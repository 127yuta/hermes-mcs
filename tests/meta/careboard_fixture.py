"""Shared, handwritten SQLite fixture for the static care-board bundle tests."""
from functools import cache
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


@cache
def published_fixture():
    """Use the generator's own fictional script for publication tests. Never open an installed snapshot."""
    repo = Path(__file__).resolve().parents[2]
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        env = {"PATH": os.environ["PATH"], "HOME": str(root), "MCS_ROOT": str(root), "TMPDIR": str(root)}
        subprocess.run([sys.executable, "-IB", "-c", """
import sys
from pathlib import Path
repo = Path(sys.argv[1])
sys.path[:0] = [str(repo), str(repo / "scripts/development")]
from scripts.development.careboard_demo.build import snapshot_for_demo
snapshot_for_demo(Path.cwd() / "fixture")
""", str(repo)], check=True, env=env, cwd=root)
        return (root / "fixture/public/ledger-snapshot.db").read_bytes()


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
