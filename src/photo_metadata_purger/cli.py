"""Command-line interface."""

import argparse
import os
import shutil
import sys
import tempfile
from importlib import metadata
from pathlib import Path

from .errors import PurgeError
from .inspect import inspect, remaining
from .strip import purge

SUFFIX = "_clean"
SUPPORTED = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp",
    ".heic", ".heif", ".hif", ".avif",
}
# Found in folders too, so they are reported rather than silently left uncleaned.
UNSUPPORTED = {
    ".tif", ".tiff", ".gif", ".jxl",
    ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf",
}


DESCRIPTION = """\
Remove metadata from photos without losing image quality.

Removes location, dates, camera and owner details, AI and origin labels,
comments, thumbnails and anything else that is not needed to show the photo.
Works with JPEG, PNG, WebP, HEIC and AVIF."""

EPILOG = """\
examples:
  photo-purge photo.jpg                     make a clean copy, photo_clean.jpg
  photo-purge -r holiday -o cleaned         clean a folder and its subfolders
  photo-purge -r --rename holiday -o out    also give the copies neutral names
  photo-purge --in-place photo.jpg          replace the original
  photo-purge --show photo.jpg              see what a photo reveals
  photo-purge --check -r holiday            fail if any photo has metadata

exit codes:
  0  everything worked
  1  a photo could not be cleaned or read, or --check found metadata
  2  the command was not understood

Originals are never changed unless you use --in-place."""


def get_version() -> str:
    try:
        return metadata.version("photo-metadata-purger")
    except metadata.PackageNotFoundError:
        return "(not installed)"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo-purge",
        usage="photo-purge [options] PHOTO_OR_FOLDER ...",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    parser.add_argument("paths", nargs="*", type=Path, help=argparse.SUPPRESS)

    cleaning = parser.add_argument_group("cleaning")
    where = cleaning.add_mutually_exclusive_group()
    where.add_argument(
        "-o", "--output-dir", type=Path, metavar="FOLDER",
        help="put clean copies in this folder (default: next to each original)",
    )
    where.add_argument(
        "--in-place", action="store_true", help="overwrite the originals; cannot be undone"
    )
    cleaning.add_argument(
        "--rename", action="store_true",
        help="name copies photo_0001.jpg and so on, as names can reveal dates",
    )
    cleaning.add_argument(
        "-f", "--force", action="store_true", help="replace clean copies that already exist"
    )
    cleaning.add_argument(
        "-n", "--dry-run", action="store_true", help="say what would happen, write nothing"
    )

    looking = parser.add_argument_group("looking without changing anything")
    report = looking.add_mutually_exclusive_group()
    report.add_argument("--show", action="store_true", help="list the metadata in each photo")
    report.add_argument(
        "--check", action="store_true",
        help="list photos that still have metadata, and exit with 1 if there are any",
    )

    menu_group = parser.add_argument_group("Windows right-click menu (optional)")
    menu = menu_group.add_mutually_exclusive_group()
    menu.add_argument(
        "--install-menu", action="store_true",
        help='add "Remove metadata" to the menu for photos and folders',
    )
    menu.add_argument("--remove-menu", action="store_true", help="take it away again")

    general = parser.add_argument_group("general")
    general.add_argument(
        "-r", "--recursive", action="store_true", help="include subfolders of folders"
    )
    general.add_argument("-h", "--help", action="help", help="show this help")
    general.add_argument(
        "--version", action="version", version=f"photo-purge {get_version()}",
        help="show the version",
    )
    return parser


def find_photos(folder: Path, recursive: bool, output_dir, include_copies=False):
    """Yield photos in a folder, by default skipping copies made by earlier runs."""
    excluded = output_dir.resolve() if output_dir else None
    if excluded == folder.resolve():
        excluded = None
    for path in sorted(folder.rglob("*") if recursive else folder.glob("*")):
        if path.suffix.lower() not in SUPPORTED | UNSUPPORTED or not path.is_file():
            continue
        if path.stem.endswith(SUFFIX) and not include_copies:
            continue
        if excluded and excluded in path.resolve().parents:
            continue
        yield path


