import io
import random
import struct

import pillow_heif
import pytest
from PIL import Image, PngImagePlugin

from photo_metadata_purger import PurgeError, inspect, purge
from photo_metadata_purger.cli import main

pillow_heif.register_heif_opener()

XMP = (
    b"<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF><rdf:Description xmp:CreateDate='2026-01-02'"
    b" Iptc4xmpExt:DigitalSourceType='http://cv.iptc.org/newscodes/digitalsourcetype/"
    b"trainedAlgorithmicMedia'><dc:creator><rdf:Seq><rdf:li>Jane Doe</rdf:li></rdf:Seq>"
    b"</dc:creator><photoshop:City>Paris</photoshop:City></rdf:Description></rdf:RDF></x:xmpmeta>"
)
FORMATS = ["JPEG", "PNG", "WEBP", "HEIF", "AVIF"]


def make(fmt, **options):
    exif = Image.Exif()
    exif[0x010F] = "Acme"
    exif[0x0112] = 6
    exif[0x013B] = "Jane \x1b[31mDoe"
    exif.get_ifd(0x8769)[0x9003] = "2026:01:02 03:04:05"
    exif.get_ifd(0x8769)[0xA431] = "SN123"
    exif.get_ifd(0x8769)[0x829A] = 0.01
    gps = exif.get_ifd(0x8825)
    gps.update({1: "S", 2: (33.0, 30.0, 0.0), 3: "E", 4: (151.0, 15.0, 0.0)})
    if fmt == "PNG":
        info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", XMP.decode())
        info.add_text("parameters", "a cat, Steps: 20", zip=True)
        options["pnginfo"] = info
    else:
        options["xmp"] = XMP
    buffer = io.BytesIO()
    Image.effect_noise((64, 48), 80).convert("RGB").save(buffer, fmt, exif=exif, **options)
    return buffer.getvalue()


@pytest.mark.parametrize("fmt", FORMATS)
def test_groups_metadata(fmt):
    found = inspect(make(fmt))
    assert ("Artist", "Jane [31mDoe") in found["Owner"]  # no escape character
    assert ("Creator", "Jane Doe") in found["Owner"]
    assert found["Device"] == [("Make", "Acme"), ("Camera serial number", "SN123")]
    assert sorted(found["Location"]) == [
        ("City", "Paris"), ("GPS position", "-33.50000, 151.25000"),
    ]
    assert ("Taken", "2026:01:02 03:04:05") in found["Date and time"]
    assert ("CreateDate", "2026-01-02") in found["Date and time"]
    assert ("DigitalSourceType", "trainedAlgorithmicMedia") in found["AI and origin"]
    assert found["Camera settings"] == [("Exposure, lens and similar", "1 fields")]
    if fmt == "PNG":
        assert ("parameters", "a cat, Steps: 20") in found["AI and origin"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_nothing_is_found_after_cleaning(fmt):
    assert inspect(purge(make(fmt))) == {}


def test_jpeg_iptc_credentials_and_trailing_data():
    def segment(marker, payload):
        return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload

    iptc = b"\x1c\x02\x50\x00\x04Jane\x1c\x02\x5a\x00\x05Paris"
    photoshop = b"Photoshop 3.0\x008BIM\x04\x04\x00\x00" + struct.pack(">I", len(iptc)) + iptc
    data = purge(make("JPEG"))
    data = data[:2] + segment(0xED, photoshop) + segment(0xEB, b"JP..jumbc2pa") + data[2:]
    assert inspect(data + b"video") == {
        "Owner": [("By-line", "Jane")],
        "Location": [("City", "Paris")],
        "AI and origin": [("Content Credentials (C2PA)", "")],
        "Other": [("Data after the image", "5 bytes")],
    }


@pytest.mark.parametrize("fmt", FORMATS)
def test_corrupt_files_fail_cleanly(fmt):
    data = make(fmt)
    rng = random.Random(1)
    for _ in range(1500):
        damaged = bytearray(data)
        for _ in range(rng.randint(1, 4)):
            damaged[rng.randrange(min(len(data), 1500))] = rng.randrange(256)
        try:
            inspect(bytes(damaged[:rng.randint(1, len(data))]))
        except PurgeError:
            pass


def test_show_writes_nothing(tmp_path, capsys):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(make("JPEG"))
    assert main(["--show", str(photo)]) == 0
    assert "GPS position: -33.50000, 151.25000" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [photo]


def test_cleaning_reports_categories(tmp_path, capsys):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(make("JPEG"))
    main([str(photo)])
    assert "removed: owner, device, location, date and time, ai and origin" in (
        capsys.readouterr().out
    )


def test_rename(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    for name in ("IMG_20260102.JPG", "IMG_20260103.JPG"):
        (folder / name).write_bytes(make("JPEG"))
    out = tmp_path / "out"
    assert main(["--rename", str(folder), "-o", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["photo_0001.jpg", "photo_0002.jpg"]
    for _ in range(2):  # a later run adds copies without replacing or re-cleaning any
        assert main(["--rename", str(folder)]) == 0
    assert len(list(folder.glob("photo_*_clean.jpg"))) == 4


def test_rename_refuses_in_place(tmp_path):
    with pytest.raises(SystemExit):
        main(["--rename", "--in-place", str(tmp_path)])
