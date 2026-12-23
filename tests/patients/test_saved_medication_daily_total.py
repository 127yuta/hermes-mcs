"""A stored daily total is labelled on reading, on fully synthetic reports."""
from contextlib import closing
import copy
import json

import pytest

import extract_validation
import inference_version as inference
import rollup
from clinical_display import medication_display_name, rollup_dose_text
from clinical_medication_text import medication_attribute_supported, medication_dose_issue
from extract_testkit import _hash, _ledger, _message
from notify_patient_summary import patient_summary_text
from patient_context_projection import clinical_state_fact

NAME = "合成薬K"


def _item(body, dose, **changes):
    return {"name": NAME, "dose": dose, "freq": "1日3回", "subject": "patient", "status": "current",
            "action": "none", "negated": False, "evidence": body, **changes}


def _fact(body, item):
    return clinical_state_fact({"project_id": 1, "message_id": 1, "content_hash": "synthetic",
                                "body_text": body, "body_state": "full"}, item, "medications")


@pytest.mark.parametrize("dose,amount", [
    ("15mg", "を15mg分3で内服中です"), ("15mg", "を１５ｍｇ　分３で内服中です"), ("15mg", "は15mg 分3 7日分です"),
    ("15mg", "を15mgを3回に分けて内服中です"), ("3錠", "を3錠を3回に分けて内服中です"),
    ("15mg", "を1日量15mgで内服中です"), ("15mg", "を1日量は15mgで内服中です"), ("15mg", "を1日あたり15mg内服中です"),
    ("15mg", "を一日あたり 15mg内服中です"), ("15mg", "を1日に15mg内服中です"), ("15mg", "を1日15mg内服中です"),
    ("15mg", "は日量15mgです"), ("3錠", "を1日あたり3錠内服中です"),
])
def test_stored_daily_total_is_labelled_without_changing_the_item(dose, amount):
    body = f"本人は{NAME}{amount}。"
    item = _item(body, dose)
    original = copy.deepcopy(item)
    fact = _fact(body, item)
    assert fact["dose_scope"] == "daily"
    assert not any(detail["key"] == "actual_dose" for detail in fact["details"])
    assert fact["reported"]["dose"] == dose and not fact["temporal"]["unknown"]
    assert medication_display_name(item, body=body) == f"{NAME}（1日量 {dose}）"
    assert fact["reported"] == original == item


@pytest.mark.parametrize("dose,amount", [
    ("5mg", "を1回5mg 1日3回内服中です"), ("5mg", "を1回5mg 分3で内服中です"), ("5mg", "を5mg分1で内服中です"),
    ("5mg", "を5mg錠を3錠内服中です"), ("5mg", "を1日5mg錠3錠内服中です"),
    ("1錠", "を1錠 分3で内服中です"), ("3錠", "を3錠 分3で内服中です"),
    ("15mg", "を10月1日に15mgへ増量しました"), ("5mg", "を11日に5mg内服しました"), ("6mg", "を週1日に6mg内服中です"),
    ("5mg", "を1日5mgを3回内服中です"), ("5mg", "を1日に5mgずつ3回内服中です"), ("5mg", "を1日15mg、1回5mgで内服中です"),
    ("5mg", "を5mg分3か月です"), ("5mg", "を5mg分30錠処方です"), ("5mg", "錠5mg 分3で内服中です"),
    ("1日15mg", "を1日15mg内服中です"),
])
def test_single_or_undecided_wording_keeps_the_usual_display(dose, amount):
    body = f"本人は{NAME}{amount}。"
    item = _item(body, dose)
    assert "dose_scope" not in _fact(body, item)
    assert medication_display_name(item, body=body) == f"{NAME} {dose}"


def test_unbound_evidence_and_unknown_dose_are_not_labelled_daily():
    body = f"本人は{NAME}を15mg分3で内服中です。"
    assert medication_dose_issue(_item("別の引用", "15mg"), body) is None
    assert medication_dose_issue(_item(None, "15mg"), None) is None
    assert "dose_scope" not in _fact(body, _item("別の引用", "15mg"))
    unknown = f"本人は{NAME}を1日量15mgで継続です。服用量は不明です。"
    item = _item(unknown, "15mg")
    assert "dose_scope" not in _fact(unknown, item)
    assert "用量要確認" in medication_display_name(item, body=unknown)


def test_validation_still_accepts_the_amount_so_stored_results_stay_current():
    body = f"本人は{NAME}を15mg分3で内服中です。"
    assert medication_attribute_supported("dose", "15mg", body, surface=NAME)
    saved = extract_validation.validate({"meds": [_item(body, "15mg")]}, body)
    assert saved["meds"][0]["dose"] == "15mg" and not saved["meds"][0].get("unverified")
    assert extract_validation.validate(copy.deepcopy(saved), body) == saved


