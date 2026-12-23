"""Reject physical-hardware routes before any request body is received.

FastAPI reads and parses the request body (``/rides/confirm`` declares a
Pydantic body; ``/docks/{id}/scan`` reads raw image bytes) *before* route
dependencies run, so a dependency alone cannot prevent body processing. This
pure ASGI middleware answers 503 ``HARDWARE_DISABLED`` without ever calling
``receive()`` while hardware is disabled. ``require_hardware_enabled`` remains
on the routes as defense in depth.
"""
from __future__ import annotations

import json
import re

from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.core.exceptions import HardwareDisabledError

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def _hardware_route_patterns(prefix: str) -> list[re.Pattern[str]]:
    p = re.escape(prefix.rstrip("/"))
    return [
        re.compile(rf"^{p}/rides/confirm/?$"),
        re.compile(rf"^{p}/docks/{_UUID}/scan/?$"),
    ]


class HardwareGateMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.patterns = _hardware_route_patterns(settings.API_V1_PREFIX)

    def _is_hardware_route(self, scope: Scope) -> bool:
        return scope.get("method") == "POST" and any(
            p.match(scope.get("path", "")) for p in self.patterns
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or settings.HARDWARE_ENABLED or not self._is_hardware_route(scope):
            await self.app(scope, receive, send)
            return
        exc = HardwareDisabledError()
        body = json.dumps(
            {"success": False, "error": {"code": exc.code, "message": exc.message}}
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": exc.http_status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    # The request body was never read; don't reuse the connection.
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


async def require_hardware_enabled() -> None:
    """Route-level defense in depth (the middleware normally answers first)."""
    if not settings.HARDWARE_ENABLED:
        raise HardwareDisabledError()
