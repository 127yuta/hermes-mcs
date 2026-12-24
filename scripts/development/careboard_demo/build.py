"""Build one static, self-contained care-board demo from the tracked files of a release."""
import argparse
import ast
from contextlib import contextmanager
import csv
import gzip
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from time import perf_counter
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PYODIDE = "314.0.8"
ENGINE = (f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz",
          "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb")
LICENSES = (
    (f"https://raw.githubusercontent.com/pyodide/pyodide/{PYODIDE}/LICENSE",
     "1f256ecad192880510e84ad60474eab7589218784b9a50bc7ceee34c2b91f1d5"),
    ("https://raw.githubusercontent.com/python/cpython/v3.14.2/LICENSE",
     "b0e25a78cffb43f4d92de8b61ccfa1f1f98ecbc22330b54b5251e7b6ba010231"),
)
TIMEZONE = ("https://files.pythonhosted.org/packages/c7/b0/003792df09decd6849a5e39c28b513c06e84436a54440380862b5aeff25d/"
            "tzdata-2025.3-py2.py3-none-any.whl",
            "06a47e5700f3081aab02b2e513160914ff0694bce9947d6b76ebd6bf57cfc5d1")
ENGINE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip")
SEED = "scripts/development/local_chat_demo.py"
RESOURCES = ("resources/rx-usage/usage.tsv", "resources/rx-products/exclusions.json")
ENTRY = ("browser.py", "scenarios.py")


class Timings:
    """Time only the innermost active phase, including the map reader's lazy download."""

    def __init__(self, args):
        self.seconds = dict.fromkeys(("git_archive", "source_editions", "source_download",
                                      "dependencies", "map_convert", "pack", "other"))
        self.cache = {"persistent": args.cache is not None, "hits": 0, "misses": 0}
        self.tag = None
        self.commit = self.generator_commit = self.failed_phase = self.pbf_bytes = None
        self.active = "other"
        self.started = self.last = perf_counter()

    def switch(self, phase):
        now = perf_counter()
        self.seconds[self.active] = (self.seconds[self.active] or 0) + (now - self.last)
        self.active, self.last = phase, now

    def report(self):
        self.switch("other")
        return {"schema": 1, "tag": self.tag, "commit": self.commit, "generator_commit": self.generator_commit,
                "status": "failed" if self.failed_phase else "success", "failed_phase": self.failed_phase,
                "cache": self.cache, "pbf_bytes": self.pbf_bytes, "seconds": {**self.seconds, "total": self.last - self.started}}


@contextmanager
def measure(timing, phase):
    if timing is None:
        yield
        return
    previous = timing.active
    timing.switch(phase)
    try:
        yield
    except BaseException:
        timing.failed_phase = timing.failed_phase or phase
        raise
    finally:
        timing.switch(previous)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def dependency(pin, cache, timing=None):
    url, digest = pin
    path = cache / digest
    cached = path.exists()
    if cached:
        raw = path.read_bytes()
    else:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with client.open(url, timeout=45) as response:
            raw = response.read(12 * 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"unexpected dependency digest: {url}")
    if timing:
        timing.cache["hits" if cached else "misses"] += 1
    if not path.exists():
        path.write_bytes(raw)
    return BytesIO(raw)


def release(root, tag, timing=None):
    """Only material from the pinned tree, never an installed checkout or private input."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+|HEAD", tag):
        raise ValueError("expected a stable version tag or HEAD for a local compatibility check")
    if timing:
        timing.tag = tag
    ref = "HEAD" if tag == "HEAD" else "refs/tags/" + tag
    sha = subprocess.check_output(["git", "rev-parse", "--verify", ref + "^{commit}"], cwd=REPO, text=True).strip()
    if timing:
        timing.commit = sha
    with measure(timing, "git_archive"):
        tar = subprocess.check_output(["git", "archive", "--format=tar", sha, "--",
                                       "mcs", "adapters/common", SEED, *RESOURCES], cwd=REPO)
        with tarfile.open(fileobj=BytesIO(tar)) as archive:
            archive.extractall(root, filter="data")
    return sha


def runtime_files(root):
    """Follow the release's flat imports, including imports deferred until a screen is opened."""
    import extract_llm_source_contract

    modules = {p.stem: p for p in (root / "mcs").rglob("*.py") if p.name != "__init__.py"}
    pending = [HERE / name for name in ENTRY]
    # These data dependencies include source files hashed at reader startup.
    pending.extend(Path(name) for name in extract_llm_source_contract._LOADED_SOURCE_PATHS.values())
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        if path.parent != HERE:
            yield path
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.ImportFrom):
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            pending.extend(modules[name] for name in names if name in modules)
    yield from (root / "mcs/homecare").rglob("*.sql")
    yield from (root / "adapters/common").glob("*.py")
    yield root / "mcs/views/local_chat/enroll.html"
    yield root / "mcs/extract/llm/extract_llm_historical_contracts.json"
    yield from (root / path for path in RESOURCES)