def test_rollup_row_carries_the_label_only_for_a_daily_total(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        for mid, name, dose, amount in ((1, "合成薬K", "15mg", "15mg分3"), (2, "合成薬L", "5mg", "1回5mg")):
            body = f"本人は{name}を{amount}で内服中です。"
            ledger.save_messages([_message(mid=mid, body=body, posted_at="2026-10-01T09:00:00+09:00")])
            ledger.artifact_add("extract_llm", json.dumps({"meds": [{"name": name, "dose": dose, "evidence": body,
                "subject": "patient"}]}, ensure_ascii=False), project_id=1, message_id=mid,
                meta={"hash": _hash(ledger, mid), inference.VERSION_KEY: inference.CURRENT_VERSION})
        view = rollup.build_rollup(ledger.db, 1)
    rows = {row["name"]: row for key in ("medications", "unverified_medications") for row in view.get(key, [])}
    assert rows["合成薬K"]["dose"] is None
    assert rows["合成薬K"]["daily_dose"] == "15mg" and rows["合成薬K"]["dose_scope"] == "daily"
    assert rows["合成薬L"]["dose"] == "5mg" and "dose_scope" not in rows["合成薬L"]
    assert medication_display_name(rows["合成薬K"]) == "合成薬K（1日量 15mg）"


DAILY = f"本人は現在{NAME}を服用しています（15mg分3）。"
MORE = f"本人は現在{NAME}を服用しています（20mg分3）。"
SINGLE = f"本人は現在{NAME}を服用しています（1回5mg、1日3回）。"
STOP = f"本人は{NAME}を本日から中止しました。"


@pytest.mark.parametrize("posts,current,unverified", [
    ([("2026-10-01", DAILY, "15mg", "分3")], ["1日量 15mg"], []),
    # A later amount or wording replaces the older one; it never leaves both in use.
    ([("2026-10-01", DAILY, "15mg", "分3"), ("2026-10-10", MORE, "20mg", "分3")], ["1日量 20mg"], []),
    ([("2026-10-01", DAILY, "15mg", "分3"), ("2026-10-10", SINGLE, "5mg", "1日3回")], ["5mg"], []),
    ([("2026-10-01", SINGLE, "5mg", "1日3回"), ("2026-10-10", DAILY, "15mg", "分3")], ["1日量 15mg"], []),
    ([("2026-10-01", DAILY, "15mg", "分3"), ("2026-10-10", STOP, None, None)], [], []),
    ([("2026-10-01", DAILY, "15mg", "分3"), ("2026-10-01", MORE, "20mg", "分3")], [], ["1日量 20mg", "1日量 15mg"]),
])
def test_a_daily_total_does_not_decide_whether_the_drug_is_in_use(tmp_path, posts, current, unverified):
    with closing(_ledger(tmp_path)) as ledger:
        for mid, (day, body, dose, freq) in enumerate(posts, 1):
            ledger.save_messages([_message(mid=mid, body=body, posted_at=day + "T09:00:00+09:00")])
            item = _item(body, dose, freq=freq, **({} if dose else {"status": "stopped", "action": "stop"}))
            ledger.artifact_add("extract_llm", json.dumps({"meds": [item]}, ensure_ascii=False), project_id=1,
                message_id=mid, meta={"hash": _hash(ledger, mid), inference.VERSION_KEY: inference.CURRENT_VERSION})
        view = rollup.build_rollup(ledger.db, 1)
    shown = {key: [rollup_dose_text(row) for row in view.get(key, [])] for key in ("medications", "unverified_medications")}
    assert shown == {"medications": current, "unverified_medications": unverified}


def test_patient_summary_names_the_daily_total(tmp_path, monkeypatch):
    row = {"name": NAME, "dose": None, "dose_scope": "daily", "daily_dose": "15mg", "freq": "分3"}
    monkeypatch.setattr("notify_patient_summary.current_cached_refs",
                        lambda *args, **kwargs: {"medications": [row], "unverified_medications": [row]})
    with closing(_ledger(tmp_path)) as ledger:
        ledger.save_messages([_message(mid=1, body=DAILY, posted_at="2026-10-01T09:00:00+09:00")])
        ledger.artifact_add("patient_rollup", "{}", project_id=1)
        _, text = patient_summary_text(ledger.db, 1)
    assert f"・{NAME} 1日量 15mg 分3" in text and f"確認待ち: {NAME} 1日量 15mg 分3" in text
