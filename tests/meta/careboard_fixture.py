"""Shared, entirely synthetic inputs for the static care-board bundle tests."""
from functools import cache
import gzip
import hashlib
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
try:
    from scripts.development.careboard_demo import bundle_contract, operations, site_layout, synthetic_seed, ui_assets
finally:
    sys.path.pop(0)
PAGE = f"""<!doctype html><html><head><title>元の画面名</title><link rel="stylesheet" href="{site_layout.UI}workspace.css">
<script src="{site_layout.UI}workspace.js" defer></script></head><body><header id="site-header"></header></body></html>"""

def _generated(name, code):
    """Return a file the generator's own code writes in a child that cannot see an installed root."""
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        env = {"PATH": os.environ["PATH"], "HOME": str(root), "MCS_ROOT": str(root), "TMPDIR": str(root)}
        subprocess.run([sys.executable, "-IB", "-c", """
import sys
from pathlib import Path
repo = Path(sys.argv[1])
sys.path[:0] = [str(repo), str(repo / "mcs"), str(repo / "scripts/development")]
import _mcs_path
""" + code, str(REPO)], check=True, env=env, cwd=root)
        return (root / name).read_bytes()


@cache
def published_fixture():
    """Use the generator's own fictional script for publication tests. Never open an installed snapshot."""
    return _generated("fixture/public/ledger-snapshot.db", """
from scripts.development.careboard_demo.build import snapshot_for_demo
snapshot_for_demo(Path.cwd() / "fixture")
""")


@cache
def office_archive():
    """Pack this checkout's application as a build would, for tests that run it. It has no time zones."""
    return _generated("office.zip", """
from scripts.development.careboard_demo import build, bundle_contract, operations, site_layout
table, _ = operations.select(operations.declared(repo), operations.load())
contents = {**build.application(repo), "operations.json": site_layout.canonical(table)}
Path("office.zip").write_bytes(bundle_contract.pack_office(contents))
""")


@cache
def approved_seed():
    with TemporaryDirectory() as folder:
        snapshot = Path(folder) / "fixture/public/ledger-snapshot.db"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(published_fixture())
        return synthetic_seed.seed_bytes(snapshot)


def zipped(contents):
    data = BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in contents.items():
            archive.writestr(name, value)
    return data.getvalue()


def engine_files():
    files = {name: b"synthetic engine" for name in site_layout.FOLDERS["runtime"]}
    files[site_layout.WASM] = b"\0asm\x01\0\0\0"  # Empty WebAssembly module.
    return {**files, "python_stdlib.zip": zipped({"runtime.py": b"synthetic-runtime"})}


def road_region(packed, raw):
    return {"edition": "2026-10-20", "center": [130.8, 33.8], "radius": 25, "lines": 12, "arcs": 24,
            "bytes": len(raw), "digest": hashlib.sha256(raw).hexdigest(), "format": "gzip",
            "compressed_bytes": len(packed), "compressed_sha256": hashlib.sha256(packed).hexdigest()}


def office_contents():
    table, _ = operations.select({"GET api/chats", "POST api/hc/route.map"}, operations.load())
    return {"browser.py": b"# private-test-body", "board_gateway.py": b"gateway", "scenarios.py": b"scenes",
            "conversation_practice.py": b"sample", "kitakyushu.tsv": b"places",
            "operations.json": site_layout.canonical(table)}


def site_parts():
    """A small, complete site which the inspector accepts, ready to be damaged by a test."""
    office = office_contents()
    raw = b"fictional-map" * 73
    road = gzip.compress(raw, mtime=0)
    return site_layout.Parts(
        page=ui_assets.render(PAGE, version="v1.5.1", demo="<p>案内</p>", policy="default-src 'none'").encode(),
        top={"NOTICE.txt": b"synthetic notice", "mcs-reactions.png": b"synthetic image", "favicon.ico": b"synthetic icon"},
        folders={
            "ui": {"workspace.js": b'img.src = "mcs-reactions.png";', "workspace.css": b'@import "parts/print.css";',
                   "parts/print.css": b"body {background: url(icon.webp)}", "parts/icon.webp": b"synthetic icon"},
            "shell": dict.fromkeys(site_layout.FOLDERS["shell"], b"synthetic shell"),
            "worker": {**dict.fromkeys(site_layout.FOLDERS["worker"], b"synthetic worker"),
                       "operations.js": operations.script(office["operations.json"])},
            "runtime": engine_files(),
        },
        files={"office": bundle_contract.pack_office(office), "map": road, "seed": gzip.compress(approved_seed(), mtime=0)},
        region=road_region(road, raw),
        release={"tag": "v1.5.1", "commit": "a" * 40, "generator": {"commit": "b" * 40, "inputs": "c" * 64}},
    )


def fill_seed(db):
    """Populate a new temporary database without loading production code or any external data."""
    db.executescript("""
        CREATE TABLE patients(project_id INTEGER PRIMARY KEY,patient_name,url,karte_id);
        INSERT INTO patients VALUES(101,'デモ 花子',NULL,NULL),(102,'サンプル 太郎',NULL,NULL),
                                   (103,'テスト さくら',NULL,NULL);
        CREATE TABLE messages(message_id INTEGER PRIMARY KEY,project_id,organization,posted_at_ts,
                              body_text,first_seen REAL,updated_seen REAL);
        CREATE VIRTUAL TABLE messages_fts USING fts5(body_text);
        CREATE TABLE attachments(message_id,name,state,url,local_path);
        INSERT INTO attachments VALUES(7,'合成_訪問記録.pdf','withdrawn',NULL,NULL);
        CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY,kind,content,created_at REAL);
        CREATE TABLE message_revisions(message_id,seq,observed_at REAL);
        INSERT INTO message_revisions VALUES(7,1,12),(7,2,25);
        CREATE TABLE message_metadata(message_id,source,checked_at REAL);
        INSERT INTO message_metadata VALUES(7,'capture',25);
        CREATE TABLE ledger_relation_recount(counted_at REAL);
        INSERT INTO ledger_relation_recount VALUES(2);
        CREATE TABLE cloud_usage_guard(audited_at REAL);
        INSERT INTO cloud_usage_guard VALUES(3);
        CREATE TABLE snapshot_meta(singleton INTEGER PRIMARY KEY,generation_id TEXT,generated_at REAL);
        INSERT INTO snapshot_meta VALUES(1,'initial',40);
        CREATE TABLE notify_outbox(note);
    """)
    for mid, pid in enumerate([101] * 7 + [102, 103], 1):
        db.execute("INSERT INTO messages VALUES(?,?,'合成デモ事業所',?,'example',?,?)",
                   (mid, pid, 1794976200 if mid == 7 else 1794900000, mid + 5, mid + 5))
    db.execute("INSERT INTO messages_fts(rowid,body_text) SELECT message_id,body_text FROM messages")
    kinds = ["extract_v1"] * 9 + ["canonical_projection"] * 6 + ["inference_dependency_loss"] + ["canonical_projection"] * 3
    db.executemany("INSERT INTO artifacts VALUES(?,?,'合成結果',?)",
                   [(i, kind, i + 14) for i, kind in enumerate(kinds, 1)])
    db.commit()
