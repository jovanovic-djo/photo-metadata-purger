"""Remove metadata from HEIC, HEIF and AVIF still images.

A HEIF file is a set of numbered items (images, tiles, EXIF blocks...) described
by a "meta" box that points at their bytes. The file is rebuilt with only the
items needed to display its images. Compressed image data is copied unchanged.
"""

import struct
from collections import defaultdict, namedtuple

from .errors import PurgeError

HEIF_BRANDS = {
    b"mif1", b"mif2", b"msf1", b"miaf", b"heic", b"heix", b"heim", b"heis",
    b"hevc", b"hevx", b"avif", b"avis", b"avci", b"jpeg", b"j2ki", b"vvic",
}
IMAGE_ITEMS = {
    b"hvc1", b"av01", b"avc1", b"lhv1", b"vvc1", b"evc1", b"j2k1", b"jpeg", b"unci",
    b"grid", b"iovl", b"iden", b"tmap", b"sato",
}
PROPERTIES = {
    b"hvcC", b"av1C", b"avcC", b"lhvC", b"vvcC", b"evcC", b"j2kH", b"jpgC", b"uncC",
    b"cmpd", b"ispe", b"pixi", b"colr", b"pasp", b"clap", b"irot", b"imir", b"iscl",
    b"rloc", b"auxC", b"a1op", b"a1lx", b"lsel", b"tols", b"oinf", b"rref",
    b"clli", b"mdcv", b"cclv", b"amve", b"reve", b"ndwt",
}
# References from an image to other items needed to decode it.
DEPENDENCIES = {b"dimg", b"base", b"tbas", b"dpnd", b"exbl"}
# Thumbnails are dropped, unless another image is built from one. It must then
# stay marked as a thumbnail, or viewers would list it as a separate photo.
KEPT_REFERENCES = DEPENDENCIES | {b"auxl", b"prem", b"thmb"}
KEPT_GROUPS = {b"altr", b"ster", b"pymd"}
# Depth maps, portrait mattes and other auxiliary images are dropped.
KEPT_AUXILIARY = {
    b"urn:mpeg:mpegB:cicp:systems:auxiliary:alpha",
    b"urn:mpeg:hevc:2015:auxid:1",  # alpha
    b"urn:mpeg:avc:2015:auxid:1",  # alpha
    b"urn:com:apple:photo:2020:aux:hdrgainmap",
}

# Damaged or malicious files can claim far more data than they hold.
MAX_EXPANSION = 4

Item = namedtuple("Item", "id type hidden name")
Reference = namedtuple("Reference", "type source targets")
Location = namedtuple("Location", "method extents")


def is_heif(data: bytes) -> bool:
    if data[4:8] != b"ftyp":
        return False
    size = int.from_bytes(data[:4], "big")
    brands = data[8:12] + data[16:max(16, size)]
    return any(brands[i:i + 4] in HEIF_BRANDS for i in range(0, len(brands), 4))


