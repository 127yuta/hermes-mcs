"""地域データの取得、世代の切替、端末内の訪問経路を合成の OSM スナップショットで検証する。"""
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import weakref
import zlib

import homecare_api as api
import homecare_catalog
import homecare_history
import homecare_map_builder as builder
import homecare_map_downloads as downloads
import homecare_map_files as files
import homecare_map_graph
import homecare_map_source as source
import homecare_records as records
import homecare_roads as roads
import homecare_route as route
import homecare_store as store
import homecare_visits as visits

DAY = "2026-12-21"
BASE = (135., 34.)
EAST = (135.0005, 34.)
NORTH = (135.0005, 34.0005)
POINTS = (BASE, EAST, NORTH, (135.01, 34.), (135.02, 34.))
WAYS = [(10, (1, 2), {"highway": "residential", "oneway": "yes"}),
        (11, (2, 3), {"highway": "primary"}),
        (12, (3, 1), {"highway": "secondary", "oneway": "yes"}),
        (13, (2, 4, 5), {"highway": "residential"}),
        (14, (3, 4), {"railway": "rail"}),
        (15, (5, 3), {"waterway": "river"})]


def varint(value):
    result = bytearray()
    while value > 127:
        result.append(128 | value & 127)
        value >>= 7
    return bytes(result) + bytes([value])


def field(key, value):
    if isinstance(value, bytes):
        return varint(key * 8 + 2) + varint(len(value)) + value
    return varint(key * 8) + varint(value)


def packed(values):
    return b"".join(map(varint, values))


def deltas(values):
    return packed(2 * (v - p) if v >= p else 2 * (p - v) - 1 for p, v in zip([0, *values], values))


def block(kind, data):
    blob = field(2, len(data)) + field(3, zlib.compress(data))
    header = field(1, kind) + field(3, len(blob))
    return len(header).to_bytes(4, "big") + header + blob


def synthetic_pbf(points=POINTS, ways=WAYS, *, barrier=0, restrict=False):
    strings = {"": 0}

    def tags(values):
        return (field(2, packed(strings.setdefault(k, len(strings)) for k in values)) +
                field(3, packed(strings.setdefault(v, len(strings)) for v in values.values())))

    ids = list(range(1, len(points) + 1))
    xy = [deltas([round(p[i] * 10_000_000) for p in points]) for i in (0, 1)]
    keys = b""
    for node in ids:
        if node == barrier:
            keys += packed([strings.setdefault(x, len(strings)) for x in ("barrier", "gate")])
        keys += b"\0"
    nodes = field(1, deltas(ids)) + field(8, xy[1]) + field(9, xy[0]) + field(10, keys)
    data = field(2, field(2, nodes))
    data += field(2, b"".join(field(3, field(1, wid) + tags(values) + field(8, deltas(refs)))
                              for wid, refs, values in ways))
    if restrict:
        relation = field(1, 501) + tags({"type": "restriction",
                                         **(restrict if isinstance(restrict, dict) else {"restriction": "no_right_turn"})})
        roles = [strings.setdefault(k, len(strings)) for k in ("from", "via", "to")]
        relation += field(8, packed(roles)) + field(9, deltas((10, 2, 11))) + field(10, packed([1, 0, 1]))
        data += field(2, field(4, relation))
    table = b"".join(field(1, entry.encode()) for entry in strings)
    return (block(b"OSMHeader", field(4, b"OsmSchema-V0.6") + field(4, b"DenseNodes")) +
            block(b"OSMData", field(1, table) + data))


class PublicSource:
    def __init__(self):
        self.calls = []
        self.data = synthetic_pbf()
        self.stamp = (datetime.now(timezone.utc).date() - timedelta(days=1)).strftime("%y%m%d")
        self.wait = None
        self.corrupt_region = None
        self.border = False

    def open(self, request, *, timeout):
        url = request.full_url
        self.calls.append(url)
        assert timeout > 0 and request.data is None
        assert url.startswith(source.ROOT) and "?" not in url
        area, name = url.removeprefix(source.ROOT).split("/")
        assert area in source.REGIONS
        filename = f"{area}-{self.stamp}.osm.pbf"
        if name == "index.html":
            data = f'<a href="{filename}">file</a>'.encode()
            if self.border and area == "chugoku":
                newer = datetime.now(timezone.utc).date().strftime("%y%m%d")
                data += f'<a href="{area}-{newer}.osm.pbf">newer</a>'.encode()
        elif name.endswith(".geojson"):
            x = 134 if area == "kansai" else 137
            if self.border and area == "chugoku":
                x = 132.99
            ring = [[x, 33], [x + 2, 33], [x + 2, 35], [x, 35], [x, 33]]
            data = json.dumps({"type": "MultiPolygon", "coordinates": [[ring]]}).encode()
        elif name == filename + ".md5":
            digest = hashlib.md5(self.data, usedforsecurity=False).hexdigest()
            data = (digest + "  " + filename).encode()
        else:
            assert name == filename
            if self.wait:
                self.wait[0].set()
                assert self.wait[1].wait(timeout=8)
            data = self.data + b"x" if self.corrupt_region == area else self.data
        response = io.BytesIO(data)
        response.status = 200
        response.geturl = lambda: url
        response.headers = {"Content-Length": str(len(data))}
        return response


class DownloadsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "office.db"
        self.registry = homecare_catalog.registry(["pharmacy"])
        self.db = store.connect(self.path, self.registry.modules)
        self.addCleanup(self.db.close)
        self.admin = records.create(self.db, "staff", {"name": "合成 管理者", "admin": True,
                                    "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                                    registry=self.registry)["staff_id"]
        self.clerk = records.create(self.db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]},
                                    actor=self.admin, registry=self.registry)["staff_id"]
        self.source = PublicSource()
        opener = patch.object(source, "no_proxy_opener", return_value=self.source)
        self.opener = opener.start()
        self.addCleanup(opener.stop)
        self.manager = downloads.MapDownloads(self.path, self.registry)
        self.addCleanup(self.manager.close)

    def write(self, op, *, actor=None, allowed=None, context=None, settings=None, **values):
        return api.write(self.db, op, {"actor": actor or self.admin, **values}, registry=self.registry,
                         allowed=allowed, actor_context=context, map_downloads=self.manager, route_settings=settings)

    def status(self, *, actor=None, allowed=None, before=None):
        return api.read(self.db, "map-status", {"actor": str(actor or self.admin), "before": before},
                        registry=self.registry, allowed=allowed, map_downloads=self.manager)

    def position(self, center=BASE, version=0):
        self.write("settings.update", changes=[{"key": "core.office." + name, "value": value,
                                               "expected_version": version}
                                              for name, value in zip(("lon", "lat"), center)], reason="合成データ")

    def book_entrance(self, point, **timing):
        patient = records.create(self.db, "patient", {"name": "合成のみ", "address": "合成テスト", "phone": "000"},
                                 actor=self.admin, registry=self.registry)["patient_id"]
        visit = visits.create(self.db, self.registry, {"staff_id": self.admin, "patient_id": patient,
                              "visit_date": DAY, "kind": "pharmacy.home_visit", **timing}, actor=self.admin)
        target = {"date": DAY, "target": f"p-{patient}"}
        place = self.write("route.location", **target)
        self.write("route.location.save", **target, confirmed=True, position=point, purpose="entrance",
                   expected_version=place["version"])
        return visit["visit_id"]

    def start(self, radius=25):
        return self.write("map.download", confirmed=True, radius=radius, revision=self.status()["revision"])

    def finish(self):
        self.manager.thread.join(timeout=8)
        self.assertFalse(self.manager.thread.is_alive())
        return self.status()

    def run_job(self, radius=25):
        self.start(radius)
        return self.finish()

    def test_admin_confirmation_scope_origin_and_radius(self):
        blank = self.status()
        self.assertEqual(blank["default_radius"], 25)
        self.assertIsNone(blank["center"])
        self.assertEqual(blank["history"], [])
        with self.assertRaisesRegex(ValueError, "route_unavailable"):
            self.start()
        self.position()
        for args, reason in (({"actor": self.clerk}, "admin_required"), ({"allowed": {11}}, "project_not_allowed")):
            with self.assertRaisesRegex(ValueError, reason):
                self.status(**args)
            with self.assertRaisesRegex(ValueError, reason):
                self.write("map.download", confirmed=True, revision=self.status()["revision"], radius=25, **args)
        for bad in ("", None, True, -1, 0, "25", float("inf"), float("nan"), 10 ** 400):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.start(bad)
        with self.assertRaisesRegex(ValueError, "actor_required"):
            self.write("map.download", radius=25, confirmed=True, revision=self.status()["revision"],
                       context={"resident": True, "staff_id": self.clerk})
        with self.assertRaises(store.Conflict):
            self.write("map.download", radius=25, confirmed=True, revision=blank["revision"])
        for extras in ({"url": "https://example.invalid"}, {"path": ".."}, {"confirmed": 1}, {"patient": 1}):
            with self.assertRaisesRegex(ValueError, "bad_request"):
                self.write("map.download", revision=self.status()["revision"], **{"confirmed": True, "radius": 25, **extras})
        self.assertEqual(self.source.calls, [])

    def test_local_download_map_route_and_restart(self):
        self.position()
        status = self.run_job(.125)
        self.assertEqual(status["history"][0]["status"], "ready", status)
        self.assertTrue(status["current"]["available"])
        self.assertEqual(status["current"]["radius"], .125)
        self.assertTrue(all(isinstance(call.args[0], source.NoRedirect) for call in self.opener.call_args_list))
        self.assertEqual(len([url for url in self.source.calls if url.endswith(".osm.pbf")]), 1)
        self.assertTrue(all("?" not in url and "135" not in url for url in self.source.calls))
        self.assertNotIn("file_id", json.dumps(status))
        folder = self.manager.files.folder
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(next(folder.glob("*.sqlite")).stat().st_mode & 0o777, 0o400)
        self.manager.close()
        self.manager = downloads.MapDownloads(self.path, self.registry)
        self.addCleanup(self.manager.close)
        self.source.calls.clear()
        self.book_entrance(EAST)
        overview = self.write("route.map", date=DAY, staff=self.admin)
        self.assertEqual(overview["state"], "ready")
        self.assertTrue(overview["background"]["routing"])
        drawing = {"generation": overview["background"]["generation"], "bounds": [134.99, 33.99, 135.05, 34.05]}
        lines = self.write("route.background", **drawing)["lines"]
        self.assertGreaterEqual(len(lines), 4)
        for _, p, q in lines:
            for point in (p, q):
                self.assertLessEqual(source.locations.distance_km(point[::-1], BASE[::-1]), .12501)
        with self.assertRaisesRegex(ValueError, "not_qualified"):
            self.write("route.background", actor=self.clerk, **drawing)
        result = self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads",
                            "map_version": overview["map_version"]})
        self.assertTrue(result["ready"])
        self.assertEqual(result["legs"][0]["line"], [BASE, EAST])
        self.assertEqual(result["legs"][1]["line"], [EAST, NORTH, BASE])
        self.assertGreater(result["totals"]["distance_m"], 0)
        self.assertEqual(self.source.calls, [])
        audit = self.db.execute("SELECT after_json FROM audit_events WHERE kind LIKE 'map.%'").fetchall()
        self.assertEqual(len(audit), 2)
        self.assertNotIn("135.0", str([row[0] for row in audit]))
        self.assertNotIn("合成", str([row[0] for row in audit]))
        kinds = self.db.execute("SELECT DISTINCT kind FROM audit_events WHERE kind LIKE 'map.%' OR kind LIKE 'route.%'")
        for kind, in kinds:
            self.assertIn("訪問", homecare_history.kind_label(kind))

    def test_background_reports_coverage_and_download_permission(self):
        self.position()
        generation = self.run_job(.125)["current"]["update_id"]
        cases = (
            ([134.9999, 33.9999, 135.0001, 34.0001], "inside"),
            ([134.9999, 33.9999, 135.002, 34.002], "partial"),
            ([135.002, 34.002, 135.003, 34.003], "outside"),
        )
        for bounds, coverage in cases:
            result = self.write("route.background", generation=generation, bounds=bounds)
            self.assertEqual(result["coverage"], coverage)
            self.assertTrue(result["can_download"])
        scoped = self.write("route.background", generation=generation, bounds=cases[-1][0], allowed={11})
        self.assertFalse(scoped["can_download"])
        pharmacist = records.create(self.db, "staff", {"name": "合成 薬剤師",
                                    "qualifications": ["pharmacy.pharmacist"]}, actor=self.admin,
                                    registry=self.registry)["staff_id"]
        result = self.write("route.background", actor=pharmacist, generation=generation, bounds=cases[-1][0])
        self.assertEqual(result["coverage"], "outside")
        self.assertFalse(result["can_download"])

    def test_map_preserves_early_shift_and_explicit_departure(self):
        self.position()
        self.db.execute("INSERT INTO staff_availability(staff_id,weekdays,start_time,end_time,daily_target) "
                        "VALUES(?,'0','08:00','16:00',5)", (self.admin,))
        visit = self.book_entrance(EAST, start_time="08:30")

        def manual():
            options = {"mode": "manual"}
            preview = self.write("route.plan", date=DAY, staff=self.admin, options=options)
            options.update(version=preview["version"], order=[visit], travel_minutes=[10, 10])
            return self.write("route.plan", date=DAY, staff=self.admin, options=options)

        before = manual()
        self.assertTrue(before["ready"])
        self.assertEqual(before["departure"], "08:00")
        self.assertTrue(self.run_job()["current"]["arcs"])
        after = manual()
        for field in ("departure", "stops", "ready", "return_at"):
            self.assertEqual(after[field], before[field])
        plan = self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads"})
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["departure"], "08:00")
        config = self.path.with_name("route.json")
        config.write_text('{"mode":"local","depart_time":"08:15"}', encoding="utf-8")
        config.chmod(0o600)
        settings = route.RouteSettings(config)
        plan = self.write("route.plan", date=DAY, staff=self.admin, settings=settings, options={"mode": "roads"})
        self.assertEqual(plan["departure"], "08:15")

    def test_excluded_road_does_not_capture_nearby_stops(self):
        office = (135., 34.000045)
        entrance = (135.0006667, 34.000045)
        self.position(office)
        self.book_entrance(entrance)
        # The office is near a real junction, the entrance near an interpolated point.
        # Endpoint 2 is also the receiving end of one-way 11, so it must survive.
        points = (BASE, (135.002, 34.), (135., 34.000135), (135.0006667, 34.000135), (135.002, 34.000135))
        self.source.data = synthetic_pbf(points, [(10, (1, 2), {"highway": "primary"}),
                                                  (11, (5, 2), {"highway": "primary", "oneway": "yes"}),
                                                  (12, (5, 4, 3), {"highway": "residential"})],
                                         restrict={"restriction:conditional": "no_left_turn @ (Mo-Fr)"})
        self.assertTrue(self.run_job()["current"]["arcs"])
        with self.manager.files.routing(self.db, None) as (config, _):
            graph = config.region
            self.assertEqual(graph.snap(office), 3)
            self.assertEqual(graph.snap(entrance), 4)
            self.assertEqual(graph.snap(points[1]), 2)
            self.assertIn(2, graph.paths(5, {2}, float("inf"))[0])
            self.assertNotIn(5, graph.paths(2, {5}, float("inf"))[0])
            self.assertFalse(graph.db.execute("SELECT 1 FROM arcs WHERE way=10").fetchone())
        plan = self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads"})
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["legs"][0]["line"], [points[2], points[3]])
        self.assertEqual(plan["legs"][1]["line"], [points[3], points[2]])

    def test_unchanged_failure_and_restore_keep_the_correct_generation(self):
        self.position()
        original = self.run_job()["current"]
        self.source.calls.clear()
        status = self.run_job()
        self.assertEqual(status["history"][0]["status"], "current")
        self.assertFalse(any(call.endswith(".osm.pbf") for call in self.source.calls))
        self.source.corrupt_region = "kansai"
        status = self.run_job(19.7)
        self.assertEqual(status["history"][0]["problem"], "checksum")
        self.assertEqual(status["current"], original)
        self.source.corrupt_region = None
        second = self.run_job(18.75)
        self.assertEqual(second["previous"]["update_id"], original["update_id"])
        self.assertEqual(second["current"]["radius"], 18.75)
        with self.assertRaises(store.Conflict):
            self.write("route.background", generation=original["update_id"], bounds=[134, 33, 136, 35])
        self.source.calls.clear()
        self.write("map.restore", update_id=original["update_id"], confirmed=True, revision=second["revision"])
        restored = self.status()
        self.assertEqual(restored["current"]["radius"], 25)
        self.assertEqual(restored["current"]["status"], "restored")
        self.assertEqual(restored["previous"]["radius"], 18.75)
        self.assertEqual(self.source.calls, [])
        history = self.status(before=restored["history"][1]["update_id"])["history"]
        self.assertEqual([r["status"] for r in history], ["failed", "current", "ready"])
        self.run_job(12)
        self.assertEqual(len(list(self.manager.files.folder.glob("*.sqlite"))), 2)

    def test_staging_never_reopens_an_existing_file(self):
        for path in (self.path, self.path.parent / "existing"):
            if path != self.path:
                path.write_bytes(b"reserved")
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                builder.build(path, BASE, 25, lambda: (), lambda stage: None)
            self.assertEqual(path.read_bytes(), original)

    def test_registered_office_builds_a_new_map_without_a_homecare_ledger(self):
        import mcs_tenant
        import tenant_enrollment
        import mcs_util

        root = self.path.parent / "registered"
        root.mkdir(mode=0o700)
        with patch.object(mcs_util, "HOME", str(root)):
            tenant_enrollment.enroll(root, {"mcs_login_id": "synthetic", "mcs_account_user_id": 123})
            maps = files.Files(store.default_path(root), self.registry)
            maps.directory(create=True)
            path = maps.path("a" * 32)
            counts = builder.build(path, BASE, 25, lambda: [io.BytesIO(synthetic_pbf())], lambda *a, **kw: None)
            self.assertFalse(store.default_path(root).exists())
            with closing(files._connect(path)) as graph:
                self.assertEqual({row[0] for row in graph.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                                 {"lines", "nodes", "arcs", "turns"})
                self.assertEqual(counts, tuple(graph.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                                               for table in ("lines", "arcs")))
                self.assertTrue(all(counts))
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                builder.build(path, BASE, 25, lambda: (), lambda stage: None)
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaises(mcs_tenant.TenantError):
                store.connect_readonly(self.path).close()

    def test_new_map_cannot_open_or_create_a_ledger(self):
        for name, modules, options in (
            ("ledger.db", (), {}),
            ("homecare.db", (), {}),
            ("migration.sqlite", (), {"migrate": True}),
            ("module.sqlite", self.registry.modules, {}),
            ("existing.sqlite", (), {"existing_only": True}),
            ("enroll.sqlite", (), {"enrollment": {}}),
        ):
            path = self.path.parent / name
            with self.subTest(name=name), self.assertRaises(ValueError):
                store.connect(path, modules, create_map=True, **{"migrate": False, **options}).close()
            self.assertFalse(path.exists())

    def test_map_creation_refuses_a_changed_reservation_before_writing(self):
        import os
        import safe_io

        reserve = safe_io.create_exclusive
        original = self.path.read_bytes()
        for change in ("other_file", "hardlink", "writable", "nonempty", "journal"):
            path = self.path.parent / (change + ".sqlite")

            def changed(name):
                fd = reserve(name)
                if change == "other_file":
                    path.unlink()
                    os.link(self.path, path)
                elif change == "hardlink":
                    os.link(path, path.with_suffix(".link"))
                elif change == "writable":
                    path.chmod(0o666)
                elif change == "nonempty":
                    os.write(fd, b"occupied")
                else:
                    path.with_name(path.name + "-journal").touch()
                return fd

            with self.subTest(change=change), patch.object(safe_io, "create_exclusive", changed):
                with self.assertRaises(ValueError):
                    builder.build(path, BASE, 25, lambda: self.fail("read map input"), lambda stage: None)
                self.assertEqual(self.path.read_bytes(), original)

    def test_two_regions_use_one_common_date_and_publish_together(self):
        self.position()
        original = self.run_job()["current"]
        self.source.calls.clear()
        self.source.border = True
        # First region valid, second region corrupt. Keep the previously verified generation.
        self.source.corrupt_region = "kansai"
        failure = self.run_job(15)
        self.assertEqual(failure["history"][0]["problem"], "checksum")
        self.assertEqual(failure["current"], original)
        self.assertEqual(len(list(self.manager.files.folder.glob("*.sqlite"))), 1)
        self.source.corrupt_region = None
        self.source.calls.clear()
        latest = self.run_job(15)["current"]
        self.assertEqual(latest["radius"], 15)
        self.assertEqual(latest["edition"], original["edition"])
        self.assertEqual(latest["arcs"], original["arcs"])
        self.assertEqual(latest["lines"], original["lines"], "duplicate border ways must not be drawn twice")
        self.assertEqual([url.split("/")[-1] for url in self.source.calls if url.endswith(".osm.pbf")],
                         [f"{name}-{self.source.stamp}.osm.pbf" for name in ("chugoku", "kansai")])

    def test_narrow_view_at_a_busy_junction_filters_before_limiting(self):
        self.position()
        # These primary roads share a grid cell with the local street but are not in view.
        ways = [(i, (1, 2), {"highway": "primary"}) for i in range(1, 4002)]
        ways.append((5000, (3, 4), {"highway": "residential"}))
        self.source.data = synthetic_pbf((BASE, EAST, (135.006, 34.006), (135.007, 34.006)), ways)
        generation = self.run_job()["current"]["update_id"]
        result = self.write("route.background", generation=generation, bounds=[135.005, 34.005, 135.008, 34.007])
        self.assertEqual(result["lines"], [(5, (135.006, 34.006), (135.007, 34.006))])
        self.assertFalse(result["partial"])

    def test_crossing_roads_without_a_shared_node_are_not_connected(self):
        self.position()
        self.source.data = synthetic_pbf((BASE, NORTH, EAST, (135., 34.0005)), [
            (1, (1, 2), {"highway": "primary"}), (2, (3, 4), {"highway": "primary"})])
        self.run_job()
        with self.manager.files.routing(self.db, None) as (config, _):
            costs, _ = config.region.paths(1, {2, 3, 4}, float("inf"))
            self.assertEqual(set(costs), {2})

    def test_routing_releases_the_request_graph_even_on_interruption(self):
        self.position()
        self.run_job()
        # The next lookup must not have to wait for cyclic collection.
        if gc.isenabled():
            self.addCleanup(gc.enable)
            gc.disable()
        for interrupt in (False, True):
            with self.assertRaisesRegex(InterruptedError, "synthetic") if interrupt else nullcontext():
                with self.manager.files.routing(self.db, None) as (config, _):
                    graph = weakref.ref(config.region)
                    self.assertIs(config.region.nodes, config.region)
                    self.assertIn(2, config.region.paths(1, {2}, float("inf"))[0])
                    self.assertTrue(config.region.edges(1))
                    if interrupt:
                        raise InterruptedError("synthetic")
            self.assertEqual(config.region.edges.cache_info().currsize, 0)
            self.assertIsNone(config.region._active_adj)
            with self.assertRaises(sqlite3.ProgrammingError):
                config.region.db.execute("SELECT 1")
            del config
            self.assertIsNone(graph())

    def build(self, points, ways, **options):
        """Convert without a ledger or a job. Returns the open database and its graph."""
        self.built = getattr(self, "built", 0) + 1
        path = self.path.parent / f"built-{self.built}.sqlite"
        data = synthetic_pbf(points, ways, **options)
        _, arcs = builder.build(path, BASE, 25, lambda: [io.BytesIO(data)], lambda *args, **kwargs: None)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        return db, homecare_map_graph.Graph(db, {"edition": "synthetic", "digest": files.file_digest(path), "arcs": arcs})

    def test_neighbouring_samples_and_corners_connect_but_separate_roads_do_not(self):
        # Samples 10 m apart: halfway between any two, the distances alone cannot decide.
        dense = tuple((135 + i * .0001, 34.) for i in range(12))
        _, graph = self.build(dense, [(10, tuple(range(1, 13)), {"highway": "residential"})])
        for step in range(8):
            self.assertIsNotNone(graph.snap((135.0004 + step * .0000125, 34.00005)))
        self.assertEqual(graph.snap((135.00046, 34.0001)), 6)
        # Two streets of one corner, equally far from the entrance.
        corner = ((135.0003, 34.), BASE, (135., 34.00025))
        _, graph = self.build(corner, [(10, (1, 2), {"highway": "residential"}), (11, (2, 3), {"highway": "residential"})])
        self.assertIsNotNone(graph.snap((135.0003, 34.00025)))
        # Connectors within one long segment, midway between the first two.
        db, graph = self.build((BASE, (135.01, 34.)), [(10, (1, 2), {"highway": "primary", "oneway": "yes"})])
        a, b = (graph[node] for node, in db.execute("SELECT id FROM nodes WHERE way=10 ORDER BY fraction LIMIT 2"))
        self.assertLess(graph.snap(((a[0] + b[0]) / 2, 34.)), 0)
        # Separate carriageways, a crossing without a junction and coincident but unconnected ends stay ambiguous.
        for points, ways, place in (
                ((BASE, EAST, (135., 34.0002), (135.0005, 34.0002)), ((1, 2), (3, 4)), (135., 34.0001)),
                ((BASE, NORTH, EAST, (135., 34.0005)), ((1, 2), (3, 4)), (135.00025, 34.00025)),
                ((BASE, EAST, BASE, (135., 34.0005)), ((1, 2), (3, 4)), BASE)):
            _, graph = self.build(points, [(10 + i, refs, {"highway": "primary"}) for i, refs in enumerate(ways)])
            self.assertIsNone(graph.snap(place))

    def test_private_region_uses_the_same_connection_rule(self):
        def region(edges):
            return roads.Region({"schema": "mcs-visit-region/1", "edition": "synthetic", "attribution": "合成道路",
                                 "nodes": [BASE, (135.0001, 34.), (135.0002, 34.)], "edges": edges}, "synthetic")

        place = (135.00005, 34.0001)
        self.assertIn(region([[1, 0, 2, 10]]).snap(place), (0, 1))
        self.assertIn(region([[0, 2, 4, 20], [1, 2, 2, 10]]).snap(place), (0, 1))
        self.assertIsNone(region([[1, 2, 2, 10]]).snap(place))

    def test_expressways_carry_routes_but_never_receive_an_entrance(self):
        points = (BASE, (135.005, 34.), (135.01, 34.), (135.005, 34.002))
        street = (20, (2, 4), {"highway": "residential"})
        for tags in ({"highway": "motorway"}, {"highway": "motorway_link"}, {"highway": "trunk", "motorroad": "yes"}):
            for number in (10, 30):  # the shared junction may be read from either road first
                express = (number, (1, 2, 3), tags)
                db, graph = self.build(points, sorted([street, express]))
                self.assertIsNone(graph.snap(BASE))
                self.assertIsNone(graph.snap((135.0025, 34.)))
                self.assertEqual(graph.snap(points[1]), 2)
                self.assertEqual(graph.snap(points[3]), 4)
                self.assertFalse(db.execute("SELECT 1 FROM nodes WHERE way=?", (number,)).fetchone())
                self.assertEqual(set(graph.paths(1, {3, 4}, float("inf"))[0]), {3, 4})
        _, graph = self.build(points, [(10, (1, 2, 3), {"highway": "trunk"})])
        self.assertEqual(graph.snap(BASE), 1)

    def test_excluding_the_street_leaves_no_entrance_on_the_expressway(self):
        points = (BASE, (135.005, 34.), (135.01, 34.), (135.005, 34.002))
        ways = [(10, (2, 4), {"highway": "residential"}), (30, (1, 2, 3), {"highway": "motorway"})]
        db, graph = self.build(points, ways, restrict={"restriction:conditional": "no_left_turn @ (Mo-Fr)"})
        self.assertIsNone(graph.snap(points[1]))
        self.assertIn(3, graph.paths(1, {3}, float("inf"))[0])
        self.assertEqual({name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                         {"lines", "nodes", "arcs", "turns"})

    def test_distinct_nodes_at_one_position_keep_the_road_connected(self):
        db, graph = self.build((BASE, EAST, EAST, NORTH), [(10, (1, 2, 3, 3, 4), {"highway": "residential"})])
        costs, _ = graph.paths(1, {4}, float("inf"))
        self.assertIn(4, costs)
        self.assertEqual(db.execute("SELECT seconds,metres FROM arcs WHERE a=2 AND b=3").fetchone(), (1, 1))
        self.assertFalse(db.execute("SELECT 1 FROM arcs WHERE a=b").fetchone())
        self.assertFalse(db.execute("SELECT 1 FROM lines WHERE ax=bx AND ay=by").fetchone())
        self.assertIn(graph.snap(EAST), (2, 3))

    def test_a_full_map_file_is_not_reported_as_a_full_disk(self):
        self.position()
        self.source.data = synthetic_pbf(ways=[(i, (1, 2, 3), {"highway": "primary"}) for i in range(1, 4000)])
        with patch.object(builder, "MAX_BYTES", 20 * 4096):
            self.assertEqual(self.run_job()["history"][0]["problem"], "size")
            with patch.object(builder, "check_space", side_effect=source.MapError("space")):
                self.assertEqual(self.run_job()["history"][0]["problem"], "space")
        self.assertEqual(list(self.manager.files.folder.glob("*.sqlite")), [])
        with patch.object(builder, "build", side_effect=sqlite3.OperationalError("synthetic")):
            self.assertEqual(self.run_job()["history"][0]["problem"], "storage")

    def test_finishing_during_a_read_is_not_an_interruption(self):
        self.position()
        self.source.wait = entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        key = self.start()["update_id"]
        self.assertTrue(entered.wait(5))
        with store.read_snapshot(self.db):
            self.db.execute("SELECT count(*) FROM visit_map_updates").fetchone()  # pins the snapshot
            resume.set()
            self.manager.thread.join(timeout=8)
            self.assertFalse(self.manager.thread.is_alive())
            status = self.manager.status(self.db, self.admin, None)
            self.assertEqual(status["job"]["update_id"], key)
            self.assertEqual(status["history"][0]["status"], "running")
            self.assertIsNone(status["history"][0]["problem"])
        status = self.status()
        self.assertIsNone(status["job"])
        self.assertEqual(status["history"][0]["status"], "ready")

    def test_a_new_conversion_replaces_the_same_edition_but_keeps_the_old_file_usable(self):
        self.position()
        original = self.run_job()["current"]
        self.assertIs(original["outdated"], False)
        with patch.object(builder, "VERSION", builder.VERSION + 1):
            before = self.status()["current"]
            self.assertTrue(before["outdated"])
            self.assertTrue(before["available"])
            with self.manager.files.routing(self.db, None) as (config, _):
                self.assertTrue(config.region.segments)
            status = self.run_job()
            self.assertEqual(status["history"][0]["status"], "ready")
            self.assertEqual(status["current"]["edition"], original["edition"])
            self.assertFalse(status["current"]["outdated"])
            self.assertEqual(self.run_job()["history"][0]["status"], "current")

    def test_expired_search_continues_and_is_not_reused_for_another_map(self):
        _, graph = self.build(POINTS, WAYS)
        places = [BASE, EAST, NORTH]
        search, origins = graph.paths, []

        def paths(origin, targets, deadline):
            # The second search of the first request finds the deadline already past.
            origins.append(origin)
            return search(origin, targets, 0 if len(origins) == 2 else deadline)

        with patch.object(graph, "solutions", roads.Solutions(), create=True), patch.object(graph, "paths", paths):
            with self.assertRaisesRegex(ValueError, "route_timeout"):
                roads.Matrix(graph, places, deadline=float("inf"))
            matrix = roads.Matrix(graph, places, deadline=float("inf"))
            self.assertEqual(len(origins), 4)
            self.assertEqual(origins.count(origins[0]), 1)
            again = roads.Matrix(graph, places, deadline=0)
            self.assertEqual(len(origins), 4)
            self.assertEqual((again.costs, again.previous), (matrix.costs, matrix.previous))
            self.assertEqual(again.geometry(EAST, BASE, 5), [EAST, NORTH, BASE])
            with patch.object(graph, "digest", "another"):
                roads.Matrix(graph, places, deadline=float("inf"))
            self.assertEqual(len(origins), 7)

    def test_retained_searches_are_bounded(self):
        solutions = roads.Solutions(sets=2, steps=5)
        for digest, steps in (("a", 1), ("b", 1), ("c", 1), ("d", 5)):
            solutions.add(solutions.of(digest, {1}), 1, ({}, dict.fromkeys(range(steps))))
        self.assertTrue(solutions.of("d", {1}))
        for digest in "abc":
            self.assertFalse(solutions.of(digest, {1}))
        solutions.add(solutions.of("oversize", {1}), 1, ({}, dict.fromkeys(range(6))))
        self.assertFalse(solutions.of("oversize", {1}))

    def test_cancellation_competing_workspaces_and_office_changes(self):
        self.position()
        self.source.wait = entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        key = self.start()["update_id"]
        self.assertTrue(entered.wait(5))
        other = downloads.MapDownloads(self.path, self.registry)
        self.assertEqual(other.status(self.db, self.admin, None)["job"]["update_id"], key)
        with self.assertRaises(store.Conflict):
            self.write("map.cancel", update_id=key + 1)
        with self.assertRaises(store.Conflict):
            api.write(self.db, "map.download", {"actor": self.admin, "confirmed": True, "radius": 10,
                      "revision": self.status()["revision"]}, registry=self.registry, allowed=None, map_downloads=other)
        self.write("map.cancel", update_id=key)
        resume.set()
        status = self.finish()
        self.assertIsNone(status["current"])
        self.assertEqual(status["history"][0]["status"], "cancelled")
        entered.clear()
        resume.clear()
        self.start()
        self.assertTrue(entered.wait(5))
        self.position(EAST, 1)
        resume.set()
        status = self.finish()
        self.assertEqual(status["history"][0]["problem"], "moved")
        self.assertIsNone(status["current"])
        self.assertEqual(list(self.manager.files.folder.glob("*.sqlite")), [])

    def test_publishing_rechecks_administrator_and_requires_audit(self):
        self.position()
        self.source.wait = entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        self.start()
        self.assertTrue(entered.wait(5))
        self.db.execute("UPDATE staff SET admin=0 WHERE staff_id=?", (self.admin,))
        resume.set()
        self.manager.thread.join(8)
        self.db.execute("UPDATE staff SET admin=1 WHERE staff_id=?", (self.admin,))
        self.assertEqual(self.status()["history"][0]["problem"], "permission")
        with patch.object(store, "audit", side_effect=sqlite3.IntegrityError):
            with self.assertRaises(sqlite3.IntegrityError):
                self.start()
        self.assertEqual(len(self.status()["history"]), 1)
        self.assertIsNone(self.status()["current"])

    def test_private_graph_corruption_and_wrong_directory_are_rejected(self):
        self.position()
        folder = self.manager.files.folder
        target = self.path.parent / "elsewhere"
        target.mkdir(mode=0o700)
        folder.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "route_unavailable"):
            self.start()
        self.assertEqual(list(target.iterdir()), [])
        folder.unlink()
        self.run_job()
        file = self.manager.files.path(files.published(self.db)["file_id"])
        file.chmod(0o644)
        self.assertFalse(self.status()["current"]["available"])
        file.chmod(0o600)
        with file.open("r+b") as stream:
            stream.write(b"!")
        self.assertFalse(self.status()["current"]["available"])
        self.assertNotEqual(self.write("route.map", date=DAY)["state"], "ready")
        self.assertTrue(self.run_job()["current"]["available"])
        self.position(NORTH, 1)
        self.assertTrue(self.status()["current"]["moved"])
        self.assertNotIn("background", self.write("route.map", date=DAY))

    def test_bounds_no_coverage_no_space_and_untrusted_source(self):
        self.position()
        with patch.object(source.shutil, "disk_usage") as usage:
            usage.return_value.free = 1
            self.assertEqual(self.run_job()["history"][0]["problem"], "space")
        self.assertEqual(self.source.calls, [])
        for name in ("../escape", "https://example.invalid", "kansai-latest.osm.pbf", "kansai-123456.osm.pbf?x"):
            with self.assertRaises(source.MapError):
                source._url("kansai", name)
        self.source.data = b"invalid"
        self.assertEqual(self.run_job()["history"][0]["problem"], "format")
        self.source.data = synthetic_pbf()
        with patch.object(builder.osm, "MAX_FIELDS", 5):
            self.assertEqual(self.run_job()["history"][0]["problem"], "size")
        with patch.object(self.source, "open", side_effect=OSError("never include raw details")):
            status = self.run_job()
        self.assertEqual(status["history"][0]["problem"], "network")
        self.assertNotIn("raw details", json.dumps(status))
        self.position((142., 40.), 1)
        self.assertEqual(self.run_job()["history"][0]["problem"], "outside")
        self.assertIsNone(self.status()["current"])

    def test_turns_barriers_private_access_and_reverse_only(self):
        self.position()
        self.source.data = synthetic_pbf(restrict=True)
        self.run_job()
        with self.manager.files.routing(self.db, None) as (config, _):
            costs, _ = config.region.paths(1, {2, 3}, float("inf"))
            self.assertIn(2, costs)
            self.assertNotIn(3, costs)
        self.source.data = synthetic_pbf(restrict={"restriction:motorcar:conditional": "no_right_turn @ (Mo-Fr)"})
        self.run_job(20)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.assertNotIn(3, config.region.paths(1, {3}, float("inf"))[0])
        self.source.data = synthetic_pbf(barrier=2)
        self.run_job(15)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.assertEqual(config.region.paths(1, {2}, float("inf"))[0], {})
        self.source.data = synthetic_pbf(ways=[(1, (1, 2), {"highway": "primary", "oneway": "-1"}),
                                              (2, (2, 3), {"highway": "service", "access": "private"})])
        self.run_job(10)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.assertEqual(config.region.paths(1, {2}, float("inf"))[0], {})
            self.assertEqual(set(config.region.paths(2, {1, 3}, float("inf"))[0]), {1})

    def test_legal_detour_can_return_to_a_restricted_junction_via_a_bidirectional_branch(self):
        self.position()
        points = (BASE, EAST, NORTH, (135.001, 34.), (135.0015, 34.0005), (135.0015, 34.))
        ways = [(number, nodes, {"highway": "residential"}) for number, nodes in (
            (10, (1, 2)), (11, (2, 3)), (12, (2, 4)), (13, (4, 5, 6, 4)))]
        self.source.data = synthetic_pbf(points, ways, restrict=True)
        self.run_job()
        with self.manager.files.routing(self.db, None) as (config, _):
            graph = config.region
            matrix = roads.Matrix(graph, [BASE, EAST, NORTH, points[3]], deadline=float("inf"))
            path = matrix.geometry(BASE, NORTH, 12)
            self.assertIn(path, [[points[n-1] for n in ids] for ids in
                                 ((1, 2, 4, 5, 6, 4, 2, 3), (1, 2, 4, 6, 5, 4, 2, 3))])
            self.assertEqual(matrix.geometry(BASE, points[3], 10), [BASE, EAST, points[3]])
            self.assertEqual(matrix.geometry(NORTH, BASE, 10), [NORTH, EAST, BASE])
            self.assertGreater(matrix.cost(BASE, NORTH)[0], matrix.cost(NORTH, BASE)[0])
        # A dead end by itself must never allow a quick out-and-back to bypass the turn rule.
        self.source.data = synthetic_pbf(points, ways[:-1], restrict=True)
        self.run_job(20)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.assertNotIn(3, config.region.paths(1, {3}, float("inf"))[0])

    def test_multiple_stops_on_a_long_one_way_do_not_create_shortcuts(self):
        self.position()
        self.source.data = synthetic_pbf(ways=[(10, (1, 4), {"highway": "primary", "oneway": "yes"}),
                                              (11, (4, 3, 1), {"highway": "secondary", "oneway": "yes"})])
        self.run_job()
        with self.manager.files.routing(self.db, None) as (config, _):
            graph = config.region
            samples = [graph[node] for node, in graph.db.execute(
                "SELECT id FROM nodes WHERE way=10 ORDER BY fraction")]
            first, last = samples[2], samples[-3]
            matrix = roads.Matrix(graph, [BASE, first, last, POINTS[3]], deadline=float("inf"))
            self.assertEqual(matrix.geometry(first, last, 20), [first, last])
            self.assertEqual(matrix.geometry(last, first, 20), [last, POINTS[3], NORTH, BASE, first])
            total = tuple(sum(costs) for costs in zip(matrix.cost(BASE, first), matrix.cost(first, last),
                                                      matrix.cost(last, POINTS[3])))
            self.assertEqual(matrix.cost(BASE, POINTS[3]), total)

    def test_places_between_close_points_of_one_road_can_be_routed(self):
        # The office and the entrance are 20 m from a road whose points are 9 m apart. The road is one-way
        # past both, and the way back starts farther on.
        road = [(round(135 + i / 10000, 4), 34.) for i in range(31)]
        back = [(135.003, 34.002), (135., 34.002)]
        office, entrance = (135.000548, 34.00018), (135.002048, 34.00018)
        self.position(office)
        self.book_entrance(entrance)
        ways = [(10, range(1, 32), {"highway": "residential", "oneway": "yes"}),
                (11, (31, 32, 33, 1), {"highway": "residential", "oneway": "yes"})]
        self.source.data = synthetic_pbf(road + back, [(n, tuple(refs), tags) for n, refs, tags in ways])
        self.run_job()
        plan = self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads"})
        self.assertTrue(plan["ready"])
        self.assertEqual((plan["legs"][0]["line"][0], plan["legs"][0]["line"][-1]), (road[5], road[20]))
        with self.manager.files.routing(self.db, None) as (config, _):
            graph = config.region
            # The long side has only interpolated points. Halfway between two of them is still one road.
            samples = [graph[node] for node, in graph.db.execute(
                "SELECT id FROM nodes WHERE source=32 AND target=33 ORDER BY fraction")]
            middle = (samples[0][0] + samples[1][0]) / 2, 34.0021
            self.assertIn(graph[graph.snap(middle)], samples[:2])
        # A second road without a junction is equally close to the same places.
        self.source.data = synthetic_pbf(road + back + [(135., 34.00036), (135.000548, 34.00036), (135.003, 34.00036)],
                                         [*((n, tuple(refs), tags) for n, refs, tags in ways),
                                          (12, (34, 35, 36), {"highway": "residential"})])
        self.run_job(20)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.assertIsNone(config.region.snap(office))
        with self.assertRaisesRegex(ValueError, "route_unavailable"):
            self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads"})

    def test_one_disconnected_stop_costs_a_single_search_of_the_whole_map(self):
        self.position()
        points = [(round(135 + i / 1000, 3), 34.) for i in range(40)]
        island = [(135.001, 34.01), (135.0015, 34.01)]
        self.source.data = synthetic_pbf(points + island, [
            (10, tuple(range(1, 41)), {"highway": "residential"}), (11, (41, 42), {"highway": "residential"})])
        stops = [self.book_entrance(point) for point in points[1:4]]
        lost = self.book_entrance(island[0])
        self.run_job()
        plan = self.write("route.plan", date=DAY, staff=self.admin, options={"mode": "roads"})
        self.assertEqual({s["visit_id"] for s in plan["stops"]}, set(stops))
        self.assertEqual([(r["visit_id"], r["reason"]) for r in plan["excluded"]], [(lost, "unreachable")])
        with self.manager.files.routing(self.db, None) as (config, _):
            graph = config.region
            plain = roads.Matrix(graph, points[:4], deadline=float("inf"))
            started = roads.Matrix(graph, points[:4], deadline=float("inf"), start=BASE)
            self.assertEqual((started.costs, started.previous), (plain.costs, plain.previous))
            with patch.object(graph, "edges", wraps=graph.edges) as edges:
                partial = roads.Matrix(graph, [*points[:4], island[0]], deadline=float("inf"), start=BASE)
            self.assertLess(edges.call_count, 2 * len(points))
            self.assertEqual((partial.costs, partial.previous), (plain.costs, plain.previous))

    def test_mixed_map_generations_and_stale_screen_are_rejected(self):
        self.position()
        self.run_job()
        overview = self.write("route.map", date=DAY, staff=self.admin)
        with self.manager.files.routing(self.db, None) as (config, _):
            self.run_job(.15)
            with self.assertRaises(store.Conflict):
                config.recheck()
        with self.assertRaises(store.Conflict):
            self.write("route.plan", date=DAY, staff=self.admin, options={"map_version": overview["map_version"]})
        with self.assertRaises(store.Conflict):
            self.write("route.background", generation=overview["background"]["generation"], bounds=[134, 33, 136, 35])

    def test_interrupted_attempt_allows_retry_without_activation(self):
        self.position()
        with patch("homecare_map_downloads.threading.Thread.start", side_effect=RuntimeError):
            self.start()
        row = self.status()["history"][0]
        self.assertEqual(row["problem"], "interrupted")
        for query in ("UPDATE visit_map_updates SET status='running', problem=NULL, finished=NULL",
                      "DELETE FROM visit_map_updates"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(query)
        self.db.execute("INSERT INTO visit_map_updates(requested_by,started,radius,office_hash,status) "
                        "SELECT requested_by,started,radius,office_hash,'running' FROM visit_map_updates LIMIT 1")
        lock = self.manager.files.folder / "download.lock"
        lock.unlink()
        self.assertIsNone(self.status()["job"])
        self.assertFalse(lock.exists(), "reading history should not create a missing lock file")
        result = self.run_job()
        self.assertEqual(result["history"][1]["problem"], "interrupted")
        self.assertEqual(result["current"]["status"], "ready")
