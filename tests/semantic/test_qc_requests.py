"""extract_qc audits extracted requests after the existing questions (synthetic)."""
import json
import time

import processing_route
import semantic_drain
import semantic_qc
from extract_testkit import _hash, _ledger, _message, _v2_artifact
from semantic_testkit import _FakeJev

_REQUESTS = [{"to": "合成薬局", "from": "合成訪問看護", "kind": "request",
              "action": f"合成依頼{i}の確認", "evidence": f"合成依頼{i}の確認をお願いします。"}
             for i in range(6)]


def _cfg():
    return {"semantic": {"mode": "shadow", "summary_mode": "shadow", "loop_mode": "off",
                         "threshold_mode": "calibrated", "calibration_version": "synthetic-test-v1",
                         "daily_request_budget": 50, "project_ids": None, "extract_qc": "annotate"}}


def _extraction():
    return {"meds": [{"name": f"合成薬{i}"} for i in range(20)],
            "symptoms": [{"text": "合成症状", "negated": False}],
            "requests": _REQUESTS, "urgency": "routine"}


def test_requests_follow_the_existing_questions_unchanged():
    ex = _extraction()
    before = semantic_qc._qc_questions(ex, with_requests=False)
    questions, layout, context = semantic_qc._qc_questions(ex)
    added = len(layout) - len(before[1])
    assert added == semantic_qc.QC_MAX_REQUEST_ITEMS
    # every earlier question keeps its id, text, position and context
    assert layout[:-added] == before[1]
    assert list(questions)[:-added] == list(before[0])
    assert all(questions[qid] == before[0][qid] for qid in before[0])
    assert all(context[qid] == before[2][qid] for qid in before[2])
    tail = layout[-added:]
    assert [(qid, section, index) for qid, section, index in tail] == [
        (f"r{i}", "requests", i) for i in range(added)]
    assert all(questions[qid]["type"] == "noul" for qid, _, _ in tail)
    assert json.loads(context["r0"]) == _REQUESTS[0]


def test_no_requests_leaves_the_question_set_unchanged():
    ex = {"meds": [{"name": "合成薬"}], "urgency": "high"}
    assert semantic_qc._qc_questions(ex) == semantic_qc._qc_questions(ex, with_requests=False)


def _recent():
    return time.strftime("%Y-%m-%dT%H:%M:%S+09:00", time.localtime(time.time() - 86400))


def _run(tmp_path, content, monkeypatch=None, request_cap=None):
    db = _ledger(tmp_path)
    db.save_messages([_message(posted_at=_recent())])
    source = _v2_artifact(db, 1, _hash(db), content=content)
    if request_cap is not None:
        monkeypatch.setattr(semantic_qc, "QC_MAX_REQUEST_ITEMS", request_cap)
    out = semantic_drain.run_due(db, _cfg(), {"errors": []}, time.monotonic() + 60,
                                 jev_client=_FakeJev(noul=0.9, choice="routine"))
    assert out["done"] == 1
    row = db.db.execute("SELECT content,meta FROM artifacts WHERE kind='extract_qc' AND message_id=1").fetchone()
    return db, source, json.loads(row["content"]), json.loads(row["meta"])


def test_request_verdicts_are_stored_and_match_the_processing_route(tmp_path):
    content = _extraction()
    db, source, qc, meta = _run(tmp_path, content)
    try:
        checked = [item for item in qc["items"] if item["section"] == "requests"]
        assert [item["index"] for item in checked] == list(range(semantic_qc.QC_MAX_REQUEST_ITEMS))
        # the same verdict thresholds as the other sections
        assert {item["verdict"] for item in checked} == {"MATCH"}
        assert qc["coverage"]["by_field"]["requests"] == {
            "checked": semantic_qc.QC_MAX_REQUEST_ITEMS, "total": len(_REQUESTS),
            "unchecked": len(_REQUESTS) - semantic_qc.QC_MAX_REQUEST_ITEMS}
        assert qc["coverage"]["capped"] is True
        _, layout, _ = semantic_qc._qc_questions(content)
        assert qc["coverage"]["checked"] == len(layout)
        assert processing_route._extract_jev_state(
            db.db, 1, 1, source, _hash(db), meta["extract_version"], content) == "done"
    finally:
        db.close()


def test_a_result_made_before_requests_were_audited_stays_readable(tmp_path, monkeypatch):
    """A stored result without request answers is checked against the questions it answered."""
    content = {"meds": [{"name": "合成薬"}], "requests": _REQUESTS[:2], "urgency": "routine"}
    db, source, qc, meta = _run(tmp_path, content, monkeypatch, request_cap=0)
    try:
        assert not [item for item in qc["items"] if item["section"] == "requests"]
        monkeypatch.undo()
        assert processing_route._extract_jev_state(
            db.db, 1, 1, source, _hash(db), meta["extract_version"], content) == "done"
    finally:
        db.close()


def test_recorded_questions_follow_partial_request_answers():
    content = {"meds": [{"name": "合成薬"}], "requests": _REQUESTS[:1]}
    with_requests = semantic_qc.recorded_questions(content, {"partial_answers": {"r0": {}}})[0]
    without = semantic_qc.recorded_questions(content, {"partial_answers": {"m0": {}}})[0]
    assert "r0" in with_requests and "r0" not in without
    assert set(without) == set(with_requests) - {"r0"}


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
    content = {"meds": _meds(20, 18), "requests": _REQUESTS[:1], "urgency": "routine"}
    db, source, qc, meta = _run(tmp_path, content)
    try:
        assert 18 in [item["index"] for item in qc["items"] if item["section"] == "meds"]
        assert processing_route._extract_jev_state(
            db.db, 1, 1, source, _hash(db), meta["extract_version"], content) == "done"
    finally:
        db.close()
