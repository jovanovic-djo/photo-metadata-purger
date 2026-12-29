# photo-metadata-purger

Remove metadata from JPEG, PNG and WebP photos before you share them.

The image data is copied as is, never re-encoded, so there is no quality loss.
There are no runtime dependencies beyond Python 3.9+.

## Install

```
pip install .
```

## Usage

```
photo-purge photo.jpg                  # writes photo_clean.jpg
photo-purge -r holiday/ -o cleaned/    # cleans a folder tree into cleaned/
photo-purge --in-place photo.jpg       # overwrites the original
photo-purge --dry-run -r holiday/      # writes nothing
```

Existing copies are only replaced with `--force`. The exit code is 1 if any
photo could not be cleaned.

## What is removed

EXIF (GPS, camera, serial numbers, dates), XMP, IPTC, comments, text chunks,
embedded thumbnails, vendor data, and anything appended to the file.

## What is kept

- Image data, transparency and animation
- Colour information, including the ICC profile, and pixel density
- Orientation, if the photo is rotated, so that it still displays correctly

## Limitations

- HEIC, AVIF, TIFF, GIF and RAW files are not supported. They are reported as
  errors and left untouched.
- Motion Photo video and HDR gain maps stored in a JPEG are removed. The
  standard image remains.
- File names are not changed, and anything visible in the picture stays visible.

## Development

```
pip install -e ".[dev]"
pytest
```

## License

[MIT](LICENSE)
