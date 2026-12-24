"""Build one static, self-contained care-board demo from the tracked files of a release."""
import argparse
from contextlib import contextmanager
import csv
import gzip
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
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
    from scripts.development.careboard_demo import bundle_contract, python_assets, synthetic_seed, ui_assets
finally:
    sys.path.pop(0)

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
ENGINE_FILES = bundle_contract.ENGINE_FILES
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
                "compression": {"python": platform.python_version(), "zlib": zlib.ZLIB_RUNTIME_VERSION},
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
        try:
            with client.open(url, timeout=45) as response:
                raw = response.read(12 * 1024 * 1024)
        except urllib.error.HTTPError as error:
            error.close()
            raise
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
                # Earlier releases retained the HTTP response on the exception, including during backoff.
                if isinstance(cause, urllib.error.HTTPError) and not cause.closed:
                    cause.close()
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
    contents = {path.relative_to(root).as_posix(): path.read_bytes() for path in runtime_files(root)}
    for name in (*ENTRY, "kitakyushu.tsv"):
        contents[name] = (HERE / name).read_bytes()
    contents["fictional.db"] = synthetic_seed.seed_bytes(Path(snapshot))
    contents["map.json"] = json.dumps(region, sort_keys=True, separators=(",", ":")).encode()
    with zipfile.ZipFile(fetch(TIMEZONE)) as tz:
        for name in bundle_contract.TZ_FILES:
            contents[name] = tz.read(name)
    members = bundle_contract.write_office(output / "office.zip", contents)
    page, assets, types = ui_assets.collect(local_chat_assets, reserved=bundle_contract.FIXED)
    for name, data in assets.items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(data)
    return page, region, types, members


def render(page, output, version):
    for name in ("worker.js", "demo.js", "demo.css", "demo.svg"):
        shutil.copyfile(HERE / name, output / name)
    policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
              "font-src 'self'; worker-src 'self'; connect-src 'none'; object-src 'none'; "
              "base-uri 'none'; form-action 'none'")
    demo = (HERE / "demo.html").read_text(encoding="utf-8").replace("{{version}}", version)
    page = ui_assets.render(page, version=version, demo=demo, policy=policy)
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
            page, region, types, members = pack(root, stage, cache, timing)
            render(page, stage, args.tag)
            manifest = {"tag": args.tag, "commit": sha, "map": region,
                        "bundle": bundle_contract.describe(stage, types, members)}
            (stage / "version.json").write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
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
