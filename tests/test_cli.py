import pytest
from PIL import Image

from photo_metadata_purger.cli import main


@pytest.fixture
def photo(tmp_path):
    return save(tmp_path / "in" / "photo.jpg")


def save(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    exif[0x010F] = "SECRET"
    Image.new("RGB", (16, 16), "red").save(path, exif=exif)
    return path


def test_default_writes_copy_and_keeps_original(photo):
    original = photo.read_bytes()
    assert main([str(photo)]) == 0
    assert photo.read_bytes() == original
    assert b"SECRET" not in photo.with_name("photo_clean.jpg").read_bytes()


def test_in_place(photo):
    assert main(["--in-place", str(photo)]) == 0
    assert b"SECRET" not in photo.read_bytes()
    assert list(photo.parent.iterdir()) == [photo]


def test_existing_copy_needs_force(photo):
    copy = photo.with_name("photo_clean.jpg")
    copy.write_bytes(b"mine")
    assert main([str(photo)]) == 1
    assert copy.read_bytes() == b"mine"
    assert main(["--force", str(photo)]) == 0
    assert copy.read_bytes() != b"mine"


def test_dry_run_writes_nothing(photo):
    assert main(["--dry-run", str(photo)]) == 0
    assert list(photo.parent.iterdir()) == [photo]


def test_recursive_output_dir_keeps_structure(photo, tmp_path):
    save(photo.parent / "sub" / "other.jpg")
    out = photo.parent / "out"
    for _ in range(2):  # the second run must not pick up its own output
        assert main(["-r", "-f", str(photo.parent), "-o", str(out)]) == 0
    found = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
    assert found == {"photo.jpg", "sub/other.jpg"}


def test_folder_rerun_skips_copies(photo):
    main([str(photo.parent)])
    main(["-f", str(photo.parent)])
    assert len(list(photo.parent.iterdir())) == 2


def test_force_never_overwrites_original(photo):
    original = photo.read_bytes()
    assert main(["-f", str(photo), "-o", str(photo.parent)]) == 1
    assert photo.read_bytes() == original


def test_name_collision_is_reported(photo, tmp_path):
    other = save(tmp_path / "in2" / "photo.jpg")
    assert main(["-f", str(photo), str(other), "-o", str(tmp_path / "out")]) == 1


def test_unsupported_photo_in_folder_is_reported(photo, capsys):
    (photo.parent / "phone.heic").write_bytes(b"\x00\x00\x00\x18ftypheic")
    assert main([str(photo.parent)]) == 1
    assert "phone.heic: unsupported" in capsys.readouterr().err


def test_missing_file(tmp_path):
    assert main([str(tmp_path / "nope.jpg")]) == 1
