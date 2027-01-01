"""検証済みの地域ファイルから表示範囲と経路計算に必要な道路だけを読む。"""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from heapq import heappop, heappush
import math
import threading
import time
from typing import NamedTuple

from homecare_locations import distance_km
from homecare_map_builder import CELL, SCALE, cell
import homecare_roads as roads

ATTRIBUTION = "© OpenStreetMap contributors · ODbL · Geofabrik"
MAX_LINES = 12_000
_DEFAULT_METRE_BITS = 32
_DEADLINE_CHECK_MASK = 511
_PREP_CHECK_MASK = 1023
_PREP_FETCH_SIZE = 1024
_MAX_SETTLED_STATES = 750_000
# 想定外に極大な地図でプロセス内キャッシュのメモリ使用量が肥大するのを防ぐ上限。
# 上限超過時は事前縮約キャッシュを使わず従来のオンデマンド探索へフォールバックする。
_MAX_CONTRACT_ARCS = 1_500_000


class _ContractedBase(NamedTuple):
    turns: dict
    c_adj: dict
    node_endpoints: dict
    metre_bits: int
    metre_mask: int


_BASE_CACHE_LOCK = threading.Lock()
_BASE_CACHE = None  # None or (digest, _ContractedBase)


def clear_base_cache():
    """テストおよび検証用にプロセス内の事前縮約キャッシュを空にする。"""
    global _BASE_CACHE
    with _BASE_CACHE_LOCK:
        _BASE_CACHE = None


def _build_and_contract_base(db, deadline=float("inf")):
    """不変地図 DB から arcs・turns を2クエリで一括読込し、無規制な次数2鎖を事前縮約する。"""
    monotonic = time.monotonic
    if monotonic() > deadline:
        raise ValueError("route_timeout")

    adj = defaultdict(list)
    in_neighbors = defaultdict(set)
    metre_bits = _DEFAULT_METRE_BITS
    total_metres = 0
    arc_count = 0
    with closing(db.execute("SELECT a,b,way,seconds,metres FROM arcs")) as cursor:
        while rows := cursor.fetchmany(_PREP_FETCH_SIZE):
            if monotonic() > deadline:
                raise ValueError("route_timeout")
            arc_count += len(rows)
            if arc_count > _MAX_CONTRACT_ARCS:
                return None
            for a, b, way, sec, met in rows:
                total_metres += met
                adj[a].append((b, way, (sec << metre_bits) | met))
                in_neighbors[b].add(a)

    # 極めて大きな距離を含む合成データでも距離ビットが秒側へ桁上がりしない幅を選ぶ。
    if total_metres + 64 >= (1 << metre_bits):
        old_mask = (1 << metre_bits) - 1
        new_bits = (total_metres + 64).bit_length() + 1
        steps = 0
        for edges in adj.values():
            steps += 1
            if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
                raise ValueError("route_timeout")
            for i, (nb, way, packed) in enumerate(edges):
                edges[i] = (nb, way, ((packed >> metre_bits) << new_bits) | (packed & old_mask))
        metre_bits = new_bits
    metre_mask = (1 << metre_bits) - 1

    turns = defaultdict(list)
    with closing(db.execute("SELECT via,source,dest,rule FROM turns")) as cursor:
        while rows := cursor.fetchmany(_PREP_FETCH_SIZE):
            if monotonic() > deadline:
                raise ValueError("route_timeout")
            for via, src, dest, rule in rows:
                turns[via].append((src, dest, rule))
    turns = dict(turns)

    contractible = set()
    steps = 0
    for v, edges in adj.items():
        steps += 1
        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
            raise ValueError("route_timeout")
        if v in turns:
            continue
        inc = in_neighbors.get(v)
        if not inc:
            continue
        if len(edges) == 1 and len(inc) == 1:
            u = next(iter(inc))
            w = edges[0][0]
            if u != w and u != v and w != v:
                contractible.add(v)
        elif len(edges) == 2 and len(inc) == 2:
            w0, w1 = edges[0][0], edges[1][0]
            if w0 != w1 and w0 != v and w1 != v and inc == {w0, w1}:
                contractible.add(v)

    c_adj = {}
    node_endpoints = {}
    steps = 0
    for u, edges in adj.items():
        steps += 1
        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
            raise ValueError("route_timeout")
        if u in contractible:
            continue
        out = []
        for v, depart_way, cost in edges:
            if v not in contractible:
                out.append((v, depart_way, depart_way, cost, u, ()))
                continue
            prev = u
            cur = v
            arrive_way = depart_way
            total_cost = cost
            via = [v]
            valid = True
            while cur in contractible:
                steps += 1
                if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
                    raise ValueError("route_timeout")
                nxt_edge = None
                for nb, nway, ncost in adj[cur]:
                    if nb != prev:
                        nxt_edge = (nb, nway, ncost)
                        break
                if nxt_edge is None or nxt_edge[0] == u:
                    valid = False
                    break
                nb, nway, ncost = nxt_edge
                total_cost += ncost
                prev = cur
                cur = nb
                arrive_way = nway
                if cur in contractible:
                    via.append(cur)
            if valid:
                via_t = tuple(via)
                out.append((cur, depart_way, arrive_way, total_cost, prev, via_t))
                if via_t[0] not in node_endpoints:
                    ep_pair = (u, cur)
                    for vn in via_t:
                        steps += 1
                        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
                            raise ValueError("route_timeout")
                        node_endpoints[vn] = ep_pair
            else:
                out.append((v, depart_way, depart_way, cost, u, ()))
        c_adj[u] = out

    # 純粋な次数2閉路や u -> ... -> u の折返し閉路は縮約せず原辺のまま保持する。
    steps = 0
    for v in contractible:
        steps += 1
        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
            raise ValueError("route_timeout")
        if v not in node_endpoints:
            c_adj[v] = [(nb, w, w, cost, v, ()) for nb, w, cost in adj[v]]

    return _ContractedBase(turns, c_adj, node_endpoints, metre_bits, metre_mask)


