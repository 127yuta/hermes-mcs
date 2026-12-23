"""Later posts that question an older current medication, on fully synthetic reports."""
from contextlib import closing
from datetime import datetime
import json

import pytest

import inference_version as inference
import patient_context_projection as state
import rollup
from extract_testkit import _hash, _ledger, _message

USING = "本人は合成薬Kを服用しています。"


def _fact(mid, day, body, name="合成薬K"):
    message = {"project_id": 1, "message_id": mid, "content_hash": str(mid) * 64, "body_text": body,
               "body_state": "full", "posted_at": day,
               "posted_at_ts": datetime.fromisoformat(day + "T10:00:00+09:00").timestamp()}
    return state.clinical_state_fact(message, {"name": name, "evidence": body}, "medications")


def _groups(*facts):
    projected = state.project(list(facts))
    return ({fid: group for group, ids in projected["groups"].items() for fid in ids},
            [relation for relation in projected["relations"] if relation["type"] == "use_questioned"])


@pytest.mark.parametrize("later,own_group", [
    ("本人の合成薬Kは先週中止になりました。", "history"),
    ("本人は合成薬Kを昨日中止しました。", "history"),
    ("本人は合成薬Kを休薬中です。", "unknown"),
    ("合成薬Kを5mgから10mgへ増量しました。", "unknown"),
    ("先週中止した合成薬Kの残薬があります。", "history"),
    ("合成薬Kは中止、再開は未定です。", "unknown"),
    ("合成薬Kの記載は誤りでした。", "unknown"),
    ("先ほどの合成薬Kの記載は別の患者さんの話でした。失礼しました。", "unknown"),
])
def test_later_change_or_correction_leaves_the_older_use_unconfirmed(later, own_group):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    assert _groups(using)[0] == {using["id"]: "current"}
    groups, relations = _groups(using, report)
    assert groups == {using["id"]: "unknown", report["id"]: own_group}
    assert relations == [{"type": "use_questioned", "source_fact_id": report["id"], "target_fact_id": using["id"]}]


@pytest.mark.parametrize("later", [
    "合成薬Kは中止していません。",
    "合成薬Kは中止せず継続しています。",
    "合成薬Kは中止になっていません。",
    "合成薬Kの変更はありません。",
    "合成薬Kは来週から中止予定です。",
    "合成薬Kは来週から中止です。",
    "嘔気が出た場合は合成薬Kを中止します。",
    "合成薬Kの中止を検討しています。",
    "母は合成薬Kを昨日中止しました。",
    "別の患者さんは合成薬Kを昨日中止しました。",
    "合成薬Kの残薬を確認しました。",
    "合成薬Kを内服し、訪問を終了しました。",
    "合成薬Kは間違いなく服用しています。",
    "合成薬Kは昨日中止し、本日再開しました。",
    "合成薬Kの中止を撤回しました。",
    # An already ended past state is no later change (posting order alone decides nothing).
    "本人は以前合成薬Kを中止していました。",
])
def test_denial_plan_other_person_or_plain_mention_keeps_the_current_use(later):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    groups, relations = _groups(using, report)
    assert groups[using["id"]] == "current" and relations == []


def test_stop_reported_from_today_still_replaces_the_older_use():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", "本人は合成薬Kを本日から中止しました。")
    groups, relations = _groups(using, stop)
    assert groups == {using["id"]: "history", stop["id"]: "current"} and relations == []


def test_use_reported_after_the_stop_stays_current():
    stop, using = _fact(1, "2026-10-01", "本人の合成薬Kは中止になりました。"), _fact(2, "2026-10-10", USING)
    groups, relations = _groups(stop, using)
    assert groups[using["id"]] == "current" and relations == []


def test_change_of_another_medication_keeps_the_current_use():
    using, other = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", "本人は合成薬Lを昨日中止しました。", "合成薬L")
    assert _groups(using, other)[0][using["id"]] == "current"
    body = "合成薬Kは継続し、合成薬Lを昨日中止しました。"
    groups, relations = _groups(using, _fact(2, "2026-10-10", body), _fact(2, "2026-10-10", body, "合成薬L"))
    assert groups[using["id"]] == "current" and relations == []


def test_listed_medications_share_the_reported_stop():
    body = "合成薬Kと合成薬Lを昨日中止しました。"
    using = _fact(1, "2026-10-01", USING)
    groups, _ = _groups(using, _fact(2, "2026-10-10", body), _fact(2, "2026-10-10", body, "合成薬L"))
    assert groups[using["id"]] == "unknown"


def test_form_and_strength_do_not_hide_the_same_medication():
    using = _fact(1, "2026-10-01", "本人は合成薬K錠5mgを服用しています。", "合成薬K錠5mg")
    assert _groups(using, _fact(2, "2026-10-10", "本人は合成薬Kを本日中止しました。"))[0][using["id"]] == "unknown"
    tape = _fact(2, "2026-10-10", "本人は合成薬Kテープを昨日中止しました。", "合成薬Kテープ")
    assert _groups(using, tape)[0][using["id"]] == "current"


def test_reported_stop_is_questioned_only_by_a_correction():
    stop = _fact(1, "2026-10-01", "本人は合成薬Kを本日中止しました。")
    assert _groups(stop, _fact(2, "2026-10-10", "合成薬Kは先週から休薬中です。"))[0][stop["id"]] == "current"
    assert _groups(stop, _fact(2, "2026-10-10", "合成薬Kの中止の記載は誤りでした。"))[0][stop["id"]] == "unknown"


def test_a_withdrawn_stop_no_longer_questions_the_older_use():
    body = "本人は合成薬Kを昨日中止しました。"
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", body)
    # The withdrawal names no drug of its own; only its bound target connects it to the stop.
    withdrawal = {**_fact(3, "2026-10-11", f"投稿#2の「{body}」を撤回しました。"), "details": []}
    assert _groups(using, stop)[0][using["id"]] == "unknown"
    groups, relations = _groups(using, stop, withdrawal)
    assert groups[using["id"]] == "current" and groups[stop["id"]] == "history" and relations == []


def test_rollup_moves_the_questioned_medication_to_the_unverified_list(tmp_path):
    with closing(_ledger(tmp_path)) as ledger:
        for mid, day, body in ((1, "2026-10-01", USING), (2, "2026-10-10", "本人の合成薬Kは先週中止になりました。")):
            ledger.save_messages([_message(mid=mid, body=body, posted_at=day + "T09:00:00+09:00")])
            ledger.artifact_add("extract_llm", json.dumps({"meds": [{"name": "合成薬K", "evidence": body,
                "subject": "patient"}]}, ensure_ascii=False), project_id=1, message_id=mid,
                meta={"hash": _hash(ledger, mid), inference.VERSION_KEY: inference.CURRENT_VERSION})
        view = rollup.build_rollup(ledger.db, 1)
        assert not view.get("medications")
        assert [(row["name"], row["last"]) for row in view["unverified_medications"]] == [
            ("合成薬K", "2026-10-01T09:00:00+09:00")]
        assert [r["type"] for r in view["clinical_state"]["relations"]] == ["use_questioned"]
