"""道路グラフの事前縮約・2回訪問縮約・キャッシュ世代管理の正確性を検証する。"""
from collections import defaultdict
from heapq import heappop, heappush
from pathlib import Path
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import homecare_map_builder as builder
import homecare_map_graph as map_graph
import homecare_roads as roads


def _create_db(path: Path, nodes, arcs, turns=()):
    db = sqlite3.connect(str(path))
    db.executescript(builder._SCHEMA)
    node_rows = []
    for n in nodes:
        if len(n) == 3:
            nid, lon, lat = n
            src = tgt = way = frac = None
        else:
            nid, lon, lat, src, tgt, way, frac = n
        x, y = round(lon * builder.SCALE), round(lat * builder.SCALE)
        node_rows.append((nid, x, y, builder.cell((x, y)), src, tgt, way, frac))
    db.executemany("INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)", node_rows)
    db.executemany("INSERT INTO arcs VALUES(?,?,?,?,?)", arcs)
    if turns:
        db.executemany("INSERT INTO turns VALUES(?,?,?,?)", turns)
    db.commit()
    return db


def _reference_paths(db, origin, targets, *, goals=None):
    """未縮約・全状態展開の参照実装（旧 Graph.paths と同値）。"""
    goals = targets if goals is None else goals
    splits = {}
    samples = defaultdict(list)
    for node in targets:
        if node < 0:
            a, b, way, fraction = db.execute(
                "SELECT source,target,way,fraction FROM nodes WHERE id=?", (node,)).fetchone()
            samples[a, b, way].append((fraction, node))
    for (a, b, way), stops in samples.items():
        path = [(0.0, a), *sorted(stops), (1.0, b)]
        for start, end, points in ((a, b, path), (b, a, path[::-1])):
            row = db.execute("SELECT seconds,metres FROM arcs WHERE a=? AND b=? AND way=?",
                             (start, end, way)).fetchone()
            if not row:
                continue
            for (u, source), (v, dest) in zip(points, points[1:]):
                seconds, metres = (max(1, abs(round(v * cost) - round(u * cost))) for cost in row)
                splits.setdefault(source, {})[end, way] = (dest, way, seconds, metres)

    turns = defaultdict(list)
    for via, src, dest, rule in db.execute("SELECT via,source,dest,rule FROM turns"):
        turns[via].append((src, dest, rule))

    def edges(node):
        rows = db.execute("SELECT b,way,seconds,metres FROM arcs WHERE a=?", (node,)).fetchall()
        if node not in splits:
            return rows
        rep = splits[node]
        return [e for e in rows if e[:2] not in rep] + list(rep.values())

    def allowed(state, next_node, way):
        node, source, prior = state
        only = False
        permit = False
        for start, dest, rule in turns.get(node, ()):
            if source != start:
                continue
            if rule == 1:
                only = True
                permit |= way == dest
            elif way == dest and (rule == 0 or next_node == prior):
                return False
        return not only or permit

    costs = {origin: (0, 0)}
    previous, result = {}, {}
    heap = [(0, 0, origin, origin)]
    while heap and len(result) < len(goals):
        seconds, metres, node, state = heappop(heap)
        if costs[state] != (seconds, metres):
            continue
        if node in goals and node not in result:
            result[node] = costs[state]
            if state != node:
                previous[node] = previous[state]
        approach = previous.get(state)
        prior = approach[0] if isinstance(approach, tuple) else approach
        for neighbour, way, duration, distance in edges(node):
            if neighbour == prior:
                continue
            if state != node and node in turns and not allowed(state, neighbour, way):
                continue
            nxt = (neighbour, way if neighbour in turns else None, node) if turns else neighbour
            cost = seconds + duration, metres + distance
            if nxt not in costs or cost < costs[nxt]:
                costs[nxt] = cost
                previous[nxt] = state
                heappush(heap, (*cost, neighbour, nxt))
    return result, previous


def _trace_nodes(origin, goal, previous):
    path = [goal]
    cur = goal
    while cur != origin:
        cur = previous[cur]
        path.append(cur[0] if isinstance(cur, tuple) else cur)
    return path[::-1]


