"""Capability ``authenticated_camera_scan`` (HW-H03): POST /docks/{id}/scan
accepts only authenticated, size-bounded, structurally valid JPEGs, rate
limited per device, and validates everything before any side effect.
The hardware gate (503 before the body is read) is unchanged.
"""
from __future__ import annotations

import time
import types

import cv2
import numpy as np
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.core.exceptions import (
    DockScanImageTooSmallError,
    DockScanInvalidDimensionsError,
    DockScanInvalidImageError,
)
from app.devices import auth as device_auth
from app.dock_vision.image_validation import inspect_jpeg
from app.models import AuditLog
from app.models.device import DockDevice
from tests.devices.support import (
    create_device,
    create_dock,
    hardware_ride,
    post_scan,
    raw_asgi_post,
    scan_path,
)
from tests.dock.qr_frames import frame_with_qr, frame_without_qr

pytestmark = pytest.mark.usefixtures("hardware_enabled")

FRAME = frame_without_qr(seed=21)


def _jpeg(width, height, *, noise=True, progressive=False, quality=90) -> bytes:
    rng = np.random.default_rng(width * height)
    if noise:
        img = rng.integers(0, 255, (height, width, 3), dtype=np.uint8)
    else:
        img = np.full((height, width, 3), 128, np.uint8)
    params = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
    if progressive:
        params += [int(cv2.IMWRITE_JPEG_PROGRESSIVE), 1]
    ok, enc = cv2.imencode(".jpg", img, params)
    assert ok
    return enc.tobytes()


def _patch_marker(data: bytes, marker: bytes, new_marker: bytes) -> bytes:
    i = data.index(marker)
    return data[:i] + new_marker + data[i + len(new_marker):]


@pytest_asyncio.fixture
async def device(db_session):
    return await create_device(db_session, await create_dock(db_session))


async def _no_side_effects(db_session, device, debug_scan_dir):
    db_session.expire_all()
    assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())
    assert (await db_session.execute(select(AuditLog))).scalars().all() == []
    assert (await db_session.get(DockDevice, device.device_id)).last_seen_at is None


# ── Success ──────────────────────────────────────────────────────────────────

async def test_authenticated_scan_success(client, db_session, redis_mock, debug_scan_dir):
    dock_id, _, token, _ = await hardware_ride(db_session, redis_mock)
    device = await create_device(db_session, dock_id)
    jpeg = frame_with_qr(token)
    resp = await post_scan(client, device, jpeg)
    assert resp.status_code == 200 and resp.json()["data"]["status"] == "ACTIVE"
    assert (debug_scan_dir / "latest.jpg").read_bytes() == jpeg


# ── Authentication ───────────────────────────────────────────────────────────

async def test_unauthenticated_scan_rejected_without_reading_body(client, device, debug_scan_dir):
    status, body, _, receive_calls = await raw_asgi_post(
        scan_path(device.dock_id), {"content-type": "image/jpeg"}, [FRAME]
    )
    assert status == 401 and body["error"]["code"] == "DEVICE_AUTH_INVALID"
    assert receive_calls == 0
    assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())


async def test_invalid_device_rejected(client, db_session, debug_scan_dir):
    revoked = await create_device(db_session, await create_dock(db_session), status="REVOKED")
    resp = await post_scan(client, revoked, FRAME)
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "DEVICE_AUTH_INVALID"
    await _no_side_effects(db_session, revoked, debug_scan_dir)


async def test_dock_identity_mismatch(client, db_session, device, debug_scan_dir):
    other_dock = await create_dock(db_session)
    resp = await post_scan(client, device, FRAME, dock_id=other_dock)
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "DEVICE_DOCK_MISMATCH"
    await _no_side_effects(db_session, device, debug_scan_dir)


# ── Size limits, before the body is read ─────────────────────────────────────

async def test_oversized_body_refused_from_content_length_before_reading(
    client, db_session, device, debug_scan_dir
):
    big = b"\xff\xd8" + b"\x00" * (settings.DOCK_SCAN_MAX_IMAGE_BYTES + 10)
    path = scan_path(device.dock_id)
    headers = {"content-type": "image/jpeg", **device.sign("POST", path, big)}
    status, body, _, receive_calls = await raw_asgi_post(path, headers, [big])
    assert status == 413 and body["error"]["code"] == "DOCK_SCAN_IMAGE_TOO_LARGE"
    assert receive_calls == 0
    await _no_side_effects(db_session, device, debug_scan_dir)


async def test_missing_content_length_refused(client, device):
    path = scan_path(device.dock_id)
    headers = {
        "content-type": "image/jpeg", "transfer-encoding": "chunked",
        **device.sign("POST", path, FRAME),
    }
    status, body, _, receive_calls = await raw_asgi_post(
        path, headers, [FRAME[:500], FRAME[500:]], content_length=None
    )
    assert status == 411 and body["error"]["code"] == "REQUEST_LENGTH_REQUIRED"
    assert receive_calls == 0


@pytest.mark.parametrize("declared_delta", [-100, +100])
async def test_body_not_matching_content_length_refused(client, device, declared_delta):
    path = scan_path(device.dock_id)
    headers = {"content-type": "image/jpeg", **device.sign("POST", path, FRAME)}
    status, body, _, _ = await raw_asgi_post(
        path, headers, [FRAME[:2000], FRAME[2000:]], content_length=len(FRAME) + declared_delta
    )
    assert status == 400 and body["error"]["code"] == "REQUEST_BODY_INCOMPLETE"


