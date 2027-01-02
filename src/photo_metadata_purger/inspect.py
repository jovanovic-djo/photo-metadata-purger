"""List the metadata in a photo, grouped by what it reveals."""

import re
import struct
import zlib

from .errors import PurgeError
from .heif import (
    IMAGE_ITEMS, PROPERTIES, _boxes, _Meta, _select_items, _top_boxes, _top_level, is_heif,
)
from .strip import (
    EXIF_HEADER, PNG_KEEP, WEBP_KEEP, _jpeg_segments, _png_chunks, _riff_chunks, _tiff,
    image_format, purge,
)

OWNER = "Owner"
DEVICE = "Device"
LOCATION = "Location"
DATE = "Date and time"
ORIGIN = "AI and origin"
SOFTWARE = "Software"
TEXT = "Descriptions"
SETTINGS = "Camera settings"
IMAGES = "Extra images"
OTHER = "Other"
CATEGORIES = (
    OWNER, DEVICE, LOCATION, DATE, ORIGIN, SOFTWARE, TEXT, SETTINGS, IMAGES, OTHER,
)

EXIF_TAGS = {
    0x013B: (OWNER, "Artist"), 0x8298: (OWNER, "Copyright"),
    0x9C9D: (OWNER, "Author"), 0xA430: (OWNER, "Camera owner"),
    0x010F: (DEVICE, "Make"), 0x0110: (DEVICE, "Model"), 0x013C: (DEVICE, "Computer"),
    0x927C: (DEVICE, "Manufacturer notes"), 0xA431: (DEVICE, "Camera serial number"),
    0xA433: (DEVICE, "Lens make"), 0xA434: (DEVICE, "Lens model"),
    0xA435: (DEVICE, "Lens serial number"), 0xA420: (DEVICE, "Unique image ID"),
    0x0132: (DATE, "Modified"), 0x9003: (DATE, "Taken"), 0x9004: (DATE, "Digitised"),
    0x9010: (DATE, "Time zone"), 0x9011: (DATE, "Time zone (taken)"),
    0x9012: (DATE, "Time zone (digitised)"),
    0x0131: (SOFTWARE, "Software"),
    0x010E: (TEXT, "Description"), 0x9286: (TEXT, "User comment"),
    0x9C9B: (TEXT, "Title"), 0x9C9C: (TEXT, "Comment"),
    0x9C9E: (TEXT, "Keywords"), 0x9C9F: (TEXT, "Subject"),
}
# Orientation is kept when cleaning; the rest only describe the file's layout.
EXIF_IGNORED = {
    0x0112, 0x8769, 0x8825, 0xA005, 0x011A, 0x011B, 0x0128, 0x0213, 0x9000, 0x9101,
    0xA000, 0xA001, 0xA002, 0xA003,
}
EXIF_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}

