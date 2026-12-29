import io
import struct

import pytest
from PIL import Image, ImageCms, PngImagePlugin

from photo_metadata_purger import PurgeError, purge

SECRET = b"SECRET-CAMERA"
ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
XMP = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>SECRET-CAMERA</x:xmpmeta>"


def make(fmt, orientation=6, mode="RGB", **options):
    image = Image.effect_noise((48, 32), 80).convert(mode)
    exif = Image.Exif()
    exif[0x010F] = SECRET.decode()
    exif[0x0112] = orientation
    exif.get_ifd(0x8825)[1] = "N"
    exif.get_ifd(0x8825)[2] = (51.0, 30.0, 0.0)
    if fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_text("Author", SECRET.decode())
        info.add_itxt("XML:com.adobe.xmp", XMP.decode())
        options["pnginfo"] = info
    else:
        options["xmp"] = XMP
    if fmt == "JPEG":
        options["comment"] = SECRET
    buffer = io.BytesIO()
    image.save(buffer, fmt, exif=exif, icc_profile=ICC, **options)
    return buffer.getvalue()


def load(data):
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


CASES = [
    ("JPEG", {}),
    ("JPEG", {"progressive": True}),
    ("JPEG", {"restart_marker_blocks": 2}),
    ("JPEG", {"mode": "CMYK"}),
    ("PNG", {}),
    ("PNG", {"mode": "RGBA"}),
    ("WEBP", {}),
    ("WEBP", {"lossless": True, "mode": "RGBA"}),
]


@pytest.mark.parametrize("fmt, options", CASES)
def test_removes_metadata_and_keeps_pixels(fmt, options):
    original = make(fmt, **options)
    assert SECRET in original
    result = purge(original)
    before, after = load(original), load(result)

    assert SECRET not in result
    assert dict(after.getexif()) == {0x0112: 6}
    assert after.mode == before.mode
    assert after.tobytes() == before.tobytes()
    assert after.info["icc_profile"] == ICC
    assert purge(result) == result


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_normal_orientation_leaves_no_exif(fmt):
    assert not load(purge(make(fmt, orientation=1))).getexif()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_drops_trailing_data(fmt):
    clean = purge(make(fmt))
    assert purge(clean + SECRET) == clean


def test_drops_jpeg_vendor_segments():
    data = make("JPEG")
    payload = b"MPF\x00" + SECRET
    segment = b"\xff\xe2" + struct.pack(">H", len(payload) + 2) + payload
    assert purge(data[:2] + segment + data[2:]) == purge(data)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_keeps_animation(fmt):
    frames = [Image.new("RGB", (16, 16), c) for c in ("red", "green", "blue")]
    buffer = io.BytesIO()
    frames[0].save(buffer, fmt, save_all=True, append_images=frames[1:], duration=100)
    before, after = load(buffer.getvalue()), load(purge(buffer.getvalue()))
    assert after.n_frames == before.n_frames == 3
    for i in range(3):
        before.seek(i)
        after.seek(i)
        assert after.convert("RGB").tobytes() == before.convert("RGB").tobytes()


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_every_truncation_is_rejected(fmt):
    data = purge(make(fmt))
    for size in range(len(data)):
        with pytest.raises(PurgeError):
            purge(data[:size])


def test_rejects_unsupported_format():
    with pytest.raises(PurgeError, match="unsupported"):
        purge(b"GIF89a")