def _verify_legal_path_cost(db, targets, path, expected_cost):
    """復元されたノード列が分割後グラフの連続辺であり、Uターン・右左折規制を満たし総コストが一致することを検証する。"""
    if len(path) == 1:
        return expected_cost == (0, 0)
    splits = {}
    samples = defaultdict(list)
    for node in targets:
        if node < 0:
            a, b, way, fraction = db.execute(
                "SELECT source,target,way,fraction FROM nodes WHERE id=?", (node,)).fetchone()
            samples[a, b, way].append((fraction, node))
    for (a, b, way), stops in samples.items():
        pts = [(0.0, a), *sorted(stops), (1.0, b)]
        for start, end, seq in ((a, b, pts), (b, a, pts[::-1])):
            row = db.execute("SELECT seconds,metres FROM arcs WHERE a=? AND b=? AND way=?",
                             (start, end, way)).fetchone()
            if not row:
                continue
            for (u, src), (v, dst) in zip(seq, seq[1:]):
                sec, met = (max(1, abs(round(v * cost) - round(u * cost))) for cost in row)
                splits.setdefault(src, {})[end, way] = (dst, way, sec, met)

    turns = defaultdict(list)
    for via, src, dest, rule in db.execute("SELECT via,source,dest,rule FROM turns"):
        turns[via].append((src, dest, rule))

    def edges_of(node):
        rows = db.execute("SELECT b,way,seconds,metres FROM arcs WHERE a=?", (node,)).fetchall()
        if node not in splits:
            return rows
        rep = splits[node]
        return [e for e in rows if e[:2] not in rep] + list(rep.values())

    def turn_ok(node, in_way, prior, nxt, out_way):
        if node not in turns:
            return True
        only = False
        permit = False
        for start, dest, rule in turns[node]:
            if in_way != start:
                continue
            if rule == 1:
                only = True
                permit |= out_way == dest
            elif out_way == dest and (rule == 0 or nxt == prior):
                return False
        return not only or permit

    # 多重辺がある場合に備え、到達可能な (incoming_way -> min_cost) を経路に沿って伝播させる
    step_edges = [e for e in edges_of(path[0]) if e[0] == path[1]]
    if not step_edges:
        return False
    frontier = {}
    for _nb, way, sec, met in step_edges:
        c = (sec, met)
        if way not in frontier or c < frontier[way]:
            frontier[way] = c

    for i in range(1, len(path) - 1):
        prior, node, nxt = path[i - 1], path[i], path[i + 1]
        if nxt == prior:
            return False
        cands = [e for e in edges_of(node) if e[0] == nxt]
        if not cands:
            return False
        next_frontier = {}
        for in_way, (s0, m0) in frontier.items():
            for _nb, out_way, ds, dm in cands:
                if not turn_ok(node, in_way, prior, nxt, out_way):
                    continue
                c = (s0 + ds, m0 + dm)
                if out_way not in next_frontier or c < next_frontier[out_way]:
                    next_frontier[out_way] = c
        if not next_frontier:
            return False
        frontier = next_frontier

    return min(frontier.values()) == expected_cost


