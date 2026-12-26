"""Exercise handbook rollover without a real tag, a remote repository or a published site."""
from contextlib import redirect_stdout
from hashlib import sha1, sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
try:
    from scripts.development.manual_site import freeze
finally:
    sys.path.remove(str(ROOT))


class ManualArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = base = Path(tmp.name)
        self.records = [{"tag": f"v1.0.{i}", "id": i + 1, "published": "2026-01-01T00:00:00Z"} for i in range(3)]
        self.refs = {f"refs/tags/v1.0.{i}": str(i + 1) * 40 for i in range(3)}
        self.refs["refs/tags/v1.0.0^{}"] = "e" * 40
        self.log = base / "CHANGELOG.md"
        self.log.write_text("".join(f"## [1.0.{i}] — fixture\n" for i in (3, 2, 1, 0)))
        self.art = base / "artwork.json"
        self.art.write_text("[]\n")
        self.index = base / "editions.json"
        self.text = base / "passages.json"
        source = "docs/screenshots/careboard/today.png"
        self.png = (ROOT / source).read_bytes()  # The same synthetic, reviewed image as the current book.
        self.inventory = "scripts/development/manual_site/screens.json"
        self.pins = {"today": ["画面例", "today", "1.0.1", sha256(self.png).hexdigest()]}
        self.blobs = {}
        self.modern = {source: self.png, "docs/guides/manual/today.md": b"# Today\n", "README.md": b"# Not a chapter\n"}
        self.enterContext(patch.multiple(freeze, ROOT=base, INDEX=self.index, TEXT=self.text, PLATES=self.art,
                                         ART=base / "artwork", git=self.read_git))

    def read_git(self, command, *args):
        if command == "rev-parse":
            ref = args[0]
            return (self.refs[ref] + "\n" + self.refs.get(ref + "^{}", self.refs[ref]) + "\n").encode()
        if command == "cat-file":
            return self.blobs[args[1]]
        self.assertEqual(command, "ls-tree")
        docs = ({"README.md": b"# Early\n"} if args[1] == "e" * 40
                else {**self.modern, self.inventory: json.dumps(self.pins).encode()})
        tree = []
        for name, content in docs.items():
            oid = sha1(f"blob {len(content)}\0".encode() + content, usedforsecurity=False).hexdigest()
            self.blobs[oid] = content
            tree.append(f"100644 blob {oid}\t{name}")
        return "\n".join(tree).encode()

    def generate(self, *, write=True):
        releases, refs = self.root / "public.json", self.root / "tags.tsv"
        releases.write_text(json.dumps(self.records))
        refs.write_text("".join(f"{oid}\t{tag}\n" for tag, oid in self.refs.items()))
        argv = ["freeze", "--releases", str(releases), "--refs", str(refs)]
        with patch.object(sys, "argv", argv + (["--write"] if write else [])), redirect_stdout(io.StringIO()):
            freeze.main()

    def test_rollover_keeps_historical_text_and_shares_only_identical_images(self):
        self.generate()
        self.generate(write=False)
        old, one, two = json.loads(self.index.read_bytes())
        self.assertEqual(old["commit"], "e" * 40)
        self.assertEqual(list(old["documents"]), ["README.md"])
        self.assertEqual(one["documents"], two["documents"])
        self.assertEqual(list(one["documents"]), ["docs/guides/manual/today.md"])
        self.assertEqual(len(json.loads(self.text.read_bytes())["documents"]), 2)
        plate, = json.loads(self.art.read_bytes())
        self.assertEqual(plate["tags"], ["v1.0.1", "v1.0.2"])
        self.assertEqual((self.root / "artwork" / plate["file"]).read_bytes(), freeze.public_image(self.png))
        self.text.write_text("changed")
        with self.assertRaisesRegex(ValueError, "out of date"):
            self.generate(write=False)
        self.assertEqual(self.text.read_text(), "changed")

    def test_full_volume_closes_at_a_version_boundary_and_stays_byte_identical(self):
        # Each of our two different documents fits separately, but they cannot share a volume.
        original = self.log.read_bytes()
        self.log.write_text("## [1.0.1] — fixture\n## [1.0.0] — fixture\n")
        with patch.object(self, "records", self.records[:1]):
            self.generate()
        first = self.text.read_bytes()
        self.log.write_bytes(original)
        with patch.object(freeze, "MAX_VOLUME", len(first)):
            self.generate()
            self.generate(write=False)
            self.assertEqual(self.text.read_bytes(), first)
            old, one, two = json.loads(self.index.read_bytes())
            self.assertNotIn("startsVolume", old)
            self.assertIs(one["startsVolume"], True)
            self.assertNotIn("startsVolume", two)
            second = self.root / "passages-v1.0.1.json"
            self.assertEqual(list(self.root.glob("passages-*.json")), [second])
            for file, book in ((self.text, old), (second, one)):
                self.assertLessEqual(file.stat().st_size, len(first))
                self.assertEqual(list(json.loads(file.read_bytes())["documents"]), list(book["documents"].values()))
            second.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "out of date"):
                self.generate(write=False)
            self.generate()
            self.assertEqual(self.text.read_bytes(), first)
            self.generate(write=False)

    def test_one_oversized_edition_stops_before_writing(self):
        with patch.object(freeze, "MAX_VOLUME", 30), self.assertRaisesRegex(ValueError, "volume limit"):
            self.generate()
        self.assertFalse(self.index.exists())
        self.assertFalse(self.text.exists())

    def test_unpublished_ambiguous_and_moved_editions_stop_before_writing(self):
        for releases in (self.records[:-1], self.records + [self.records[0]],
                         [dict(self.records[0], draft=True), *self.records[1:]]):
            with patch.object(self, "records", releases), self.assertRaises(ValueError):
                self.generate()
        self.assertFalse(self.index.exists())
        self.generate()
        snapshot = self.index.read_bytes()
        self.refs["refs/tags/v1.0.2"] = "a" * 40
        with self.assertRaisesRegex(ValueError, "archived edition changed"):
            self.generate()
        self.assertEqual(self.index.read_bytes(), snapshot)

    def test_unreviewed_pictures_are_not_copied(self):
        self.pins["today"][-1] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Unverified screen"):
            self.generate()
        self.assertFalse(self.index.exists())
        self.assertFalse((self.root / "artwork").exists())
