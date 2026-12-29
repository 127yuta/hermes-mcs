"""Addresses, records and cache rules of the published demo, using only synthetic parts."""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest

spec = importlib.util.spec_from_file_location("careboard_fixture", Path(__file__).with_name("careboard_fixture.py"))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
layout = fixture.site_layout
variant_spec = importlib.util.spec_from_file_location(
    "site_variant", Path(layout.__file__).with_name("site_variant.py"))
site_variant = importlib.util.module_from_spec(variant_spec)
variant_spec.loader.exec_module(site_variant)


def addresses(site):
    return {name.split("/")[1]: re.search("[0-9a-f]{64}", name)[0] for name in site if name.startswith("assets/")}


def rules(site):
    blocks, rule = {}, None
    for line in site["_headers"].decode().splitlines():
        if line.startswith("  "):
            blocks[rule].append(line.strip())
        else:
            rule = line
            blocks[rule] = []
    return blocks


class SiteLayoutTest(unittest.TestCase):
    def setUp(self):
        self.parts = fixture.site_parts()
        self.site = layout.render(self.parts)

    def version(self, site=None):
        return json.loads((site or self.site)["version.json"])

    def test_records_describe_every_file_by_its_content(self):
        version = self.version()
        manifest = json.loads(self.site[version["manifest"]])
        self.assertEqual(manifest["format"], "site-v2")
        self.assertEqual(manifest["map"], self.parts.region)
        self.assertEqual({*manifest["assets"], *version["files"], version["manifest"], "version.json"}, set(self.site))
        for name, entry in manifest["assets"].items():
            self.assertEqual((entry["sha256"], entry["bytes"]), (layout.digest(self.site[name]), len(self.site[name])))
        for name, digest in version["files"].items():
            self.assertEqual(digest, layout.digest(self.site[name]))
        for role in ("office", "seed", "map"):
            name, = (name for name, entry in manifest["assets"].items() if entry["role"] == role)
            self.assertIn(manifest["assets"][name]["sha256"], name)
        self.assertEqual(manifest["assets"][next(n for n in manifest["assets"] if n.endswith(".wasm"))]["type"],
                         "application/wasm")

    def test_the_page_names_only_relative_addresses_of_this_site(self):
        page = self.site["index.html"].decode()
        self.assertNotIn(layout.UNPLACED + "/", "".join(re.findall(r'assets/[^"]*', page)))
        for value in re.findall(r'(?:src|href|data-worker|data-manifest)="([^"#]+)"', page):
            self.assertIn(value, self.site)

    def test_reading_a_written_site_returns_the_same_parts_and_bytes(self):
        with TemporaryDirectory() as folder:
            output = Path(folder) / "new/site"
            layout.assemble(self.parts, output)
            written = {p.relative_to(output).as_posix(): p.read_bytes() for p in output.rglob("*") if p.is_file()}
            self.assertEqual(written, self.site)
            self.assertEqual(layout.read(output), self.parts)
            with self.assertRaises(FileExistsError):
                layout.assemble(self.parts, output)

    def test_release_labels_and_input_order_do_not_move_any_asset(self):
        self.parts.release |= {"tag": "HEAD", "commit": "d" * 40}
        self.parts.folders = {role: dict(reversed(files.items())) for role, files in reversed(self.parts.folders.items())}
        other = layout.render(self.parts)
        self.assertEqual({k: v for k, v in other.items() if k != "version.json"},
                         {k: v for k, v in self.site.items() if k != "version.json"})
        self.assertEqual(layout.site_digest(self.version(other)), layout.site_digest(self.version()))
        self.parts.page += b"<!-- changed -->"
        self.assertNotEqual(layout.site_digest(self.version(layout.render(self.parts))), layout.site_digest(self.version()))

    def test_only_existing_files_at_content_addresses_are_kept_for_a_year(self):
        found = rules(self.site)
        expected = {"/*", "/", *("/" + name for name in self.site if name not in {"index.html", "_headers"})}
        self.assertEqual(set(found), expected)
        for rule, lines in found.items():
            cache = [line for line in lines if line.startswith("Cache-Control")]
            if rule == "/*":
                self.assertEqual(cache, [])
            elif rule.startswith("/assets/"):
                self.assertEqual(cache, ["Cache-Control: public, max-age=31536000, immutable"], rule)
            else:
                extra = ", no-transform" if rule == "/" else ""
                self.assertEqual(cache, ["Cache-Control: public, max-age=0, must-revalidate" + extra], rule)
            if rule.startswith("/assets/worker/"):
                self.assertLess(lines.index("! Content-Security-Policy"),
                                next(i for i, line in enumerate(lines) if "wasm-unsafe-eval" in line))

    def test_header_rules_stop_at_the_limits_of_the_host(self):
        paths = [f"assets/ui/{'0' * 64}/{n}.js" for n in range(97)]
        self.assertEqual(sum(not line.startswith(" ") for line in layout.headers(paths).decode().splitlines()), 100)
        with self.assertRaisesRegex(layout.LayoutError, "headers_limit"):
            layout.headers(paths, top=["NOTICE.txt"])
        with self.assertRaisesRegex(layout.LayoutError, "headers_limit"):
            layout.headers([*paths, f"assets/ui/{'0' * 64}/extra.js"])
        long = f"assets/office/{'a' * (2000 - len('/assets/office/'))}"
        layout.headers([long])
        with self.assertRaisesRegex(layout.LayoutError, "headers_limit"):
            layout.headers([long + "a"])

    def test_unexpected_parts_cannot_be_placed(self):
        def release(**values):
            return lambda parts: parts.release.update(values)

        def top(name):
            return lambda parts: parts.top.update({name: b"1"})

        for damage in (lambda parts: parts.folders["shell"].update({"other.js": b"1"}),
                       lambda parts: parts.folders["worker"].pop("worker.js"),
                       lambda parts: parts.files.pop("seed"), lambda parts: parts.top.pop("NOTICE.txt"),
                       release(tag="v1"), release(commit="a"), release(ci_only="other"), release(note="x"),
                       release(generator={"commit": "a" * 40}),
                       top("index.html"), top("Version.json"), top("_headers"), top("_redirects"), top("assets/a.png"),
                       top(".hidden"), top("../a.png")):
            parts = fixture.site_parts()
            damage(parts)
            with self.assertRaises(layout.LayoutError):
                layout.render(parts)

    def test_each_variant_moves_only_its_own_asset(self):
        before = addresses(self.site)
        with TemporaryDirectory() as folder:
            source = Path(folder) / "site"
            layout.assemble(self.parts, source)
            for kind, roles in {"ui": {"ui"}, "python": {"office"}, "seed": {"seed"}, "map": {"map"},
                                "runtime": {"runtime"}, "tag": set()}.items():
                with self.subTest(kind=kind):
                    output = Path(folder) / kind
                    site_variant.main([str(source), str(output), "--change", kind])
                    site = layout.render(layout.read(output))
                    after = addresses(site)
                    self.assertEqual({r for r in before if before[r] != after[r]}, roles | ({"manifest"} if roles else set()))
                    self.assertEqual(self.version(site)["ci_only"], "variant")
                    self.assertNotEqual(layout.site_digest(self.version(site)), layout.site_digest(self.version()))


class GeneratorInputsTest(unittest.TestCase):
    def test_only_files_that_shape_the_site_change_the_summary(self):
        demo = "scripts/development/careboard_demo/"
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                                                "-c", "commit.gpgsign=false", *args], cwd=root, text=True).strip()

            def commit(name, text):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                git("add", "-A")
                git("commit", "-qm", "synthetic")
                return layout.generator_inputs(root, git("rev-parse", "HEAD"))

            git("init", "-q")
            last = commit(demo + "build.py", "1")
            for name in ("README.md", "smoke.mjs", "http_check.mjs", "ci_run.py", "measure_server.mjs", "worker.test.mjs",
                         "acceptance.py", "site_variant.py", "cloudflare/site.json", "cloudflare/deploy.py"):
                self.assertEqual(commit(demo + name, "2"), last, name)
            self.assertEqual(commit("mcs/other.py", "2"), last)
            for name in (demo + "build.py", demo + "worker.js", demo + "licenses/a.txt", demo + "cloudflare/cloudflare.config.ts",
                         "ci/local_chat_script_manifest.py"):
                current = commit(name, "3")
                self.assertNotEqual(current, last, name)
                last = current


if __name__ == "__main__":
    unittest.main()
