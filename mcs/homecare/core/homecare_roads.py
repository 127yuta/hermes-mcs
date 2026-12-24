"""検証した手元の地域データだけで住所候補、道路図、方向別の最短時間を求める。"""
from collections import OrderedDict, defaultdict
import hashlib
from heapq import heappop, heappush
from math import isqrt
import os
from pathlib import Path
import threading
import time
import unicodedata

from homecare_locations import distance_km, valid_coordinates
from mcs_util import strict_json
from safe_io import read_regular_nofollow

MAX_BYTES = 16 * 1024 * 1024
MAX_NODES = 50_000
MAX_EDGES = 150_000
MAX_SNAP_METRES = 75
MAX_DRAW = 4000
MAX_GEOMETRY = 20000


def point(value):
    """Coordinates in files and JSON are always [longitude, latitude]."""
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not valid_coordinates(value[1], value[0]) or not (122 <= value[0] <= 154 and 20 <= value[1] <= 46)):
        raise ValueError("bad_route_data")
    return tuple(float(n) for n in value)


def _address(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 300:
        raise ValueError("bad_route_data")
    return unicodedata.normalize("NFKC", value).strip()


def _label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or not value.isprintable():
        raise ValueError("bad_route_data")
    return value.strip()


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("bad_route_data")
    return value


def _metres(a, b):
    return distance_km((a[1], a[0]), (b[1], b[0])) * 1000


def nearest(candidates, links):
    """The closest of [(metres, node)], unless one about as close belongs to a separate road.

    ``links(nodes)`` yields undirected pairs. It is only consulted when the distances cannot decide.
    """
    if not candidates:
        return None
    candidates.sort()
    metres, node = candidates[0]
    rivals = {other for distance, other in candidates[1:] if distance - metres < 2}
    if rivals:
        joined = defaultdict(list)
        for a, b in links({other for _, other in candidates}):
            joined[a].append(b)
            joined[b].append(a)
        reached, pending = {node}, [node]
        while pending:
            for other in joined[pending.pop()]:
                if other not in reached:
                    reached.add(other)
                    pending.append(other)
        if not rivals <= reached:
            return None
    return node


class Solutions:
    """Finished searches of recent stop sets, so an expired calculation continues where it stopped.

    Holds road node numbers and costs only. Each set belongs to one map digest.
    """

    def __init__(self, sets=8, steps=200_000):
        self._sets, self._steps = sets, steps
        self._lock = threading.Lock()
        self._recent = OrderedDict()  # (digest, nodes): {origin: (costs, previous)}

    def of(self, digest, nodes):
        key = digest, frozenset(nodes)
        with self._lock:
            solved = self._recent.setdefault(key, {})
            self._recent.move_to_end(key)
            self._trim()
            return solved

    def add(self, solved, origin, result):
        with self._lock:
            solved[origin] = result
            self._trim()

    def _trim(self):
        # Long rural routes hold far more steps than a town. Bound the memory, not just the count.
        while self._recent and (len(self._recent) > self._sets or self._steps < sum(
                len(previous) for known in self._recent.values() for _, previous in known.values())):
            self._recent.popitem(last=False)


class Region:
    """A bounded road graph. Each ordered edge is a real segment, never an inferred reverse leg."""

    def __init__(self, payload, digest):
        if (not isinstance(payload, dict) or payload.get("schema") != "mcs-visit-region/1"
                or set(payload) - {"schema", "edition", "attribution", "nodes", "edges", "addresses"}):
            raise ValueError("bad_route_data")
        self.edition = _label(payload.get("edition"))
        self.attribution = _label(payload.get("attribution"))
        self.digest = digest
        self.solutions = Solutions()
        nodes, edges = payload.get("nodes"), payload.get("edges")
        addresses = payload.get("addresses", [])
        if (not isinstance(nodes, list) or not 1 <= len(nodes) <= MAX_NODES
                or not isinstance(edges, list) or len(edges) > MAX_EDGES
                or not isinstance(addresses, list) or len(addresses) > MAX_NODES):
            raise ValueError("bad_route_data")
        self.nodes = tuple(point(p) for p in nodes)
        self.grid = defaultdict(list)
        self.outgoing = [[] for _ in self.nodes]
        self.segments = []
        self.addresses = defaultdict(set)
        pairs = set()
        for index, (lon, lat) in enumerate(self.nodes):
            self.grid[int(lon * 100), int(lat * 100)].append(index)
        for edge in edges:
            if not isinstance(edge, list) or len(edge) != 4:
                raise ValueError("bad_route_data")
            a, b, seconds, metres = edge
            _integer(a, 0, len(nodes) - 1)
            _integer(b, 0, len(nodes) - 1)
            _integer(seconds, 1, 86400)
            _integer(metres, 1, 200000)
            if (a == b or (a, b) in pairs or metres + 3 < _metres(self.nodes[a], self.nodes[b])
                    or metres > seconds * 45):
                raise ValueError("bad_route_data")
            self.outgoing[a].append((b, seconds, metres))
            if (b, a) not in pairs:
                self.segments.append((a, b))
            pairs.add((a, b))
        for row in addresses:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError("bad_route_data")
            name = _address(row[0])
            if not name:
                raise ValueError("bad_route_data")
            self.addresses[name].add(point(row[1]))

    def candidates(self, address):
        """Exact matches only, never the nearest or the first of several as a default."""
        if not address or len(address) > 300:
            return []
        return sorted(self.addresses.get(_address(address), ()))[:10]

    def drawing(self, points):
        """Only road segments in the visible area. No names, IDs, source paths or remote resources."""
        if not points:
            return [], False
        xs, ys = zip(*points)
        left, right = min(xs) - .006, max(xs) + .006
        bottom, top = min(ys) - .005, max(ys) + .005
        visible = []
        for a, b in self.segments:
            p, q = self.nodes[a], self.nodes[b]
            if (min(p[0], q[0]) <= right and max(p[0], q[0]) >= left
                    and min(p[1], q[1]) <= top and max(p[1], q[1]) >= bottom):
                visible.append((p, q))
        if len(visible) <= MAX_DRAW:
            return visible, False
        # A regional file is often ordered by locality. Truncating the first N would leave
        # entire neighbourhoods blank. Give each occupied cell a turn before taking more.
        side = isqrt(MAX_DRAW)
        cells = defaultdict(list)
        for p, q in visible:
            x = int(((p[0] + q[0]) / 2 - left) * side / (right - left))
            y = int(((p[1] + q[1]) / 2 - bottom) * side / (top - bottom))
            cells[max(0, min(side - 1, x)), max(0, min(side - 1, y))].append((p, q))
        lines = []
        remaining = list(cells.values())
        while remaining:
            for cell in remaining:
                lines.append(cell.pop())
                if len(lines) == MAX_DRAW:
                    return lines, True
            remaining = [cell for cell in remaining if cell]
        return lines, True

    def snap(self, location):
        """Reject distant and ambiguous connections, including coincident but disconnected carriageways."""
        x, y = (int(n * 100) for n in location)
        closest = []
        for col in range(x - 1, x + 2):
            for row in range(y - 1, y + 2):
                for node in self.grid.get((col, row), ()):
                    metres = _metres(self.nodes[node], location)
                    if metres <= MAX_SNAP_METRES:
                        closest.append((metres, node))
        return nearest(closest, lambda near: (
            (node, edge[0]) for node in near for edge in self.outgoing[node] if edge[0] in near))

    def paths(self, origin, targets, deadline, *, goals=None):
        """One directed Dijkstra traversal. Unreachable stops do not get a guessed speed.

        ``goals`` are the targets still worth waiting for. The search ends when they are all found."""
        goals = targets if goals is None else goals
        costs = {origin: (0, 0)}
        previous = {}
        remaining = set(goals)
        heap = [(0, 0, origin)]
        while heap and remaining:
            seconds, metres, node = heappop(heap)
            if costs[node] != (seconds, metres):
                continue
            if time.monotonic() > deadline:
                raise ValueError("route_timeout")
            remaining.discard(node)
            for neighbour, duration, distance in self.outgoing[node]:
                cost = seconds + duration, metres + distance
                if neighbour not in costs or cost < costs[neighbour]:
                    costs[neighbour] = cost
                    previous[neighbour] = node
                    heappush(heap, (*cost, neighbour))
        return {node: costs[node] for node in goals if node in costs}, previous


class Matrix:
    """Request-local shortest paths and geometry. No patient identity is needed for the calculation."""

    def __init__(self, region, points, *, deadline, start=None):
        """A stop that cannot be reached from ``start`` is never routed, so no other search looks for it."""
        self.region = region
        self.snaps = {p: region.snap(p) for p in set(points)}
        self.costs = {}
        self.previous = {}
        nodes = {node for node in self.snaps.values() if node is not None}
        if len(nodes) > 42:  # 40 stops, office, and a separate starting point after a completed visit.
            raise ValueError("too_many_stops")
        goals = nodes
        first = self.snaps[start] if start is not None else None
        if first is not None:
            self._search(first, nodes, goals, deadline)
            goals = nodes & self.costs[first].keys()
        for node in goals - {first}:
            self._search(node, nodes, goals, deadline)

    def _search(self, node, nodes, goals, deadline):
        # A partial search must never stand in for a search from a different starting point.
        solved = self.region.solutions.of(self.region.digest, nodes)
        key = node, frozenset(goals)
        cached = solved.get(key)
        if cached is not None:
            self.costs[node], self.previous[node] = cached
            return
        if goals == nodes:
            costs, previous = self.region.paths(node, nodes, deadline)
        else:
            costs, previous = self.region.paths(node, nodes, deadline, goals=goals)
        self.costs[node] = costs
        # Keep only predecessors on paths to requested destinations.
        used = {}
        for target in costs:
            while target != node and target not in used:
                used[target] = previous[target]
                target = previous[target]
        self.previous[node] = used
        self.region.solutions.add(solved, key, (costs, used))

    def cost(self, start, end):
        return self.costs.get(self.snaps[start], {}).get(self.snaps[end])

    def geometry(self, start, end, limit):
        a, b = self.snaps[start], self.snaps[end]
        if a is None or b is None or self.cost(start, end) is None or limit < 1:
            return None
        path = [self.region.nodes[b]]
        while a != b:
            if len(path) >= limit:
                return None
            b = self.previous[a][b]
            path.append(self.region.nodes[b])
        return path[::-1]


def load(settings_path, expected):
    """Read the adjacent private file only. No client-supplied path, URL or download."""
    path = Path(settings_path).with_name("visit-region.json")
    raw, info = read_regular_nofollow(path, MAX_BYTES, lambda: ValueError("bad_route_data"), with_stat=True)
    if (info.st_mode & 0o077 or info.st_uid != os.getuid() or len(raw) > MAX_BYTES
            or not isinstance(expected, str) or hashlib.sha256(raw).hexdigest() != expected):
        raise ValueError("bad_route_data")
    return Region(strict_json(raw.decode("utf-8")), expected)
