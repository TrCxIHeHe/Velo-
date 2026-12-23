"""S-H09 (Stage 1 boundary) and the documented error envelope.

* Hardware routes answer 503 HARDWARE_DISABLED before any request body is
  received (FastAPI would otherwise read/parse the body before dependencies).
* Dependency-raised 401/403 and request-validation 422 errors use the
  {"success": false, "error": {...}} envelope.
"""
import json
import uuid

import pytest

from app.main import app


async def _raw_asgi_post(path: str, body: bytes, content_type: bytes = b"application/json"):
    """Drive the ASGI app directly and record whether receive() was called."""
    received = {"calls": 0}
    sent: list[dict] = []

    async def receive():
        received["calls"] += 1
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "",
        "headers": [(b"content-type", content_type), (b"content-length", str(len(body)).encode())],
        "client": ("127.0.0.1", 1234), "server": ("test", 80),
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], json.loads(payload), received["calls"]


class TestHardwareGate:
    # Bodies are built inside the test: a 300 KB parametrize value would end
    # up in the test id and overflow PYTEST_CURRENT_TEST (32 767-char limit
    # on Windows).
    @pytest.mark.parametrize(
        "path,body_size,ctype",
        [
            ("/api/v1/rides/confirm", None, b"application/json"),
            ("/api/v1/rides/confirm", 0, b"application/json"),
            (f"/api/v1/docks/{uuid.uuid4()}/scan", 300_000, b"image/jpeg"),
        ],
        ids=["confirm-malformed-json", "confirm-invalid-body", "scan-oversized-image"],
    )
    async def test_rejected_before_body_is_received(self, path, body_size, ctype, debug_scan_dir):
        if body_size is None:
            body = b"{not json at all"
        elif body_size == 0:
            body = b'{"ride_token": "x"}'
        else:
            body = b"\xff" * body_size
        status, payload, receive_calls = await _raw_asgi_post(path, body, ctype)
        assert status == 503
        assert payload == {
            "success": False,
            "error": {"code": "HARDWARE_DISABLED", "message": payload["error"]["message"]},
        }
        assert receive_calls == 0
        assert not debug_scan_dir.exists() or not any(debug_scan_dir.iterdir())

    async def test_route_dependency_is_defense_in_depth(self):
        from app.core.exceptions import HardwareDisabledError
        from app.core.hardware_gate import require_hardware_enabled

        with pytest.raises(HardwareDisabledError):
            await require_hardware_enabled()

    async def test_other_routes_are_not_gated(self, client):
        resp = await client.get("/api/v1/docks")
        assert resp.status_code == 200

    async def test_gate_lifts_when_enabled_in_test_env(self, client, hardware_enabled):
        resp = await client.post("/api/v1/rides/confirm", json={})
        # Gate is open: the request reached device authentication (HW-H01).
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "DEVICE_AUTH_INVALID"


class TestErrorEnvelope:
    async def test_missing_bearer_uses_envelope(self, client):
        resp = await client.get("/api/v1/wallet")
        assert resp.status_code == 401
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "AUTH_INVALID_TOKEN"
        assert "detail" not in body

    async def test_forbidden_uses_envelope(self, client, auth_headers):
        resp = await client.get("/api/v1/docks/vehicles/all", headers=auth_headers)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "AUTH_FORBIDDEN"

    async def test_validation_error_uses_envelope_without_echoing_input(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/rides/token", json={"dock_id": "secret-looking-value"}, headers=auth_headers
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert "secret-looking-value" not in resp.text

    async def test_unknown_route_uses_envelope(self, client):
        resp = await client.get("/api/v1/definitely-not-a-route")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "NOT_FOUND"
