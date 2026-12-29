"""Follow-up and day mark syncs stop at the work deadline without publishing partial state."""
from contextlib import ExitStack, closing
import sqlite3
from unittest.mock import patch

import drug_map
import extract
import followup_items
import ledger
import mcs_signals
import patient_day_marks
import run_derive
import upgrade_scope

_PROBE = ("WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM n WHERE x<1000) "
          "SELECT max(x) FROM n")
_STAGES = ["derive_followup_items", "derive_patient_day_marks"]


def _derive(store, clock):
    with ExitStack() as stack:
        def stub(module, name, value):
            stack.enter_context(patch.object(module, name, return_value=value))

        # The stage budget and its SQLite interrupt callback must share the
        # same clock as run_derive. Limit this module-wide patch to this call.
        stack.enter_context(patch.object(run_derive.time, "monotonic", lambda: clock[0]))
        stub(run_derive, "_optional_work_deadline", 20)
        stub(upgrade_scope, "live", None)
        stub(upgrade_scope, "selection_sql", "")
        stub(extract, "run_pending", {"done": 0, "pids": []})
        stub(run_derive, "_derive_realtime_llm", None)
        stub(drug_map, "configured", (None, None))
        stub(drug_map, "derive", {"status": "unavailable", "pids": []})
        stub(run_derive, "_derive_rollups", None)
        stub(mcs_signals, "evaluate", {"errors": []})
        stub(run_derive, "_homecare_cooperation_target", (None, (), "pharmacy_module_disabled"))
        result = {"errors": []}
        run_derive.stage_derive(store, result, 100, {"synthetic": True})
        return result


def test_expired_work_does_not_start_either_sync(tmp_path):
    with closing(ledger.Ledger(str(tmp_path / "ledger.db"))) as store, \
            patch.object(followup_items, "sync") as follow, patch.object(patient_day_marks, "sync") as marks:
        result = _derive(store, [20])
        follow.assert_not_called()
        marks.assert_not_called()
        assert result["deferred_stages"] == _STAGES
        assert result["errors"] == ["deadline_deferred:" + ",".join(_STAGES)]


def test_interrupted_followup_keeps_prior_item_and_retries_without_lock(tmp_path):
    path = str(tmp_path / "ledger.db")
    clock = [10]
    with closing(ledger.Ledger(path)) as store:
        store.ensure_patient(1)
        with store.db:
            store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,priority,"
                             "first_seen_at,last_seen_at,opened_at) VALUES(?,'task:1','task',1,3,1,1,1)", ('a' * 32,))

        def expire(db, cfg):
            db.execute("UPDATE followup_items SET closed_at=2")
            clock[0] = 20
            db.execute(_PROBE).fetchone()
            raise AssertionError("The expired SQL statement was not interrupted")

        with patch.object(followup_items, "sync", expire):
            result = _derive(store, clock)
        assert result["deferred_stages"] == _STAGES
        assert result["errors"] == ["deadline_deferred:" + ",".join(_STAGES)]
        assert "followup_items" not in result and "patient_day_marks" not in result
        assert not store.db.in_transaction
        assert store.db.execute(_PROBE).fetchone()[0] == 1000
        with closing(sqlite3.connect(path, timeout=0)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            assert writer.execute("SELECT closed_at FROM followup_items").fetchone()[0] is None
        retried = _derive(store, [10])
        assert retried["errors"] == []
        assert retried["followup_items"]["closed"] == 1 and "patient_day_marks" in retried


def test_short_statement_overrun_rolls_back_only_day_marks(tmp_path):
    clock = [10]

    def expire(db):
        db.execute("INSERT INTO patient_day_marks_state(key,value) VALUES('test','1')")
        clock[0] = 20
        return {"days": 1}

    with closing(ledger.Ledger(str(tmp_path / "ledger.db"))) as store, patch.object(patient_day_marks, "sync", expire):
        result = _derive(store, clock)
        assert result["errors"] == ["deadline_deferred:derive_patient_day_marks"]
        assert result["followup_items"]["open"] == 0 and "patient_day_marks" not in result
        assert not store.db.in_transaction
        assert not store.db.execute("SELECT 1 FROM patient_day_marks_state").fetchall()