XMP_FIELDS = {
    OWNER: ("creator", "rights", "OwnerName", "CameraOwnerName", "Artist", "Copyright",
            "CreatorContactInfo", "CiEmailWork", "CiTelWork", "CiUrlWork", "WebStatement"),
    DEVICE: ("Make", "Model", "SerialNumber", "BodySerialNumber", "Lens", "LensModel",
             "LensSerialNumber"),
    LOCATION: ("GPSLatitude", "GPSLongitude", "GPSAltitude", "City", "State", "Country",
               "Location", "Sublocation", "CountryCode", "LocationCreated", "LocationShown"),
    DATE: ("CreateDate", "ModifyDate", "MetadataDate", "DateCreated", "DateTimeOriginal",
           "DateTimeDigitized"),
    ORIGIN: ("DigitalSourceType", "AISystemUsed", "AIPromptInformation", "Credit"),
    SOFTWARE: ("CreatorTool", "Software", "History", "DocumentID", "OriginalDocumentID"),
    TEXT: ("title", "description", "subject", "Headline", "PersonInImage", "Rating"),
}
IPTC_FIELDS = {
    80: (OWNER, "By-line"), 110: (OWNER, "Credit"), 115: (OWNER, "Source"),
    116: (OWNER, "Copyright"), 118: (OWNER, "Contact"),
    90: (LOCATION, "City"), 92: (LOCATION, "Sublocation"), 95: (LOCATION, "State"),
    101: (LOCATION, "Country"),
    55: (DATE, "Date created"), 60: (DATE, "Time created"),
    65: (SOFTWARE, "Program"),
    5: (TEXT, "Title"), 25: (TEXT, "Keyword"), 105: (TEXT, "Headline"),
    120: (TEXT, "Caption"),
}
PNG_KEYWORDS = {
    "author": OWNER, "copyright": OWNER, "source": DEVICE, "creation time": DATE,
    "software": SOFTWARE, "title": TEXT, "description": TEXT, "comment": TEXT,
    # Generation settings written by common AI image tools.
    "parameters": ORIGIN, "prompt": ORIGIN, "workflow": ORIGIN, "dream": ORIGIN,
    "sd-metadata": ORIGIN, "invokeai_metadata": ORIGIN, "generation_data": ORIGIN,
}
# Structural boxes that do not hold metadata of their own.
HEIF_BOXES = {b"ftyp", b"meta", b"mdat", b"free", b"skip"}
HEIF_META_BOXES = {
    b"hdlr", b"pitm", b"iinf", b"iloc", b"iref", b"iprp", b"idat", b"grpl", b"dinf",
    b"free", b"skip",
}
# Standard item names written by encoders. Any other name is free text.
HEIF_NAMES = {
    b"", b"Color", b"Alpha", b"GMap", b"SampleTransform", b"Derived image", b"HEVC Image",
    b"L-HEVC Image", b"AVC Image", b"Exif", b"Exif data", b"XMP",
}
C2PA_UUID = bytes.fromhex("d8fec3d61b0e483c92975828877ec481")
XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
XMP_EXTENSION = b"http://ns.adobe.com/xmp/extension/\x00"
MAX_TEXT = 1 << 20
MAX_UNPACKED = 8 << 20  # compressed text read per photo
MAX_MARKUP = 20_000  # of an XMP value, including its tags
MAX_VALUE = 1000  # only the start of a value is shown


def printable(text: str) -> str:
    """Replace control characters, which could otherwise act on the terminal."""
    return "".join(c if c.isprintable() else " " for c in text)


class _Findings:
    def __init__(self):
        self.categories = {}
        self.allowance = MAX_UNPACKED

    def add(self, category: str, label: str, value="") -> None:
        text = " ".join(printable(str(value)[:MAX_VALUE]).split())
        entry = (label, text if len(text) <= 100 else text[:97] + "...")
        self.categories.setdefault(category, {})[entry] = None  # an ordered set

    def count(self) -> int:
        return sum(map(len, self.categories.values()))

    def result(self) -> dict:
        found = self.categories
        return {category: list(found[category]) for category in CATEGORIES if category in found}


def inspect(data: bytes) -> dict:
    """Return {category: [(label, value), ...]} for a photo's known metadata."""
    readers = {
        "JPEG": _inspect_jpeg, "PNG": _inspect_png, "WebP": _inspect_webp,
        "HEIF": _inspect_heif,
    }
    found = _Findings()
    readers[image_format(data)](data, found)
    return found.result()


def remaining(data: bytes) -> dict:
    """Return what cleaning a photo would remove; empty if it is already clean.

    Unlike inspect(), this also reports data of an unknown kind, and raises
    PurgeError for photos that cannot be cleaned.
    """
    cleaned = purge(data)
    found = inspect(data)
    # HEIF files are always laid out afresh, so there a difference proves nothing;
    # _inspect_heif reports unknown content itself.
    if not found and cleaned != data and not is_heif(data):
        return {OTHER: [("Unrecognised data", "")]}
    return found


# --- Containers -------------------------------------------------------------


