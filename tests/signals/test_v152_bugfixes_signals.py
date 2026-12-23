"""Regression tests for v1.5.2 signal store corruption tombstones and detector timestamps."""
import json
import math

import ledger
import mcs_signals
import signal_store


def _led(tmp_path):
    return ledger.Ledger(str(tmp_path / "ledger.db"))


def test_corrupt_meta_tombstones_older_open_signal_for_same_project(tmp_path):
    led = _led(tmp_path)
    try:
        key = "med_change_no_followup:1:synthetic"
        sig = {"project_id": 1, "type": "med_change_no_followup", "state": "open",
               "detected_at": 1000, "evidence": {"message_ids": [1]}}
        signal_store._insert(led.db, key, sig)
        led.db.execute(
            "INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) VALUES(?,?,?,?,?,?)",
            (signal_store.ARTIFACT_KIND, 1, json.dumps(sig), "mcs_signals", "{corrupt", 1001))
        led.db.commit()
        assert signal_store.latest_signal_states(led.db)[key] is None
    finally:
        led.close()


def test_due_detectors_treats_non_finite_or_out_of_range_last_as_due():
    first = mcs_signals.DETECTORS[0][0]
    for bad in (float("nan"), float("inf"), float("-inf"), -1, 1e15):
        due = mcs_signals._due_detectors({"ran_at": {first: bad}}, 1_760_000_000)
        assert first in due
    assert not math.isfinite(float("inf"))