class _Reader:
    """Bounds-checked big-endian reader."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise PurgeError("malformed or truncated HEIF")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def uint(self, size: int) -> int:
        return int.from_bytes(self.take(size), "big")

    def full_box(self):
        """Read a FullBox header, returning (version, flags)."""
        return self.uint(1), self.uint(3)

    def rest(self) -> bytes:
        return self.take(len(self.data) - self.pos)


def _boxes(data: bytes):
    reader = _Reader(data)
    while reader.pos < len(data):
        start = reader.pos
        size, kind = reader.uint(4), reader.take(4)
        if size == 1:
            size = reader.uint(8)
        elif size == 0:
            size = len(data) - start
        yield kind, reader.take(max(0, size - (reader.pos - start)))


def _box(kind: bytes, *parts: bytes) -> bytes:
    payload = b"".join(parts)
    return struct.pack(">I", len(payload) + 8) + kind + payload


def _full_box(kind: bytes, version: int, flags: int, *parts: bytes) -> bytes:
    return _box(kind, struct.pack(">I", version << 24 | flags), *parts)


def purge_heif(data: bytes) -> bytes:
    ftyp, meta = _top_level(data)
    source = _Meta(meta, data)
    kept = _select_items(source)
    items = [item for item in source.items.values() if item.id in kept]

    # Offsets are fixed-width, so the size of "meta" is known before their values.
    contents = [source.item_data(item) for item in items]
    header = _box(b"ftyp", ftyp)
    offset = len(header) + len(_build_meta(source, items, contents, 0)) + 8
    if offset + sum(map(len, contents)) > 0xFFFFFFFF:
        raise PurgeError("HEIF file is too large")
    return header + _build_meta(source, items, contents, offset) + _box(
        b"mdat", *dict.fromkeys(contents)
    )


def _top_boxes(data: bytes):
    """Yield (type, offset of the payload, payload) for each outermost box.

    Trailing data that is not a box comes last, with None as its type.
    """
    reader = _Reader(data)
    while reader.pos < len(data):
        start = reader.pos
        if len(data) - start < 8:
            yield None, start, data[start:]
            return
        size, kind = reader.uint(4), reader.take(4)
        if size == 1:
            size = reader.uint(8)
        elif size == 0:
            size = len(data) - start
        header = reader.pos - start
        if size < header or start + size > len(data):
            if kind in (b"ftyp", b"meta", b"mdat"):
                raise PurgeError("malformed or truncated HEIF")
            yield None, start, data[start:]
            return
        yield kind, reader.pos, reader.take(size - header)


def _top_level(data: bytes):
    found = {}
    for kind, _, payload in _top_boxes(data):
        if kind in (b"moov", b"moof"):
            raise PurgeError("HEIF/AVIF image sequences (animations) are not supported")
        if kind in (b"ftyp", b"meta"):
            if kind in found:
                raise PurgeError(f"HEIF has more than one {kind.decode()} box")
            found[kind] = payload
    if b"meta" not in found:
        raise PurgeError("unsupported or truncated HEIF (no meta box)")
    return found[b"ftyp"], found[b"meta"]


class _Meta:
    """The parsed parts of a "meta" box."""

    def __init__(self, payload: bytes, file: bytes):
        self.file = file
        self.idat = b""
        self.primary = None
        self.items = {}
        self.locations = {}
        self.references = []
        self.references_from = defaultdict(list)
        self.properties = []
        self.associations = {}
        self.groups = []
        self.contents = {}
        self.allowance = MAX_EXPANSION * len(file)
        reader = _Reader(payload)
        reader.full_box()
        parsers = {
            b"hdlr": self._hdlr, b"pitm": self._pitm, b"iinf": self._iinf,
            b"iloc": self._iloc, b"iref": self._iref, b"iprp": self._iprp,
            b"grpl": self._grpl,
        }
        for kind, box in _boxes(reader.rest()):
            if kind == b"idat":
                self.idat = box
            elif kind in parsers:
                parsers[kind](_Reader(box))
        if self.primary not in self.items:
            raise PurgeError("HEIF has no primary image")

    def _hdlr(self, reader):
        reader.take(8)
        if reader.take(4) != b"pict":
            raise PurgeError("HEIF does not contain a picture")

    def _pitm(self, reader):
        version, _ = reader.full_box()
        self.primary = reader.uint(4 if version else 2)

    def _iinf(self, reader):
        version, _ = reader.full_box()
        reader.uint(4 if version else 2)
        for kind, box in _boxes(reader.rest()):
            if kind != b"infe":
                continue
            entry = _Reader(box)
            version, flags = entry.full_box()
            if version not in (2, 3):
                raise PurgeError("unsupported HEIF item version")
            item_id = entry.uint(4 if version == 3 else 2)
            protection, item_type = entry.uint(2), entry.take(4)
            if protection:
                raise PurgeError("protected HEIF images are not supported")
            if item_id in self.items:
                raise PurgeError("HEIF has duplicate item IDs")
            name = entry.rest().split(b"\x00")[0]
            self.items[item_id] = Item(item_id, item_type, bool(flags & 1), name)

    def _iloc(self, reader):
        version, _ = reader.full_box()
        if version > 2:
            raise PurgeError("unsupported HEIF location version")
        sizes = reader.uint(2)
        offset_size, length_size = sizes >> 12, sizes >> 8 & 15
        base_size, index_size = sizes >> 4 & 15, sizes & 15 if version else 0
        for _ in range(reader.uint(4 if version == 2 else 2)):
            item_id = reader.uint(4 if version == 2 else 2)
            method = reader.uint(2) & 15 if version else 0
            if reader.uint(2):
                method = None  # stored in another file
            base = reader.uint(base_size)
            extents = []
            count = reader.uint(2)
            if count > 1 and not (index_size or offset_size or length_size):
                raise PurgeError("malformed HEIF item location")
            for _ in range(count):
                index = reader.uint(index_size)
                offset = base + reader.uint(offset_size)
                extents.append((index, offset, reader.uint(length_size)))
            self.locations[item_id] = Location(method, extents)

    def _iref(self, reader):
        version, _ = reader.full_box()
        id_size = 4 if version else 2
        for kind, box in _boxes(reader.rest()):
            entry = _Reader(box)
            source = entry.uint(id_size)
            targets = [entry.uint(id_size) for _ in range(entry.uint(2))]
            reference = Reference(kind, source, targets)
            self.references.append(reference)
            self.references_from[source].append(reference)

    def _iprp(self, reader):
        for kind, box in _boxes(reader.rest()):
            if kind == b"ipco":
                self.properties.extend(_boxes(box))
            elif kind == b"ipma":
                self._ipma(_Reader(box))

    def _ipma(self, reader):
        version, flags = reader.full_box()
        index_size = 2 if flags & 1 else 1
        essential_bit = 1 << (index_size * 8 - 1)
        for _ in range(reader.uint(4)):
            entries = self.associations.setdefault(reader.uint(4 if version else 2), [])
            for _ in range(reader.uint(1)):
                value = reader.uint(index_size)
                index = value & (essential_bit - 1)
                if index:  # 0 means "no property"
                    entries.append((index, bool(value & essential_bit)))

    def _grpl(self, reader):
        for kind, box in _boxes(reader.rest()):
            if kind not in KEPT_GROUPS:
                continue
            entry = _Reader(box)
            entry.full_box()
            group_id = entry.uint(4)
            members = [entry.uint(4) for _ in range(entry.uint(4))]
            self.groups.append((kind, group_id, members, box))

    def item_properties(self, item_id: int):
        """Yield (index, essential, type, payload) for an item's properties."""
        for index, essential in self.associations.get(item_id, []):
            if index > len(self.properties):
                raise PurgeError("malformed HEIF properties")
            yield (index, essential, *self.properties[index - 1])

    def item_data(self, item: Item) -> bytes:
        if item.type == b"iden" and item.id not in self.locations:
            return b""  # a crop or rotation of another item, with no data of its own
        content = self._read_item(item.id, ())
        if item.type == b"jpeg":
            from .strip import purge  # a nested JPEG can hold its own metadata

            if not content.startswith(b"\xff\xd8\xff"):
                raise PurgeError("unsupported JPEG image inside HEIF")
            return purge(content)
        return content

    def _read_item(self, item_id: int, parents: tuple) -> bytes:
        location = self.locations.get(item_id)
        if location is None or item_id in parents or len(parents) > 8:
            raise PurgeError("malformed HEIF item location")
        if location.method not in (0, 1, 2):
            raise PurgeError("HEIF images stored in other files are not supported")
        # Items may share their data, which is then read only once.
        owner = item_id if location.method == 2 else None
        key = (owner, location.method, *location.extents)
        if key not in self.contents:
            self.contents[key] = self._read_extents(item_id, location, parents)
        return self.contents[key]

    def _read_extents(self, item_id: int, location: Location, parents: tuple) -> bytes:
        targets = []
        if location.method == 2:
            for ref in self.references_from[item_id]:
                if ref.type == b"iloc":
                    targets.extend(ref.targets)
        parts = []
        for index, offset, length in location.extents:
            if location.method == 2:
                position = max(index, 1) - 1
                if position >= len(targets):
                    raise PurgeError("malformed HEIF item location")
                store = self._read_item(targets[position], (*parents, item_id))
            else:
                store = self.idat if location.method else self.file
            end = offset + length if length else len(store)
            if offset > end or end > len(store):
                raise PurgeError("malformed or truncated HEIF")
            self.allowance -= end - offset
            if self.allowance < 0:  # overlapping items could exhaust memory
                raise PurgeError("malformed HEIF item location")
            parts.append(store[offset:end])
        return b"".join(parts)


