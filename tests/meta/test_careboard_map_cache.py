"""Converted-map cache tests using only small local fixtures and no database connection."""
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]):
    from scripts.development.careboard_demo import map_cache as cache

CENTER = (130.9, 33.9)
PIN = {"region": "kyushu", "edition": "2026-12-23", "sha256": "a" * 64, "bytes": 320488963}


def _archive(data):
    return {"compressed_bytes": len(data), "compressed_sha256": sha256(data).hexdigest()}


class MapCacheTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(cache.sqlite3, "connect", side_effect=AssertionError("opened a cached DB")))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for name in cache.SOURCES:
            source = self.root / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("# fixture\n", encoding="utf-8")
        self.identity = cache.key(self.root, CENTER, 25, PIN)
        self.directory, self.output, self.site = (self.root / part for part in ("cache", "output", "site"))
        self.output.mkdir()
        self.site.mkdir()
        self.entry = self.directory / self.identity
        self.manifest, self.road = self.entry / "map.json", self.entry / cache.ROAD
        raw = b"synthetic road" * 160000 + Random(0).randbytes(80000)  # several compressed and expanded chunks
        self.data = gzip.compress(raw, compresslevel=6, mtime=0)
        self.region = {"edition": PIN["edition"], "center": CENTER, "radius": 25, "lines": 100, "arcs": 42,
                       "digest": sha256(raw).hexdigest(), "bytes": len(raw), "format": "gzip", **_archive(self.data)}
        (self.output / cache.ROAD).write_bytes(self.data)

    def save(self):
        cache.save(self.directory, self.identity, self.output, self.region)

    def restore(self, identity=None, center=CENTER, radius=25, pin=PIN):
        return cache.restore(self.directory, identity or self.identity, self.site, center, radius, pin)

    def test_key_binds_pinned_input_converter_versions_and_region(self):
        self.assertRegex(self.identity, "^[0-9a-f]{64}$")
        self.assertEqual(cache.key(self.root, list(CENTER), 25, dict(reversed(PIN.items()))), self.identity)
        for change in ({"sha256": "c" * 64}, {"edition": "2026-12-22"}, {"bytes": 3}):
            self.assertNotEqual(cache.key(self.root, CENTER, 25, PIN | change), self.identity)
        self.assertNotEqual(cache.key(self.root, (130, 33), 25, PIN), self.identity)
        self.assertNotEqual(cache.key(self.root, CENTER, 10, PIN), self.identity)
        with patch.object(cache.sqlite3, "sqlite_version", "different"):
            self.assertNotEqual(cache.key(self.root, CENTER, 25, PIN), self.identity)
        for name in cache.SOURCES:
            path = self.root / name
            path.write_bytes(b"changed")
            self.assertNotEqual(cache.key(self.root, CENTER, 25, PIN), self.identity)
            path.write_bytes(b"# fixture\n")
        path.unlink()
        with self.assertRaises(ValueError):
            cache.key(self.root, CENTER, 25, PIN)

    def test_split_value_reader_is_part_of_the_converter_identity(self):
        reader = self.root / cache.VALUE_READER
        reader.write_bytes(b"# split reader")
        split = cache.key(self.root, CENTER, 25, PIN)
        self.assertNotEqual(split, self.identity)
        reader.write_bytes(b"# changed reader")
        self.assertNotEqual(cache.key(self.root, CENTER, 25, PIN), split)
        reader.unlink()
        self.assertEqual(cache.key(self.root, CENTER, 25, PIN), self.identity)

    def test_only_the_verified_file_is_published_and_never_overwritten(self):
        self.assertIsNone(self.restore())
        self.save()
        self.assertEqual({p.name for p in self.entry.iterdir()}, {"map.json", cache.ROAD})
        self.assertIsNone(self.restore(center=(134, 33)))
        self.assertIsNone(self.restore(radius=5))
        self.assertIsNone(self.restore(pin=PIN | {"edition": "2026-12-22"}))
        self.assertIsNone(self.restore(identity="../cache"))
        wrong = "f" * 64
        self.entry.rename(self.directory / wrong)
        self.assertIsNone(self.restore(identity=wrong))
        self.assertFalse(list(self.site.iterdir()))
        self.save()
        self.assertEqual(self.restore(), self.region)
        copy = self.site / cache.ROAD
        self.assertEqual(copy.read_bytes(), self.data)
        self.assertFalse(copy.samefile(self.road))
        copy.write_bytes(b"existing")
        self.assertIsNone(self.restore())
        self.assertEqual(copy.read_bytes(), b"existing")

    def test_rejects_truncation_trailing_bytes_and_second_member_even_with_matching_compressed_hash(self):
        self.save()
        for data in (self.data[:-1], self.data + b"\0", self.data + gzip.compress(b""), b"bad gzip"):
            self.road.write_bytes(data)
            self.manifest.write_bytes(cache._manifest(self.identity, self.region | _archive(data)))
            self.assertIsNone(self.restore())
        self.road.write_bytes(self.data)
        for change in ({"bytes": 32}, {"bytes": 2**32}, {"digest": "0" * 64}, {"compressed_bytes": 1},
                       {"compressed_sha256": "1" * 64}, {"arcs": 0}, {"format": "other"}):
            self.manifest.write_bytes(cache._manifest(self.identity, self.region | change))
            self.assertIsNone(self.restore())
        self.assertFalse(list(self.site.iterdir()))

    def test_bad_crc_neither_replaces_a_good_entry_nor_publishes_a_file(self):
        self.save()
        damaged = self.data[:-8] + bytes([self.data[-8] ^ 1]) + self.data[-7:]
        region = self.region | _archive(damaged)
        (self.output / cache.ROAD).write_bytes(damaged)
        cache.save(self.directory, self.identity, self.output, region)
        self.assertEqual(self.road.read_bytes(), self.data)
        self.assertEqual(self.manifest.read_bytes(), cache._manifest(self.identity, self.region))
        self.road.write_bytes(damaged)
        self.manifest.write_bytes(cache._manifest(self.identity, region))
        self.assertIsNone(self.restore())
        self.assertFalse(list(self.site.iterdir()))

    def test_partial_and_corrupt_entries_are_replaceable(self):
        self.save()
        manifest = json.loads(self.manifest.read_bytes())
        manifest["map"]["lines"] += 1
        for invalid in (b"{", b" " * 4097, cache._json(manifest)):
            self.manifest.write_bytes(invalid)
            self.assertIsNone(self.restore())
        self.manifest.unlink()
        self.assertIsNone(self.restore())
        self.save()
        self.road.unlink()
        self.road.symlink_to(self.output / cache.ROAD)
        self.assertIsNone(self.restore())
        self.save()
        os.link(self.road, self.root / "alias")
        self.assertIsNone(self.restore())
        self.save()
        (self.entry / "unexpected").write_bytes(b"partial")
        self.assertIsNone(self.restore())
        self.save()
        self.assertEqual(self.restore(), self.region)

    def test_large_road_bypasses_cache_without_changing_pages_output(self):
        cache.save(self.output / "cache", self.identity, self.output, self.region)
        self.assertFalse((self.output / "cache").exists())
        with patch.object(cache.inspect, "LIMIT_BYTES", len(self.data) - 1):
            self.save()
            self.assertFalse(self.entry.exists())
            self.assertEqual((self.output / cache.ROAD).read_bytes(), self.data)
        self.save()
        with patch.object(cache.inspect, "LIMIT_BYTES", len(self.data) - 1):
            self.assertIsNone(self.restore())
            self.assertFalse(list(self.site.iterdir()))


if __name__ == "__main__":
    unittest.main()