async def test_body_streaming_stops_once_over_declared_length(client, device):
    """A client streaming more than it declared is cut off without buffering it all."""
    path = scan_path(device.dock_id)
    headers = {"content-type": "image/jpeg", **device.sign("POST", path, FRAME)}
    chunks = [FRAME] + [b"\x00" * 1024] * 50
    status, body, _, receive_calls = await raw_asgi_post(
        path, headers, chunks, content_length=len(FRAME)
    )
    assert status == 400 and body["error"]["code"] == "REQUEST_BODY_INCOMPLETE"
    assert receive_calls <= 2


# ── Image validation ─────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "build",
    [
        lambda: b"\x00" * 4096,
        lambda: FRAME[:-200],  # truncated: no EOI
        lambda: cv2.imencode(".png", np.zeros((240, 320, 3), np.uint8) + 7)[1].tobytes() + b"\x00" * 2048,
        lambda: _patch_marker(FRAME, b"\xff\xc0", b"\xff\xc3"),  # lossless SOF3
        lambda: b"\xff\xd8\xff\xda\x00\x08" + b"\x01" * 6 + b"\x11" * 1100 + b"\xff\xd9",  # SOS before SOF
    ],
    ids=["zeros", "truncated", "png", "lossless-sof3", "sos-before-sof"],
)
async def test_invalid_jpeg_rejected_before_side_effects(
    client, db_session, device, debug_scan_dir, build
):
    resp = await post_scan(client, device, build())
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "DOCK_SCAN_INVALID_IMAGE"
    await _no_side_effects(db_session, device, debug_scan_dir)


@pytest.mark.parametrize(
    "width,height", [(100, 80), (320, 100), (1700, 1100), (1200, 1300)],
)
async def test_invalid_dimensions_rejected(client, db_session, device, debug_scan_dir, width, height):
    jpeg = _jpeg(width, height, noise=width * height < 100_000)
    assert len(jpeg) < settings.DOCK_SCAN_MAX_IMAGE_BYTES
    resp = await post_scan(client, device, jpeg)
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "DOCK_SCAN_INVALID_DIMENSIONS"
    await _no_side_effects(db_session, device, debug_scan_dir)


def test_inspect_jpeg_accepts_camera_shapes():
    assert inspect_jpeg(FRAME).width == 320
    vga = inspect_jpeg(_jpeg(640, 480, noise=False))
    assert (vga.width, vga.height, vga.progressive) == (640, 480, False)
    assert inspect_jpeg(_jpeg(640, 480, progressive=True, noise=False)).progressive
    assert inspect_jpeg(FRAME + b"\x00" * 64).height == 240  # OV2640 DMA padding


def test_inspect_jpeg_rejections():
    with pytest.raises(DockScanImageTooSmallError):
        inspect_jpeg(b"\xff\xd8\xff\xd9")
    with pytest.raises(DockScanInvalidImageError):
        inspect_jpeg(FRAME + b"\x01" * 64)  # non-zero junk after EOI
    i = FRAME.index(b"\xff\xdb") + 2  # DQT length -> past the end
    with pytest.raises(DockScanInvalidImageError):
        inspect_jpeg(FRAME[:i] + b"\xff\xff" + FRAME[i + 2:])
    i = FRAME.index(b"\xff\xc0") + 4  # precision 12
    with pytest.raises(DockScanInvalidImageError):
        inspect_jpeg(FRAME[:i] + b"\x0c" + FRAME[i + 1:])
    with pytest.raises(DockScanInvalidDimensionsError):
        inspect_jpeg(_jpeg(150, 120, noise=True))


# ── Rate limiting ────────────────────────────────────────────────────────────

async def test_per_device_rate_limit(client, db_session, device, monkeypatch):
    monkeypatch.setattr(settings, "DEVICE_RATE_LIMIT_PER_MINUTE", 2)
    # Pin the limiter's clock inside one window so the test cannot straddle a minute.
    fixed = (int(time.time()) // 60) * 60 + 5
    monkeypatch.setattr(device_auth, "time", types.SimpleNamespace(time=lambda: float(fixed)))

    for _ in range(2):
        assert (await post_scan(client, device, FRAME, timestamp=fixed)).status_code == 422
    limited = await post_scan(client, device, FRAME, timestamp=fixed)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "DEVICE_RATE_LIMITED"
    assert limited.headers["retry-after"] == "55"

    other = await create_device(db_session, await create_dock(db_session))
    assert (await post_scan(client, other, FRAME, timestamp=fixed)).status_code == 422


# ── Hardware gate unchanged ──────────────────────────────────────────────────

async def test_hardware_disabled_refuses_before_auth_and_body(
    client, device, redis_mock, monkeypatch, debug_scan_dir
):
    monkeypatch.setattr(settings, "HARDWARE_ENABLED", False)
    path = scan_path(device.dock_id)
    headers = {"content-type": "image/jpeg", **device.sign("POST", path, FRAME)}
    status, body, _, receive_calls = await raw_asgi_post(path, headers, [FRAME])
    assert status == 503 and body["error"]["code"] == "HARDWARE_DISABLED"
    assert receive_calls == 0
    assert await redis_mock.keys("velo:device_nonce:*") == []  # nonce not consumed
    assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())
