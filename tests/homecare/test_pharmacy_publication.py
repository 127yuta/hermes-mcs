"""投稿が根拠のときだけ、その公開版を保存直前まで照合する。"""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_store
import local_chat_homecare as chat


@pytest.mark.parametrize("op", [
    "discharge.save", "inquiry.answer", "problem.link", "problem.decide", "matching.link", "matching.review",
    "state.confirm", "state.baseline", "state.review", "state.resolve",
])
def test_cannot_commit_a_post_reference_after_its_publication_changes(tmp_path, op):
    server = SimpleNamespace(snapshot=tmp_path / "snapshot", allowed={11})
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("CREATE TABLE synthetic (n INTEGER)")
        with chat._team_publication(server, db, "pharmacy/" + op):
            # No reference was read. A purely manual entry does not need a published MCS database.
            db.execute("INSERT INTO synthetic VALUES (1)")
        server.snapshot.write_bytes(b"first")
        signature = chat._snapshot_signature(server.snapshot, server.allowed)
        server.patient_import = SimpleNamespace(signature=signature)
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with chat._team_publication(server, db, "pharmacy/" + op) as pin:
                pin(signature)
                db.execute("INSERT INTO synthetic VALUES (2)")
                server.snapshot.write_bytes(b"second")
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with chat._team_publication(server, db, "pharmacy/" + op) as pin:
                pin(chat._snapshot_signature(server.snapshot, server.allowed))
        assert db.execute("SELECT n FROM synthetic").fetchall() == [(1,)]