def _splice_targets(db, base, keep_nodes, splits, deadline=float("inf")):
    """検索対象・合成コネクタが触れた鎖だけを原辺へ一時展開し、未縮約の隣接表を常駐させない。"""
    monotonic = time.monotonic
    if monotonic() > deadline:
        raise ValueError("route_timeout")

    base_c_adj = base.c_adj
    node_endpoints = base.node_endpoints

    must_keep = set(keep_nodes)
    for src, replacements in splits.items():
        must_keep.add(src)
        for dest, _way, _sec, _met in replacements.values():
            must_keep.add(dest)
        for orig_dest, _way in replacements:
            must_keep.add(orig_dest)

    dirty_endpoints = set()
    for node in must_keep:
        eps = node_endpoints.get(node)
        if eps is not None:
            dirty_endpoints.update(eps)
        elif node in splits:
            dirty_endpoints.add(node)

    if not dirty_endpoints and not splits:
        return base_c_adj

    uncontracted_interior = set()
    affected_endpoints = set()
    for ep in list(dirty_endpoints):
        if monotonic() > deadline:
            raise ValueError("route_timeout")
        edges = base_c_adj.get(ep)
        if not edges:
            if ep in splits:
                affected_endpoints.add(ep)
            continue
        ep_dirty = ep in splits
        for nb, _dw, _aw, _ec, _epr, via in edges:
            if via and not must_keep.isdisjoint(via):
                uncontracted_interior.update(via)
                ep_dirty = True
                if nb in base_c_adj:
                    affected_endpoints.add(nb)
        if ep_dirty:
            affected_endpoints.add(ep)

    if not uncontracted_interior and not affected_endpoints and not splits:
        return base_c_adj

    split_nodes = set(splits)
    need_raw = [n for n in (uncontracted_interior | affected_endpoints | split_nodes) if n >= 0]
    raw_by_node = defaultdict(list)
    metre_bits = base.metre_bits
    for i in range(0, len(need_raw), 900):
        if monotonic() > deadline:
            raise ValueError("route_timeout")
        chunk = need_raw[i:i + 900]
        placeholders = ",".join("?" * len(chunk))
        for a, b, way, sec, met in db.execute(
            f"SELECT a,b,way,seconds,metres FROM arcs WHERE a IN ({placeholders})", chunk
        ):
            raw_by_node[a].append((b, way, (sec << metre_bits) | met))

    def raw_edges(node):
        edges = raw_by_node.get(node, ())
        rep = splits.get(node)
        if rep:
            packed_rep = [(dest, way, (sec << metre_bits) | met) for dest, way, sec, met in rep.values()]
            edges = [e for e in edges if (e[0], e[1]) not in rep] + packed_rep
        return [(nb, w, w, ec, node, ()) for nb, w, ec in edges]

    c_adj = dict(base_c_adj)
    steps = 0
    for node in (uncontracted_interior | split_nodes) - affected_endpoints:
        steps += 1
        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
            raise ValueError("route_timeout")
        c_adj[node] = raw_edges(node)

    for ep in affected_endpoints:
        steps += 1
        if (steps & _PREP_CHECK_MASK) == 0 and monotonic() > deadline:
            raise ValueError("route_timeout")
        old_edges = base_c_adj.get(ep, ())
        rep = splits.get(ep)
        kept_contracted = {
            (e[5][0], e[1]): e
            for e in old_edges
            if e[5] and e[5][0] not in uncontracted_interior
        }
        rebuilt = []
        for nb, dw, _aw, ec, _epr, _via in raw_edges(ep):
            kept = kept_contracted.get((nb, dw))
            if kept is not None and (not rep or (nb, dw) not in rep):
                rebuilt.append(kept)
            else:
                rebuilt.append((nb, dw, dw, ec, ep, ()))
        c_adj[ep] = rebuilt

    return c_adj


