"""公開 OSM PBF の順序付きスナップショットを読み、範囲内の地物だけを地図作成に渡す。"""
from array import array
from bisect import bisect_left
from itertools import accumulate
import math
import os
import zlib

from homecare_map_source import MIB, MapError

SCALE = 10_000_000
MAX_BLOCK = 32 * MIB
MAX_NODES = 24_000_000
MAX_FIELDS = 262_144
_FEATURES = {b"OsmSchema-V0.6", b"DenseNodes", b"Sort.Type_then_ID"}
_DRAW = (b"highway", b"railway", b"waterway")
_ACCESS = (b"motorcar", b"motor_vehicle", b"vehicle", b"access")


def _varint(data, start):
    result = 0
    for i in range(start, min(start + 10, len(data))):
        value = data[i]
        result |= (value & 127) << (7 * (i - start))
        if value < 128 and result < 1 << 64:
            return result, i + 1
    raise MapError("format")


def _fields(data):
    """OSM-binary fileformat.proto and osmformat.proto use varint and length-delimited fields."""
    i = count = 0
    while i < len(data):
        # Tiny repeated fields can take substantially more space as Python objects than on disk.
        count += 1
        if count > MAX_FIELDS:
            raise MapError("size")
        field, i = _varint(data, i)
        if field < 8 or field & 7 not in (0, 2):
            raise MapError("format")
        value, i = _varint(data, i)
        if field & 7:
            if value > len(data) - i:
                raise MapError("format")
            value, i = data[i:i + value], i + value
        yield field >> 3, value


def _packed(data, *, signed=False):
    value = shift = 0
    for b in data:
        value |= (b & 127) << shift
        if b < 128:
            if value >= 1 << 64:
                raise MapError("format")
            yield (value >> 1) ^ -(value & 1) if signed else value
            value = shift = 0
        else:
            shift += 7
            if shift >= 64:
                raise MapError("format")
    if shift:
        raise MapError("format")


def _deltas(data):
    return accumulate(_packed(data, signed=True))


def _exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise MapError("format")
    return data


def _blocks(stream):
    header = False
    expanded = 0
    while prefix := stream.read(4):
        if len(prefix) != 4 or not 0 < (size := int.from_bytes(prefix, "big")) < 65536:
            raise MapError("format")
        info = dict(_fields(_exact(stream, size)))
        if not 0 < info[3] <= MAX_BLOCK:
            raise MapError("format")
        blob = dict(_fields(_exact(stream, info[3])))
        if 1 in blob:
            raw = blob[1]
        else:
            if not 0 < blob[2] <= MAX_BLOCK:
                raise MapError("format")
            decoder = zlib.decompressobj()
            raw = decoder.decompress(blob[3], blob[2] + 1)
            if not decoder.eof or decoder.unused_data or len(raw) != blob[2]:
                raise MapError("format")
        expanded += len(raw)
        if expanded > 8192 * MIB:
            raise MapError("size")
        if not header:
            required = {s for key, s in _fields(raw) if key == 4}
            if info[1] != b"OSMHeader" or b"OsmSchema-V0.6" not in required or required - _FEATURES:
                raise MapError("format")
            header = True
        elif info[1] == b"OSMData":
            yield raw
        else:
            raise MapError("format")
    if not header:
        raise MapError("format")


def denies_car(tags):
    permission = next((tags[key] for key in _ACCESS if key in tags), None)
    return (permission is not None and permission not in (b"yes", b"permissive", b"designated")
            or any(key + b":conditional" in tags for key in _ACCESS)
            or tags.get(b"barrier", b"no") not in (b"no", b"cattle_grid", b"toll_booth"))


class _Nodes:
    """Keep only a compact local slice of the sorted node stream, including a margin for clipping."""

    def __init__(self, center, radius):
        self.ids, self.x, self.y = array("q"), array("i"), array("i")
        self.blocked = set()
        lon, lat = center
        delta = (radius + 2) / 111
        width = delta / math.cos(math.radians(47))
        self.bounds = (max(121, lon - width) * SCALE, min(155, lon + width) * SCALE,
                       max(19, lat - delta) * SCALE, min(47, lat + delta) * SCALE)
        self.last = 0

    def add(self, node, x, y, tags):
        if node <= self.last:
            raise MapError("format")
        self.last = node
        a, b, c, d = self.bounds
        if a <= x <= b and c <= y <= d:
            if len(self.ids) >= MAX_NODES:
                raise MapError("size")
            self.ids.append(node)
            self.x.append(x)
            self.y.append(y)
            if tags and denies_car(tags):
                self.blocked.add(node)

    def point(self, node):
        i = bisect_left(self.ids, node)
        if i < len(self.ids) and self.ids[i] == node:
            return self.x[i], self.y[i]
        return None


def _tags(fields, strings):
    return {strings[key]: strings[val] for key, val in
            zip(_packed(fields.get(2, b"")), _packed(fields.get(3, b"")), strict=True)}


def _dense(row, strings, nodes):
    pairs = iter(_packed(row.get(10, b"")))
    tagged = bool(row.get(10))
    for node, y, x in zip(_deltas(row[1]), _deltas(row[8]), _deltas(row[9]), strict=True):
        tags = None
        if tagged:
            while key := next(pairs):
                if tags is None:
                    tags = {}
                tags[strings[key]] = strings[next(pairs)]
        nodes.add(node, x, y, tags)
    if next(pairs, None) is not None:
        raise MapError("format")


def _relation(row, strings, nodes, builder):
    tags = _tags(row, strings)
    if not tags.get(b"type", b"").startswith(b"restriction"):
        return
    if len(row[10]) > 65536:
        raise MapError("size")
    members = [(strings[role], mid, kind) for role, mid, kind in
               zip(_packed(row[8]), _deltas(row[9]), _packed(row[10]), strict=True)]
    if any(role == b"via" and (kind == 1 or nodes.point(mid)) for role, mid, kind in members):
        builder.restriction(tags, members)


def read(stream, builder, report):
    """The dated Geofabrik extracts use 100-nanodegree units and nodes before ways."""
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    nodes = _Nodes(builder.center, builder.radius)
    phase = 0
    for raw in _blocks(stream):
        report("building", done=stream.tell(), size=size)
        block = list(_fields(raw))
        meta = dict(block)
        if meta.get(17, 100) != 100 or meta.get(19, 0) or meta.get(20, 0):
            raise MapError("format")
        strings = [value for field, value in _fields(meta[1]) if field == 1]
        if not strings or strings[0] != b"":
            raise MapError("format")
        relevant = not set(_DRAW).isdisjoint(strings)
        for field, group in block:
            if field != 2:
                continue
            for kind, payload in _fields(group):
                if kind not in (1, 2, 3, 4) or kind < phase:
                    raise MapError("format")
                phase = max(phase, 1 if kind <= 2 else kind)
                if kind == 3 and not relevant:
                    continue
                row = dict(_fields(payload))
                if kind == 2:
                    _dense(row, strings, nodes)
                elif kind == 1:
                    node, x, y = ((row[n] >> 1) ^ -(row[n] & 1) for n in (1, 9, 8))
                    nodes.add(node, x, y, _tags(row, strings))
                elif kind == 3:
                    tags = _tags(row, strings)
                    if any(key in tags for key in _DRAW):
                        builder.way(row[1], tags, _deltas(row[8]), nodes)
                else:
                    _relation(row, strings, nodes, builder)
    if not nodes.last or phase < 3:
        raise MapError("format")
