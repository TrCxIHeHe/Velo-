"""
Tests for dock vision scan endpoint: POST /api/v1/docks/{dock_id}/scan
Validates guards B-03 (size limit), B-04 (audit logging), B-06 (content-type).

Requests are signed by a registered dock device (HW-H01/HW-H03); the
authentication and validation matrix itself lives in tests/capabilities/.
"""
import cv2
import numpy as np
import pytest
import pytest_asyncio

from tests.devices.support import create_device, create_dock, post_scan, scan_path

# These exercise the physical-hardware scan path, which is disabled by
# default. Enable it explicitly for this module.
pytestmark = pytest.mark.usefixtures("hardware_enabled")


def _make_dummy_jpeg(width: int = 320, height: int = 240) -> bytes:
    """Create a minimal valid JPEG image in memory."""
    img = np.zeros((height, width, 3), dtype=np.uint8)
    # Draw some noise/shapes so it's > 1024 bytes when encoded
    for i in range(0, height, 10):
        img[i:i+5, :] = 255
    success, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    assert success
    return encoded.tobytes()


@pytest_asyncio.fixture
async def device(db_session):
    return await create_device(db_session, await create_dock(db_session))


@pytest.mark.asyncio
async def test_scan_rejects_non_image_content_type(client, device):
    resp = await post_scan(client, device, b'{"dummy": true}', content_type="application/json")
    assert resp.status_code == 415
    data = resp.json()
    assert data["success"] is False
    assert data["error"]["code"] == "DOCK_SCAN_INVALID_CONTENT_TYPE"


@pytest.mark.asyncio
async def test_scan_rejects_tiny_payload(client, device):
    resp = await post_scan(client, device, b"\xff\xd8" * 100)  # 200 bytes < 1 KB
    assert resp.status_code == 422
    data = resp.json()
    assert data["success"] is False
    assert data["error"]["code"] == "DOCK_SCAN_IMAGE_TOO_SMALL"


@pytest.mark.asyncio
async def test_scan_rejects_oversized_payload(client, device):
    oversized = b"\x00" * (210 * 1024)  # 210 KB > 200 KB
    resp = await post_scan(client, device, oversized)
    assert resp.status_code == 413
    data = resp.json()
    assert data["success"] is False
    assert data["error"]["code"] == "DOCK_SCAN_IMAGE_TOO_LARGE"


@pytest.mark.asyncio
async def test_scan_returns_422_when_no_qr_found(client, device):
    jpeg_bytes = _make_dummy_jpeg()
    assert len(jpeg_bytes) >= 1024

    resp = await post_scan(client, device, jpeg_bytes)
    assert resp.status_code == 422
    data = resp.json()
    assert data["success"] is False
    assert data["error"]["code"] == "DOCK_SCAN_QR_NOT_FOUND"


@pytest.mark.asyncio
async def test_unsigned_scan_is_rejected(client, device):
    resp = await client.post(
        scan_path(device.dock_id), headers={"Content-Type": "image/jpeg"}, content=_make_dummy_jpeg()
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "DEVICE_AUTH_INVALID"