def _point(x, y):
    return x / SCALE, y / SCALE


def _viewport(bounds):
    if (not isinstance(bounds, list) or len(bounds) != 4
            or any(type(n) not in (float, int) or not -360 <= n <= 360 for n in bounds)):
        raise ValueError("bad_request")
    west, south, east, north = bounds
    if not (west < east and south < north):
        raise ValueError("bad_request")
    west, south = max(121, west), max(19, south)
    east, north = min(155, east), min(47, north)
    if west >= east or south >= north:
        return None
    return west, south, east, north


def _coverage(center, radius, box):
    """Classify the visible rectangle against the circular area selected for download."""
    if box is None:
        return "outside"
    west, south, east, north = box
    lon, lat = center

    def kilometres(point):
        return distance_km((lat, lon), (point[1], point[0]))

    farthest = max(kilometres((x, y)) for x in (west, east) for y in (south, north))
    if farthest <= radius:
        return "inside"
    nearest = (min(max(lon, west), east), min(max(lat, south), north))
    return "partial" if kilometres(nearest) <= radius else "outside"


def background(db, bounds, center=None, radius=None):
    """Query only local grid cells. Bound both the amount read and the response for wide viewports."""
    box = _viewport(bounds)

    def answer(lines, partial):
        result = {"lines": lines, "partial": partial}
        if center is not None:
            result["coverage"] = _coverage(center, radius, box)
        return result

    if box is None:
        return answer([], False)
    west, south, east, north = box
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
                return answer(lines, True)
            lines.append(group.pop())
        groups = [group for group in groups if group]
    return answer(lines, partial)


