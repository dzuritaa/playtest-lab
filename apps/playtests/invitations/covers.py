"""Accept only small, noninterlaced 8-bit RGB, RGBA or indexed PNG covers."""

from struct import pack, unpack
import zlib

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_BYTES = 512 * 1024
INVALID = _("Use a noninterlaced 8-bit RGB, RGBA or indexed PNG up to 512 KiB and 1920 × 1080 pixels.")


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
    if not (1 <= width <= 1920 and 1 <= height <= 1080 and depth == 8 and color in (2, 3, 6)):
        raise ValidationError(INVALID)
    if compression or filters or interlace or raw[8:33] != _chunk(b"IHDR", header):
        raise ValidationError(INVALID)

    # Drop all ancillary chunks (text, EXIF, profiles), keeping PLTE/tRNS only for indexed PNGs.
    image = bytearray()
    palette = None
    transparency = None
    offset = 33
    while offset + 12 <= len(raw):
        size, kind = unpack(">I4s", raw[offset : offset + 8])
        end = offset + size + 12
        if end > len(raw) or zlib.crc32(raw[offset + 4 : end - 4]) != int.from_bytes(raw[end - 4 : end], "big"):
            raise ValidationError(INVALID)
        payload = raw[offset + 8 : end - 4]
        if kind == b"IEND" and not size and end == len(raw):
            break
        if kind == b"IDAT":
            image.extend(payload)
        elif kind == b"PLTE":
            if color != 3 or palette is not None or image or not (3 <= size <= 768) or size % 3 != 0:
                raise ValidationError(INVALID)
            palette = payload
        elif kind == b"tRNS" and color == 3:
            if palette is None or transparency is not None or image or not (1 <= size <= len(palette) // 3):
                raise ValidationError(INVALID)
            transparency = payload
        elif not kind[:1].islower():
            raise ValidationError(INVALID)
        offset = end
    else:
        raise ValidationError(INVALID)

    if color == 3 and palette is None:
        raise ValidationError(INVALID)

    bytes_per_pixel = 1 if color == 3 else (3 if color == 2 else 4)
    stride = 1 + width * bytes_per_pixel
    expected = height * stride
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(image, expected + 1)
    except zlib.error as exc:
        raise ValidationError(INVALID) from exc
    if len(pixels) != expected or not decoder.eof or decoder.unused_data or max(pixels[::stride]) > 4:
        raise ValidationError(INVALID)

    chunks = [SIGNATURE, _chunk(b"IHDR", header)]
    if palette is not None:
        chunks.append(_chunk(b"PLTE", palette))
        if transparency is not None:
            chunks.append(_chunk(b"tRNS", transparency))
    chunks.extend([_chunk(b"IDAT", bytes(image)), _chunk(b"IEND", b"")])
    return b"".join(chunks)
