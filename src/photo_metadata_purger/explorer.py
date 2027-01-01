"""The optional "Remove metadata" entry in the Windows right-click menu.

Nothing here runs unless the user asks for it with --install-menu. The entry is
stored for the current Windows account only, so no administrator rights are needed.
"""

import contextlib
import io
import sys
import sysconfig
from pathlib import Path

from . import cli

TITLE = "Remove metadata"
KEY = "PhotoPurge"
CLASSES = r"Software\Classes"
LAUNCHER = "photo-purge-menu.exe"
MAX_LINES = 8


def _menu_keys() -> list:
    """Return the registry keys of the entry, one per photo type plus folders."""
    types = [rf"SystemFileAssociations\{suffix}" for suffix in sorted(cli.SUPPORTED)]
    return [rf"{name}\shell\{KEY}" for name in [*types, "Directory"]]


def find_launcher() -> Path:
    """Return the windowless launcher that pip installs next to photo-purge.

    A launcher is used rather than "python -m", which would also import modules
    from the clicked photo's folder.
    """
    for folder in (Path(sys.argv[0]).parent, Path(sysconfig.get_path("scripts"))):
        launcher = folder.resolve() / LAUNCHER
        if launcher.is_file():
            return launcher
    raise OSError(f"{LAUNCHER} was not found; install the tool with pip first")


def install(launcher: Path, root: str = CLASSES) -> None:
    import winreg

    for name in _menu_keys():
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\{name}") as key:
            winreg.SetValueEx(key, "MUIVerb", 0, winreg.REG_SZ, TITLE)
            with winreg.CreateKey(key, "command") as command:
                winreg.SetValueEx(command, None, 0, winreg.REG_SZ, f'"{launcher}" "%1"')


def remove(root: str = CLASSES) -> bool:
    """Remove the entry, returning whether there was one."""
    import winreg

    found = False
    for name in _menu_keys():
        for path in (rf"{name}\command", name):
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"{root}\{path}")
                found = True
        parent = name.rpartition("\\")[0]
        while parent and _delete_if_empty(rf"{root}\{parent}"):
            parent = parent.rpartition("\\")[0]
    return found


def _delete_if_empty(path: str) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
        if subkeys or values:
            return False
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass
    return True


def show_message(text: str) -> None:
    import ctypes

    warning_icon, to_front = 0x30, 0x10000
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, warning_icon | to_front)


def menu_main(argv=None) -> int:
    """Clean the clicked photo or folder, showing a message only if that fails."""
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        show_message("Right-click a photo or folder to use this.")
        return 2
    path = Path(argv[0])
    errors = io.StringIO()
    try:
        if path.is_dir() and not any(cli.find_photos(path, False, None)):
            show_message(f"No photos to clean were found in {path.name}.")
            return 1
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            status = cli.main([str(path)])
    except Exception as exc:  # without a console, anything else would be invisible
        show_message(f"{path.name} was not cleaned.\n\n{type(exc).__name__}: {exc}")
        return 1
    if status:
        lines = [
            line.removeprefix("error: ").replace(" (use --force to replace it)", "")
            for line in errors.getvalue().splitlines()
        ]
        if len(lines) > MAX_LINES:
            lines[MAX_LINES:] = [f"...and {len(lines) - MAX_LINES} more"]
        heading = "Some photos were" if path.is_dir() else f"{path.name} was"
        show_message(f"{heading} not cleaned.\n\n" + "\n".join(lines))
    return status