def _inspect_jpeg(data, found):
    extension = b""
    for marker, payload, following in _jpeg_segments(data):
        if marker == 0xD9:
            if following:
                found.add(OTHER, "Data after the image", f"{len(following)} bytes")
        elif marker == 0xE1 and payload.startswith(EXIF_HEADER):
            _exif(payload, found)
        elif marker == 0xE1 and payload.startswith(XMP_HEADER):
            _xmp(payload[len(XMP_HEADER):], found)
        elif marker == 0xE1 and payload.startswith(XMP_EXTENSION):
            extension += payload[len(XMP_EXTENSION) + 40:]
        elif marker == 0xE2 and payload.startswith(b"MPF\x00"):
            found.add(IMAGES, "Additional images (previews or HDR)")
        elif marker == 0xEB and b"c2pa" in payload:
            _c2pa(payload, found)
        elif marker == 0xED:
            _photoshop(payload, found)
        elif marker == 0xFE:
            found.add(TEXT, "Comment", _decode(payload))
        elif marker == 0xE0 and payload.startswith(b"JFIF\x00"):
            if payload[12:14] not in (b"", b"\x00\x00"):
                found.add(IMAGES, "Thumbnail")
        elif marker == 0xE2 and payload.startswith(b"ICC_PROFILE\x00"):
            pass
        elif marker == 0xEE and payload.startswith(b"Adobe"):
            pass
        elif 0xE0 <= marker <= 0xEF:
            found.add(OTHER, f"Application data (APP{marker - 0xE0})")
    if extension:
        _xmp(extension, found)


def _inspect_png(data, found):
    end = 0
    for kind, start, end in _png_chunks(data):
        payload = data[start + 8:end - 4]
        if kind == b"eXIf":
            _exif(payload, found)
        elif kind in (b"tEXt", b"zTXt", b"iTXt"):
            _png_text(kind, payload, found)
        elif kind == b"tIME" and len(payload) == 7:
            stamp = struct.unpack(">H5B", payload)
            found.add(DATE, "Modified", "{}-{:02}-{:02} {:02}:{:02}:{:02}".format(*stamp))
        elif kind == b"caBX":
            _c2pa(payload, found)
        elif kind not in PNG_KEEP:
            found.add(OTHER, "PNG section", _decode(kind))
    if end < len(data):
        found.add(OTHER, "Data after the image", f"{len(data) - end} bytes")


def _png_text(kind, payload, found):
    keyword, _, rest = payload.partition(b"\x00")
    compressed = kind == b"zTXt"
    if kind == b"zTXt":
        rest = rest[1:]
    elif kind == b"iTXt":
        compressed = rest[:1] == b"\x01"
        rest = rest[2:].split(b"\x00", 2)[-1]
    if compressed:
        limit = min(MAX_TEXT, found.allowance)
        try:  # a limit of 0 would mean "no limit"
            rest = zlib.decompressobj().decompress(rest, limit) if limit else b""
        except zlib.error:
            rest = b""
        found.allowance -= len(rest)
    name = _decode(keyword)
    if name == "XML:com.adobe.xmp":
        _xmp(rest, found)
    else:
        found.add(PNG_KEYWORDS.get(name.lower(), OTHER), name, _decode(rest))


def _inspect_webp(data, found):
    (size,) = struct.unpack_from("<I", data, 4)
    for kind, payload in _riff_chunks(data[12:size + 8]):
        if kind == b"EXIF":
            _exif(payload, found)
        elif kind == b"XMP ":
            _xmp(payload, found)
        elif kind == b"C2PA":
            _c2pa(payload, found)
        elif kind not in WEBP_KEEP:
            found.add(OTHER, "WebP section", _decode(kind))
    if len(data) > size + 8 + (size & 1):
        found.add(OTHER, "Data after the image", f"{len(data) - size - 8} bytes")