def snapshot_for_demo(folder):
    """Keep the chat examples but use a handover instead of the failed-download exercise."""
    import local_chat_demo as sample

    sample.create(folder)
    path = folder / "synthetic-ledger.db"
    ledger = sample.Ledger(str(path))
    try:
        latest = sample.Message(7, 101, None, 101, "訪問看護 デモ", "staff", "看護師", "合成デモ事業所",
                                "2026-11-18T13:30:00+09:00",
                                "本日の訪問記録です。体温36.6℃。食欲に変化はありません。<br>"
                                "お薬カレンダーに朝の薬が残っています。次の訪問で残薬の確認をお願いします。",
                                "full", False, 0, files_present=True)
        ledger.save_messages([latest])
        with ledger.db:
            summaries = {
                7: {"summary": "次の訪問で朝の薬の残りを確認してほしいとの依頼", "vitals": {"bt": 36.6},
                    "requests": [{"action": "残薬を確認する", "evidence": "次の訪問で残薬の確認をお願いします。"}]},
                8: {"summary": "薬の受け取り予定を確認"},
                9: {"summary": "来週のサービス予定を確認中"},
            }
            for mid, pid, digest in ledger.db.execute(
                    "SELECT message_id,project_id,content_hash FROM messages WHERE message_id IN (7,8,9)"):
                ledger.artifact_add_tx("canonical_projection", json.dumps(summaries[mid], ensure_ascii=False),
                                       project_id=pid, message_id=mid,
                                       meta={"hash": digest, sample.VERSION_KEY: sample.CURRENT_VERSION,
                                             "projection_version": sample.PROJECTION_VERSION})
        return sample.publish_snapshot(str(path), str(folder / "public"))
    finally:
        ledger.close()


def map_assets(root, output, timing=None):
    """Build a public Kyushu extract once per release, outside the browser."""
    import homecare_map_builder as builder
    import homecare_map_source as source

    with (HERE / "kitakyushu.tsv").open(encoding="utf-8") as data:
        office = next(row for row in csv.DictReader(data, delimiter="\t") if row["role"] == "office")
    center = (float(office["lon"]), float(office["lat"]))
    radius = 25

    def progress(stage, *, done=0, size=0):
        if stage == "verifying" or stage == "downloading" and done == size:
            print("Kitakyushu map:", stage, size, flush=True)

    def read_source(fetch, *args, delays):
        # The production reader closes partial downloads before it raises MapError.
        for attempt in range(len(delays) + 1):
            try:
                return fetch(*args)
            except source.MapError as error:
                cause = error.__cause__
                if (error.args != ("network",) or attempt == len(delays)
                        or isinstance(cause, ssl.SSLError) or isinstance(getattr(cause, "reason", None), ssl.SSLError)
                        or getattr(cause, "code", None) not in (None, 408, 500, 502, 503, 504)):
                    raise
                print("Kitakyushu map: temporary network failure, retrying in", delays[attempt], "s", flush=True)
                time.sleep(delays[attempt])

    with measure(timing, "source_editions"):
        regions, edition = read_source(source.editions, center, radius, progress, delays=(5, 15))
        if "kyushu" not in regions:
            raise ValueError("the office must be in the Kyushu extract")

    def load():
        # All demo sites are in Kitakyushu. The other shore of the strait is outside the demo.
        with measure(timing, "source_download"):
            downloaded = read_source(source.download, "kyushu", edition, root, progress, delays=(5,))
        with downloaded as stream:
            if timing:
                position = stream.tell()
                timing.pbf_bytes = stream.seek(0, os.SEEK_END)
                stream.seek(position)
            yield stream

    path = root / "kitakyushu.sqlite"
    lines, arcs = builder.build(path, center, radius, load, progress)
    if not arcs:
        raise ValueError("the published map must contain routable roads")
    return {"edition": edition, "center": center, "radius": radius, "lines": lines, "arcs": arcs,
            **compress_map(path, output / "kitakyushu.sqlite.gz")}


def compress_map(path, target):
    """Write one stable gzip and identify both the download and the restored database."""
    with path.open("rb") as raw, target.open("xb") as packed:
        digest = hashlib.file_digest(raw, "sha256").hexdigest()
        raw.seek(0)
        # A UI-only rebuild must not change the road asset's identity.
        with gzip.GzipFile(filename="", mode="wb", fileobj=packed, compresslevel=6, mtime=0) as compressed:
            shutil.copyfileobj(raw, compressed)
    with target.open("rb") as packed:
        compressed_digest = hashlib.file_digest(packed, "sha256").hexdigest()
    return {"format": "gzip", "compressed_bytes": target.stat().st_size, "compressed_sha256": compressed_digest,
            "bytes": path.stat().st_size, "digest": digest}


