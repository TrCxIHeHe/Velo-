"""Size-bounded request body reading for device routes (HW-H03).

The declared Content-Length is checked against the limit BEFORE any body
byte is received, and the stream is cut off as soon as it exceeds what was
declared. Chunked uploads (no Content-Length) are refused with 411.
"""
from __future__ import annotations

from fastapi import Request
from starlette.requests import ClientDisconnect

from app.core.exceptions import (
    RequestBodyIncompleteError,
    RequestBodyTooLargeError,
    RequestLengthRequiredError,
)

_MAX_LENGTH_DIGITS = 10


def declared_content_length(request: Request) -> int:
    if "chunked" in request.headers.get("transfer-encoding", "").lower():
        raise RequestLengthRequiredError()
    raw = request.headers.get("content-length")
    if raw is None or not raw.isascii() or not raw.isdigit() or len(raw) > _MAX_LENGTH_DIGITS:
        raise RequestLengthRequiredError()
    return int(raw)


def check_declared_length(
    request: Request,
    max_bytes: int,
    too_large: type[RequestBodyTooLargeError] = RequestBodyTooLargeError,
) -> int:
    declared = declared_content_length(request)
    if declared > max_bytes:
        raise too_large()
    return declared


async def read_bounded_body(
    request: Request,
    max_bytes: int,
    too_large: type[RequestBodyTooLargeError] = RequestBodyTooLargeError,
) -> bytes:
    declared = check_declared_length(request, max_bytes, too_large)
    buf = bytearray()
    try:
        async for chunk in request.stream():
            buf += chunk
            if len(buf) > declared:
                raise RequestBodyIncompleteError()
    except ClientDisconnect:
        raise RequestBodyIncompleteError() from None
    if len(buf) != declared:
        raise RequestBodyIncompleteError()
    return bytes(buf)