def _inspect_heif(data, found):
    payload = _top_level(data)[1]
    meta = _Meta(payload, data)
    try:
        kept = _select_items(meta)
    except PurgeError:
        kept = set()
    parsed = set()  # items can share the same content
    thumbnails = {ref.source for ref in meta.references if ref.type == b"thmb"}
    for item in meta.items.values():
        if item.name not in HEIF_NAMES:
            found.add(OTHER, "Image name", _decode(item.name))
        for _, _, kind, _ in meta.item_properties(item.id):
            if kind not in PROPERTIES | {b"free", b"skip"}:
                found.add(OTHER, "Image property", _decode(kind))
        if item.id in kept:
            if item.type == b"jpeg" and meta.item_data(item) != meta._read_item(item.id, ()):
                found.add(OTHER, "Metadata in an embedded JPEG")
            continue
        content = meta.item_data(item) if item.type in (b"Exif", b"mime") else None
        if content is not None and content in parsed:
            continue
        parsed.add(content)
        if item.type == b"Exif":
            before = found.count()
            _exif(content[4 + int.from_bytes(content[:4], "big"):], found)
            if found.count() == before:
                found.add(OTHER, "EXIF data")
        elif item.type == b"mime":
            if b"xmpmeta" in content or b"rdf:RDF" in content:
                _xmp(content, found)
            else:
                found.add(OTHER, "Embedded data")
        elif item.id in thumbnails:
            found.add(IMAGES, "Thumbnail")
        elif item.type in IMAGE_ITEMS:
            found.add(IMAGES, "Depth map, cut-out or similar")
        else:
            found.add(OTHER, "Embedded data", _decode(item.type))

    for kind, content in _boxes(payload[4:]):
        if kind not in HEIF_META_BOXES:
            found.add(OTHER, "HEIF section", _decode(kind))
        elif kind in (b"free", b"skip") and any(content):
            found.add(OTHER, "Data in unused space")
    for kind, start, content in _top_boxes(data):
        if kind is None:
            found.add(OTHER, "Data after the image", f"{len(content)} bytes")
        elif kind == b"uuid" and content.startswith(C2PA_UUID):
            _c2pa(content, found)
        elif kind not in HEIF_BOXES:
            found.add(OTHER, "HEIF section", _decode(kind))
        elif kind in (b"free", b"skip") and any(content):
            found.add(OTHER, "Data in unused space")
        elif kind == b"mdat" and _has_unused_data(meta, start, content):
            found.add(OTHER, "Data in unused space")


def _has_unused_data(meta, start: int, content: bytes) -> bool:
    """Return whether an "mdat" box holds data that belongs to no item."""
    used = sorted(
        (offset, offset + length if length else len(meta.file))
        for location in meta.locations.values() if location.method == 0
        for _, offset, length in location.extents
    )
    pos = start
    for begin, end in [*used, (start + len(content),) * 2]:
        if any(content[pos - start:max(begin, pos) - start]):
            return True
        pos = max(pos, end)
    return False


# --- Metadata formats -------------------------------------------------------


def _decode(data: bytes) -> str:
    return data[:MAX_TEXT].decode("utf-8", "replace").strip("\x00 ")


def _c2pa(data, found):
    found.add(ORIGIN, "Content Credentials (C2PA)")
    if b"trainedAlgorithmicMedia" in data or b"TrainedAlgorithmicMedia" in data:
        found.add(ORIGIN, "Content Credentials say", "made or edited with AI")


def _exif(data, found):
    order, data = _tiff(data)
    if order is None:
        return
    try:
        (offset,) = struct.unpack_from(order + "I", data, 4)
        main, following = _read_ifd(data, order, offset)
        details = {}
        if 0x8769 in main:
            details, _ = _read_ifd(data, order, main[0x8769][0])
        settings = 0
        for tag, value in {**main, **details}.items():
            if tag in EXIF_TAGS:
                category, label = EXIF_TAGS[tag]
                if tag == 0x927C:
                    value = f"{len(value)} bytes"
                elif 0x9C9B <= tag <= 0x9C9F:
                    value = bytes(value).decode("utf-16-le", "replace").rstrip("\x00")
                elif tag == 0x9286 and isinstance(value, bytes):
                    value = _decode(value[8:])  # skip the character set name
                elif isinstance(value, bytes):
                    value = _decode(value)
                if value:
                    found.add(category, label, value)
            elif tag not in EXIF_IGNORED:
                settings += 1
        if settings:
            found.add(SETTINGS, "Exposure, lens and similar", f"{settings} fields")
        if 0x8825 in main:
            _gps(_read_ifd(data, order, main[0x8825][0])[0], found)
        if following and 0x0201 in _read_ifd(data, order, following)[0]:
            found.add(IMAGES, "Thumbnail")
    except (struct.error, AttributeError, IndexError, TypeError, ValueError):
        found.add(OTHER, "Damaged EXIF data")


