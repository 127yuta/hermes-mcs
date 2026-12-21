"""公開地図の線と自動車用の有向道路を、患者情報を含まない新しい地域ファイルにまとめる。"""
from contextlib import closing, contextmanager
import math
import os
import sqlite3

import homecare_osm as osm
from homecare_map_source import MapError, check_space
import homecare_store as store
from safe_io import create_exclusive

SCALE = osm.SCALE
CELL = SCALE // 100  # one hundredth of a degree
MAX_BYTES = 2 * 1024 ** 3
# Raise this whenever the same extract would produce a different file. Files from before it existed read as 0.
VERSION = 1
# Conservative planning speeds in km/h. These are neither legal limits nor live traffic.
_SPEED = {b"motorway": 65, b"trunk": 45, b"primary": 35, b"secondary": 30, b"tertiary": 25,
          b"unclassified": 20, b"residential": 15, b"living_street": 10, b"service": 10}
_SCHEMA = """
CREATE TABLE lines(cell INTEGER, kind INTEGER, ax INTEGER, ay INTEGER, bx INTEGER, by INTEGER);
CREATE INDEX drawing ON lines(cell,kind);
CREATE TABLE nodes(id INTEGER PRIMARY KEY, x INTEGER, y INTEGER, cell INTEGER,
                   source INTEGER, target INTEGER, way INTEGER, fraction REAL);
CREATE INDEX nearby ON nodes(cell);
CREATE TABLE arcs(a INTEGER, b INTEGER, way INTEGER, seconds INTEGER, metres INTEGER,
                  PRIMARY KEY(a,b,way)) WITHOUT ROWID;
CREATE TABLE turns(via INTEGER, source INTEGER, dest INTEGER, rule INTEGER,
                   PRIMARY KEY(via,source,dest,rule)) WITHOUT ROWID;
CREATE TABLE excluded(way INTEGER PRIMARY KEY);
CREATE TABLE express(way INTEGER PRIMARY KEY);
CREATE TABLE processed(way INTEGER PRIMARY KEY);
"""


def cell(point):
    return point[0] // CELL * 10000 + point[1] // CELL


def _road(tags):
    """Drawing class, allowed direction and estimated km/h. Unknown access stays display-only."""
    road = tags.get(b"highway")
    if not road:
        if tags.get(b"waterway") in (b"river", b"canal", b"stream"):
            return 2, 0, 0
        if tags.get(b"railway") in (b"rail", b"light_rail", b"tram"):
            return 3, 0, 0
        return 0, 0, 0
    base = road.removesuffix(b"_link")
    speed = _SPEED.get(base)
    if speed is None:
        return (6 if road in (b"footway", b"path", b"pedestrian", b"cycleway", b"steps") else 0), 0, 0
    kind = 1 if speed >= 35 else 4 if speed >= 25 else 5
    if (osm.denies_car(tags) or tags.get(b"area") == b"yes" or b"ford" in tags
            or tags.get(b"service") in (b"driveway", b"parking_aisle", b"emergency_access")
            or any(key in tags for key in (b"oneway:motorcar", b"oneway:motor_vehicle", b"oneway:vehicle",
                                           b"oneway:conditional", b"maxwidth", b"maxheight", b"maxweight"))):
        return kind, 0, 0
    implied = base == b"motorway" or tags.get(b"junction") == b"roundabout"
    direction = tags.get(b"oneway", b"yes" if implied else b"no")
    if direction in (b"1", b"yes", b"true"):
        allowed = 1
    elif direction == b"-1":
        allowed = 2
    elif direction in (b"no", b"false", b"0"):
        allowed = 3
    else:
        return kind, 0, 0
    if road != base:
        speed = min(speed, 25)
    limit = tags.get(b"maxspeed", b"").removesuffix(b" km/h")
    if limit.isdigit() and 0 < len(limit) < 4:
        speed = min(speed, int(limit))
    return kind, allowed if speed else 0, speed


def _express(tags):
    """Roads without entrances along them. Routes may use them, but no door opens onto one."""
    return tags.get(b"highway") in (b"motorway", b"motorway_link") or tags.get(b"motorroad") == b"yes"


def _distance(a, b):
    """Haversine distance in metres between two integer coordinate pairs."""
    unit = math.pi / (SCALE * 180)
    d = (math.sin((b[1] - a[1]) * unit / 2) ** 2 + math.cos(a[1] * unit) * math.cos(b[1] * unit)
         * math.sin((b[0] - a[0]) * unit / 2) ** 2)
    return 12742000 * math.asin(min(1, math.sqrt(d)))