def _select_items(meta: _Meta) -> set:
    """Return the IDs of the items needed to display the file's images."""
    auxiliary = {}
    for item_id in meta.items:
        for _, _, kind, payload in meta.item_properties(item_id):
            if kind == b"auxC":
                auxiliary[item_id] = payload[4:].split(b"\x00")[0]

    secondary = set(auxiliary)  # images that only exist to support another one
    for ref in meta.references:
        if ref.type in (b"thmb", b"auxl"):
            secondary.add(ref.source)
        elif ref.type in DEPENDENCIES:
            secondary.update(ref.targets)

    pending = [meta.primary] + [
        item.id for item in meta.items.values()
        if item.type in IMAGE_ITEMS and not item.hidden and item.id not in secondary
    ]
    # Transparency and HDR gain maps are kept along with the image they belong to.
    extras = defaultdict(list)
    for ref in meta.references:
        if ref.source not in meta.items:
            continue
        if ref.type == b"auxl" and auxiliary.get(ref.source) in KEPT_AUXILIARY:
            for target in ref.targets:
                extras[target].append(ref.source)
        elif ref.type == b"dimg" and meta.items[ref.source].type == b"tmap" and ref.targets:
            extras[ref.targets[0]].append(ref.source)

    kept = set()
    while pending:
        item_id = pending.pop()
        if item_id in kept:
            continue
        if item_id not in meta.items or meta.items[item_id].type not in IMAGE_ITEMS:
            raise PurgeError("unsupported HEIF image type")
        kept.add(item_id)
        for ref in meta.references_from[item_id]:
            if ref.type in DEPENDENCIES:
                pending.extend(ref.targets)
        pending.extend(extras[item_id])
    return kept