def _edge_cache(db, splits):
    # Capture the query inputs only. Caching a bound Graph method would keep
    # the whole request and its prepared adjacency alive until cyclic GC.
    @lru_cache(maxsize=150_000)
    def edges(node):
        rows = db.execute("SELECT b,way,seconds,metres FROM arcs WHERE a=?", (node,)).fetchall()
        if node not in splits:
            return rows
        replacements = splits[node]
        return [e for e in rows if e[:2] not in replacements] + list(replacements.values())

    return edges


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
        self.turns = None
        self.targets = None
        self.splits = {}
        self._base = None
        self._skip_contract = bool(self.segments and self.segments > _MAX_CONTRACT_ARCS)
        self._active_adj = None
        self._prepared_key = None
        self.edges = _edge_cache(db, self.splits)

    @property
    def nodes(self):
        return self

    def close(self):
        """Drop request-only state; Files owns the database and the shared base survives."""
        self.edges.cache_clear()
        self.splits.clear()
        self.targets = self.turns = None
        self._base = self._active_adj = self._prepared_key = None

    def _ensure_base(self, deadline=float("inf")):
        global _BASE_CACHE
        if self._skip_contract:
            return None
        if self._base is not None:
            return self._base
        with _BASE_CACHE_LOCK:
            cached = _BASE_CACHE
            if cached is not None and cached[0] == self.digest:
                self._base = cached[1]
                self.turns = self._base.turns
                return self._base
        base = _build_and_contract_base(self.db, deadline)
        if base is None:
            self._skip_contract = True
            return None
        with _BASE_CACHE_LOCK:
            _BASE_CACHE = (self.digest, base)
        self._base = base
        self.turns = base.turns
        return base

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

    def _prepare(self, origin, targets, deadline):
        base = self._ensure_base(deadline)
        if base is None:
            return None
        target_set = frozenset(targets)
        extra_origin = origin if origin not in target_set and origin in base.node_endpoints else None
        key = (target_set, extra_origin)
        if self._prepared_key == key:
            return base
        if self.targets != target_set:
            self.targets = target_set
            self.splits.clear()
            self.edges.cache_clear()
            self._connect(target_set)
        keep_nodes = target_set if extra_origin is None else (target_set | {extra_origin})
        self._active_adj = _splice_targets(self.db, base, keep_nodes, self.splits, deadline)
        self._prepared_key = key
        return base

    def _allowed_fallback(self, state, next_node, way):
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

    def _paths_fallback(self, origin, targets, goals, deadline):
        """極大地図で縮約上限を超えた場合のみ、キャッシュなしでオンデマンド探索へフォールバックする。"""
        monotonic = time.monotonic
        target_set = frozenset(targets)
        if self.targets != target_set:
            self.targets = target_set
            self.splits.clear()
            self.edges.cache_clear()
            self._connect(target_set)
        if self.turns is None:
            turns = defaultdict(list)
            with closing(self.db.execute("SELECT via,source,dest,rule FROM turns")) as cursor:
                while rows := cursor.fetchmany(_PREP_FETCH_SIZE):
                    if monotonic() > deadline:
                        raise ValueError("route_timeout")
                    for via, src, dest, rule in rows:
                        turns[via].append((src, dest, rule))
            self.turns = dict(turns)
        costs = {origin: (0, 0)}
        previous, result = {}, {}
        heap = [(0, 0, origin, origin)]
        pops = 0
        while heap and len(result) < len(goals):
            seconds, metres, node, state = heappop(heap)
            if costs[state] != (seconds, metres):
                continue
            pops += 1
            if (pops & _DEADLINE_CHECK_MASK) == 0 and monotonic() > deadline:
                raise ValueError("route_timeout")
            if len(costs) > _MAX_SETTLED_STATES:
                raise ValueError("route_failed")
            if node in goals and node not in result:
                result[node] = costs[state]
                if state != node:
                    previous[node] = previous[state]
            approach = previous.get(state)
            prior = approach[0] if isinstance(approach, tuple) else approach
            for neighbour, way, duration, distance in self.edges(node):
                if neighbour == prior:
                    continue
                if state != node and node in self.turns and not self._allowed_fallback(state, neighbour, way):
                    continue
                nxt = (neighbour, way if neighbour in self.turns else None, node) if self.turns else neighbour
                cost = seconds + duration, metres + distance
                if nxt not in costs or cost < costs[nxt]:
                    costs[nxt] = cost
                    previous[nxt] = state
                    heappush(heap, (*cost, neighbour, nxt))
        return result, previous

    def _paths_no_turns(self, origin, goals, adj, metre_bits, metre_mask, deadline):
        monotonic = time.monotonic
        if monotonic() > deadline:
            raise ValueError("route_timeout")
        goal_count = len(goals)
        costs = {origin: 0}
        prev_raw = {}
        result = {}
        heap = [(0, origin)]
        pops = 0
        while heap and len(result) < goal_count:
            cost, node = heappop(heap)
            if costs[node] != cost:
                continue
            pops += 1
            if (pops & _DEADLINE_CHECK_MASK) == 0 and monotonic() > deadline:
                raise ValueError("route_timeout")
            if len(costs) > _MAX_SETTLED_STATES:
                raise ValueError("route_failed")
            if node in goals and node not in result:
                result[node] = (cost >> metre_bits, cost & metre_mask)
            edges = adj.get(node)
            if not edges:
                continue
            for nb, _dw, _aw, ecost, _ep, via in edges:
                nc = cost + ecost
                old = costs.get(nb)
                if old is None or nc < old:
                    costs[nb] = nc
                    prev_raw[nb] = (node, via)
                    heappush(heap, (nc, nb))
        previous = {}
        for g in result:
            cur = g
            while cur != origin and cur not in previous:
                par, via = prev_raw[cur]
                p = par
                for vn in via:
                    previous[vn] = p
                    p = vn
                previous[cur] = p
                cur = par
        return result, previous

    def _paths_with_turns(self, origin, goals, adj, turns, metre_bits, metre_mask, deadline):
        monotonic = time.monotonic
        if monotonic() > deadline:
            raise ValueError("route_timeout")
        goal_count = len(goals)
        result = {}
        if origin in goals:
            result[origin] = (0, 0)
            if len(result) >= goal_count:
                return result, {}

        def allowed(node, source, prior, next_node, way):
            only = False
            permit = False
            for start, dest, rule in turns[node]:
                if source != start:
                    continue
                if rule == 1:
                    only = True
                    if way == dest:
                        permit = True
                elif way == dest and (rule == 0 or next_node == prior):
                    return False
            return not only or permit

        goal_state = {}
        first_prior = {}
        second_done = set()
        r_costs = {}
        u_c1 = {}
        u_p1 = {}
        u_c2 = {}
        u_p2 = {}
        prev_state = {}
        heap = []

        def relax(nb, away, eprior, nc, st, via):
            if nb == origin:
                return
            if nb in turns:
                nst = (nb, away, eprior)
                old = r_costs.get(nst)
                if old is None or nc < old:
                    r_costs[nst] = nc
                    prev_state[nst] = (st, via)
                    heappush(heap, (nc, nb, eprior, away))
                return
            if nb in second_done:
                return
            nfp = first_prior.get(nb)
            if nfp is not None:
                if eprior == nfp:
                    return
                old2 = u_c2.get(nb)
                if old2 is None or nc < old2:
                    u_c2[nb] = nc
                    u_p2[nb] = eprior
                    prev_state[(nb, eprior)] = (st, via)
                    heappush(heap, (nc, nb, eprior, 0))
                return
            old1 = u_c1.get(nb)
            if old1 is None:
                u_c1[nb] = nc
                u_p1[nb] = eprior
                prev_state[(nb, eprior)] = (st, via)
                heappush(heap, (nc, nb, eprior, 0))
                return
            p1 = u_p1[nb]
            if eprior == p1:
                if nc < old1:
                    u_c1[nb] = nc
                    prev_state[(nb, eprior)] = (st, via)
                    heappush(heap, (nc, nb, eprior, 0))
            elif nc < old1:
                u_c2[nb] = old1
                u_p2[nb] = p1
                u_c1[nb] = nc
                u_p1[nb] = eprior
                prev_state[(nb, eprior)] = (st, via)
                heappush(heap, (nc, nb, eprior, 0))
            else:
                old2 = u_c2.get(nb)
                if old2 is None or nc < old2:
                    u_c2[nb] = nc
                    u_p2[nb] = eprior
                    prev_state[(nb, eprior)] = (st, via)
                    heappush(heap, (nc, nb, eprior, 0))

        for nb, _dway, away, ecost, eprior, via in adj.get(origin, ()):
            relax(nb, away, eprior, ecost, origin, via)

        pops = 0
        settled_states = 1
        while heap and len(result) < goal_count:
            cost, node, prior, way = heappop(heap)
            pops += 1
            if (pops & _DEADLINE_CHECK_MASK) == 0 and monotonic() > deadline:
                raise ValueError("route_timeout")

            if node in turns:
                st = (node, way, prior)
                if r_costs.get(st) != cost:
                    continue
                settled_states += 1
                if settled_states > _MAX_SETTLED_STATES:
                    raise ValueError("route_failed")
                if node in goals and node not in result:
                    result[node] = (cost >> metre_bits, cost & metre_mask)
                    goal_state[node] = st
                edges = adj.get(node)
                if not edges:
                    continue
                for nb, dway, away, ecost, eprior, via in edges:
                    first_hop = via[0] if via else nb
                    if first_hop == prior:
                        continue
                    if not allowed(node, way, prior, first_hop, dway):
                        continue
                    relax(nb, away, eprior, cost + ecost, st, via)
            else:
                if node in second_done:
                    continue
                fp = first_prior.get(node)
                if fp is None:
                    c1 = u_c1.get(node)
                    p1 = u_p1.get(node)
                    if cost == c1 and prior == p1:
                        first_prior[node] = prior
                        mode_only = None
                        skip_hop = prior
                    elif cost == u_c2.get(node) and prior == u_p2.get(node):
                        u_c1[node], u_p1[node], u_c2[node], u_p2[node] = cost, prior, c1, p1
                        first_prior[node] = prior
                        mode_only = None
                        skip_hop = prior
                    else:
                        continue
                else:
                    if prior == fp or u_c2.get(node) != cost or u_p2.get(node) != prior:
                        continue
                    second_done.add(node)
                    mode_only = fp
                    skip_hop = None

                settled_states += 1
                if settled_states > _MAX_SETTLED_STATES:
                    raise ValueError("route_failed")
                st = (node, prior)
                if node in goals and node not in result:
                    result[node] = (cost >> metre_bits, cost & metre_mask)
                    goal_state[node] = st
                edges = adj.get(node)
                if not edges:
                    continue
                for nb, _dway, away, ecost, eprior, via in edges:
                    first_hop = via[0] if via else nb
                    if mode_only is not None:
                        if first_hop != mode_only:
                            continue
                    elif first_hop == skip_hop:
                        continue
                    relax(nb, away, eprior, cost + ecost, st, via)

        previous = {}
        for g, gst in goal_state.items():
            cur_key = g
            cur_st = gst
            step_idx = 0
            while cur_st != origin:
                par_st, via = prev_state[cur_st]
                if via:
                    prev_k = cur_key
                    for vn in reversed(via):
                        step_idx += 1
                        vk = (vn, -1, g, step_idx)
                        previous[prev_k] = vk
                        prev_k = vk
                    previous[prev_k] = par_st
                else:
                    previous[cur_key] = par_st
                cur_key = par_st
                cur_st = par_st
                if cur_key in previous:
                    break
        return result, previous

    def paths(self, origin, targets, deadline, *, goals=None):
        """``targets`` fix how the roads are split. ``goals`` only decide when the search can end."""
        goals = targets if goals is None else goals
        if time.monotonic() > deadline:
            raise ValueError("route_timeout")
        base = self._prepare(origin, targets, deadline)
        if base is None:
            return self._paths_fallback(origin, targets, goals, deadline)
        adj = self._active_adj
        if not base.turns:
            return self._paths_no_turns(origin, goals, adj, base.metre_bits, base.metre_mask, deadline)
        return self._paths_with_turns(origin, goals, adj, base.turns, base.metre_bits, base.metre_mask, deadline)

    def drawing(self, points):
        # The canvas queries this generation again for its actual viewport.
        return [], False