def write_atomic(dest: Path, data: bytes, mode_from: Path) -> None:
    """Write via a temporary file so a failure never leaves a partial photo."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".photo-purge-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        shutil.copymode(mode_from, tmp)
        os.replace(tmp, dest)
    except BaseException:
        os.unlink(tmp)
        raise


def neutral_path(folder: Path, ending: str, written: set) -> Path:
    """Return the first unused numbered path in a folder."""
    number = 1
    while True:
        path = folder / f"photo_{number:04}{ending}"
        if not path.exists() and path.resolve() not in written:
            return path
        number += 1


def show(source: Path) -> None:
    found = inspect(source.read_bytes())
    print(source if found else f"{source}: no metadata found")
    for category, entries in found.items():
        print(f"  {category}")
        for label, value in entries:
            print(f"    {label}: {value}" if value else f"    {label}")


def change_menu(install: bool) -> int:
    if sys.platform != "win32":
        print("error: the right-click menu entry is for Windows only", file=sys.stderr)
        return 1
    from . import explorer

    try:
        if install:
            explorer.install(explorer.find_launcher())
            print('Added "Remove metadata" to the right-click menu for photos and folders.')
            print('On Windows 11, look under "Show more options".')
        elif explorer.remove():
            print("Removed the right-click menu entry.")
        else:
            print("There was no right-click menu entry to remove.")
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    if not (sys.argv[1:] if argv is None else argv):
        parser.print_help()
        return 2
    args = parser.parse_args(argv)
    if args.install_menu or args.remove_menu:
        if args.paths or args.show or args.check:
            parser.error("use --install-menu and --remove-menu on their own")
        return change_menu(args.install_menu)
    if not args.paths:
        parser.error("name at least one photo or folder")
    read_only = args.show or args.check
    if read_only and (args.in_place or args.output_dir or args.rename):
        parser.error("--show and --check do not clean photos; remove the output options")
    if args.rename and args.in_place:
        parser.error("--rename cannot be used with --in-place")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # metadata can hold any character
            stream.reconfigure(errors="replace")
    failures = 0

    def fail(path, reason):
        nonlocal failures
        failures += 1
        print(f"error: {path}: {reason}", file=sys.stderr)

    jobs = []  # (source, path relative to the output folder)
    for path in args.paths:
        if path.is_dir():
            for photo in find_photos(path, args.recursive, args.output_dir, read_only):
                jobs.append((photo, photo.relative_to(path)))
        elif path.is_file():
            jobs.append((path, Path(path.name)))
        else:
            fail(path, "not found")

    if args.show:
        for source, _ in jobs:
            try:
                show(source)
            except (PurgeError, OSError) as exc:
                fail(source, exc)
        return 1 if failures else 0

    if args.check:
        flagged = 0
        for source, _ in jobs:
            try:
                found = remaining(source.read_bytes())
            except (PurgeError, OSError) as exc:
                fail(source, exc)
                continue
            if found:
                flagged += 1
                print(f"{source}: has metadata ({', '.join(found).lower()})")
        print(f"{len(jobs)} checked, {flagged} with metadata, {failures} failed")
        return 1 if flagged or failures else 0

    sources = {source.resolve() for source, _ in jobs}
    written = set()
    cleaned = 0
    for source, relative in jobs:
        if args.in_place:
            dest = source.resolve()  # follow symlinks instead of replacing them
        elif args.output_dir:
            dest = args.output_dir / relative
        else:
            dest = source.with_name(source.stem + SUFFIX + source.suffix)

        if args.rename:
            ending = source.suffix.lower()
            if not args.output_dir:
                ending = SUFFIX + ending  # so that later runs skip it
            dest = neutral_path(dest.parent, ending, written)

        if not args.in_place:
            if dest.resolve() in sources:
                fail(source, f"would overwrite an original: {dest}")
                continue
            if dest.resolve() in written:
                fail(source, f"another photo was already written to {dest}")
                continue
            if dest.exists() and not args.force:
                fail(source, f"{dest} already exists (use --force to replace it)")
                continue
        try:
            original = source.read_bytes()
            result = purge(original)
            if not args.dry_run and not (args.in_place and result == original):
                write_atomic(dest, result, source)
        except (PurgeError, OSError) as exc:
            fail(source, exc)
            continue
        written.add(dest.resolve())
        cleaned += 1
        print(f"{source} -> {dest}")
        try:
            categories = ", ".join(inspect(original)).lower()
        except PurgeError:
            categories = "unknown"
        label = "would remove" if args.dry_run else "removed"
        print(f"  {label}: {categories or 'nothing found'}")

    verb = "would be cleaned" if args.dry_run else "cleaned"
    print(f"{cleaned} {verb}, {failures} failed")
    return 1 if failures else 0
