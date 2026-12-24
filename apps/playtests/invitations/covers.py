"""Accept only small, noninterlaced 8-bit RGB/RGBA PNG covers."""

from struct import pack, unpack
import zlib

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_BYTES = 512 * 1024
INVALID = _("Use a noninterlaced 8-bit RGB or RGBA PNG up to 512 KiB and 1920 × 1080 pixels.")


def _chunk(kind, data):
    return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))


def clean_cover(file):
    if file.size > MAX_BYTES:
        raise ValidationError(INVALID)
    raw = file.read()
    if not raw.startswith(SIGNATURE + b"\x00\x00\x00\rIHDR") or len(raw) < 33:
        raise ValidationError(INVALID)
    header = raw[16:29]
    width, height, depth, color, compression, filters, interlace = unpack(">IIBBBBB", header)
    if not (1 <= width <= 1920 and 1 <= height <= 1080 and depth == 8 and color in (2, 6)):
        raise ValidationError(INVALID)
    if compression or filters or interlace or raw[8:33] != _chunk(b"IHDR", header):
        raise ValidationError(INVALID)

    # Drop all ancillary chunks, including text, EXIF and embedded profiles.
    image = bytearray()
    offset = 33
    while offset + 12 <= len(raw):
        size, kind = unpack(">I4s", raw[offset : offset + 8])
        end = offset + size + 12
        if end > len(raw) or zlib.crc32(raw[offset + 4 : end - 4]) != int.from_bytes(raw[end - 4 : end], "big"):
            raise ValidationError(INVALID)
        if kind == b"IEND" and not size and end == len(raw):
            break
        if kind == b"IDAT":
            image.extend(raw[offset + 8 : end - 4])
        elif not kind[:1].islower():
            raise ValidationError(INVALID)
        offset = end
    else:
        raise ValidationError(INVALID)

    stride = 1 + width * (3 if color == 2 else 4)
    expected = height * stride
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(image, expected + 1)
    except zlib.error as exc:
        raise ValidationError(INVALID) from exc
    if len(pixels) != expected or not decoder.eof or decoder.unused_data or max(pixels[::stride]) > 4:
        raise ValidationError(INVALID)
    return SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", bytes(image)) + _chunk(b"IEND", b"")
