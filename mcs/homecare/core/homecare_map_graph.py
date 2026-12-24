"""検証済みの地域ファイルから表示範囲と経路計算に必要な道路だけを読む。"""
from collections import defaultdict
from functools import lru_cache
from heapq import heappop, heappush
import math
import time

from homecare_map_builder import CELL, SCALE, cell
import homecare_roads as roads

ATTRIBUTION = "© OpenStreetMap contributors · ODbL · Geofabrik"
MAX_LINES = 12_000


def _point(x, y):
    return x / SCALE, y / SCALE


def background(db, bounds):
    """Query only local grid cells. Bound both the amount read and the response for wide viewports."""
    if (not isinstance(bounds, list) or len(bounds) != 4
            or any(type(n) not in (float, int) or not -360 <= n <= 360 for n in bounds)):
        raise ValueError("bad_request")
    west, south, east, north = bounds
    if not (west < east and south < north):
        raise ValueError("bad_request")
    west, south = max(121, west), max(19, south)
    east, north = min(155, east), min(47, north)
    if west >= east or south >= north:
        return {"lines": [], "partial": False}
    x0, y0, x1, y1 = (math.floor(n * SCALE / CELL) for n in (west, south, east, north))
    count = (x1 - x0 + 3) * (y1 - y0 + 3)
    stride = max(1, math.ceil(math.sqrt(count / 6000)))
    limit = max(2, min(MAX_LINES, 3 * MAX_LINES * stride ** 2 // count))
    groups = []
    partial = stride > 1
    # At street scale the visible portion can be much smaller than one grid cell.
    # Do not let off-screen arterial roads consume the cell's entire drawing budget.
    window = (east * SCALE, west * SCALE, north * SCALE, south * SCALE)
    for x in range(x0 - 1, x1 + 2, stride):
        for y in range(y0 - 1, y1 + 2, stride):
            rows = db.execute("SELECT kind, ax, ay, bx, by FROM lines WHERE cell=? "
                              "AND min(ax,bx)<=? AND max(ax,bx)>=? AND min(ay,by)<=? AND max(ay,by)>=? "
                              "ORDER BY kind LIMIT ?", (x * 10000 + y, *window, limit + 1)).fetchall()
            if len(rows) > limit:
                partial = True
                rows.pop()
            if rows:
                groups.append([(kind, _point(a, b), _point(c, d)) for kind, a, b, c, d in reversed(rows)])
    lines = []
    while groups:
        for group in groups:
            if len(lines) >= MAX_LINES:
                return {"lines": lines, "partial": True}
            lines.append(group.pop())
        groups = [group for group in groups if group]
    return {"lines": lines, "partial": partial}


class Graph:
    """Request-local graph compatible with the same Matrix used by the private JSON region."""

    # Shared by all requests: the digest identifies the immutable file behind each one.
    solutions = roads.Solutions()

    def __init__(self, db, row):
        self.db = db
        self.edition = row["edition"]
        self.digest = row["digest"]
        self.segments = row["arcs"]
        self.attribution = ATTRIBUTION
        self.nodes = self
        self.turns = None
        self.targets = None
        self.splits = {}
        self.edges = lru_cache(maxsize=150_000)(self._edges)

    def _edges(self, node):
        edges = self.db.execute("SELECT b,way,seconds,metres FROM arcs WHERE a=?", (node,)).fetchall()
        if node not in self.splits:
            return edges
        replacements = self.splits[node]
        return [e for e in edges if e[:2] not in replacements] + list(replacements.values())

    def _connect(self, targets):
        """Split only the directions present in the source, in order along a straight edge."""
        samples = defaultdict(list)
        for node in targets:
            if node < 0:
                a, b, way, fraction = self.db.execute(
                    "SELECT source,target,way,fraction FROM nodes WHERE id=?", (node,)).fetchone()
                samples[a, b, way].append((fraction, node))
        for (a, b, way), stops in samples.items():
            path = [(0., a), *sorted(stops), (1., b)]
            for start, end, points in ((a, b, path), (b, a, path[::-1])):
                row = self.db.execute("SELECT seconds,metres FROM arcs WHERE a=? AND b=? AND way=?",
                                      (start, end, way)).fetchone()
                if not row:
                    continue
                for (u, source), (v, dest) in zip(points, points[1:]):
                    seconds, metres = (max(1, abs(round(v * cost) - round(u * cost))) for cost in row)
                    self.splits.setdefault(source, {})[end, way] = (dest, way, seconds, metres)

    def __getitem__(self, node):
        # A restriction can distinguish several arrivals at the same physical node.
        if isinstance(node, tuple):
            node = node[0]
        return _point(*self.db.execute("SELECT x,y FROM nodes WHERE id=?", (node,)).fetchone())

    def snap(self, location):
        key = cell([round(n * SCALE) for n in location])
        nearby, spans = [], {}
        for x in (-10000, 0, 10000):
            for y in (-1, 0, 1):
                for node, a, b, *span in self.db.execute(
                        "SELECT id,x,y,source,target,way FROM nodes WHERE cell=?", (key + x + y,)):
                    distance = roads._metres(_point(a, b), location)
                    if distance <= roads.MAX_SNAP_METRES:
                        nearby.append((distance, node))
                        spans[node] = tuple(span)

        def links(near):
            for node in near:
                if node < 0:
                    # Connectors of one straight segment meet in the segment itself and at its ends.
                    span = spans[node]
                    yield node, span
                    yield from ((span, end) for end in span[:2] if end in near)
                else:
                    for other, in self.db.execute("SELECT b FROM arcs WHERE a=?", (node,)):
                        if other in near:
                            yield node, other

        return roads.nearest(nearby, links)

    def _allowed(self, state, next_node, way):
        node, source, prior = state
        only = False
        permit = False
        for start, dest, rule in self.turns.get(node, ()):
            if source != start:
                continue
            if rule == 1:
                only = True
                permit |= way == dest
            elif way == dest and (rule == 0 or next_node == prior):
                return False
        return not only or permit

    def paths(self, origin, targets, deadline, *, goals=None):
        """``targets`` fix how the roads are split. ``goals`` only decide when the search can end."""
        goals = targets if goals is None else goals
        if self.targets != targets:
            self.targets = frozenset(targets)
            self.splits.clear()
            self.edges.cache_clear()
            self._connect(targets)
        if self.turns is None:
            self.turns = defaultdict(list)
            for via, src, dest, rule in self.db.execute("SELECT via,source,dest,rule FROM turns"):
                self.turns[via].append((src, dest, rule))
        # On a graph with turns, even an unrestricted node can be the way back from a
        # detour. A cheaper arrival there may forbid the needed exit as an immediate U-turn.
        # Keep the incoming neighbour; only a restricted node also needs the road identifier.
        costs = {origin: (0, 0)}
        previous, result = {}, {}
        heap = [(0, 0, origin, origin)]
        while heap and len(result) < len(goals):
            seconds, metres, node, state = heappop(heap)
            if costs[state] != (seconds, metres):
                continue
            if time.monotonic() > deadline:
                raise ValueError("route_timeout")
            if len(costs) > 750000:
                raise ValueError("route_failed")
            if node in goals and node not in result:
                result[node] = costs[state]
                if state != node:
                    previous[node] = previous[state]
            approach = previous.get(state)
            prior = approach[0] if isinstance(approach, tuple) else approach
            for neighbour, way, duration, distance in self.edges(node):
                # Do not manufacture a U-turn one sample beyond a prohibited turn.
                if neighbour == prior:
                    continue
                if state != node and node in self.turns and not self._allowed(state, neighbour, way):
                    continue
                nxt = (neighbour, way if neighbour in self.turns else None, node) if self.turns else neighbour
                cost = seconds + duration, metres + distance
                if nxt not in costs or cost < costs[nxt]:
                    costs[nxt] = cost
                    previous[nxt] = state
                    heappush(heap, (*cost, neighbour, nxt))
        return result, previous

    def drawing(self, points):
        # The canvas queries this generation again for its actual viewport.
        return [], False