def _between(a, b, f):
    return (round(a[0] + (b[0] - a[0]) * f), round(a[1] + (b[1] - a[1]) * f))


class Builder:
    """OSM node identities, never a geometric crossing, connect two streets."""

    def __init__(self, db, center, radius):
        self.db = db
        self.center = center
        self.radius = radius
        self.origin = tuple(round(n * SCALE) for n in center)
        self.synthetic = 0

    def inside(self, p):
        return _distance(self.origin, p) <= self.radius * 1000

    def _boundary(self, inner, outer):
        while max(abs(inner[0] - outer[0]), abs(inner[1] - outer[1])) > 1:
            mid = _between(inner, outer, .5)
            if self.inside(mid):
                inner = mid
            else:
                outer = mid
        return inner

    def _clip(self, a, b, first, last):
        if first and last:
            return a, b
        if first:
            return a, self._boundary(a, b)
        if last:
            return self._boundary(b, a), b
        # A short segment can cross a small circle with both endpoints outside.
        scale = math.cos(math.radians(self.center[1]))
        dx, dy = (b[0] - a[0]) * scale, b[1] - a[1]
        if not (dx or dy):
            return None
        f = ((self.origin[0] - a[0]) * scale * dx + (self.origin[1] - a[1]) * dy) / (dx * dx + dy * dy)
        if 0 < f < 1 and self.inside(mid := _between(a, b, f)):
            return self._boundary(mid, a), self._boundary(mid, b)
        return None

    def way(self, way, tags, refs, nodes):
        kind, direction, speed = _road(tags)
        if not kind or not 0 < way < 1 << 63:
            return
        express = _express(tags)
        previous, was_inside, prior = None, False, None
        recorded = False
        for node in refs:
            point = nodes.point(node)
            inside = point is not None and self.inside(point)
            if previous and point and node != prior:
                clipped = self._clip(previous, point, was_inside, inside)
                # A clipped endpoint is not a junction, and must never connect across the boundary.
                usable = (direction if was_inside and inside and prior not in nodes.blocked
                          and node not in nodes.blocked else 0)
                # Distinct nodes can share a position. Nothing is drawn there, but the road goes on.
                if clipped and (clipped[0] != clipped[1] or usable):
                    if not recorded:
                        if not self.db.execute("INSERT OR IGNORE INTO processed VALUES(?)", (way,)).rowcount:
                            return
                        if express:
                            self.db.execute("INSERT INTO express VALUES(?)", (way,))
                        recorded = True
                    self._segment(way, kind, usable, speed, prior, node, *clipped, express)
            previous, was_inside, prior = point, inside, node

    def _segment(self, way, kind, direction, speed, source, target, a, b, express):
        distance = _distance(a, b)
        if distance > 50000:
            raise MapError("format")
        # Only the drawing needs to be split at cell scale. Keep one real
        # traversal per direction, regardless of how many points are selectable.
        count = math.ceil(distance / 400)
        p = a
        for i in range(1, count + 1):
            q = b if i == count else _between(a, b, i / count)
            self.db.execute("INSERT INTO lines VALUES(?,?,?,?,?,?)", (cell(p), kind, *p, *q))
            p = q
        if not direction:
            return
        metres = max(1, round(distance))
        seconds = max(1, math.ceil(metres * 3.6 / speed))
        for key, point in ((source, a), (target, b)):
            self.db.execute("INSERT OR IGNORE INTO nodes(id,x,y,cell) VALUES(?,?,?,?)", (key, *point, cell(point)))
        if direction & 1:
            self.db.execute("INSERT OR IGNORE INTO arcs VALUES(?,?,?,?,?)", (source, target, way, seconds, metres))
        if direction & 2:
            self.db.execute("INSERT OR IGNORE INTO arcs VALUES(?,?,?,?,?)", (target, source, way, seconds, metres))
        if express:
            return
        # Negative IDs are *only* connectors. Matrix splits a real arc at
        # requested points, never at a geometric crossing or a nearby overpass.
        count = math.ceil(distance / 90)
        for i in range(1, count):
            self.synthetic -= 1
            p = _between(a, b, i / count)
            self.db.execute("INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
                            (self.synthetic, *p, cell(p), source, target, way, i / count))

    def restriction(self, tags, members):
        if set(tags.get(b"except", b"").split(b";")).intersection((b"motorcar", b"motor_vehicle", b"vehicle")):
            return
        keys = (b"restriction:motorcar", b"restriction:motor_vehicle", b"restriction:vehicle", b"restriction")
        rule = next((tags[k] for k in keys if k in tags), b"")
        if any(key + b":conditional" in tags for key in keys):
            rule = b""  # time-dependent restrictions cannot be certified from a static snapshot
        elif not rule:
            return
        sources = [mid for role, mid, kind in members if role == b"from" and kind == 1]
        destinations = [mid for role, mid, kind in members if role == b"to" and kind == 1]
        if len(sources) * len(destinations) * len(members) > 100_000:
            raise MapError("size")
        for role, mid, kind in members:
            if role != b"via":
                continue
            if kind == 1 or not sources or not destinations or not rule.startswith((b"only_", b"no_")):
                # Complex via-way / conditional restrictions cannot be assumed passable.
                for way in ([mid] if kind == 1 else sources):
                    self.db.execute("INSERT OR IGNORE INTO excluded VALUES(?)", (way,))
            elif kind == 0:
                for source in sources:
                    for dest in destinations:
                        code = 2 if rule == b"no_u_turn" and source == dest else int(rule.startswith(b"only_"))
                        self.db.execute("INSERT OR IGNORE INTO turns VALUES(?,?,?,?)", (mid, source, dest, code))


