"""Remove metadata by rewriting image containers; pixel data is never re-encoded.

Each format uses an allowlist: anything not known to affect rendering is dropped.
Orientation is the one EXIF value kept, in a freshly built minimal EXIF block.
"""

import re
import struct
import zlib

from .errors import PurgeError
from .heif import is_heif, purge_heif

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXIF_HEADER = b"Exif\x00\x00"
# Inside image data, 0xFF is followed by 0x00 (a literal 0xFF), a restart marker
# (0xD0-0xD7) or padding (0xFF). Anything else is the next marker.
JPEG_SCAN_END = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]", re.DOTALL)

PNG_KEEP = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS",
    b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"cICP", b"mDCV", b"cLLI",
    b"bKGD", b"pHYs",
    b"acTL", b"fcTL", b"fdAT",  # animation
}
WEBP_KEEP = {b"VP8X", b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}
WEBP_FLAG_EXIF = 0x08
WEBP_FLAG_XMP = 0x04


def image_format(data: bytes) -> str:
    """Return the format of an image file, judged by its contents."""
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data.startswith(PNG_SIGNATURE):
        return "PNG"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WebP"
    if is_heif(data):
        return "HEIF"
    raise PurgeError("unsupported format (only JPEG, PNG, WebP, HEIC and AVIF are supported)")


def purge(data: bytes) -> bytes:
    """Return a copy of an image file's bytes with its metadata removed."""
    cleaners = {
        "JPEG": _purge_jpeg, "PNG": _purge_png, "WebP": _purge_webp, "HEIF": purge_heif,
    }
    return cleaners[image_format(data)](data)


def _tiff(exif: bytes):
    """Return (byte order, TIFF data) of an EXIF block; the order is None if invalid."""
    if exif.startswith(EXIF_HEADER):
        exif = exif[len(EXIF_HEADER):]
    return {b"II": "<", b"MM": ">"}.get(exif[:2]), exif


def _read_orientation(exif: bytes) -> int:
    """Return the EXIF orientation (1-8), or 1 if absent or unreadable."""
    order, exif = _tiff(exif)
    if order is None:
        return 1
    try:
        (ifd,) = struct.unpack_from(order + "I", exif, 4)
        (count,) = struct.unpack_from(order + "H", exif, ifd)
        for i in range(count):
            entry = ifd + 2 + i * 12
            tag, kind = struct.unpack_from(order + "HH", exif, entry)
            if tag == 0x0112 and kind == 3:
                (value,) = struct.unpack_from(order + "H", exif, entry + 8)
                return value if 1 <= value <= 8 else 1
    except struct.error:
        pass
    return 1


def _orientation_exif(orientation: int) -> bytes:
    """Build a TIFF-structured EXIF block holding only the orientation tag."""
    return (
        b"MM\x00\x2a" + struct.pack(">IH", 8, 1)
        + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
        + struct.pack(">I", 0)
    )


# --- JPEG -------------------------------------------------------------------


def _jpeg_segments(data: bytes):
    """Yield (marker, payload, following data) for each segment of a JPEG.

    The following data is the compressed image after a scan header, and whatever
    comes after the end of the image for the final marker. Otherwise it is empty.
    """
    pos = 2
    while True:
        if data[pos:pos + 1] != b"\xff":
            raise PurgeError("malformed or truncated JPEG")
        while data[pos:pos + 1] == b"\xff":  # markers may be padded with 0xFF
            pos += 1
        if pos >= len(data):
            raise PurgeError("truncated JPEG")
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            yield marker, b"", data[pos:]
            return

        if pos + 2 > len(data):
            raise PurgeError("truncated JPEG")
        (length,) = struct.unpack_from(">H", data, pos)
        end = pos + length
        if length < 2 or end > len(data):
            raise PurgeError("malformed or truncated JPEG")
        payload = data[pos + 2:end]
        pos = _jpeg_scan_end(data, end) if marker == 0xDA else end
        yield marker, payload, data[end:pos]


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def _purge_jpeg(data: bytes) -> bytes:
    jfif = b""
    body = bytearray()
    orientation = 1
    for marker, payload, following in _jpeg_segments(data):
        if marker == 0xD9:
            pass  # anything after the image (previews, video) is dropped
        elif marker == 0xE0:
            if payload.startswith(b"JFIF\x00") and len(payload) >= 14 and not jfif:
                # Keep version and density, but drop any embedded thumbnail.
                jfif = _jpeg_segment(marker, payload[:12] + b"\x00\x00")
        elif marker == 0xE1:
            if payload.startswith(EXIF_HEADER) and orientation == 1:
                orientation = _read_orientation(payload)
        elif marker == 0xE2:
            if payload.startswith(b"ICC_PROFILE\x00"):
                body += _jpeg_segment(marker, payload)
        elif marker == 0xEE:
            if payload.startswith(b"Adobe") and len(payload) >= 12:
                body += _jpeg_segment(marker, payload[:12])  # defines the colour transform
        elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
            pass  # other application data and comments
        elif 0xC0 <= marker <= 0xCF or 0xDA <= marker <= 0xDF:
            body += _jpeg_segment(marker, payload) + following
        else:
            raise PurgeError(f"unexpected JPEG marker 0x{marker:02X}")

    exif = b""
    if orientation != 1:
        exif = _jpeg_segment(0xE1, EXIF_HEADER + _orientation_exif(orientation))
    return b"\xff\xd8" + jfif + exif + bytes(body) + b"\xff\xd9"


