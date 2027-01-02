import sys
import threading

import pytest
from PIL import Image

from photo_metadata_purger import cli
from photo_metadata_purger.cli import main


@pytest.fixture
def folder(tmp_path):
    """Forty tagged photos, with a broken one in the middle."""
    path = tmp_path / "in"
    path.mkdir()
    for i in range(40):
        exif = Image.Exif()
        exif[0x010F] = "SECRET"
        Image.new("RGB", (32, 32), (i * 6, 0, 0)).save(path / f"{i:02}.jpg", exif=exif)
    (path / "20.jpg").write_bytes(b"broken")
    return path


def run(capsys, *argv):
    status = main([str(arg) for arg in argv])
    out, err = capsys.readouterr()
    return status, out, err


def contents(path):
    return {p.name: p.read_bytes() for p in path.iterdir()}


@pytest.mark.parametrize("options", [[], ["--rename"]])
def test_same_result_as_one_at_a_time(folder, tmp_path, capsys, options):
    outputs = []
    for jobs in (1, 8):
        out = tmp_path / f"out{jobs}"
        status, text, errors = run(capsys, folder, "-o", out, "-j", jobs, *options)
        assert status == 1 and "39 cleaned, 1 failed" in text and "20.jpg" in errors
        outputs.append((contents(out), text.replace(str(out), "OUT"), errors))
    assert outputs[0] == outputs[1]
    assert len(outputs[0][0]) == 39
    assert not any(b"SECRET" in data for data in outputs[0][0].values())


@pytest.mark.parametrize("option", ["--show", "--check"])
def test_reports_stay_in_order(folder, capsys, option):
    assert run(capsys, folder, option, "-j", 1) == run(capsys, folder, option, "-j", 8)


def test_in_place_with_a_photo_named_twice(folder, capsys):
    (folder / "20.jpg").unlink()
    status, text, _ = run(capsys, folder, folder / "00.jpg", "--in-place", "-j", 8)
    assert status == 0 and "39 cleaned" in text
    assert not any(b"SECRET" in data for data in contents(folder).values())
    assert len(contents(folder)) == 39


def test_photos_never_share_an_output(folder, tmp_path, capsys):
    other = tmp_path / "other"
    other.mkdir()
    name = "00.JPG" if sys.platform in ("win32", "darwin") else "00.jpg"
    (other / name).write_bytes((folder / "01.jpg").read_bytes())
    out = tmp_path / "out"
    status, _, errors = run(capsys, folder / "00.jpg", other / name, "-o", out, "-f", "-j", 8)
    assert status == 1 and "same output name" in errors
    assert len(contents(out)) == 1


def test_works_on_several_photos_at_once(folder, capsys, monkeypatch):
    meeting = threading.Barrier(3, timeout=30)  # passes only if three run together
    (folder / "20.jpg").unlink()
    for path in sorted(folder.iterdir())[3:]:
        path.unlink()
    original = cli.purge

    def purge(data):
        meeting.wait()
        return original(data)

    monkeypatch.setattr(cli, "purge", purge)
    assert run(capsys, folder, "-j", 3)[0] == 0


def test_interruption_stops_without_writing(folder, monkeypatch):
    def purge(data):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "purge", purge)
    with pytest.raises(KeyboardInterrupt):
        main([str(folder), "-j", "2"])
    assert len(list(folder.iterdir())) == 40


@pytest.mark.parametrize("value", ["0", "65", "x"])
def test_bad_job_count(folder, value):
    with pytest.raises(SystemExit):
        main([str(folder), "-j", value])
