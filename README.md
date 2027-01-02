# photo-metadata-purger

Remove metadata from JPEG, PNG, WebP, HEIC and AVIF photos before you share them.

The image data is copied as is, never re-encoded, so there is no quality loss.
There are no runtime dependencies beyond Python 3.9+.

## Install

```
pip install .
```

## Usage

Run `photo-purge --help` for every option, with examples.

```
photo-purge photo.jpg                  # writes photo_clean.jpg
photo-purge -r holiday/ -o cleaned/    # cleans a folder tree into cleaned/
photo-purge --in-place photo.jpg       # overwrites the original
photo-purge --show photo.jpg           # lists what the photo reveals
photo-purge --check -r holiday/        # fails if any photo still has metadata
photo-purge -r --rename holiday/ -o cleaned/   # also gives copies neutral names
photo-purge --dry-run -r holiday/      # writes nothing
```

Several photos are processed at the same time. Use `--jobs 1` to do one at a time,
or a higher number on a fast disk.

Existing copies are only replaced with `--force`. The exit code is 1 if any
photo could not be cleaned.

### Windows right-click menu (optional)

Installing the tool does not change the right-click menu. To turn the entry on or
off for your Windows account:

```
photo-purge --install-menu
photo-purge --remove-menu
```

Right-click a photo or folder and choose **Remove metadata**. On Windows 11 it is
under **Show more options**. Cleaned copies appear next to the originals, and a
message is shown only if something could not be cleaned. In a folder, only the
photos directly inside it are cleaned.

Run `--install-menu` again if you move the installation, and `--remove-menu`
before uninstalling.

`--show` groups what it finds: owner, device, location, date and time, AI and
origin labels, software, descriptions, camera settings and extra images. Cleaning
always removes all of them, along with anything `--show` does not recognise.

`--check` is meant for scripts and CI. It exits with 1 if cleaning would remove
anything, or if a photo cannot be read or is in an unsupported format.

## What is removed

EXIF (GPS, camera, serial numbers, dates), XMP, IPTC, comments, text chunks,
embedded thumbnails, vendor data, and anything appended to the file. In HEIC and
AVIF, depth maps and portrait mattes are removed too.

## What is kept

- Image data, transparency and animation
- Colour information, including the ICC profile, and pixel density
- HDR gain maps in HEIC and AVIF
- Orientation, if the photo is rotated, so that it still displays correctly

## Limitations

- TIFF, GIF and RAW files, and animated HEIC and AVIF files, are not supported. They are reported as
  errors and left untouched.
- Motion Photo video and HDR gain maps stored in a JPEG are removed. The
  standard image remains.
- Some HEIC files keep part of their HDR settings in EXIF. Without it, viewers may
  show the standard version even though the gain map is still there.
- Settings that a video encoder wrote inside the compressed image data of HEIC and
  AVIF files are not removed.
- File names are only changed with `--rename`, which keeps folder names. Anything visible in the picture stays visible.

## Development

```
pip install -e ".[dev]"
pytest
```

## License

[MIT](LICENSE)