def pack(root, output, cache, timing=None):
    """Prepare synthetic data with the native publisher. Never give it an installed root."""
    private = root / "empty"
    private.mkdir(mode=0o700)
    os.environ.update(HOME=str(private), MCS_ROOT=str(private))
    sys.path[:0] = [str(root / "mcs"), str((root / SEED).parent)]
    snapshot = snapshot_for_demo(root / "fixture")
    if not snapshot or Path(snapshot).resolve() != (root / "fixture/public/ledger-snapshot.db").resolve():
        raise RuntimeError("the synthetic snapshot could not be published")
    import local_chat_assets

    def fetch(pin):
        with measure(timing, "dependencies"):
            return dependency(pin, cache, timing)

    with measure(timing, "map_convert"):
        region = map_assets(root, output, timing)
    with tarfile.open(fileobj=fetch(ENGINE)) as archive:
        for name in ENGINE_FILES:
            (output / name).write_bytes(archive.extractfile("package/" + name).read())
    notices = [(HERE / "NOTICE.txt").read_bytes(), *(fetch(pin).read() for pin in LICENSES)]
    (output / "NOTICE.txt").write_bytes(b"\n\n".join(notices))
    with zipfile.ZipFile(output / "office.zip", "w", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as bundle:
        for path in sorted(runtime_files(root)):
            bundle.write(path, path.relative_to(root))
        for name in (*ENTRY, "kitakyushu.tsv"):
            bundle.write(HERE / name, name)
        bundle.write(snapshot, "fictional.db")
        bundle.writestr("map.json", json.dumps(region))
        with zipfile.ZipFile(fetch(TIMEZONE)) as tz:
            for name in tz.namelist():
                if name in ("tzdata/__init__.py", "tzdata/zoneinfo/__init__.py", "tzdata/zoneinfo/Asia/__init__.py",
                            "tzdata/zoneinfo/Asia/Tokyo") or "/licenses/" in name:
                    bundle.writestr(name, tz.read(name))
    assets = local_chat_assets.resident_page()
    for name in ("workspace.js", "workspace.css"):
        (output / name).write_bytes(assets[name][0])
    shutil.copyfile(local_chat_assets.ASSETS / "mcs-reactions.png", output / "mcs-reactions.png")
    return assets[""][0].decode(), region


def insert(page, marker, replacement):
    if page.count(marker) != 1:
        raise ValueError(f"the release's UI changed at {marker!r}; inspect before publishing")
    return page.replace(marker, replacement, 1)


def render(page, output, version):
    for name in ("worker.js", "demo.js", "demo.css", "demo.svg"):
        shutil.copyfile(HERE / name, output / name)
    policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
              "font-src 'self'; worker-src 'self'; connect-src 'none'; object-src 'none'; "
              "base-uri 'none'; form-action 'none'")
    page = insert(page, "<title>ケアボード</title>", f"""<title>ケアボードを試す | {version}</title>
  <meta http-equiv="Content-Security-Policy" content="{policy}">
  <meta name="referrer" content="no-referrer">
  <meta name="description" content="患者の登録、処方の入力、訪問の準備を架空の事業所で試せます。アカウント登録は不要です。">
  <link rel="icon" type="image/svg+xml" href="demo.svg">""")
    js = '<script src="workspace.js" defer></script>'
    page = insert(page, js, '<link rel="stylesheet" href="demo.css">\n  <script src="demo.js" defer></script>\n  ' + js)
    header = '<header id="site-header">'
    demo = (HERE / "demo.html").read_text(encoding="utf-8").replace("{{version}}", version)
    page = insert(page, header, header + "\n" + demo)
    (output / "index.html").write_text(page, encoding="utf-8")


def build(args, output, timing=None):
    with tempfile.TemporaryDirectory(prefix="careboard-") as private:
        root = Path(private).resolve()
        cache = args.cache or root / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        sha = release(root, args.tag, timing)
        stage = root / "site"
        stage.mkdir()
        with measure(timing, "pack"):
            page, region = pack(root, stage, cache, timing)
            render(page, stage, args.tag)
            manifest = {"tag": args.tag, "commit": sha, "map": region}
            (stage / "version.json").write_text(json.dumps(manifest) + "\n")
            shutil.copytree(stage, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--timings", type=Path, help="write build measurements to a new JSON file outside the site")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.exists():
        parser.error("use a new output directory")
    if not args.timings:
        return build(args, output)
    if args.timings.resolve().is_relative_to(output):
        parser.error("keep --timings outside the output directory")
    with args.timings.open("x", encoding="utf-8") as report:
        timing = Timings(args)
        try:
            timing.generator_commit = subprocess.check_output(
                ["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=REPO, text=True).strip()
            build(args, output, timing)
        except BaseException:
            timing.failed_phase = timing.failed_phase or "other"
            raise
        finally:
            json.dump(timing.report(), report)
            report.write("\n")


if __name__ == "__main__":
    main()
