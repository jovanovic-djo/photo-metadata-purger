"""Remove metadata by rewriting image containers; pixel data is never re-encoded.

Each format uses an allowlist: anything not known to affect rendering is dropped.
Orientation is the one EXIF value kept, in a freshly built minimal EXIF block.
"""

import struct
import zlib

from .errors import PurgeError
from .heif import is_heif, purge_heif

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXIF_HEADER = b"Exif\x00\x00"

PNG_KEEP = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS",
    b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT", b"cICP", b"mDCV", b"cLLI",
    b"bKGD", b"pHYs",
    b"acTL", b"fcTL", b"fdAT",  # animation
}
WEBP_KEEP = {b"VP8X", b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}
WEBP_FLAG_EXIF = 0x08
WEBP_FLAG_XMP = 0x04


def purge(data: bytes) -> bytes:
    """Return a copy of an image file's bytes with its metadata removed."""
    if data.startswith(b"\xff\xd8\xff"):
        return _purge_jpeg(data)
    if data.startswith(PNG_SIGNATURE):
        return _purge_png(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _purge_webp(data)
    if is_heif(data):
        return purge_heif(data)
    raise PurgeError("unsupported format (only JPEG, PNG, WebP, HEIC and AVIF are supported)")


def _read_orientation(exif: bytes) -> int:
    """Return the EXIF orientation (1-8), or 1 if absent or unreadable."""
    if exif.startswith(EXIF_HEADER):
        exif = exif[len(EXIF_HEADER):]
    order = {b"II": "<", b"MM": ">"}.get(exif[:2])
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


def _purge_jpeg(data: bytes) -> bytes:
    jfif = b""
    body = bytearray()
    orientation = 1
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

        if marker == 0xD9:  # EOI: anything after it (previews, video) is dropped
            break

        if pos + 2 > len(data):
            raise PurgeError("truncated JPEG")
        (length,) = struct.unpack_from(">H", data, pos)
        end = pos + length
        if length < 2 or end > len(data):
            raise PurgeError("malformed or truncated JPEG")
        payload = data[pos + 2:end]
        pos = end
        segment = b"\xff" + bytes([marker]) + struct.pack(">H", length) + payload

        if marker == 0xE0:
            if payload.startswith(b"JFIF\x00") and len(payload) >= 14 and not jfif:
                # Keep version and density, but drop any embedded thumbnail.
                jfif = b"\xff\xe0\x00\x10" + payload[:12] + b"\x00\x00"
        elif marker == 0xE1:
            if payload.startswith(EXIF_HEADER) and orientation == 1:
                orientation = _read_orientation(payload)
        elif marker == 0xE2:
            if payload.startswith(b"ICC_PROFILE\x00"):
                body += segment
        elif marker == 0xEE:
            if payload.startswith(b"Adobe") and len(payload) >= 12:
                body += b"\xff\xee\x00\x0e" + payload[:12]  # defines the colour transform
        elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
            pass  # other application data and comments
        elif 0xC0 <= marker <= 0xCF or 0xDA <= marker <= 0xDF:
            body += segment
            if marker == 0xDA:
                scan_end = _jpeg_scan_end(data, pos)
                body += data[pos:scan_end]
                pos = scan_end
        else:
            raise PurgeError(f"unexpected JPEG marker 0x{marker:02X}")

    exif = b""
    if orientation != 1:
        payload = EXIF_HEADER + _orientation_exif(orientation)
        exif = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    return b"\xff\xd8" + jfif + exif + bytes(body) + b"\xff\xd9"


def _jpeg_scan_end(data: bytes, pos: int) -> int:
    """Return the offset of the marker that ends the entropy-coded data."""
    while True:
        pos = data.find(b"\xff", pos)
        if pos < 0 or pos + 1 >= len(data):
            raise PurgeError("truncated JPEG")
        following = data[pos + 1]
        if following == 0xFF:
            pos += 1
        elif following == 0x00 or 0xD0 <= following <= 0xD7:
            pos += 2  # stuffed byte or restart marker
        else:
            return pos


# --- PNG --------------------------------------------------------------------


def _purge_png(data: bytes) -> bytes:
    chunks = []
    orientation = 1
    pos = len(PNG_SIGNATURE)
    while True:
        if pos + 12 > len(data):
            raise PurgeError("truncated PNG")
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        if end > len(data):
            raise PurgeError("truncated PNG")
        if kind in PNG_KEEP:
            chunks.append((kind, data[pos:end]))
        elif kind == b"eXIf":
            orientation = _read_orientation(data[pos + 8:end - 4])
        elif not kind[0] & 0x20:
            raise PurgeError(f"unknown critical PNG chunk {kind!r}")
        pos = end
        if kind == b"IEND":  # anything after it is dropped
            break

    out = bytearray(PNG_SIGNATURE)
    for kind, chunk in chunks:
        out += chunk
        if kind == b"IHDR" and orientation != 1:
            body = b"eXIf" + _orientation_exif(orientation)
            out += struct.pack(">I", len(body) - 4) + body
            out += struct.pack(">I", zlib.crc32(body))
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
        header = bytearray(chunks[0][1])
        header[0] &= ~(WEBP_FLAG_EXIF | WEBP_FLAG_XMP) & 0xFF
        if orientation != 1:
            header[0] |= WEBP_FLAG_EXIF
            chunks.append((b"EXIF", _orientation_exif(orientation)))
        chunks[0] = (b"VP8X", bytes(header))

    body = b"WEBP" + b"".join(_riff_chunk(k, p) for k, p in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body
