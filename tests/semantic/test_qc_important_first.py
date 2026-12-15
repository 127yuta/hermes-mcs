"""extract_qc audits important items first within each section's share (synthetic)."""
import json
import time

import processing_route
import semantic_drain
import semantic_qc
from extract_testkit import _hash, _ledger, _message, _v2_artifact
from semantic_testkit import _FakeJev


def _cfg():
    return {"semantic": {"mode": "shadow", "summary_mode": "shadow", "loop_mode": "off",
                         "threshold_mode": "calibrated", "calibration_version": "synthetic-test-v1",
                         "daily_request_budget": 50, "project_ids": None, "extract_qc": "annotate"}}


def _recent():
    return time.strftime("%Y-%m-%dT%H:%M:%S+09:00", time.localtime(time.time() - 86400))


def _meds(count, stopped_at):
    return [{"name": f"合成薬{i}", "action": "stop" if i == stopped_at else "none"} for i in range(count)]


def test_a_late_stopped_medication_is_audited_when_the_section_is_capped():
    ex = {"meds": _meds(20, 19),
          "symptoms": [{"text": f"合成症状{i}", "negated": False} for i in range(12)]
          + [{"text": "合成の否定された症状", "negated": True}]}
    _, layout, _ = semantic_qc._qc_questions(ex)
    meds = [index for _, section, index in layout if section == "meds"]
    symptoms = [index for _, section, index in layout if section == "symptoms"]
    assert 19 in meds and meds == sorted(meds)
    assert 12 in symptoms  # the negated symptom
    # the round-robin share of each section is unchanged
    plain = {"meds": [{"name": m["name"]} for m in ex["meds"]],
             "symptoms": [{"text": s["text"]} for s in ex["symptoms"]]}
    _, before, _ = semantic_qc._qc_questions(plain)
    assert [(qid, section) for qid, section, _ in layout] == [(qid, section) for qid, section, _ in before]


def test_an_uncapped_extraction_keeps_its_items_and_ids():
    ex = {"meds": _meds(8, 7), "symptoms": [{"text": "合成症状", "negated": True, "severity": "severe"},
                                            {"text": "合成症状2", "negated": False}],
          "urgency": "routine"}
    plain = {"meds": [{"name": m["name"]} for m in ex["meds"]],
             "symptoms": [{"text": s["text"]} for s in ex["symptoms"]], "urgency": "routine"}
    _, layout, _ = semantic_qc._qc_questions(ex)
    _, before, _ = semantic_qc._qc_questions(plain)
    assert layout == before


def test_prioritised_capped_result_matches_the_processing_route(tmp_path):
    content = {"meds": _meds(20, 18), "urgency": "routine"}
    db = _ledger(tmp_path)
    db.save_messages([_message(posted_at=_recent())])
    source = _v2_artifact(db, 1, _hash(db), content=content)
    out = semantic_drain.run_due(db, _cfg(), {"errors": []}, time.monotonic() + 60,
                                 jev_client=_FakeJev(noul=0.9, choice="routine"))
    try:
        assert out["done"] == 1
        row = db.db.execute("SELECT content,meta FROM artifacts WHERE kind='extract_qc' AND message_id=1").fetchone()
        qc, meta = json.loads(row["content"]), json.loads(row["meta"])
        assert 18 in [item["index"] for item in qc["items"] if item["section"] == "meds"]
        assert processing_route._extract_jev_state(
            db.db, 1, 1, source, _hash(db), meta["extract_version"], content) == "done"
    finally:
        db.close()
