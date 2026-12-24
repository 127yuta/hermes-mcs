"""Build a small, fictional road network for offline PR checks only. Never publish this map."""
import csv
from io import BytesIO
import math


def _points(places, center, scale):
    def coordinate(lon, lat):
        x, y = float(lon), float(lat)
        if not (121 <= x <= 155 and 19 <= y <= 47):
            raise ValueError("invalid smoke map position")
        return round(x * scale), round(y * scale)

    origin = coordinate(*center)
    points, offices = [origin], []
    with places.open(encoding="utf-8") as source:
        for row in csv.DictReader(source, delimiter="\t"):
            point = coordinate(row["lon"], row["lat"])
            if row["role"] == "office":
                offices.append(point)
            points.append(point)
            # A parking stop, when supplied, is the point used by the routing engine.
            if row["stop_lon"] or row["stop_lat"]:
                points.append(coordinate(row["stop_lon"], row["stop_lat"]))
    points = list(dict.fromkeys(points))
    if offices != [origin] or len(points) < 2:
        raise ValueError("smoke map needs the configured office and another point")
    return points


# Encode only the two raw PBF blocks needed here. The release's own reader and converter
# handle clipping, road speeds, drawing, junctions, SQLite schema and file verification.
def _uint(value):
    data = bytearray()
    while value > 127:
        data.append(128 | (value & 127))
        value >>= 7
    data.append(value)
    return bytes(data)


def _field(key, value):
    if isinstance(value, bytes):
        return _uint(key * 8 + 2) + _uint(len(value)) + value
    return _uint(key * 8) + _uint(value)


def _block(kind, data):
    blob = _field(1, data)
    header = _field(1, kind) + _field(3, len(blob))
    return len(header).to_bytes(4, "big") + header + blob


def _roads(points, latitude):
    # Connect each point to the closest earlier one. All nodes lead back to the office.
    width = math.cos(math.radians(latitude))
    strings = b"".join(_field(1, word) for word in (b"", b"highway", b"tertiary"))
    nodes, ways = bytearray(), bytearray()
    for node, (x, y) in enumerate(points, start=1):
        # Node coordinates and IDs are positive signed varints (zigzag encoding).
        nodes.extend(_field(1, _field(1, 2 * node) + _field(8, 2 * y) + _field(9, 2 * x)))
        if node == 1:
            continue
        parent = min(range(1, node), key=lambda n: ((points[n - 1][0] - x) * width) ** 2
                     + (points[n - 1][1] - y) ** 2)
        refs = _uint(2 * parent) + _uint(2 * (node - parent))
        way = _field(1, node - 1) + _field(2, b"\x01") + _field(3, b"\x02") + _field(8, refs)
        ways.extend(_field(3, way))
    data = _field(1, strings) + _field(2, bytes(nodes)) + _field(2, bytes(ways))
    return _block(b"OSMHeader", _field(4, b"OsmSchema-V0.6")) + _block(b"OSMData", data)


def build(path, center, radius, places):
    """Create a fresh SQLite map using the selected release, without a regional download."""
    import homecare_map_builder as builder

    points = _points(places, center, builder.SCALE)
    with BytesIO(_roads(points, center[1])) as data:
        lines, arcs = builder.build(path, center, radius, lambda: (data,), lambda *args, **kwargs: None)
    if arcs != 2 * (len(points) - 1):
        raise ValueError("incomplete smoke map")
    return lines, arcs