def _read_ifd(data, order, offset):
    """Return ({tag: value}, offset of the next directory)."""
    (count,) = struct.unpack_from(order + "H", data, offset)
    values = {}
    total = 0
    for i in range(count):
        entry = offset + 2 + i * 12
        tag, kind, length = struct.unpack_from(order + "HHI", data, entry)
        size = EXIF_SIZES.get(kind, 0) * length
        start = entry + 8
        if size > 4:
            (start,) = struct.unpack_from(order + "I", data, start)
            total += size
        if start + size > len(data) or total > len(data):  # outside, or overlapping
            raise struct.error("malformed EXIF value")
        raw = data[start:start + size]
        if kind in (3, 4, 9):
            values[tag] = struct.unpack(f"{order}{length}{ {3: 'H', 4: 'I', 9: 'i'}[kind] }", raw)
        elif kind in (5, 10):
            parts = struct.unpack(f"{order}{length * 2}{'I' if kind == 5 else 'i'}", raw)
            values[tag] = [a / b if b else 0 for a, b in zip(parts[::2], parts[1::2])]
        else:
            values[tag] = raw
    (following,) = struct.unpack_from(order + "I", data, offset + 2 + count * 12)
    return values, following


def _gps(gps, found):
    if 2 in gps and 4 in gps:
        coordinates = []
        for reference, tag in ((1, 2), (3, 4)):
            degrees, minutes, seconds = gps[tag]
            value = degrees + minutes / 60 + seconds / 3600
            negative = bytes(gps.get(reference, b""))[:1] in (b"S", b"W")
            coordinates.append(f"{-value if negative else value:.5f}")
        found.add(LOCATION, "GPS position", ", ".join(coordinates))
    if 6 in gps:
        found.add(LOCATION, "Altitude", f"{gps[6][0]:.0f} m")
    if 0x1D in gps:
        found.add(DATE, "GPS date", _decode(gps[0x1D]))
    if set(gps) - {0, 1, 2, 3, 4, 5, 6, 0x1D}:
        found.add(LOCATION, "Other GPS details")


def _xmp(data, found):
    text = data[:MAX_TEXT].decode("utf-8", "replace")
    known = False
    for category, names in XMP_FIELDS.items():
        for name in names:
            match = re.search(rf"<[\w-]+:{name}[\s>/]|\s[\w-]+:{name}\s*=", text)
            if not match:
                continue
            known = True
            if match.group().startswith("<"):
                start = text.find(">", match.end() - 1) + 1
                end = text.find(f":{name}>", start)
                value = ""
                if end > start > 0:
                    value = re.sub(r"<[^<>]*>", " ", text[start:min(end, start + MAX_MARKUP)])
                value = value.split("</")[0]
            else:
                quoted = re.match(r"\s*([\"'])([^\"']*)", text[match.end():match.end() + 2000])
                value = quoted.group(2) if quoted else ""
            if name == "DigitalSourceType":
                value = value.rsplit("/", 1)[-1]
            elif name == "Credit" and "AI" not in value:
                found.add(OWNER, "Credit", value)
                continue
            found.add(category, name[0].upper() + name[1:], value)
    if not known:
        found.add(OTHER, "XMP data", f"{len(data)} bytes")


def _photoshop(payload, found):
    """Read the IPTC fields inside a JPEG's Photoshop block."""
    pos = payload.find(b"8BIM\x04\x04")
    if pos < 0:
        found.add(OTHER, "Photoshop data")
        return
    pos += 6
    name_size = (payload[pos] if pos < len(payload) else 0) + 1
    pos += name_size + (name_size & 1) + 4
    while payload[pos:pos + 1] == b"\x1c" and pos + 5 <= len(payload):
        record, field, size = payload[pos + 1], payload[pos + 2], payload[pos + 3:pos + 5]
        size = int.from_bytes(size, "big")
        if record == 2 and field in IPTC_FIELDS:
            found.add(*IPTC_FIELDS[field], _decode(payload[pos + 5:pos + 5 + size]))
        pos += 5 + size