def _build_meta(meta: _Meta, items, contents, offset: int) -> bytes:
    """Build a "meta" box for items whose contents start at a file offset."""
    kept = {item.id for item in items}
    wide = max(kept) > 0xFFFF
    id_format = ">I" if wide else ">H"

    def pack_id(value):
        return struct.pack(id_format, value)

    # Names are left empty: they are free text that is not needed for display.
    entries = [
        _full_box(b"infe", 3 if wide else 2, int(item.hidden),
                  pack_id(item.id), b"\x00\x00", item.type, b"\x00")
        for item in items
    ]

    locations = []
    positions = {}
    for item, content in zip(items, contents):
        if not content:
            continue  # a zero length would mean "the whole file"
        if content not in positions:
            positions[content] = offset
            offset += len(content)
        locations.append(
            pack_id(item.id) + struct.pack(">HHHII", 0, 0, 1, positions[content], len(content))
        )

    parts = [
        _full_box(b"hdlr", 0, 0, bytes(4), b"pict", bytes(13)),
        _full_box(b"pitm", int(wide), 0, pack_id(meta.primary)),
        _full_box(b"iloc", 2 if wide else 1, 0, b"\x44\x00",
                  struct.pack(id_format, len(locations)), *locations),
        _full_box(b"iinf", int(wide), 0, struct.pack(id_format, len(entries)), *entries),
    ]

    references = []
    for ref in meta.references:
        targets = [target for target in ref.targets if target in kept]
        if ref.type in KEPT_REFERENCES and ref.source in kept and targets:
            references.append(_box(
                ref.type, pack_id(ref.source), struct.pack(">H", len(targets)),
                *map(pack_id, targets),
            ))
    if references:
        parts.append(_full_box(b"iref", int(wide), 0, *references))
    parts.append(_build_properties(meta, kept, wide))

    groups = []
    for kind, group_id, members, box in meta.groups:
        remaining = [member for member in members if member in kept]
        if remaining == members:
            groups.append(_box(kind, box))
        elif kind == b"altr" and len(remaining) > 1:
            groups.append(_full_box(
                kind, 0, 0, struct.pack(f">II{len(remaining)}I", group_id, len(remaining), *remaining)
            ))
    if groups:
        parts.append(_box(b"grpl", *groups))
    return _full_box(b"meta", 0, 0, *parts)


def _build_properties(meta: _Meta, kept: set, wide: bool) -> bytes:
    used = {}
    for item_id in sorted(kept):
        used[item_id] = []
        for index, essential, kind, _ in meta.item_properties(item_id):
            if kind in PROPERTIES:
                used[item_id].append((index, essential))
            elif essential:
                raise PurgeError(f"unknown essential HEIF property {kind!r}")

    indexes = sorted({index for entries in used.values() for index, _ in entries})
    renumbered = {old: new for new, old in enumerate(indexes, 1)}
    large = len(indexes) > 0x7F
    associations = []
    for item_id, entries in used.items():
        if not entries:
            continue
        associations.append(struct.pack(">IB" if wide else ">HB", item_id, len(entries)))
        for index, essential in entries:
            value = renumbered[index] | essential << (15 if large else 7)
            associations.append(struct.pack(">H" if large else ">B", value))
    count = sum(bool(entries) for entries in used.values())
    return _box(
        b"iprp",
        _box(b"ipco", *(_box(*meta.properties[index - 1]) for index in indexes)),
        _full_box(b"ipma", int(wide), int(large), struct.pack(">I", count), *associations),
    )
