import io
import random

import pillow_heif
import pytest
from PIL import Image

from photo_metadata_purger import PurgeError, purge
from photo_metadata_purger.heif import _Meta, _top_level

pillow_heif.register_heif_opener()

SECRET = b"SECRET-CAMERA"
XMP = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>SECRET-CAMERA</x:xmpmeta>"
ALPHA = b"urn:mpeg:hevc:2015:auxid:1"
DEPTH = b"urn:mpeg:hevc:2015:auxid:2"


def make(fmt, mode="RGB", size=(64, 48), **options):
    image = Image.effect_noise(size, 80).convert(mode)
    if mode == "RGBA":
        image.putalpha(Image.linear_gradient("L").resize(size))
    exif = Image.Exif()
    exif[0x010F] = SECRET.decode()
    buffer = io.BytesIO()
    image.save(buffer, fmt, exif=exif, xmp=XMP, **options)
    return buffer.getvalue()


def load(data):
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def item_types(data):
    return [item.type for item in _Meta(_top_level(data)[1], data).items.values()]


@pytest.mark.parametrize("fmt", ["HEIF", "AVIF"])
@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_removes_metadata_and_keeps_pixels(fmt, mode):
    original = make(fmt, mode)
    assert SECRET in original and b"Exif" in original
    result = purge(original)
    before, after = load(original), load(result)

    assert SECRET not in result and b"Exif" not in result
    assert not after.getexif() and not after.info.get("xmp")
    assert (after.mode, after.size) == (before.mode, before.size) == (mode, (64, 48))
    assert after.tobytes() == before.tobytes()
    assert purge(result) == result


def test_drops_thumbnails():
    original = make("HEIF", size=(256, 192), thumbnails=[64])
    assert item_types(original).count(b"hvc1") == 2
    assert item_types(purge(original)) == [b"hvc1"]


def test_drops_depth_maps_but_keeps_transparency():
    original = make("HEIF", "RGBA")
    assert original.count(ALPHA) == 1
    assert ALPHA in purge(original)
    depth = original.replace(ALPHA, DEPTH)
    assert DEPTH not in purge(depth)
    assert item_types(purge(depth)) == [b"hvc1"]


def test_keeps_every_photo_and_the_primary():
    heif = pillow_heif.HeifFile()
    for colour in ("red", "green", "blue"):
        heif.add_from_pillow(Image.new("RGB", (64, 64), colour))
    buffer = io.BytesIO()
    heif.save(buffer, primary_index=1)
    before = pillow_heif.open_heif(buffer.getvalue())
    after = pillow_heif.open_heif(purge(buffer.getvalue()))
    assert after.primary_index == before.primary_index == 1
    assert [bytes(i.data) for i in after] == [bytes(i.data) for i in before]


@pytest.mark.parametrize("fmt", ["HEIF", "AVIF"])
def test_drops_extra_boxes_and_trailing_data(fmt):
    clean = purge(make(fmt))
    provenance = b"\x00\x00\x00\x15uuid" + SECRET
    assert purge(clean + provenance) == clean
    assert purge(clean + SECRET) == clean


@pytest.mark.parametrize("fmt", ["HEIF", "AVIF"])
def test_every_truncation_is_rejected(fmt):
    data = purge(make(fmt))
    for size in range(len(data)):
        with pytest.raises(PurgeError):
            purge(data[:size])


@pytest.mark.parametrize("fmt", ["HEIF", "AVIF"])
def test_corrupt_files_fail_cleanly(fmt):
    data = make(fmt, "RGBA")
    rng = random.Random(1)
    for _ in range(3000):
        damaged = bytearray(data)
        for _ in range(rng.randint(1, 4)):
            damaged[rng.randrange(900)] = rng.randrange(256)
        try:
            purge(bytes(damaged))
        except PurgeError:
            pass


def test_animation_is_rejected():
    buffer = io.BytesIO()
    frames = [Image.new("RGB", (16, 16), c) for c in ("red", "blue")]
    frames[0].save(buffer, "AVIF", save_all=True, append_images=frames[1:])
    with pytest.raises(PurgeError, match="animations"):
        purge(buffer.getvalue())
