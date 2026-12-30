"""Command-line interface."""

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

from .errors import PurgeError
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo-purge",
        description="Losslessly remove metadata (EXIF, GPS, XMP, comments, thumbnails) "
        "from JPEG, PNG, WebP, HEIC and AVIF photos.",
    )
    parser.add_argument("paths", nargs="+", type=Path, help="photos or folders")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("-o", "--output-dir", type=Path, help="write cleaned copies here")
    where.add_argument("--in-place", action="store_true", help="overwrite the originals")
    parser.add_argument("-r", "--recursive", action="store_true", help="include subfolders")
    parser.add_argument("-f", "--force", action="store_true", help="replace existing copies")
    parser.add_argument("-n", "--dry-run", action="store_true", help="write nothing")
    return parser


def find_photos(folder: Path, recursive: bool, output_dir):
    """Yield photos in a folder, skipping copies made by earlier runs."""
    excluded = output_dir.resolve() if output_dir else None
    if excluded == folder.resolve():
        excluded = None
    for path in sorted(folder.rglob("*") if recursive else folder.glob("*")):
        if path.suffix.lower() not in SUPPORTED | UNSUPPORTED or not path.is_file():
            continue
        if path.stem.endswith(SUFFIX):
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


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    failures = 0

    def fail(path, reason):
        nonlocal failures
        failures += 1
        print(f"error: {path}: {reason}", file=sys.stderr)

    jobs = []  # (source, path relative to the output folder)
    for path in args.paths:
        if path.is_dir():
            for photo in find_photos(path, args.recursive, args.output_dir):
                jobs.append((photo, photo.relative_to(path)))
        elif path.is_file():
            jobs.append((path, Path(path.name)))
        else:
            fail(path, "not found")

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
        removed = len(original) - len(result)
        print(f"{source} -> {dest} ({removed} bytes removed)")

    verb = "would be cleaned" if args.dry_run else "cleaned"
    print(f"{cleaned} {verb}, {failures} failed")
    return 1 if failures else 0
