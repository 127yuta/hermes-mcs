"""Build one static, self-contained care-board demo from the tracked files of a release."""
import argparse
from contextlib import contextmanager
import csv
import gzip
import hashlib
import inspect
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from time import perf_counter
import urllib.error
import urllib.request
import zipfile
import zlib

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
# -I does not put the script directory on the import path. Load only the trusted generator's helpers.
sys.path.insert(0, str(REPO))
try:
    from scripts.development.careboard_demo import (
        bundle_contract, favicon, inspect_artifact, map_cache, map_input, operations, python_assets, site_layout, smoke_map,
        synthetic_seed, ui_assets,
    )
finally:
    sys.path.pop(0)

PYODIDE = "314.0.8"
ENGINE = (f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz",
          "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb")
LICENSES = (
    (f"pyodide-{PYODIDE}.txt",
     "1f256ecad192880510e84ad60474eab7589218784b9a50bc7ceee34c2b91f1d5"),
    ("cpython-3.14.2.txt",
     "b0e25a78cffb43f4d92de8b61ccfa1f1f98ecbc22330b54b5251e7b6ba010231"),
)
TIMEZONE = ("https://files.pythonhosted.org/packages/c7/b0/003792df09decd6849a5e39c28b513c06e84436a54440380862b5aeff25d/"
            "tzdata-2025.3-py2.py3-none-any.whl",
            "06a47e5700f3081aab02b2e513160914ff0694bce9947d6b76ebd6bf57cfc5d1")
SEED = "scripts/development/local_chat_demo.py"
RESOURCES = ("resources/rx-usage/usage.tsv", "resources/rx-products/exclusions.json")
ENTRY = python_assets.ENTRIES


class Timings:
    """Time only the innermost active phase, including the map reader's lazy download."""

    def __init__(self, args):
        self.seconds = dict.fromkeys(("git_archive", "source_editions", "source_download",
                                      "dependencies", "map_convert", "pack", "other"))
        self.cache = {"persistent": args.cache is not None, "hits": 0, "misses": 0}
        self.map_input = "unused"
        self.map_cache = "disabled"
        self.map_error = None
        self.map_input_definition = None
        self.map_cache_key = self.map_workspace = self.map_input_cache = None
        self.map_network = "not_applicable"
        self.tag = self.operations = None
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
                "compression": {"python": platform.python_version(), "zlib": zlib.ZLIB_RUNTIME_VERSION},
                "status": "failed" if self.failed_phase else "success", "failed_phase": self.failed_phase,
                "cache": self.cache, "map_input": self.map_input, "map_cache": self.map_cache, "map_error": self.map_error,
                "map_input_definition": self.map_input_definition, "map_cache_key": self.map_cache_key,
                "map_workspace": self.map_workspace, "map_input_cache": self.map_input_cache,
                "map_network": self.map_network,
                "pbf_bytes": self.pbf_bytes, "operations": self.operations, "seconds": {**self.seconds, "total": self.last - self.started}}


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


def _verified(raw, pin):
    name, digest = pin
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"unexpected dependency digest: {name}")
    return raw


def dependency(pin, cache, timing=None):
    url, digest = pin
    path = cache / digest
    cached = path.exists()
    if cached:
        raw = path.read_bytes()
    else:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        try:
            with client.open(url, timeout=45) as response:
                raw = response.read(12 * 1024 * 1024)
        except urllib.error.HTTPError as error:
            error.close()
            raise
    _verified(raw, pin)
    if timing:
        timing.cache["hits" if cached else "misses"] += 1
    if not path.exists():
        path.write_bytes(raw)
    return BytesIO(raw)


def release(root, tag, timing=None, *, sources=None):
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
        files = sources or ("mcs", "adapters/common", SEED, *RESOURCES)
        tar = subprocess.check_output(["git", "archive", "--format=tar", sha, "--", *files], cwd=REPO)
        with tarfile.open(fileobj=BytesIO(tar)) as archive:
            if any(not (member.isdir() or member.isfile()) for member in archive):
                raise ValueError("git_archive: unexpected link or special file")
            archive.extractall(root, filter="data")
    return sha


def runtime_files(root):
    """Follow the exact released imports, including files hashed by the native reader."""
    import extract_llm_source_contract as contract

    paths = contract._LOADED_SOURCE_PATHS
    if paths.keys() != contract._LOADED_SOURCE_DIGESTS.keys():
        raise ValueError("runtime: source hash list mismatch")
    files = python_assets.runtime_files(root, entries=tuple(HERE / name for name in ENTRY),
                                        resources=RESOURCES, loaded=paths.values())
    for name, path in paths.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != contract._LOADED_SOURCE_DIGESTS[name]:
            raise ValueError(f"runtime: hash mismatch: {name}")
    return files


