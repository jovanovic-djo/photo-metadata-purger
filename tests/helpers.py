"""Shared by the tests."""

import io
import struct

import pillow_heif
from PIL import Image

pillow_heif.register_heif_opener()

FORMATS = ["JPEG", "PNG", "WEBP", "HEIF", "AVIF"]
SECRET = b"SECRET-CAMERA"
XMP = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>SECRET-CAMERA</x:xmpmeta>"


def load(data):
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def jpeg_segment(marker, payload):
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def box(kind, *parts):
    payload = b"".join(parts)
    return struct.pack(">I", len(payload) + 8) + kind + payload