def _only_on(ways):
    """Match the real nodes that no road outside this table uses, in either direction."""
    # Keep the temporary set small by starting with just the endpoints of the listed roads.
    return f"""id IN (
        SELECT a FROM arcs WHERE way IN (SELECT way FROM {ways})
        UNION SELECT b FROM arcs WHERE way IN (SELECT way FROM {ways})
        EXCEPT SELECT a FROM arcs WHERE way NOT IN (SELECT way FROM {ways})
        EXCEPT SELECT b FROM arcs WHERE way NOT IN (SELECT way FROM {ways})
    )"""


def _limit_connections(db):
    """Drop unusable connectors without losing shared junctions or one-way endpoints."""
    if db.execute("SELECT 1 FROM excluded LIMIT 1").fetchone():
        # Only interpolated nodes belong to a single way.
        db.execute("DELETE FROM nodes WHERE way IN (SELECT way FROM excluded)")
        db.execute("DELETE FROM nodes WHERE " + _only_on("excluded"))
        db.execute("DELETE FROM arcs WHERE way IN (SELECT way FROM excluded)")
    # After the exclusions, because they can leave a former junction on an expressway alone.
    if db.execute("SELECT 1 FROM express LIMIT 1").fetchone():
        db.execute("UPDATE nodes SET cell=NULL WHERE " + _only_on("express"))


@contextmanager
def _capacity(folder):
    """SQLite reports a full disk and our own page limit with the same error."""
    try:
        yield
    except sqlite3.Error as error:
        if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
            raise
        check_space(folder)
        raise MapError("size") from error


def build(path, center, radius, load, report):
    """Construct and validate a fresh private SQLite file. Never open a downloaded database."""
    # Reserve the name exclusively. The shared opener verifies the empty file
    # before any writes and refuses a ledger or snapshot from another source.
    os.close(create_exclusive(path))
    with _capacity(path.parent), closing(store.connect(path, (), migrate=False)) as db:
        db.execute("PRAGMA journal_mode=OFF")  # the uncommitted staging file is always disposable
        db.execute("PRAGMA cache_size=-32000")
        db.execute(f"PRAGMA max_page_count={MAX_BYTES // db.execute('PRAGMA page_size').fetchone()[0]}")
        db.execute(f"PRAGMA user_version={VERSION}")
        db.executescript(_SCHEMA)
        db.execute("BEGIN")
        builder = Builder(db, center, radius)
        for stream in load():
            osm.read(stream, builder, report)
        report("verifying")
        check_space(path.parent)
        _limit_connections(db)
        for table in ("excluded", "express", "processed"):
            db.execute("DROP TABLE " + table)
        lines = db.execute("SELECT count(*) FROM lines").fetchone()[0]
        arcs = db.execute("SELECT count(*) FROM arcs").fetchone()[0]
        if not lines:
            raise MapError("empty")
        db.commit()
        if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise MapError("format")
        return lines, arcs