def _jpeg_scan_end(data: bytes, pos: int) -> int:
    """Return the offset of the marker that ends the entropy-coded data."""
    marker = JPEG_SCAN_END.search(data, pos)
    if marker is None:
        raise PurgeError("truncated JPEG")
    return marker.start()


# --- PNG --------------------------------------------------------------------


def _png_chunks(data: bytes):
    """Yield (type, start, end) for each chunk of a PNG, up to the end marker."""
    pos = len(PNG_SIGNATURE)
    kind = b""
    while kind != b"IEND":
        if pos + 12 > len(data):
            raise PurgeError("truncated PNG")
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        if end > len(data):
            raise PurgeError("truncated PNG")
        yield kind, pos, end
        pos = end


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    checksum = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)


def _purge_png(data: bytes) -> bytes:
    chunks = []
    orientation = 1
    for kind, start, end in _png_chunks(data):
        if kind == b"IEND":  # written anew, as data could be hidden in it
            chunks.append((kind, _png_chunk(kind, b"")))
        elif kind in PNG_KEEP:
            chunks.append((kind, data[start:end]))
        elif kind == b"eXIf":
            orientation = _read_orientation(data[start + 8:end - 4])
        elif not kind[0] & 0x20:
            raise PurgeError(f"unknown critical PNG chunk {kind!r}")

    out = bytearray(PNG_SIGNATURE)
    for kind, chunk in chunks:
        out += chunk
        if kind == b"IHDR" and orientation != 1:
            out += _png_chunk(b"eXIf", _orientation_exif(orientation))
    return bytes(out)


# --- WebP -------------------------------------------------------------------


def _riff_chunks(data: bytes):
    pos = 0
    while pos < len(data):
        if pos + 8 > len(data):
            raise PurgeError("truncated WebP")
        kind, size = struct.unpack_from("<4sI", data, pos)
        if pos + 8 + size > len(data):
            raise PurgeError("truncated WebP")
        yield kind, data[pos + 8:pos + 8 + size]
        pos += 8 + size + (size & 1)


def _riff_chunk(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("<I", len(payload)) + payload + b"\x00" * (len(payload) & 1)


def _purge_webp(data: bytes) -> bytes:
    (riff_size,) = struct.unpack_from("<I", data, 4)
    if riff_size + 8 > len(data):
        raise PurgeError("truncated WebP")
    chunks = []
    orientation = 1
    for kind, payload in _riff_chunks(data[12:riff_size + 8]):
        if kind == b"EXIF":
            orientation = _read_orientation(payload)
        elif kind == b"ANMF":
            frame = b"".join(
                _riff_chunk(k, p) for k, p in _riff_chunks(payload[16:]) if k in WEBP_KEEP
            )
            chunks.append((kind, payload[:16] + frame))
        elif kind in WEBP_KEEP:
            chunks.append((kind, payload))

    extended = bool(chunks) and chunks[0][0] == b"VP8X" and len(chunks[0][1]) >= 10
    if extended:
        header = bytearray(chunks[0][1][:10])  # data could be hidden after it
        header[0] &= ~(WEBP_FLAG_EXIF | WEBP_FLAG_XMP) & 0xFF
        if orientation != 1:
            header[0] |= WEBP_FLAG_EXIF
            chunks.append((b"EXIF", _orientation_exif(orientation)))
        chunks[0] = (b"VP8X", bytes(header))

    body = b"WEBP" + b"".join(_riff_chunk(k, p) for k, p in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body