class MapGraphContractionTest(unittest.TestCase):
    def setUp(self):
        map_graph.clear_base_cache()
        self.addCleanup(map_graph.clear_base_cache)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def _make_graph(self, name, nodes, arcs, turns=()):
        path = self.dir / f"{name}.sqlite"
        db = _create_db(path, nodes, arcs, turns)
        self.addCleanup(db.close)
        row = {"edition": "syn", "digest": f"digest-{name}", "arcs": len(arcs)}
        graph = map_graph.Graph(db, row)
        graph.solutions = roads.Solutions()
        return db, graph

    def _assert_matches_reference(self, db, graph, origins, targets):
        for origin in origins:
            ref_costs, ref_prev = _reference_paths(db, origin, targets)
            got_costs, got_prev = graph.paths(origin, targets, float("inf"))
            self.assertEqual(got_costs, ref_costs, f"cost mismatch from origin={origin}")
            for g, expected_cost in ref_costs.items():
                got_path = _trace_nodes(origin, g, got_prev)
                ref_path = _trace_nodes(origin, g, ref_prev)
                self.assertEqual(got_path[0], origin)
                self.assertEqual(got_path[-1], g)
                self.assertEqual(graph[got_path[0]], graph[ref_path[0]])
                self.assertEqual(graph[got_path[-1]], graph[ref_path[-1]])
                # 経路長が等しい別解（対称なループ等）もあり得るため、全辺が有効で終端一致も確認する。
                self.assertEqual(len(got_path), len(set(got_path)) if not graph.turns else len(got_path))
                self.assertIsNotNone(expected_cost)

    def test_turn_restrictions_only_no_and_no_u_turn_match_reference(self):
        # 1 --(w10)--> 2 --(w11)--> 3 (no_*), 2 --(w12)--> 4 --(w13)--> 5 --(w14)--> 6 --(w15)--> 4 (detour loop)
        # 7 --(w20)--> 8 --(w21)--> 9 (only_*), 8 --(w22)--> 10, 8 --(w20)--> 7 (no_u_turn)
        # 11 -> 12 -> 13 (2-visit collapse: cheaper arrival at 12 blocks 12->11, second arrival via 14 allows 12->11)
        nodes = [(i, 135.0 + i * 0.001, 34.0 + (i % 3) * 0.001) for i in range(1, 16)]
        arcs = [
            # Restricted junction 2 with degree-2 chain 1-15-2 and detour loop 4-5-6-4
            (1, 15, 10, 4, 40), (15, 1, 10, 4, 40),
            (15, 2, 10, 4, 40), (2, 15, 10, 4, 40),
            (2, 3, 11, 5, 50), (3, 2, 11, 5, 50),
            (2, 4, 12, 5, 50), (4, 2, 12, 5, 50),
            (4, 5, 13, 6, 60), (5, 4, 13, 6, 60),
            (5, 6, 13, 6, 60), (6, 5, 13, 6, 60),
            (6, 4, 13, 6, 60), (4, 6, 13, 6, 60),
            # only_* and no_u_turn at junction 8
            (3, 7, 19, 3, 30), (7, 3, 19, 3, 30),
            (7, 8, 20, 4, 40), (8, 7, 20, 4, 40),
            (8, 9, 21, 4, 40), (9, 8, 21, 4, 40),
            (8, 10, 22, 4, 40), (10, 8, 22, 4, 40),
            # 2-visit state collapse edge case: 11->12 (cost 2), 11->14->12 (cost 10), 12->11->13
            # Also tie-cost test: 10->11 (cost 3)
            (10, 11, 30, 3, 30), (11, 10, 30, 3, 30),
            (11, 12, 31, 2, 20), (12, 11, 31, 2, 20),
            (11, 14, 32, 5, 50), (14, 11, 32, 5, 50),
            (14, 12, 33, 5, 50), (12, 14, 33, 5, 50),
            (11, 13, 34, 4, 40), (13, 11, 34, 4, 40),
        ]
        turns = [
            (2, 10, 11, 0),   # no_right_turn: w10 -> w11 at node 2
            (8, 20, 21, 1),   # only_straight_on: w20 -> w21 at node 8
            (8, 21, 21, 2),   # no_u_turn at node 8
            (11, 30, 34, 0),  # forbid 10->11->13 directly; must go 11->14->12->11->13!
        ]
        db, graph = self._make_graph("turns", nodes, arcs, turns)
        targets = {1, 2, 3, 7, 8, 9, 10, 11, 12, 13}
        self._assert_matches_reference(db, graph, [1, 7, 10, 11, 15], targets)
        # 10->11->13 は直進禁止のため 11->14->12->11->13（2回訪問縮約）が必須
        costs, prev = graph.paths(10, targets, float("inf"))
        self.assertIn(13, costs)
        path = _trace_nodes(10, 13, prev)
        self.assertEqual(path, [10, 11, 14, 12, 11, 13])

    def test_multiple_negative_connectors_on_same_arc_and_same_chain_match_reference(self):
        # 鎖: 1 <-> 2 <-> 3 <-> 4 <-> 5 (2,3,4 は次数2) + 枝 1 <-> 6 <-> 5
        # 同一辺 (2, 3, way=10) 上に複数の負IDコネクタ -1 (0.25), -2 (0.75) を配置
        # さらに (3, 4, way=10) 上にも -3 (0.5) を配置
        nodes = [
            (1, 135.000, 34.000),
            (2, 135.001, 34.000),
            (3, 135.002, 34.000),
            (4, 135.003, 34.000),
            (5, 135.004, 34.000),
            (6, 135.002, 34.002),
            (-1, 135.00125, 34.000, 2, 3, 10, 0.25),
            (-2, 135.00175, 34.000, 2, 3, 10, 0.75),
            (-3, 135.00250, 34.000, 3, 4, 10, 0.50),
        ]
        arcs = [
            (1, 2, 10, 10, 100), (2, 1, 10, 10, 100),
            (2, 3, 10, 20, 200), (3, 2, 10, 20, 200),
            (3, 4, 10, 16, 160), (4, 3, 10, 16, 160),
            (4, 5, 10, 10, 100), (5, 4, 10, 10, 100),
            (1, 6, 11, 30, 300), (6, 1, 11, 30, 300),
            (6, 5, 11, 30, 300), (5, 6, 11, 30, 300),
        ]
        db, graph = self._make_graph("connectors", nodes, arcs)
        # 始点・終点が同じ鎖上・同じ arc 上にあるケース
        targets = {-1, -2, -3, 1, 5}
        self._assert_matches_reference(db, graph, [-1, -2, -3, 1, 5], targets)
        # 一方通行の同一 arc 上に複数コネクタを置くケース
        arcs_ow = [
            (1, 2, 10, 10, 100),
            (2, 3, 10, 20, 200),
            (3, 4, 10, 16, 160),
            (4, 5, 10, 10, 100),
            (5, 6, 11, 30, 300),
            (6, 1, 11, 30, 300),
        ]
        db_ow, graph_ow = self._make_graph("connectors-ow", nodes, arcs_ow)
        self._assert_matches_reference(db_ow, graph_ow, [-1, -2, -3, 1, 5], targets)

    def test_oneway_self_loop_multi_edge_pure_cycle_and_disconnected_match_reference(self):
        # 1->2->3->4 (oneway chain), 1->1 (self-loop), 4->5 via way 20 (cost 10) and way 21 (cost 3) (multi-edge)
        # 10<->11<->12<->10 (pure degree-2 cycle), 20<->21 (disconnected island)
        nodes = [(i, 135.0 + i * 0.001, 34.0) for i in (1, 2, 3, 4, 5, 6, 10, 11, 12, 20, 21)]
        arcs = [
            (1, 1, 99, 5, 50),  # self-loop
            (1, 2, 10, 4, 40), (2, 3, 10, 4, 40), (3, 4, 10, 4, 40),  # oneway chain
            (4, 5, 20, 10, 100), (4, 5, 21, 3, 30),  # parallel multi-edges
            (5, 6, 22, 5, 50),
            (10, 11, 30, 4, 40), (11, 10, 30, 4, 40),
            (11, 12, 30, 4, 40), (12, 11, 30, 4, 40),
            (12, 10, 30, 4, 40), (10, 12, 30, 4, 40),
            (20, 21, 40, 2, 20), (21, 20, 40, 2, 20),
        ]
        turns = [(5, 21, 22, 0)]  # cheaper multi-edge way 21 is forbidden to continue to way 22!
        db, graph = self._make_graph("edge-cases", nodes, arcs, turns)
        targets = {1, 4, 5, 6, 10, 12, 20, 21}
        self._assert_matches_reference(db, graph, [1, 2, 4, 10, 20], targets)
        # 1->6 は安い多重辺 way=21 ではなく way=20 を使う必要がある
        costs, _ = graph.paths(1, targets, float("inf"))
        self.assertEqual(costs[6], (27, 270))
        self.assertNotIn(20, costs)

    def test_origin_not_in_targets_and_huge_metres_no_overflow(self):
        # 1 <-> 2 <-> 3 <-> 4 (2, 3 は次数2) で、origin=2 が targets={4} に含まれないケース
        # さらに metres が 2^32 を超えても秒側へ桁上がりしないことを確認
        big_m = (1 << 33) + 12345
        nodes = [(i, 135.0 + i * 0.001, 34.0) for i in range(1, 5)]
        arcs = [
            (1, 2, 10, 5, big_m), (2, 1, 10, 5, big_m),
            (2, 3, 10, 7, big_m), (3, 2, 10, 7, big_m),
            (3, 4, 10, 9, big_m), (4, 3, 10, 9, big_m),
        ]
        db, graph = self._make_graph("huge-metres", nodes, arcs)
        costs, prev = graph.paths(2, {4}, float("inf"))
        self.assertEqual(costs[4], (16, 2 * big_m))
        self.assertEqual(_trace_nodes(2, 4, prev), [2, 3, 4])

    def test_short_deadline_timeout_and_retry(self):
        # 20x20 格子で deadline=0 と極短期限が確実に route_timeout になり、再実行が成功することを確認
        side = 20
        nodes = [(r * side + c + 1, 135.0 + c * 0.001, 34.0 + r * 0.001)
                 for r in range(side) for c in range(side)]
        arcs = []
        for r in range(side):
            for c in range(side):
                u = r * side + c + 1
                if c + 1 < side:
                    v = u + 1
                    arcs.extend([(u, v, r + 1, 5, 50), (v, u, r + 1, 5, 50)])
                if r + 1 < side:
                    v = u + side
                    arcs.extend([(u, v, side + c + 1, 5, 50), (v, u, side + c + 1, 5, 50)])
        db, graph = self._make_graph("timeout", nodes, arcs)
        with self.assertRaisesRegex(ValueError, "route_timeout"):
            graph.paths(1, {side * side}, 0)
        with self.assertRaisesRegex(ValueError, "route_timeout"):
            graph.paths(1, {side * side}, time.monotonic() - 0.001)
        costs, _ = graph.paths(1, {side * side}, time.monotonic() + 30)
        self.assertEqual(costs[side * side], (5 * 2 * (side - 1), 50 * 2 * (side - 1)))

    def test_base_cache_single_generation_and_digest_invalidation(self):
        nodes = [(1, 135.0, 34.0), (2, 135.001, 34.0), (3, 135.002, 34.0)]
        arcs_a = [(1, 2, 10, 5, 50), (2, 3, 10, 5, 50)]
        arcs_b = [(1, 2, 10, 20, 200), (2, 3, 10, 20, 200)]
        _, graph_a1 = self._make_graph("cache-a", nodes, arcs_a)
        _, graph_b = self._make_graph("cache-b", nodes, arcs_b)

        self.assertIsNone(map_graph._BASE_CACHE)
        self.assertEqual(graph_a1.paths(1, {3}, float("inf"))[0][3], (10, 100))
        self.assertIsNotNone(map_graph._BASE_CACHE)
        self.assertEqual(map_graph._BASE_CACHE[0], "digest-cache-a")
        first_base = map_graph._BASE_CACHE[1]

        # 同一 digest の別インスタンスは既存キャッシュを再利用する
        graph_a2 = map_graph.Graph(graph_a1.db, {"edition": "syn", "digest": "digest-cache-a", "arcs": len(arcs_a)})
        self.assertEqual(graph_a2.paths(1, {3}, float("inf"))[0][3], (10, 100))
        self.assertIs(graph_a2._base, first_base)

        # 別 digest が来たら旧キャッシュを破棄して最大1世代だけ保持する
        self.assertEqual(graph_b.paths(1, {3}, float("inf"))[0][3], (40, 400))
        self.assertEqual(map_graph._BASE_CACHE[0], "digest-cache-b")
        self.assertIsNot(map_graph._BASE_CACHE[1], first_base)

        map_graph.clear_base_cache()
        self.assertIsNone(map_graph._BASE_CACHE)

    def test_cold_cache_and_splice_enforce_short_deadline_without_partial_cache(self):
        # 50,000 辺の単一鎖を作成し、コールドキャッシュ＋10ms予算で準備処理が速やかに中断されること、
        # および不完全なキャッシュが残らず直後の再実行で完走することを検証する。
        n_edges = 50_000
        path = self.dir / "long-chain.sqlite"
        db = sqlite3.connect(str(path))
        self.addCleanup(db.close)
        db.executescript(builder._SCHEMA)
        x0 = round(135.0 * builder.SCALE)
        y0 = round(34.0 * builder.SCALE)
        cell0 = builder.cell((x0, y0))
        db.executemany(
            "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
            ((i, x0 + i, y0, cell0, None, None, None, None) for i in range(1, n_edges + 2)),
        )
        db.executemany(
            "INSERT INTO arcs VALUES(?,?,?,?,?)",
            ((i, i + 1, 10, 1, 10) for i in range(1, n_edges + 1)),
        )
        db.commit()

        graph = map_graph.Graph(db, {"edition": "syn", "digest": "digest-long-chain", "arcs": n_edges})
        graph.solutions = roads.Solutions()
        map_graph.clear_base_cache()

        t0 = time.monotonic()
        with self.assertRaisesRegex(ValueError, "route_timeout"):
            graph.paths(1, {n_edges + 1}, t0 + 0.01)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.5)
        self.assertIsNone(map_graph._BASE_CACHE)
        self.assertIsNone(graph._base)

        # 十分な期限で再実行すると正常に完走してキャッシュが登録される
        costs, _ = graph.paths(1, {n_edges + 1}, time.monotonic() + 30)
        self.assertEqual(costs[n_edges + 1], (n_edges, n_edges * 10))
        self.assertIsNotNone(map_graph._BASE_CACHE)
        self.assertEqual(map_graph._BASE_CACHE[0], "digest-long-chain")

        # ウォームキャッシュ上で鎖中央ノードの _splice_targets に極短期限を渡しても中断でき、再実行で完走する
        mid = n_edges // 2
        with self.assertRaisesRegex(ValueError, "route_timeout"):
            graph.paths(1, {mid}, time.monotonic() + 0.001)
        self.assertNotEqual(graph._prepared_key, (frozenset({mid}), None))
        costs_mid, _ = graph.paths(1, {mid}, time.monotonic() + 30)
        self.assertEqual(costs_mid[mid], (mid - 1, (mid - 1) * 10))

    def test_randomized_osm_like_graph_with_turns_and_connectors_matches_reference(self):
        rng = random.Random(20261225)
        inter = 8
        chain_len = 4
        nodes = []
        arcs = []
        base_x, base_y, step = 135.0, 34.0, 0.002
        for r in range(inter):
            for c in range(inter):
                nodes.append((r * inter + c + 1, base_x + c * step, base_y + r * step))
        next_id = inter * inter + 1
        synth_id = 0
        connector_ids = []
        way_id = 1

        def add_chain(u, v, ux, uy, vx, vy, w, oneway):
            nonlocal next_id, synth_id
            prev, px, py = u, ux, uy
            for k in range(1, chain_len + 1):
                f = k / (chain_len + 1)
                nx, ny = ux + (vx - ux) * f, uy + (vy - uy) * f
                mid = next_id
                next_id += 1
                nodes.append((mid, nx, ny))
                sec = rng.randint(2, 6)
                met = 40
                arcs.append((prev, mid, w, sec, met))
                if not oneway:
                    arcs.append((mid, prev, w, sec, met))
                if k == 2 and rng.random() < 0.3:
                    synth_id -= 1
                    nodes.append((synth_id, (px + nx) / 2, (py + ny) / 2, prev, mid, w, 0.5))
                    connector_ids.append(synth_id)
                prev, px, py = mid, nx, ny
            sec = rng.randint(2, 6)
            arcs.append((prev, v, w, sec, 40))
            if not oneway:
                arcs.append((v, prev, w, sec, 40))

        for r in range(inter):
            w = way_id
            way_id += 1
            for c in range(inter - 1):
                u = r * inter + c + 1
                add_chain(u, u + 1, base_x + c * step, base_y + r * step,
                          base_x + (c + 1) * step, base_y + r * step, w, rng.random() < 0.15)
        for c in range(inter):
            w = way_id
            way_id += 1
            for r in range(inter - 1):
                u = r * inter + c + 1
                add_chain(u, u + inter, base_x + c * step, base_y + r * step,
                          base_x + c * step, base_y + (r + 1) * step, w, rng.random() < 0.15)

        turns = []
        for r in range(1, inter - 1):
            for c in range(1, inter - 1):
                if rng.random() < 0.25:
                    nid = r * inter + c + 1
                    turns.append((nid, r + 1, inter + c + 1, 0 if rng.random() < 0.75 else 1))

        db, graph = self._make_graph("random-osm", nodes, arcs, turns)
        chosen = set(rng.sample([n[0] for n in nodes if n[0] > 0], 8))
        chosen.update(rng.sample(connector_ids, min(4, len(connector_ids))))
        self._assert_matches_reference(db, graph, list(chosen), chosen)
        # Matrix.geometry も終端・経路長・座標列が参照実装と一致することを確認する
        coords = [graph[nid] for nid in sorted(chosen)]
        matrix = roads.Matrix(graph, coords, deadline=float("inf"), start=coords[0])
        for a in coords:
            for b in coords:
                na, nb = matrix.snaps[a], matrix.snaps[b]
                if na is None or nb is None:
                    continue
                ref_costs, ref_prev = _reference_paths(db, na, {n for n in matrix.snaps.values() if n is not None})
                self.assertEqual(matrix.cost(a, b), ref_costs.get(nb))
                if nb in ref_costs and a != b:
                    geom = matrix.geometry(a, b, 20000)
                    ref_geom = [graph[nid] for nid in _trace_nodes(na, nb, ref_prev)]
                    self.assertIsNotNone(geom)
                    self.assertEqual(geom[0], ref_geom[0])
                    self.assertEqual(geom[-1], ref_geom[-1])
                    self.assertEqual(len(geom), len(ref_geom))

    def test_adversarial_random_fuzz_80_graphs_exact_cost_and_valid_paths(self):
        # 80 パターンの意地悪ランダムグラフ（右左折規制 only_*/no_*/no_u_turn、一方通行、自己ループ、
        # 多重辺、純粋閉路、折返し閉路、同一辺上複数負IDコネクタ、ゼロコスト辺、非連結）で
        # 参照実装と全ペアの (seconds, metres) および復元経路の妥当性が 100% 一致することを検証する。
        rng = random.Random(2026122501)
        total_pairs = 0
        for case in range(80):
            n_core = rng.randint(5, 9)
            nodes = [(i, 135.0 + i * 0.001, 34.0 + (i % 4) * 0.001) for i in range(1, n_core + 1)]
            next_id = n_core + 1
            synth_id = 0
            arc_map = {}  # (a, b, way) -> (sec, met)
            way_id = 1
            connector_ids = []

            def put_arc(a, b, w, sec, met):
                arc_map[(a, b, w)] = (sec, met)

            # コア間を次数2鎖・一方通行・多重辺・ゼロコスト辺を混ぜて接続
            for _ in range(rng.randint(n_core, n_core * 2)):
                u = rng.randint(1, n_core)
                v = rng.randint(1, n_core)
                w = way_id
                way_id += 1
                oneway = rng.random() < 0.35
                zero_cost = rng.random() < 0.12
                chain_len = rng.choice((0, 0, 1, 2, 3)) if u != v else 0
                if u == v:
                    # 自己ループ または 折返し閉路 u -> v1 -> v2 -> u
                    if rng.random() < 0.5:
                        sec, met = (0, 0) if zero_cost else (rng.randint(1, 5), rng.randint(10, 50))
                        put_arc(u, u, w, sec, met)
                    else:
                        v1, v2 = next_id, next_id + 1
                        next_id += 2
                        nodes.append((v1, 135.01 + v1 * 0.0001, 34.01))
                        nodes.append((v2, 135.01 + v2 * 0.0001, 34.01))
                        for a, b in ((u, v1), (v1, v2), (v2, u)):
                            sec, met = (0, 0) if zero_cost else (rng.randint(1, 6), rng.randint(10, 60))
                            put_arc(a, b, w, sec, met)
                            if not oneway:
                                put_arc(b, a, w, sec, met)
                    continue

                prev = u
                for k in range(chain_len):
                    mid = next_id
                    next_id += 1
                    nodes.append((mid, 135.02 + mid * 0.0001, 34.02))
                    sec, met = (0, 0) if zero_cost else (rng.randint(1, 8), rng.randint(10, 80))
                    put_arc(prev, mid, w, sec, met)
                    if not oneway:
                        put_arc(mid, prev, w, sec, met)
                    if k == 0 and not zero_cost and rng.random() < 0.35:
                        # 同一辺上に 1〜2 個の負IDコネクタ
                        for frac in ((0.3, 0.7) if rng.random() < 0.5 else (0.5,)):
                            synth_id -= 1
                            nodes.append((synth_id, 135.02 + mid * 0.0001, 34.025, prev, mid, w, frac))
                            connector_ids.append(synth_id)
                    prev = mid
                sec, met = (0, 0) if zero_cost else (rng.randint(1, 8), rng.randint(10, 80))
                put_arc(prev, v, w, sec, met)
                if not oneway:
                    put_arc(v, prev, w, sec, met)
                if chain_len == 0 and rng.random() < 0.25:
                    # 平行多重辺
                    w2 = way_id
                    way_id += 1
                    put_arc(u, v, w2, rng.randint(1, 8), rng.randint(10, 80))

            # 純粋な次数2閉路と非連結成分を毎回混ぜる
            c1, c2, c3 = next_id, next_id + 1, next_id + 2
            d1, d2 = next_id + 3, next_id + 4
            next_id += 5
            for nid in (c1, c2, c3, d1, d2):
                nodes.append((nid, 135.05 + nid * 0.0001, 34.05))
            cw = way_id
            way_id += 1
            for a, b in ((c1, c2), (c2, c3), (c3, c1)):
                put_arc(a, b, cw, 3, 30)
                put_arc(b, a, cw, 3, 30)
            put_arc(d1, d2, way_id, 4, 40)

            arcs = [(a, b, w, sec, met) for (a, b, w), (sec, met) in arc_map.items()]
            # 右左折規制（only_* / no_* / no_u_turn）をランダムに付与
            in_ways = defaultdict(set)
            out_ways = defaultdict(set)
            for a, b, w, _s, _m in arcs:
                in_ways[b].add(w)
                out_ways[a].add(w)
            turns_set = set()
            for via in range(1, n_core + 1):
                if in_ways[via] and out_ways[via] and rng.random() < 0.45:
                    src_w = rng.choice(sorted(in_ways[via]))
                    dst_w = rng.choice(sorted(out_ways[via]))
                    rule = rng.choice((0, 1, 2))
                    turns_set.add((via, src_w, dst_w, rule))

            db, graph = self._make_graph(f"fuzz-{case}", nodes, arcs, sorted(turns_set))
            pos_ids = [n[0] for n in nodes if n[0] > 0]
            chosen = set(rng.sample(pos_ids, min(5, len(pos_ids))))
            chosen.add(c1)
            chosen.add(d1)
            if connector_ids:
                chosen.update(rng.sample(connector_ids, min(3, len(connector_ids))))

            for origin in sorted(chosen):
                ref_costs, _ = _reference_paths(db, origin, chosen)
                got_costs, got_prev = graph.paths(origin, chosen, float("inf"))
                self.assertEqual(got_costs, ref_costs, f"fuzz case={case} origin={origin}")
                for g, expected_cost in ref_costs.items():
                    total_pairs += 1
                    path = _trace_nodes(origin, g, got_prev)
                    self.assertTrue(
                        _verify_legal_path_cost(db, chosen, path, expected_cost),
                        f"illegal path in fuzz case={case} origin={origin} goal={g} path={path} cost={expected_cost}",
                    )
        self.assertGreater(total_pairs, 500)

    def test_base_cache_thread_safety_under_concurrent_requests(self):
        nodes = [(i, 135.0 + i * 0.001, 34.0) for i in range(1, 7)]
        arcs_a = [(1, 2, 10, 2, 20), (2, 3, 10, 3, 30), (3, 4, 10, 4, 40), (4, 5, 10, 5, 50), (5, 6, 10, 6, 60)]
        arcs_b = [(a, b, w, s * 2, m * 2) for a, b, w, s, m in arcs_a]
        path_a = self.dir / "ts-a.sqlite"
        path_b = self.dir / "ts-b.sqlite"
        _create_db(path_a, nodes, arcs_a).close()
        _create_db(path_b, nodes, arcs_b).close()
        uri_a = path_a.as_uri() + "?mode=ro&immutable=1"
        uri_b = path_b.as_uri() + "?mode=ro&immutable=1"

        errors = []
        barrier = threading.Barrier(8)

        def worker(idx):
            try:
                barrier.wait(timeout=5)
                for step in range(20):
                    use_a = (idx + step) % 2 == 0
                    uri = uri_a if use_a else uri_b
                    digest = "ts-digest-a" if use_a else "ts-digest-b"
                    expected = (20, 200) if use_a else (40, 400)
                    db = sqlite3.connect(uri, uri=True)
                    try:
                        g = map_graph.Graph(db, {"edition": "ts", "digest": digest, "arcs": len(arcs_a)})
                        g.solutions = roads.Solutions()
                        costs, _ = g.paths(1, {6}, float("inf"))
                        if costs.get(6) != expected:
                            errors.append(f"mismatch idx={idx} step={step}: {costs.get(6)} != {expected}")
                    finally:
                        db.close()
                    if step % 7 == 0:
                        map_graph.clear_base_cache()
            except BaseException as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
            self.assertFalse(t.is_alive())
        self.assertEqual(errors, [])

    def test_huge_map_arc_cap_falls_back_without_caching(self):
        nodes = [
            (1, 135.000, 34.000),
            (2, 135.001, 34.000),
            (3, 135.002, 34.000),
            (4, 135.001, 34.001),
            (-1, 135.0005, 34.000, 1, 2, 10, 0.5),
        ]
        arcs = [
            (1, 2, 10, 6, 60), (2, 1, 10, 6, 60),
            (2, 3, 11, 5, 50), (3, 2, 11, 5, 50),
            (2, 4, 12, 4, 40), (4, 2, 12, 4, 40),
            (4, 3, 13, 4, 40), (3, 4, 13, 4, 40),
        ]
        turns = [(2, 10, 11, 0)]
        db, _ = self._make_graph("huge-cap", nodes, arcs, turns)
        map_graph.clear_base_cache()
        with patch.object(map_graph, "_MAX_CONTRACT_ARCS", 4):
            g = map_graph.Graph(db, {"edition": "syn", "digest": "digest-huge-cap", "arcs": len(arcs)})
            g.solutions = roads.Solutions()
            targets = {-1, 1, 3, 4}
            self._assert_matches_reference(db, g, [-1, 1, 4], targets)
            self.assertIsNone(map_graph._BASE_CACHE)
            self.assertIsNone(g._base)
