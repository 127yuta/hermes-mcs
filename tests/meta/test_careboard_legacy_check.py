"""The old Pages links must serve the archived files. All network answers and payloads are synthetic."""
from contextlib import redirect_stdout
import gzip
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
try:
    from scripts.development.careboard_demo.cloudflare import legacy_check as legacy
finally:
    sys.path.pop(0)

PAGES = "https://127yuta.github.io/hermes-mcs/"
ROAD = "kitakyushu.sqlite.gz"
CURRENT = "https://demo.example.invalid/"
GUIDE = (f'<meta name="referrer" content="no-referrer"><p><a href="{CURRENT}">Demo</a></p>'
         f'<a href="{ROAD}">Map</a><a href="./NOTICE.txt">Sources</a>')


class LegacyCheckTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        raw = b"fictional roads" * 80
        packed = gzip.compress(raw, mtime=0)
        digest = legacy.site_layout.digest
        self.version = {"tag": "v1.5.1", "commit": "a" * 40, "bundle": {"format": "office-v1"},
                        "map": {"edition": "2026-10-20", "center": [130.8, 33.8], "radius": 25, "lines": 12, "arcs": 24,
                                "bytes": len(raw), "digest": digest(raw), "format": "gzip",
                                "compressed_bytes": len(packed), "compressed_sha256": digest(packed)}}
        self.replies = {
            "": (200, {"content-type": "text/html; charset=utf-8"}, GUIDE.encode()),
            ROAD: (200, {"content-type": "application/gzip"}, packed),
            "NOTICE.txt": (200, {"content-type": "text/plain"}, b"OpenStreetMap ODbL kitakyushu.sqlite.gz version.json"),
        }
        self.write_version()
        for name in (ROAD, "NOTICE.txt"):
            (self.root / name).write_bytes(self.replies[name][2])
        self.calls = []
        self.settings = self.enterContext(patch.object(legacy.deploy, "settings", return_value={
            "worker": legacy.deploy.LAUNCH_WORKER, "url": CURRENT}))

    def write_version(self):
        raw = json.dumps(self.version).encode()
        (self.root / "version.json").write_bytes(raw)
        self.replies["version.json"] = (200, {"content-type": "application/json"}, raw)

    def fetch(self, url):
        self.calls.append(url)
        self.assertIn(url, [PAGES, PAGES + "version.json", PAGES + ROAD, PAGES + "NOTICE.txt"])
        answer = self.replies[url.removeprefix(PAGES)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def check(self):
        return legacy.check(self.root, fetch=self.fetch)

    def test_fixed_addresses_and_both_flat_pages_formats(self):
        result = self.check()
        self.assertEqual(result["state"], "passed")
        self.assertEqual(result["reference"][ROAD], self.version["map"]["compressed_sha256"])
        self.assertCountEqual(self.calls, [PAGES, PAGES + "version.json", PAGES + ROAD, PAGES + "NOTICE.txt"])
        del self.version["bundle"]
        for field in ("format", "compressed_bytes", "compressed_sha256"):
            del self.version["map"][field]
        self.write_version()
        self.assertEqual(self.check()["state"], "passed")
        self.version["map"]["digest"] = "b" * 64
        self.write_version()
        self.assertEqual(self.check()["unknown"], ["archive_invalid"])

    def test_no_automatic_navigation_user_input_or_referrer_forwarding(self):
        for text in (
            GUIDE.replace(CURRENT, CURRENT + "?q=synthetic"), GUIDE.replace(CURRENT, CURRENT + "#synthetic"),
            GUIDE.replace(CURRENT, "https://other.invalid/"), GUIDE.replace("no-referrer", "unsafe-url"),
            GUIDE.replace("Map", ""), GUIDE.replace("Sources", ""),
            GUIDE.replace("Demo", ""), GUIDE.replace(ROAD, CURRENT + ROAD), GUIDE.replace("./NOTICE.txt", "//other.invalid/"),
            '<meta http-equiv="refresh" content="0">' + GUIDE, GUIDE + '<script>location.reload()</script>',
            GUIDE + '<form><input></form>', GUIDE.replace("<p>", '<p onclick="go()">'), GUIDE + '<base href="/">',
        ):
            with self.subTest(text=text):
                self.replies[""] = 200, {"content-type": "text/html"}, text.encode()
                self.assertEqual(self.check()["failures"], ["guide"])
        self.replies[""] = 200, {"content-type": "text/html", "refresh": "0"}, GUIDE.encode()
        self.assertEqual(self.check()["failures"], ["guide"])

    def test_no_substitution_by_a_newer_release_redirect_or_html_fallback(self):
        for name, (status, headers, body) in list(self.replies.items()):
            for changed in ((307, {"location": CURRENT}, b""), (404, {}, b""), (200, headers, b"other release"),
                            (200, {"content-type": "text/html"}, b"<html>demo</html>")):
                with self.subTest(name=name, status=changed[0]):
                    self.replies[name] = changed
                    result = self.check()
                    self.assertEqual([result["state"], result["failures"]], ["failed", [name or "guide"]])
            self.replies[name] = status, headers, body
        self.replies[ROAD][1]["content-encoding"] = "gzip"
        self.assertEqual(self.check()["failures"], [ROAD])

    def test_reference_must_be_a_known_public_distribution_before_any_request(self):
        for change in ({"ci_only": "synthetic_roads"}, {"tag": "HEAD"}, {"format": "site-v2"},
                       {"map": {**self.version["map"], "format": "parts"}},
                       {"map": {**self.version["map"], "compressed_sha256": "f" * 64}}):
            with patch.dict(self.version, change):
                self.write_version()
                self.assertEqual(self.check()["unknown"], ["archive_invalid"])
        self.write_version()
        self.settings.return_value = {"worker": "other-preview", "url": CURRENT}
        self.assertEqual(self.check()["unknown"], ["site_settings"])
        notice = self.root / "NOTICE.txt"
        notice.unlink()
        self.assertEqual(self.check()["unknown"], ["archive_missing"])
        notice.symlink_to(self.root / "version.json")
        self.assertEqual(self.check()["unknown"], ["archive_invalid"])
        self.assertEqual(self.calls, [])

    def test_temporary_refusal_stays_unknown_and_does_not_hide_a_broken_direct_link(self):
        self.replies[""] = OSError("synthetic-private")
        self.replies["version.json"] = 403, {}, b"synthetic-private"
        self.replies[ROAD] = 503, {}, b"synthetic-private"
        with patch.object(legacy.deploy, "_fetch", self.fetch), redirect_stdout(StringIO()) as output:
            self.assertEqual(legacy.main(["--archive", str(self.root)]), 75)
        self.assertNotIn("synthetic-private", output.getvalue())
        self.assertNotIn("https://", output.getvalue())
        self.assertCountEqual(json.loads(output.getvalue())["unknown"], ["guide", "version.json", ROAD])
        self.replies["NOTICE.txt"] = 404, {}, b""
        result = self.check()
        self.assertEqual([result["state"], result["failures"]], ["failed", ["NOTICE.txt"]])


class OfficialLinksTest(unittest.TestCase):
    def test_current_readmes_link_to_the_public_demo_in_site_settings(self):
        public = legacy.deploy.settings()
        self.assertEqual(public["worker"], legacy.deploy.LAUNCH_WORKER)
        for name in ("README.md", "scripts/development/careboard_demo/README.md", "docs/guides/manual/README.md"):
            with self.subTest(name=name):
                text = (REPO / name).read_text(encoding="utf-8")
                self.assertIn("](" + public["url"] + ")", text)


if __name__ == "__main__":
    unittest.main()
