import os
import subprocess
import sys
import time
import uuid

import pytest
from PIL import Image

from photo_metadata_purger import explorer
from photo_metadata_purger.cli import SUPPORTED, main

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def messages(monkeypatch):
    shown = []
    monkeypatch.setattr(explorer, "show_message", shown.append)
    return shown


@pytest.fixture
def photo(tmp_path):
    exif = Image.Exif()
    exif[0x010F] = "SECRET"
    path = tmp_path / "my photo é.jpg"
    Image.new("RGB", (16, 16), "red").save(path, exif=exif)
    return path


def copy_of(photo):
    return photo.with_name(photo.stem + "_clean.jpg")


def test_click_on_photo_is_silent_when_it_works(photo, messages):
    original = photo.read_bytes()
    assert explorer.menu_main([str(photo)]) == 0
    assert b"SECRET" not in copy_of(photo).read_bytes()
    assert photo.read_bytes() == original
    assert messages == []


def test_second_click_explains_and_keeps_copy(photo, messages):
    copy_of(photo).write_bytes(b"mine")
    assert explorer.menu_main([str(photo)]) == 1
    assert copy_of(photo).read_bytes() == b"mine"
    assert "was not cleaned" in messages[0] and "already exists" in messages[0]
    assert "--force" not in messages[0]


def test_click_on_folder(photo, messages):
    assert explorer.menu_main([str(photo.parent)]) == 0
    assert copy_of(photo).is_file() and messages == []


def test_folder_messages(tmp_path, messages):
    assert explorer.menu_main([str(tmp_path)]) == 1
    assert "No photos" in messages[0]
    for i in range(12):
        (tmp_path / f"{i}.jpg").write_bytes(b"broken")
    assert explorer.menu_main([str(tmp_path)]) == 1
    assert "...and 4 more" in messages[1]


def test_unexpected_error_is_shown(photo, messages, monkeypatch):
    def crash(argv):
        raise RuntimeError("boom")

    monkeypatch.setattr(explorer.cli, "main", crash)
    assert explorer.menu_main([str(photo)]) == 1
    assert "boom" in messages[0]


def test_menu_options_take_no_photos(photo):
    for option in ("--install-menu", "--remove-menu"):
        with pytest.raises(SystemExit):
            main([option, str(photo)])
        with pytest.raises(SystemExit):
            main([option, "--show"])


@pytest.mark.skipif(sys.platform == "win32", reason="other systems only")
def test_other_systems_refuse(capsys):
    assert main(["--install-menu"]) == 1
    assert "Windows only" in capsys.readouterr().err


@windows
def test_install_and_remove_leave_other_entries_alone():
    import winreg

    def tree(path):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
            found = {path: [winreg.EnumValue(key, i)[:2] for i in range(values)]}
            names = [winreg.EnumKey(key, i) for i in range(subkeys)]
        for name in names:
            found.update(tree(rf"{path}\{name}"))
        return found

    # A temporary key stands in for the real menu settings.
    root = rf"Software\photo-metadata-purger-test-{uuid.uuid4()}"
    other = rf"{root}\SystemFileAssociations\.jpg\shell\Other"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, other) as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "Other app")
    try:
        before = tree(root)
        launcher = r"C:\My Tools\photo-purge-menu.exe"
        for _ in range(2):  # running setup again is harmless
            explorer.install(launcher, root)
        after = tree(root)
        commands = {k: v for k, v in after.items() if k.endswith(r"PhotoPurge\command")}
        assert len(commands) == len(SUPPORTED) + 1
        assert all(v == [("", f'"{launcher}" "%1"')] for v in commands.values())
        entry = rf"{root}\Directory\shell\PhotoPurge"
        assert after[entry] == [("MUIVerb", "Remove metadata")]
        assert explorer.remove(root) is True
        assert tree(root) == before
        assert explorer.remove(root) is False
    finally:
        for path in sorted(tree(root), key=len, reverse=True):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


@windows
def test_launcher_ignores_code_in_the_photo_folder(photo):
    for name in ("photo_metadata_purger", "argparse", "pathlib"):
        planted = "open('planted.txt', 'w').close()"
        (photo.parent / f"{name}.py").write_text(planted)
    launcher = explorer.find_launcher()
    subprocess.run([str(launcher), str(photo)], cwd=photo.parent, check=True, timeout=60)
    assert copy_of(photo).is_file()
    assert not (photo.parent / "planted.txt").exists()


@windows
@pytest.mark.skipif(not os.environ.get("CI"), reason="changes the real right-click menu")
def test_windows_runs_the_entry(photo):
    assert main(["--install-menu"]) == 0
    try:
        os.startfile(str(photo), explorer.KEY)
        deadline = time.monotonic() + 60
        while not copy_of(photo).is_file() and time.monotonic() < deadline:
            time.sleep(0.2)
        assert copy_of(photo).is_file()
    finally:
        assert main(["--remove-menu"]) == 0
    with pytest.raises(OSError):
        os.startfile(str(photo), explorer.KEY)
