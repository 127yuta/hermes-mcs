"""Exercise the PR-only offline map with the actual road converter and route reader."""
from contextlib import closing
import csv
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "scripts/development/careboard_demo"
SPEC = importlib.util.spec_from_file_location("smoke_map", DEMO / "smoke_map.py")
smoke_map = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke_map)

SITES = """role\tlon\tlat\tstop_lon\tstop_lat\taddress
office\t135\t34\t\t\tsynthetic-office
home\t135.003\t34\t135.002\t34\tsynthetic-home
facility\t135.003\t34.005\t\t\tsynthetic-facility
home\t135.003\t34\t\t\tsynthetic-other
"""


class SmokeMapTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path, self.places = self.folder / "map.sqlite", self.folder / "places.tsv"
        self.places.write_text(SITES, encoding="utf-8")
        self.enterContext(patch.object(sys, "path", [str(ROOT / "mcs/homecare/core"), str(ROOT / "mcs/core"), *sys.path]))
        import homecare_map_source as source

        for name in ("editions", "download"):
            self.enterContext(patch.object(source, name, side_effect=AssertionError("unexpected network request")))

    def test_offline_converter_is_deterministic_and_keeps_only_geometry(self):
        import homecare_map_builder as builder

        lines, arcs = smoke_map.build(self.path, (135, 34), 25, self.places)
        self.assertGreater(lines, 0)
        self.assertEqual(arcs, 6)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], getattr(builder, "VERSION", 0))
            self.assertEqual(db.execute("SELECT count(*) FROM lines").fetchone()[0], lines)
            self.assertEqual(db.execute("SELECT count(*) FROM arcs").fetchone()[0], arcs)
            self.assertEqual(db.execute("SELECT count(*) FROM nodes WHERE id>0").fetchone()[0], 4)
        other = self.folder / "second.sqlite"
        self.places.write_text(SITES.replace("synthetic", "different"), encoding="utf-8")
        smoke_map.build(other, (135, 34), 25, self.places)
        self.assertEqual(other.read_bytes(), self.path.read_bytes())
        self.assertNotIn(b"synthetic", self.path.read_bytes())

    def test_demo_office_and_every_visit_stop_are_connected_in_both_directions(self):
        import homecare_map_graph as maps

        places = DEMO / "kitakyushu.tsv"
        with places.open(encoding="utf-8") as source:
            rows = list(csv.DictReader(source, delimiter="\t"))
        office = next(row for row in rows if row["role"] == "office")
        center = (float(office["lon"]), float(office["lat"]))
        stops = [(float(row["stop_lon"] or row["lon"]), float(row["stop_lat"] or row["lat"])) for row in rows]
        _, arcs = smoke_map.build(self.path, center, 25, places)
        with closing(sqlite3.connect(self.path)) as db:
            digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
            graph = maps.Graph(db, {"edition": "2000-01-01", "digest": digest, "arcs": arcs})
            x, y = center
            self.assertTrue(maps.background(db, [x - .01, y - .01, x + .01, y + .01])["lines"])
            origin = graph.snap(center)
            nodes = {origin, *(graph.snap(stop) for stop in stops)}
            self.assertNotIn(None, nodes)
            self.assertEqual(len(nodes), len(set(stops) | {center}))
            reached, _ = graph.paths(origin, nodes, float("inf"))
            self.assertEqual(set(reached), nodes)
            self.assertIsNone(db.execute("SELECT a,b FROM arcs EXCEPT SELECT b,a FROM arcs").fetchone())

    def test_refuses_invalid_fixture_and_never_overwrites_an_existing_file(self):
        for sites in (SITES.replace("135.002\t34", "135.002\t"), SITES.replace("135.003", "nan"),
                      SITES.replace("office\t135", "office\t134"), "\n".join(SITES.splitlines()[:2])):
            with self.subTest(sites=sites), self.assertRaises(ValueError):
                self.places.write_text(sites, encoding="utf-8")
                smoke_map.build(self.path, (135, 34), 25, self.places)
            self.assertFalse(self.path.exists())
        self.places.write_text(SITES, encoding="utf-8")
        self.path.write_bytes(b"reserved")
        with self.assertRaises(FileExistsError):
            smoke_map.build(self.path, (135, 34), 25, self.places)
        self.assertEqual(self.path.read_bytes(), b"reserved")


if __name__ == "__main__":
    unittest.main()