def application(root):
    """Return what /app holds, except the time zones and the shipped table of operations."""
    contents = {path.relative_to(root).as_posix(): path.read_bytes() for path in runtime_files(root)}
    return {**contents, **{name: (HERE / name).read_bytes() for name in (*ENTRY, "kitakyushu.tsv")}}


def snapshot_for_demo(folder):
    """Keep the chat examples but use a handover instead of the failed-download exercise."""
    import local_chat_demo as sample

    # Older releases have the original sample and no admission review screen.
    admission = "admission_example" in inspect.signature(sample.create).parameters
    if admission:
        sample.create(folder, admission_example=True)
    else:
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
                9: {"summary": "入院中。入院日は確認中" if admission else "来週のサービス予定を確認中"},
            }
            for mid, pid, digest in ledger.db.execute(
                    "SELECT message_id,project_id,content_hash FROM messages WHERE message_id IN (7,8,9)"):
                ledger.artifact_add_tx("canonical_projection", json.dumps(summaries[mid], ensure_ascii=False),
                                       project_id=pid, message_id=mid,
                                       meta={"hash": digest, sample.VERSION_KEY: sample.CURRENT_VERSION,
                                             "projection_version": sample.PROJECTION_VERSION})
            # Newer ledgers bind derived rosters to the file that created them. Only remove
            # this fixture's own marker. The public seed gate still rejects any other state.
            if ledger.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='member_directory_state'").fetchone():
                from mcs_util import payload_hash

                info = path.stat()
                source = payload_hash([info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)])
                ledger.db.execute("DELETE FROM member_directory_state WHERE project_id=-1 AND artifact_id IS NULL "
                                  "AND content IS NULL AND digest=?", (source,))
        return sample.publish_snapshot(str(path), str(folder / "public"))
    finally:
        ledger.close()


def area():
    with (HERE / "kitakyushu.tsv").open(encoding="utf-8") as data:
        office = next(row for row in csv.DictReader(data, delimiter="\t") if row["role"] == "office")
    return (float(office["lon"]), float(office["lat"])), 25


def map_key(tag):
    """Calculate the same key before restoring a cache, without importing the selected application."""
    with tempfile.TemporaryDirectory(prefix="careboard-key-") as temporary:
        root = Path(temporary)
        # The split value reader is absent from older tags. Extract both variants with a single pathspec.
        release(root, tag, sources=(*map_cache.SOURCES, "mcs/core/mcs_[uv]*.py"))
        return map_cache.key(root, *area(), map_input.pinned())


def map_assets(root, output, timing=None, *, small=False, maps=None, inputs=None):
    """Use only reviewed map inputs. A HEAD-only smoke gets its own offline road graph."""
    import homecare_map_builder as builder

    center, radius = area()
    path = root / "kitakyushu.sqlite"

    def progress(stage, *, done=0, size=0):
        if stage == "verifying" or stage == "downloading" and done == size:
            print("Kitakyushu map:", stage, size, flush=True)

    if small:
        edition = "2000-01-01"
        lines, arcs = smoke_map.build(path, center, radius, HERE / "kitakyushu.tsv")
        if timing:
            timing.map_cache = "synthetic"
    else:
        with measure(timing, "source_editions"):
            pin = map_input.pinned()
        if timing:
            timing.map_input_definition = dict(pin)
            timing.map_workspace = str(root)
            timing.map_input_cache = str(inputs) if inputs is not None else None
        edition = pin["edition"]
        if maps is not None:
            identity = map_cache.key(root, center, radius, pin)
            if timing:
                timing.map_cache_key = identity
            restored = map_cache.restore(maps, identity, output, center, radius, pin)
            if timing:
                timing.map_cache = "hit" if restored else "invalid" if (maps / identity).exists() else "miss"
            if restored:
                if timing:
                    timing.map_network = "not_needed"
                return restored

        def load():
            with measure(timing, "source_download"):
                downloaded = map_input.open_extract(root, inputs, pin, progress, timing)
            with downloaded as stream:
                yield stream

        lines, arcs = builder.build(path, center, radius, load, progress)
    if not lines or not arcs:
        raise ValueError("the map must contain drawable and routable roads")
    region = {"edition": edition, "center": center, "radius": radius, "lines": lines, "arcs": arcs,
              **map_cache.compress(path, output / bundle_contract.ROAD)}
    if not small and maps is not None:
        map_cache.save(maps, identity, output, region)
    return region


def _gzip(data):
    """Neither the build time nor a file name may change an asset's address."""
    packed = BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=packed, compresslevel=9, mtime=0) as stream:
        stream.write(data)
    return packed.getvalue()


