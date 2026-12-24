"""Exercise resident UI packaging with synthetic releases, no browser or service."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/development/careboard_demo/ui_assets.py"
SPEC = importlib.util.spec_from_file_location("careboard_ui_assets", SCRIPT)
ui = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ui)

TITLE = "<TITLE>更新された画面名</TITLE>"
WORKSPACE = """<script defer data-a=">" src='./workspace.js?v=2'></script>"""
HEADER = "<header class='top' id='site-header'>"
PAGE = f"""<!doctype html>
<html><head><!-- <title>not this</title> -->{TITLE}
<link rel=stylesheet href="workspace.css">{WORKSPACE}</head>
<body><svg><title>図</title><use href="#item"/></svg>{HEADER}本文</header></body></html>"""


class ResidentAssets(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.resident = {
            "": (PAGE.encode(),), "workspace.css": (b"body{}",), "workspace.js": (b"boot();",),
            "private.js": (b"not public",),
        }
        self.assets = SimpleNamespace(
            ASSETS=self.root, FILES={}, BUNDLES={"workspace.js": "text/javascript; charset=utf-8",
                                                 "workspace.css": "text/css; charset=utf-8"},
            resident_page=lambda: self.resident,
        )

    def add(self, name, content, mime):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self.assets.FILES[name] = (name, mime)
        return path

    def image(self, name):
        self.resident[""] = (PAGE.replace("</body>", f'<img src="{name}"></body>').encode(),)

    def test_follows_only_reachable_public_bytes_and_keeps_paths_and_types(self):
        self.resident[""] = (PAGE.replace("</head>", """
          <link href='theme/dark.css' rel='stylesheet'><script defer src=feature.js></script>
          <style>.badge { background: url(img/icon.png#v) }</style></head>""").encode(),)
        self.resident["workspace.js"] = (b"""// img.src = 'missing.png'
          img.src = 'mcs-reactions.png'; image.src = objectURL;
          addModule(new URL("visit_audio.js", document.baseURI));""",)
        self.add("mcs-reactions.png", b"reaction", "image/png")
        self.add("visit_audio.js", b"worklet();", "text/javascript")
        self.add("feature.js", b'import "./part.mjs"; import("./part.mjs");', "text/javascript")
        self.add("part.mjs", b'export { f } from "./feature.js";', "text/javascript")
        self.add("theme/dark.css", b'''@import /* shared */ "small.css"; /*url(invalid)*/
            p{content:"url(unused.png)";background:url('../img/icon.png?x=1')}''', "text/css")
        self.add("theme/small.css", b"@import url(dark.css); a{src:url(brand.woff2)}", "text/css")
        self.add("theme/brand.woff2", b"font", "font/woff2")
        self.add("img/icon.png", b"icon", "image/png")
        self.add("unused.css", b".unused{}", "text/css")
        self.add("developer.js", b"dev();", "text/javascript")
        page, files, types = ui.collect(self.assets)
        self.assertEqual(page.encode(), self.resident[""][0])
        self.assertEqual(set(files), set(types))
        self.assertEqual(types, {
            "workspace.css": "text/css", "workspace.js": "text/javascript",
            "feature.js": "text/javascript", "part.mjs": "text/javascript", "visit_audio.js": "text/javascript",
            "theme/dark.css": "text/css", "theme/small.css": "text/css", "theme/brand.woff2": "font/woff2",
            "img/icon.png": "image/png", "mcs-reactions.png": "image/png",
        })
        self.assertEqual(files["workspace.js"], self.resident["workspace.js"][0])
        self.assertEqual(files["img/icon.png"], b"icon")

    def test_rejects_unknown_private_mismatched_and_reserved_assets(self):
        (self.root / "unlisted.png").write_bytes(b"unlisted")
        self.add("developer.js", b"dev();", "text/javascript")
        self.add("demo.svg", b"reserved", "image/svg+xml")
        self.add("wrong.png", b"wrong", "text/css")
        self.add("other.js", b"other();", "text/javascript")
        self.assets.PAGE_SCRIPTS = {"other.html": (("other.js", "other.js"),)}
        for name in ("private.js", "unlisted.png", "missing.png", "wrong.png", "developer.js", "other.js",
                     "demo.svg", "index.html", "/local.css", "../escape.png", "%2e%2e/a.png", "a\\b.png",
                     "https://example.invalid/i", "//example.invalid/i", "javascript:void(0)"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.image(name)
                ui.collect(self.assets, reserved=("DEMO.svg",))

    def test_rejects_collisions_and_undeclared_bundle(self):
        self.assets.FILES["workspace.js"] = ("workspace.js", "text/javascript")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ui.collect(self.assets)
        self.assets.FILES.clear()
        del self.assets.BUNDLES["workspace.js"]
        with self.assertRaisesRegex(ValueError, "unresolved"):
            ui.collect(self.assets)

    def test_a_private_page_script_cannot_be_published_under_a_new_alias(self):
        self.assets.PAGE_SCRIPTS = {"other.html": (("common.js", "shared.js"), ("other.js", "own.js"))}
        self.add("shared.js", b"common();", "text/javascript")
        self.add("own.js", b"exclusive();", "text/javascript")
        self.resident["workspace.js"] = (b'import "./new.js";',)
        self.assets.FILES["new.js"] = ("own.js", "text/javascript")
        with self.assertRaisesRegex(ValueError, "backing"):
            ui.collect(self.assets)
        self.assets.FILES["new.js"] = ("shared.js", "text/javascript")
        self.assertEqual(ui.collect(self.assets)[1]["new.js"], b"common();")
        (self.root / "index.html").write_text(PAGE, encoding="utf-8")
        self.assets._SCRIPTS = ("own.js",)
        self.assets.resident_page = lambda: self.fail("private input was passed to the bundler")
        with self.assertRaisesRegex(ValueError, "non-public"):
            ui.collect(self.assets)

    def test_file_cannot_be_a_directory_or_hide_another_file(self):
        self.image("demo.js/icon.png")
        self.add("demo.js/icon.png", b"image", "image/png")
        with self.assertRaisesRegex(ValueError, "reserved"):
            ui.collect(self.assets, reserved=("demo.js",))

    def test_module_and_document_relative_urls_have_different_bases(self):
        code = b"""import './sub.js'; new URL('logo.png', import.meta.url);
            new URL('worklet.js', document.baseURI); image.src = 'image.png';"""
        self.assertEqual(ui.references("lib/main.js", code),
                         {"lib/sub.js", "lib/logo.png", "worklet.js", "image.png"})
        self.assertEqual(ui.references("img/icon.svg", b'<svg><image href="a.png"/></svg>'), {"img/a.png"})

    def test_el_rest_attributes_setattribute_and_literal_workers_are_dependencies(self):
        self.resident["workspace.js"] = (b"""// new Worker("ignored.js");
            const documentation = "new Worker(`fiction.js`)";
            const meta = {src: "not-an-element.png"};
            el('img', null, '', {src:'badge.png'});
            el('img', title(name, 2), '', {alt: title}, [{ 'src': 'wrapped.png' }]);
            el('img', {src:'not-attributes.png'}, '', options({ src:'not-attributes.png' }));
            img.setAttribute('src','set.png'); image.src = objectURL;
            new Worker(`worker2.js`);""",)
        for name in ("badge.png", "wrapped.png", "set.png"):
            self.add(name, b"image", "image/png")
        self.add("worker2.js", b"self.postMessage('ok')", "text/javascript")
        _, files, _ = ui.collect(self.assets)
        self.assertEqual(set(files), {"workspace.js", "workspace.css", "badge.png", "wrapped.png", "set.png",
                                      "worker2.js"})
        del self.assets.FILES["worker2.js"]
        with self.assertRaisesRegex(ValueError, "unresolved"):
            ui.collect(self.assets)

    def test_workers_and_dynamic_modules_require_resolvable_script_urls(self):
        valid = b"""new Worker(new URL('worker.js', import.meta.url), {type:'module'});
            const image = el("img", null, `photo-turn-${orientation}`, {alt: row.title});
            image.src = url; use.setAttribute("href", "#i-" + name);
            await audioWithin(prep.context.audioWorklet.addModule(new URL("audio.js", document.baseURI)));
            import(`./sub.js`); importScripts("a.js", "b.js");"""
        self.assertEqual(ui.references("lib/ui.js", valid),
                         {"lib/worker.js", "audio.js", "lib/sub.js", "lib/a.js", "lib/b.js"})
        for code in (b"new Worker(path)", b"new Worker('mod.js' + ext)", b"new Worker(`part-${n}.js`)",
                     b"new SharedWorker(new URL(name, document.baseURI))", b"new Worker('image.png')",
                     b"new Worker(new URL('worker.js', base))", b"worklet.addModule(script)",
                     b"import(`./part-${id}.js`)", b"import('part.js' + query)", b"importScripts('a.js', path)"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                ui.references("workspace.js", code)

    def test_symlinks_and_backing_path_escapes_cannot_supply_bytes(self):
        actual = self.add("img/icon.png", b"a", "image/png")
        (self.root / "dir").symlink_to(actual.parent, target_is_directory=True)
        (self.root / "link.png").symlink_to(actual)
        self.image("asset.png")
        for source in ("dir/icon.png", "link.png", "../file.png", str(actual), "admin/icon.png"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.assets.FILES["asset.png"] = (source, "image/png")
                ui.collect(self.assets)
        self.assets._SCRIPTS = ("link.js",)
        (self.root / "index.html").write_text(PAGE, encoding="utf-8")
        (self.root / "link.js").symlink_to(actual)
        self.assets.resident_page = lambda: self.fail("read before validating bundle inputs")
        with self.assertRaisesRegex(ValueError, "symlink"):
            ui.collect(self.assets)

    def test_unresolved_nested_reference_fails_closed(self):
        for name, data in (("workspace.js", b"import(moduleName);"), ("workspace.css", b"p{src:url(missing.woff)}")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.resident[name] = (data,)
                ui.collect(self.assets)
            self.resident[name] = (b"/* ok */",)

    def test_structural_render_preserves_original_ui_and_policy(self):
        policy = "default-src 'none'; connect-src 'none'"
        output = ui.render(PAGE, version="v1.5.1", demo="<p>案内</p>", policy=policy)
        self.assertIn(f'content="{policy}"', output)
        self.assertIn("<title>ケアボードを試す | v1.5.1</title>", output)
        self.assertIn("<title>図</title>", output)
        self.assertIn(HEADER + "\n<p>案内</p>本文", output)
        self.assertLess(output.index("Content-Security-Policy"), output.index("demo.js"))
        self.assertLess(output.index("demo.js"), output.index(WORKSPACE))
        self.assertEqual(ui.references("index.html", output.encode()),
                         {"workspace.css", "workspace.js", "demo.svg", "demo.css", "demo.js"})

    def test_missing_or_ambiguous_anchors_stop_the_build(self):
        for anchor in (TITLE, WORKSPACE, HEADER):
            for count in (0, 2):
                with self.subTest(anchor=anchor, count=count), self.assertRaisesRegex(ValueError, "exactly one"):
                    ui.render(PAGE.replace(anchor, anchor * count), version="vX", demo="", policy="")

    def test_demo_script_precedes_every_executable_release_script(self):
        data = '<script type="application/json">{"foo": 1}</script>'
        for script in ('<script defer src="first.js"></script>', '<script type=module src="first.js"></script>'):
            for anchor in (TITLE, WORKSPACE):
                with self.subTest(script=script, anchor=anchor):
                    page = PAGE.replace(anchor, data + script + anchor)
                    output = ui.render(page, version="vX", demo="", policy="default-src 'none'")
                    self.assertLess(output.index("Content-Security-Policy"), output.index("demo.js"))
                    self.assertLess(output.index(data), output.index("demo.js"))
                    self.assertLess(output.index("demo.js"), output.index(script))
                    self.assertLess(output.index(script), output.index(WORKSPACE))
                    self.assertIn("first.js", ui.references("index.html", output.encode()))

    def test_out_of_order_or_inactive_script_is_rejected(self):
        for script in ('<script src="extra.js"></script>' + WORKSPACE,
                       WORKSPACE + '<script async defer src="extra.js"></script>',
                       '<script type=module async src="extra.js"></script>' + WORKSPACE,
                       '<script>start()</script>' + WORKSPACE,
                       WORKSPACE.replace("defer", "defer nomodule"),
                       WORKSPACE.replace("defer", "defer type=application/json"),
                       "<template>" + WORKSPACE + "</template>",
                       "<noscript>" + WORKSPACE + "</noscript>"):
            with self.subTest(script=script), self.assertRaises(ValueError):
                ui.render(PAGE.replace(WORKSPACE, script), version="vX", demo="", policy="")
        with self.assertRaisesRegex(ValueError, "first executable"):
            ui.references("index.html", (PAGE + '<script src="demo.js" defer></script>').encode())

    def test_template_images_are_kept_without_treating_templates_as_executable(self):
        template = '<template><script src="inactive.js"></script><img src="icon.png"></template>'
        page = PAGE.replace(WORKSPACE, template + WORKSPACE)
        output = ui.render(page, version="vX", demo="", policy="default-src 'none'")
        self.assertLess(output.index(template), output.index("demo.js"))
        refs = ui.references("index.html", output.encode())
        self.assertIn("icon.png", refs)
        self.assertNotIn("inactive.js", refs)

    def test_csp_precedes_resources_even_if_title_moves(self):
        moved = PAGE.replace(TITLE, "").replace(WORKSPACE, TITLE + WORKSPACE)
        output = ui.render(moved, version="vX", demo="", policy="default-src 'none'")
        self.assertLess(output.index("Content-Security-Policy"), output.index("workspace.css"))
        with self.assertRaisesRegex(ValueError, "after demo.js"):
            ui.render(PAGE.replace("defer", "async"), version="vX", demo="", policy="")


if __name__ == "__main__":
    unittest.main()
