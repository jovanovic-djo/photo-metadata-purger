"""Crafted files must not hide data, crash the tool, or exhaust time or memory."""

import struct
import time
import tracemalloc
import zlib

import pytest
from helpers import SECRET, box, jpeg_segment

from photo_metadata_purger import PurgeError, inspect, purge, remaining
from photo_metadata_purger.cli import main

MEGABYTE = 1 << 20


def chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(
        ">I", zlib.crc32(kind + payload)
    )


def png(*extra, end=b""):
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    image = chunk(b"IDAT", zlib.compress(b"\x00\x00"))
    return b"\x89PNG\r\n\x1a\n" + header + b"".join(extra) + image + chunk(b"IEND", end)


def exif(*directories):
    data = b"MM\x00\x2a" + struct.pack(">I", 8)
    for entries in directories:
        data += struct.pack(">H", len(entries)) + b"".join(entries) + bytes(4)
    return data


def heif(items=1, extents=None, content=b"x" * 8, name=b"", references=b"", extra=b""):
    """Build a HEIC file; by default, every item uses the whole content."""

    def build(offset):
        location = extents or struct.pack(">HII", 1, offset, len(content))
        sizes = b"\x00\x00" if extents else b"\x44\x00"
        ids = range(1, items + 1)
        infos = [
            box(b"infe", b"\x02\x00\x00\x00", struct.pack(">HH", i, 0), b"hvc1", name, b"\x00")
            for i in ids
        ]
        return box(b"ftyp", b"heic", bytes(4), b"mif1heic") + box(
            b"meta", bytes(4),
            box(b"hdlr", bytes(8), b"pict", bytes(13)),
            box(b"pitm", bytes(4), b"\x00\x01"),
            box(b"iinf", bytes(4), struct.pack(">H", items), *infos),
            box(b"iloc", bytes(4), sizes, struct.pack(">H", items),
                *(struct.pack(">HH", i, 0) + location for i in ids)),
            references,
        )

    return build(len(build(0)) + 8) + box(b"mdat", content) + extra


@pytest.fixture
def limits():
    """Fail a test that needs far more time or memory than its small file warrants."""
    tracemalloc.start()
    start = time.perf_counter()
    yield
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 64 * MEGABYTE
    assert time.perf_counter() - start < 20


def examine(data):
    for function in (purge, inspect, remaining):
        try:
            function(data)
        except PurgeError:
            pass


def test_png_end_marker_cannot_hide_data():
    data = png(end=SECRET)
    assert purge(data) == png()
    assert remaining(data)


def test_webp_header_cannot_hide_data():
    def webp(extra):
        header = bytes(10) + extra
        body = b"WEBPVP8X" + struct.pack("<I", len(header)) + header
        body += b"VP8L" + struct.pack("<I", 2) + b"xx"
        return b"RIFF" + struct.pack("<I", len(body)) + body

    assert purge(webp(b"SECRET")) == webp(b"")


@pytest.mark.parametrize("options, label", [
    ({"name": SECRET}, "Image name"),
    ({"extra": box(b"free", SECRET)}, "Data in unused space"),
    ({"extra": box(b"mdat", SECRET)}, "Data in unused space"),
])
def test_check_finds_data_hidden_in_heif(options, label):
    data = heif(**options)
    assert [entry[0] for entry in remaining(data)["Other"]] == [label]
    assert SECRET not in purge(data)
    assert remaining(purge(data)) == {}


def test_check_accepts_empty_space_in_heif():
    assert remaining(heif(name=b"HEVC Image", extra=box(b"free", bytes(50)))) == {}


def test_wrong_type_of_gps_date():
    directory = struct.pack(">HHII", 0x8825, 4, 1, 26)
    gps = struct.pack(">HHIHH", 0x1D, 3, 1, 5, 0)
    assert inspect(png(chunk(b"eXIf", exif([directory], [gps])))) == {
        "Other": [("Damaged EXIF data", "")]
    }


def test_many_empty_heif_extents(limits):
    with pytest.raises(PurgeError):
        purge(heif(items=300, extents=struct.pack(">H", 60000)))


def test_many_heif_items_sharing_data(limits):
    data = heif(items=1000, content=bytes(MEGABYTE))
    assert len(purge(data)) < len(data) + MEGABYTE


def test_overlapping_heif_data(limits):
    extents = struct.pack(">H", 200) + b"".join(struct.pack(">II", i, MEGABYTE) for i in range(200))
    data = heif(extents=extents, content=bytes(MEGABYTE + 999))
    sizes = data.index(b"iloc") + 8
    with pytest.raises(PurgeError):
        purge(data[:sizes] + b"\x44" + data[sizes + 1:])


def test_many_heif_references(limits):
    references = box(b"iref", bytes(4), *(
        box(b"dimg", struct.pack(">HHH", i, 1, i % 5000 + 1)) for i in range(1, 5001)
    ))
    examine(heif(items=5000, references=references))


def test_overlapping_exif_values(limits):
    entries = [struct.pack(">HHII", 20000 + i, 7, MEGABYTE, 0) for i in range(2000)]
    examine(png(chunk(b"eXIf", exif(entries) + bytes(MEGABYTE))))


def test_many_comments(limits):
    comments = b"".join(jpeg_segment(0xFE, b"%d" % i) for i in range(20000))
    examine(b"\xff\xd8" + comments + b"\xff\xda\x00\x02ab\xff\xd9")


def test_unclosed_xmp_tags(limits):
    xmp = b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<dc:creator>" + b"<" * 300000 + b":creator>"
    examine(png(chunk(b"iTXt", xmp)))


def test_compressed_text_bombs(limits):
    bomb = zlib.compress(bytes(MEGABYTE))
    examine(png(*(chunk(b"zTXt", b"a%d\x00\x00" % i + bomb) for i in range(300))))


@pytest.mark.parametrize("option", ["--show", "--check", "--dry-run"])
def test_file_names_cannot_control_the_terminal(option, capsys):
    main([option, "photo\x1b[2J.jpg"])
    assert "\x1b" not in capsys.readouterr().err
