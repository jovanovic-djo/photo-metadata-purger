import io
import struct

import pillow_heif
import pytest
from PIL import Image

from photo_metadata_purger import PurgeError, purge, remaining
from photo_metadata_purger.cli import main

pillow_heif.register_heif_opener()

FORMATS = ["JPEG", "PNG", "WEBP", "HEIF", "AVIF"]


def make(fmt, tagged=True):
    options = {}
    if tagged:
        options["exif"] = Image.Exif()
        options["exif"][0x010F] = "Acme"
    buffer = io.BytesIO()
    Image.effect_noise((64, 48), 80).convert("RGB").save(buffer, fmt, **options)
    return buffer.getvalue()


@pytest.mark.parametrize("fmt", FORMATS)
def test_remaining(fmt):
    assert remaining(make(fmt)) == {"Device": [("Make", "Acme")]}
    assert remaining(purge(make(fmt))) == {}
    assert remaining(make(fmt, tagged=False)) == {}  # never cleaned, but nothing to remove


@pytest.mark.parametrize("fmt", FORMATS)
def test_trailing_data_is_reported(fmt):
    assert "Other" in remaining(purge(make(fmt)) + b"hidden")


def test_unknown_data_is_reported():
    jpeg = purge(make("JPEG"))
    vendor = b"\xff\xe2" + struct.pack(">H", 8) + b"SECRET"
    assert "Other" in remaining(jpeg[:2] + vendor + jpeg[2:])
    # --show accepts this colour marker, but its extra bytes would be removed.
    adobe = b"\xff\xee" + struct.pack(">H", 15) + b"Adobe" + bytes(7) + b"X"
    assert remaining(jpeg[:2] + adobe + jpeg[2:]) == {"Other": [("Unrecognised data", "")]}
    heif = purge(make("HEIF"))
    assert remaining(heif + struct.pack(">I", 14) + b"mpvdSECRET") == {
        "Other": [("HEIF section", "mpvd")]
    }


def test_damaged_photo_raises():
    with pytest.raises(PurgeError):
        remaining(make("JPEG")[:-10])


def test_command(tmp_path, capsys):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(make("JPEG"))
    assert main(["--check", str(tmp_path)]) == 1
    assert "has metadata (device)" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [photo]
    assert main(["--in-place", str(photo)]) == 0
    assert main(["--check", str(tmp_path)]) == 0
    assert "1 checked, 0 with metadata, 0 failed" in capsys.readouterr().out


def test_folder_check_includes_earlier_copies(tmp_path):
    (tmp_path / "photo_clean.jpg").write_bytes(make("JPEG"))
    assert main(["--check", str(tmp_path)]) == 1


@pytest.mark.parametrize("name, content", [("a.tiff", b"II*\x00"), ("a.jpg", b"\xff\xd8\xff")])
def test_unreadable_photos_fail(tmp_path, name, content):
    (tmp_path / name).write_bytes(content)
    assert main(["--check", str(tmp_path)]) == 1


@pytest.mark.parametrize("option", [["--in-place"], ["--rename"], ["-o", "out"], ["--show"]])
def test_refuses_conflicting_options(tmp_path, option):
    with pytest.raises(SystemExit):
        main(["--check", *option, str(tmp_path)])