def pack(root, cache, timing=None, *, small=False, maps=None):
    """Prepare synthetic data with the native publisher. Never give it an installed root."""
    dependencies = cache or root / "cache"
    dependencies.mkdir(parents=True, exist_ok=True)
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
            return dependency(pin, dependencies, timing)

    roads = root / "roads"
    roads.mkdir()
    with measure(timing, "map_convert"):
        region = map_assets(root, roads, timing, small=small, maps=maps, inputs=cache)
    with tarfile.open(fileobj=fetch(ENGINE)) as archive:
        runtime = {name: archive.extractfile("package/" + name).read() for name in site_layout.FOLDERS["runtime"]}
    runtime[site_layout.PACKED_WASM] = _gzip(runtime.pop(site_layout.WASM))
    with measure(timing, "dependencies"):
        notices = [(HERE / "NOTICE.txt").read_bytes()]
        notices.extend(_verified((HERE / "licenses" / pin[0]).read_bytes(), pin) for pin in LICENSES)
    table, summary = operations.select(operations.declared(root), operations.load())
    if timing:
        timing.operations = summary
    table = site_layout.canonical(table)
    contents = {**application(root), "operations.json": table}
    with zipfile.ZipFile(fetch(TIMEZONE)) as tz:
        for name in bundle_contract.TZ_FILES:
            contents[name] = tz.read(name)
    page, ui, top = ui_assets.collect(local_chat_assets)
    return site_layout.Parts(
        page=page.encode(), top={**top, "NOTICE.txt": b"\n\n".join(notices), "favicon.ico": favicon.icon_bytes()},
        folders={"ui": ui, "runtime": runtime,
                 "shell": {name: (HERE / name).read_bytes() for name in site_layout.FOLDERS["shell"]},
                 "worker": {**{name: (HERE / name).read_bytes()
                               for name in site_layout.FOLDERS["worker"] - {"operations.js"}},
                            "operations.js": operations.script(table)}},
        files={"office": bundle_contract.pack_office(contents), "map": (roads / bundle_contract.ROAD).read_bytes(),
               "seed": _gzip(synthetic_seed.seed_bytes(Path(snapshot)))},
        region={**region, "center": list(region["center"])},
    )


def render(page, version):
    policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
              "font-src 'self'; worker-src 'self'; connect-src 'none'; object-src 'none'; "
              "base-uri 'none'; form-action 'none'")
    demo = (HERE / "demo.html").read_text(encoding="utf-8").replace("{{version}}", version)
    demo = demo.replace('src="demo.svg"', f'src="{site_layout.SHELL}demo.svg"')
    return ui_assets.render(page.decode(), version=version, demo=demo, policy=policy).encode()


def build(args, output, timing=None):
    generator = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=REPO, text=True).strip()
    if timing:
        timing.generator_commit = generator
    with tempfile.TemporaryDirectory(prefix="careboard-") as private:
        root = Path(private).resolve()
        sha = release(root, args.tag, timing)
        stage = root / "site"
        with measure(timing, "pack"):
            parts = pack(root, args.cache, timing, small=args.smoke_map, maps=args.map_cache)
            parts.page = render(parts.page, args.tag)
            parts.release = {"tag": args.tag, "commit": sha,
                             "generator": {"commit": generator, "inputs": site_layout.generator_inputs(REPO, generator)}}
            if args.smoke_map:
                parts.release["ci_only"] = "synthetic_roads"
            site_layout.assemble(parts, stage)
            errors = inspect_artifact.inspect_artifact(stage)["errors"]
            if errors:
                raise ValueError("invalid site: " + ", ".join(errors))
            shutil.copytree(stage, output)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--map-cache", type=Path, help="reuse converted roads from a trusted cache outside the site")
    parser.add_argument("--smoke-map", action="store_true", help="use fictional roads for a HEAD-only CI check")
    parser.add_argument("--timings", type=Path, help="write build measurements to a new JSON file outside the site")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if args.smoke_map and (args.tag != "HEAD" or args.map_cache):
        parser.error("fictional roads are for HEAD only and cannot share a converted map cache")
    if any(path and (path.resolve().is_relative_to(output) or output.is_relative_to(path.resolve()))
           for path in (args.map_cache, args.cache)):
        parser.error("keep input and map caches separate from the output")
    if output.exists():
        parser.error("use a new output directory")
    if not args.timings:
        return build(args, output)
    if args.timings.resolve().is_relative_to(output):
        parser.error("keep --timings outside the output directory")
    with args.timings.open("x", encoding="utf-8") as report:
        timing = Timings(args)
        try:
            build(args, output, timing)
        except BaseException:
            timing.failed_phase = timing.failed_phase or "other"
            raise
        finally:
            json.dump(timing.report(), report)
            report.write("\n")


if __name__ == "__main__":
    main()
