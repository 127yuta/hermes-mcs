"""Local AI progress on a synthetic snapshot: counts per chart, never room text or IDs."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

from extract_llm_qc import EXTRACT_VERSION, UPGRADE_KIND, _upgrade_contract
from extract_testkit import _hash, _ledger, _message, _v2_artifact
from extraction_predicates import EXTRACT_FEEDBACK_KIND
from inference_version import CURRENT_VERSION, VERSION_KEY
import local_ai_progress as progress
import patient_context_refresh_state as state
import patient_context_status

META = {VERSION_KEY: CURRENT_VERSION}


def _view(ledger, tmp_path):
    return SimpleNamespace(db=ledger.db, path=str(tmp_path), meta={"generation_id": str(tmp_path), "generated_at": 500})


def _rooms(ledger):
    for pid in range(1, 13):
        # Two paired charts, two unpaired, an incomplete room, a chart without posts,
        # a missing identity, a group, an archive and a room without access.
        chart = (pid + 1) // 2 if pid <= 4 else pid if pid != 9 else None
        kind = "patient" if pid in (2, 4) else "group" if pid == 10 else "medical"
        ledger.db.execute("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state,is_archived) "
                          "VALUES(?,?,?,?,?,?)", (pid, f"合成-private-{chart}", kind, chart,
                          {7: "incomplete", 12: "forbidden"}.get(pid, "complete"), int(pid == 11)))
    ledger.db.execute("UPDATE patients SET history_floor=-1")
    ledger.db.commit()
    for pid in (1, 2, 3, 4, 5, 6, 7):
        ledger.save_messages([_message(mid=pid, project_id=pid, body="synthetic-only-body")])
        if pid not in (4, 5):
            _v2_artifact(ledger, pid, _hash(ledger, pid), content={"urgency": "routine", "meds": []}, project_id=pid)
        if pid in (1, 2, 3):
            ledger.artifact_add(state.KIND, "{}", project_id=pid, meta={**META, "published": True})


def test_one_chart_one_patient_and_no_completion_from_an_empty_or_incomplete_room(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        _rooms(ledger)
        view = _view(ledger, tmp_path)
        ledger.db.execute("PRAGMA query_only=ON")
        result = progress.report(view, now=510)
        assert (result["observed_at"], result["snapshot_at"]) == (510, 500)
        people = result["patients"]
        assert (people["total"], people["paired"], people["unmatched_rooms"]) == (6, 2, 1)
        assert people["posts"] == {"complete": 2, "pending": 2, "held": 0, "incomplete": 1, "empty": 1}
        assert people["context"]["published"] == people["context"]["partial"] == 1
        assert people["context"]["no_record"] == 4
        assert result["work"] == {"state": "missing"}
        for secret in ("project_id", "karte_id", "patient_name", "synthetic-only-body", "private", str(tmp_path)):
            assert secret not in json.dumps(result, ensure_ascii=False)


def test_pre_capture_column_is_optional_only_for_an_older_published_copy(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        _rooms(ledger)
        db = ledger.db
        db.execute("CREATE TABLE IF NOT EXISTS snapshot_meta(singleton INTEGER PRIMARY KEY, "
                   "generation_id TEXT, generated_at REAL)")
        db.execute("INSERT OR REPLACE INTO snapshot_meta(singleton,generation_id,generated_at) VALUES(1,'old',500)")
        db.execute("ALTER TABLE patients DROP COLUMN initial_import")
        db.execute("PRAGMA user_version=9")
        assert progress._posts(db, [(1, 2)])["complete"] == 1
        db.execute("UPDATE patients SET history_floor=100 WHERE project_id=1")
        assert progress._posts(db, [(1, 2)])["incomplete"] == 1
        db.execute("UPDATE patients SET history_floor=-1")
        db.execute("INSERT INTO fetch_jobs(kind,project_id,state) VALUES('reply',2,'pending')")
        assert progress._posts(db, [(1, 2)])["incomplete"] == 1
        db.execute("UPDATE fetch_jobs SET state='done' WHERE kind='reply'")
        db.execute("PRAGMA user_version=10")
        # An unexpectedly missing column is never evidence of a completed import.
        assert progress.report(_view(ledger, tmp_path), now=510)["patients"]["posts"] is None
        db.execute("PRAGMA user_version=9")
        db.execute("DELETE FROM snapshot_meta")
        assert progress.report(_view(ledger, tmp_path), now=520)["patients"]["posts"] is None


def test_history_and_held_reanalysis_prevent_premature_completion(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        _rooms(ledger)
        db = ledger.db

        def check(state):
            counts = progress._posts(db, [(1, 2)])
            assert counts[state] == sum(counts.values()) == 1

        db.execute("UPDATE patients SET history_floor=20 WHERE project_id=1")
        check("incomplete")
        db.execute("UPDATE patients SET history_floor=-1 WHERE project_id=1")
        db.execute("INSERT INTO fetch_jobs(kind,project_id,state) VALUES('thread',2,'pending')")
        check("incomplete")
        db.execute("UPDATE fetch_jobs SET state='done' WHERE kind='thread'")
        check("complete")
        prior, raw = db.execute("SELECT artifact_id,meta FROM artifacts WHERE kind='extract_llm' AND message_id=1").fetchone()
        meta = {**json.loads(raw), "extract_version": EXTRACT_VERSION - 1}
        db.execute("UPDATE artifacts SET meta=? WHERE artifact_id=?", (json.dumps(meta), prior))
        check("pending")
        receipt = {"state": "held_prior", "prior_artifact_id": prior, "reason": "protected_loss",
                   "target_version": EXTRACT_VERSION, "contract": _upgrade_contract(), "hash": meta["hash"]}
        ledger.artifact_add(UPGRADE_KIND, json.dumps(receipt), project_id=1, message_id=1, meta=META)
        check("held")
        # A report on the current extraction queues a retry without removing its automatic hold.
        feedback = ledger.artifact_add(EXTRACT_FEEDBACK_KIND, json.dumps({"artifact_id": prior}),
                                       project_id=1, message_id=1)
        check("pending")
        db.execute("DELETE FROM artifacts WHERE artifact_id=?", (feedback,))
        db.execute("UPDATE artifacts SET meta=json_set(meta,'$.invalidated',1) WHERE kind=?", (UPGRADE_KIND,))
        check("pending")


def test_incomplete_read_recovers_and_worker_counts_age_independently(tmp_path, monkeypatch):
    with closing(_ledger(tmp_path)) as ledger:
        _rooms(ledger)
        view = _view(ledger, tmp_path)
        counts = dict.fromkeys(patient_context_status.WORK_COUNTS, 0)
        payload = {"computed_at": 450, "patients": 7, "archived": {"patients": 0, **counts},
                   "counts": {**counts, "initial_pending": 6, "history_pending": 5}}
        ledger.artifact_add(state.WORK_COUNTS, json.dumps(payload), project_id=0, meta=META)
        ledger.db.execute("UPDATE messages SET body_state='partial' WHERE message_id=6")
        with monkeypatch.context() as patch:
            def interrupted(*args):
                raise sqlite3.OperationalError("interrupted")
            patch.setattr(progress, "_posts", interrupted)
            partial = progress.report(view, now=550)
        assert partial["patients"]["posts"] is None
        assert partial["patients"]["context"]["published"] == 1
        assert partial["work"] == {"state": "fresh", "computed_at": 450, "rooms": 7, "counts": payload["counts"]}
        recovered = progress.report(view, now=560)
        assert recovered["patients"]["posts"]["incomplete"] == 2
        assert recovered["patients"]["posts"]["complete"] == 1
        later = progress.report(view, now=9000)
        assert later["work"]["state"] == "stale"
        assert (later["observed_at"], later["snapshot_at"]) == (9000, 500)
        assert progress.report(view, now=50)["work"] == {"state": "invalid"}
