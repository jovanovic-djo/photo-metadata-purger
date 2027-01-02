"""Command-line interface."""

import argparse
import os
import shutil
import sys
import tempfile
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path

from .errors import PurgeError
from .inspect import inspect, printable, remaining
from .strip import purge

SUFFIX = "_clean"
DEFAULT_JOBS = min(4, os.cpu_count() or 1)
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


def job_count(text: str) -> int:
    count = int(text)
    if not 1 <= count <= 64:
        raise argparse.ArgumentTypeError("must be between 1 and 64")
    return count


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
    general.add_argument(
        "-j", "--jobs", type=job_count, default=DEFAULT_JOBS, metavar="N",
        help=f"work on N photos at the same time (default: {DEFAULT_JOBS})",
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


def path_key(path: Path):
    """Return a value that is equal for paths naming the same file."""
    resolved = path.resolve()
    if sys.platform == "darwin":  # usually ignores case and accent encoding
        return unicodedata.normalize("NFC", str(resolved)).casefold()
    return resolved


def neutral_path(folder: Path, ending: str, reserved: set, counters: dict) -> Path:
    """Return the next unused numbered path in a folder."""
    while True:
        number = counters[folder, ending] = counters.get((folder, ending), 0) + 1
        path = folder / f"photo_{number:04}{ending}"
        if not path.exists() and path_key(path) not in reserved:
            return path


def plan(jobs: list, args):
    """Yield (source, destination, problem) for each photo.

    Every destination is settled before any photo is cleaned, so that photos
    cleaned at the same time can never write to the same file.
    """
    sources = {path_key(source) for source, _ in jobs}
    reserved = set()
    counters = {}
    for source, relative in jobs:
        if args.in_place:
            dest = source.resolve()  # follow symlinks instead of replacing them
            if path_key(dest) not in reserved:  # the same photo may be named twice
                reserved.add(path_key(dest))
                yield source, dest, None
            continue
        if args.output_dir:
            dest = args.output_dir / relative
        else:
            dest = source.with_name(source.stem + SUFFIX + source.suffix)
        if args.rename:
            ending = source.suffix.lower()
            if not args.output_dir:
                ending = SUFFIX + ending  # so that later runs skip it
            dest = neutral_path(dest.parent, ending, reserved, counters)

        if path_key(dest) in sources:
            yield source, dest, f"would overwrite an original: {dest}"
        elif path_key(dest) in reserved:
            yield source, dest, f"another photo uses the same output name: {dest}"
        elif dest.exists() and not args.force:
            yield source, dest, f"{dest} already exists (use --force to replace it)"
        else:
            reserved.add(path_key(dest))
            yield source, dest, None


def clean(source: Path, dest: Path, args) -> str:
    """Clean one photo and return the names of the categories removed."""
    original = source.read_bytes()
    result = purge(original)
    if not args.dry_run and not (args.in_place and result == original):
        write_atomic(dest, result, source)
    try:
        return ", ".join(inspect(original)).lower() or "nothing found"
    except PurgeError:
        return "unknown"


def run_all(function, items: list, count: int):
    """Yield (item, result, error) in order, working on several items at once."""

    def attempt(item):
        try:
            return item, function(item), None
        except (PurgeError, OSError) as exc:
            return item, None, exc

    if count == 1 or len(items) < 2:
        yield from map(attempt, items)
        return
    pool = ThreadPoolExecutor(min(count, len(items)))
    try:
        yield from pool.map(attempt, items)
    finally:
        pool.shutdown(cancel_futures=True)  # after Ctrl+C, start no more photos


def show(source: Path, found: dict) -> None:
    name = printable(str(source))
    print(name if found else f"{name}: no metadata found")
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
        print(printable(f"error: {path}: {reason}"), file=sys.stderr)

    def results(function, items):
        """Yield (item, result) for each item that works, and report the others."""
        for item, result, error in run_all(function, items, args.jobs):
            if error:
                fail(item[0], error)
            else:
                yield item, result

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
        for (source, _), found in results(lambda job: inspect(job[0].read_bytes()), jobs):
            show(source, found)
        return 1 if failures else 0

    if args.check:
        flagged = 0
        for (source, _), found in results(lambda job: remaining(job[0].read_bytes()), jobs):
            if found:
                flagged += 1
                print(printable(f"{source}: has metadata ({', '.join(found).lower()})"))
        print(f"{len(jobs)} checked, {flagged} with metadata, {failures} failed")
        return 1 if flagged or failures else 0

    ready = []
    for source, dest, problem in plan(jobs, args):
        if problem:
            fail(source, problem)
        else:
            ready.append((source, dest))
    cleaned = 0
    label = "would remove" if args.dry_run else "removed"
    for (source, dest), categories in results(lambda pair: clean(*pair, args), ready):
        cleaned += 1
        print(printable(f"{source} -> {dest}"))
        print(f"  {label}: {categories}")

    verb = "would be cleaned" if args.dry_run else "cleaned"
    print(f"{cleaned} {verb}, {failures} failed")
    return 1 if failures else 0
