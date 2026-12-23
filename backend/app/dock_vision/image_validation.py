"""Structural JPEG validation for dock scans (HW-H03).

Runs on the raw bytes BEFORE any decoder sees them, and before anything is
stored or written. It walks the JPEG marker segments (no pixel decoding) and
checks:

* SOI at the start, EOI at the end (only 0x00 padding may follow EOI: the
  OV2640 driver occasionally pads the DMA buffer).
* Every marker segment's length stays inside the buffer.
* Exactly one frame header (SOF0 baseline, SOF1 extended or SOF2
  progressive, 8-bit, 1 or 3 components) appears before the first SOS.
  Lossless, hierarchical and arithmetic-coded JPEGs are refused: the camera
  never produces them and they widen the decoder attack surface.
* Width/height within [MIN, MAX] (bounds decode memory: a decompression
  bomb is refused before cv2.imdecode allocates the pixel buffer).
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.exceptions import (
    DockScanImageTooSmallError,
    DockScanInvalidDimensionsError,
    DockScanInvalidImageError,
)

MIN_IMAGE_BYTES = 1_024

# OV2640 range: the firmware uses VGA (640x480); UXGA 1600x1200 is the sensor max.
MIN_WIDTH, MIN_HEIGHT = 160, 120
MAX_WIDTH, MAX_HEIGHT = 1600, 1200

_SOI, _EOI, _SOS = 0xD8, 0xD9, 0xDA
_SUPPORTED_SOF = {0xC0, 0xC1, 0xC2}
_UNSUPPORTED_SOF = {0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
# Markers without a length field.
_STANDALONE = {0x01, *range(0xD0, 0xD8)}


@dataclass(frozen=True)
class JpegInfo:
    width: int
    height: int
    components: int
    progressive: bool


def inspect_jpeg(data: bytes) -> JpegInfo:
    if len(data) < MIN_IMAGE_BYTES:
        raise DockScanImageTooSmallError()
    if data[0] != 0xFF or data[1] != _SOI:
        raise DockScanInvalidImageError()

    end = len(data)
    while end > 2 and data[end - 1] == 0x00:
        end -= 1
    if end < 4 or data[end - 2] != 0xFF or data[end - 1] != _EOI:
        raise DockScanInvalidImageError()

    info: JpegInfo | None = None
    i = 2
    while True:
        if i >= end or data[i] != 0xFF:
            raise DockScanInvalidImageError()
        while i < end and data[i] == 0xFF:  # fill bytes
            i += 1
        if i >= end:
            raise DockScanInvalidImageError()
        marker = data[i]
        i += 1
        if marker in _STANDALONE:
            continue
        if marker in (_SOI, _EOI, 0x00):
            raise DockScanInvalidImageError()
        if i + 2 > end:
            raise DockScanInvalidImageError()
        seg_len = (data[i] << 8) | data[i + 1]
        if seg_len < 2 or i + seg_len > end:
            raise DockScanInvalidImageError()
        segment = data[i + 2 : i + seg_len]

        if marker in _UNSUPPORTED_SOF:
            raise DockScanInvalidImageError()
        if marker in _SUPPORTED_SOF:
            if info is not None or len(segment) < 6:
                raise DockScanInvalidImageError()
            precision = segment[0]
            height = (segment[1] << 8) | segment[2]
            width = (segment[3] << 8) | segment[4]
            components = segment[5]
            if precision != 8 or components not in (1, 3) or len(segment) != 6 + 3 * components:
                raise DockScanInvalidImageError()
            info = JpegInfo(width, height, components, progressive=marker == 0xC2)
        if marker == _SOS:
            if info is None:
                raise DockScanInvalidImageError()
            break
        i += seg_len

    if not (MIN_WIDTH <= info.width <= MAX_WIDTH and MIN_HEIGHT <= info.height <= MAX_HEIGHT):
        raise DockScanInvalidDimensionsError()
    return info
