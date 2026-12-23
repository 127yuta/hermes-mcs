"""Later posts that question an older current medication, on fully synthetic reports."""
from contextlib import closing
from datetime import datetime
from itertools import permutations
import json

import pytest

import inference_version as inference
import patient_context_projection as state
import rollup
from clinical_scope import source_medication_doubts
from extract_testkit import _hash, _ledger, _message

USING = "本人は合成薬Kを服用しています。"

QUESTIONS_USE = [
    "本人の合成薬Kは先週中止になりました。",
    "本人は合成薬Kを昨日中止しました。",
    "本人は合成薬Kを休薬中です。",
    "合成薬Kは中止です。",
    "合成薬K中止中。",
    "合成薬Kは昨日で中止。",
    "合成薬K→中止",
    "合成薬Kは中止となっています。",
    "合成薬Kは中止しております。",
    "合成薬Kを中止いたしました。",
    "合成薬Kは副作用のため中断しています。",
    "合成薬Kは昨日から保留です。",
    "合成薬Kは終了しました。",
    "合成薬Kの服用は、先週で終了となっています。",
    "合成薬Kは10/5で終了しています。",
    "合成薬Kは漸減のうえ中止されました。",
    "合成薬Kを昨日中止し、経過をみています。",
    "合成薬Kを昨日中止しましたが、発熱はありません。",
    "合成薬Kは中止、再開は未定です。",
    "主治医の指示で合成薬Kは中止となりました。",
    "医師より合成薬K中止の指示がありました。",
    "合成薬Kは中止するよう指示がありました。",
    "娘さんより、合成薬Kを昨日中止したと連絡がありました。",
    "先週中止した合成薬Kの残薬があります。",
    "合成薬Kを昨日中止しました。眠剤は服用しています。",
    "合成薬Kを服用しています。訂正します、合成薬Kは先週中止しています。",
    "合成薬Kはやめました。",
    "合成薬Kを昨日止めました。",
    "合成薬Kは止めています。",
    "合成薬Kは処方から外れました。",
    "合成薬Kは今回の処方から外れました。",
    "合成薬Kは処方削除されました。",
    "合成薬Kは処方削除。",
    "合成薬Kはストップしています。",
    "中止薬：合成薬K",
    "【中止】合成薬K",
    "合成薬Kの記載は誤りでした。",
    "先ほどの合成薬Kの投稿を撤回します。",
    "先ほどの合成薬Kの記載は別の患者さんの話でした。失礼しました。",
]

KEEPS_USE = [
    # Another subject or object owns the stop.
    "合成薬Kは継続、入浴は中止しました。",
    "合成薬Kは継続、経管栄養は昨日中止しました。",
    "合成薬Kを服用後、点滴を終了しました。",
    "合成薬Kの服用を確認し、訪問看護を終了しました。",
    "合成薬Kは継続し、眠剤は中止しました。",
    "合成薬Kを内服し、訪問を終了しました。",
    "合成薬Kの服薬指導を終了しました。",
    "母は合成薬Kを昨日中止しました。",
    "別の患者さんは合成薬Kを昨日中止しました。",
    # Denied, planned, conditional, wished or weighed.
    "合成薬Kは中止していません。",
    "合成薬Kは中止せず継続しています。",
    "合成薬Kは中止になっていません。",
    "合成薬Kは中止にしていません。",
    "合成薬Kは中止することなく継続しています。",
    "合成薬Kは減量も中止もしていません。",
    "合成薬Kの中止の指示はありません。",
    "合成薬Kの中止基準を確認しました。",
    "合成薬Kの中止の可否を主治医に相談しました。",
    "合成薬Kは中止する方向です。",
    "合成薬Kの中止も考えています。",
    "合成薬Kの中止希望があります。",
    "合成薬Kの中止を検討しています。",
    "合成薬Kは中止、継続のどちらか未定です。",
    "合成薬Kをやめたいそうです。",
    "合成薬Kは来週から中止予定です。",
    "合成薬Kは来週から中止です。",
    "来週から合成薬Kは中止となっています。",
    "嘔気が出た場合は合成薬Kを中止します。",
    "合成薬Kはやめていません。",
    "合成薬Kは処方から外れていません。",
    # The later post itself states present use, or a past state only.
    "合成薬Kは一時中止していましたが、現在は服用しています。",
    "入院中は合成薬Kを中止していましたが、退院後は服用しています。",
    "合成薬Kは昨日中止し、本日再開しました。",
    "先週中止した合成薬Kを再開しました。",
    "前医では合成薬Kを中止していたそうです。",
    "本人は以前合成薬Kを中止していました。",
    "本人は以前合成薬Kを中止しました。",
    # Dose, regimen and handling changes: the drug is still in use.
    "合成薬Kを増量しました。",
    "合成薬Kを5mgから10mgへ増量しました。",
    "合成薬Kを本日から5mgへ増量して継続しています。",
    "合成薬Kの減量は難しいとのことです。",
    "合成薬Kは一包化に変更しました。",
    "合成薬Kの管理をご家族に変更しました。",
    "合成薬Kを後発品へ変更しました。",
    "合成薬Kの服用時間を朝から夕へ変更しました。",
    "合成薬Kの変更はありません。",
    # Correction words that are not about this drug's record.
    "合成薬Kの飲み誤りに注意してください。",
    "合成薬Kは誤りのないよう一包化しています。",
    "合成薬Kの処方箋の訂正を依頼しました。",
    "合成薬Kを服用しています。訪問日の記載は誤りでした。",
    "合成薬Kの記載は誤りではありません。",
    "合成薬Kの中止を撤回しました。",
    "合成薬Kの残薬を確認しました。",
    # The stop must be affirmed and must refer to this medication.
    "「合成薬K中止」の指示は出ていません。",
    "合成薬Kは中止、という理解でよいでしょうか。",
    "合成薬Kは中止したそうですか？",
    "合成薬Kを昨日中止しましたが、主治医の指示で本日再開しました。",
    "デイサービスは合成薬Kの副作用が疑われたため中止となりました。",
    "【保留】合成薬K、増量の件",
    "合成薬Kを中止したとの報告はありません。",
    "合成薬Kを中止したとの報告がありましたか？",
    "合成薬Kを昨日中止したそうですが、本当ですか？",
    "合成薬Kを本日中止したのではありません。",
    "合成薬Kの影響でリハビリを中止しました。",
    "合成薬Kの副作用が疑われたため入浴を本日保留しました。",
    "「合成薬Kを本日中止しました。」との記載は誤りです。",
    "合成薬Kは昨日中止となりましたが、今朝は服用しています。",
    "合成薬Kを本日中止しましたが、医師からの指示で服用を再開しています。",
]


# The text-only API and the projection share the same reading of the evidence.
@pytest.mark.parametrize("quote,expected", [
    ("合成薬Kを減量して中止しました。", {"use"}),
    ("合成薬Kを中止したとの報告はありません。", set()),
    ("合成薬Kを一時中止しましたが、現在は服用しています。", set()),
    ("合成薬Kを中止した方がよいでしょうか。", set()),
    ("合成薬Kの服用の記載は誤りでした。", {"use"}),
    ("合成薬Kの中止の記載は誤りでした。", {"stop"}),
])
def test_wording_rule_reads_only_a_bound_stop_or_correction(quote, expected):
    assert source_medication_doubts(quote, "合成薬K") == expected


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
def test_later_report_keeps_its_own_period(later, own_group):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    # Questioning an older use must not relabel the period of the newer report.
    assert _groups(using, report)[0][report["id"]] == own_group


@pytest.mark.parametrize("later", QUESTIONS_USE)
def test_later_stop_or_correction_leaves_the_older_use_unconfirmed(later):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    assert _groups(using)[0] == {using["id"]: "current"}
    groups, relations = _groups(using, report)
    assert groups[using["id"]] == "unknown"
    assert relations == [{"type": "use_questioned", "source_fact_id": report["id"], "target_fact_id": using["id"]}]


@pytest.mark.parametrize("later", KEEPS_USE)
def test_later_mention_without_a_stop_of_this_drug_keeps_the_current_use(later):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    groups, relations = _groups(using, report)
    assert groups[using["id"]] == "current" and relations == []


def test_stop_reported_from_today_still_replaces_the_older_use():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", "本人は合成薬Kを本日から中止しました。")
    groups, relations = _groups(using, stop)
    assert groups == {using["id"]: "history", stop["id"]: "current"} and relations == []


def test_use_and_stop_of_the_same_day_are_a_conflict():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-01", "本人は合成薬Kを本日から中止しました。")
    assert _groups(using, stop) == ({using["id"]: "conflict", stop["id"]: "conflict"}, [])


def test_use_reported_after_the_stop_stays_current():
    stop, using = _fact(1, "2026-10-01", "本人の合成薬Kは中止になりました。"), _fact(2, "2026-10-10", USING)
    groups, relations = _groups(stop, using)
    assert groups[using["id"]] == "current" and relations == []


@pytest.mark.parametrize("body,other,expected", [
    ("本人は合成薬Lを昨日中止しました。", None, "current"),
    ("合成薬Kは継続し、合成薬Lを昨日中止しました。", "合成薬L", "current"),
    # 合成薬K is written inside the longer name of another drug.
    ("合成薬Kは継続、合成薬K加Lは昨日中止しました。", "合成薬K加L", "current"),
    ("合成薬Kと合成薬Lを昨日中止しました。", "合成薬L", "unknown"),
    ("中止薬：合成薬L、合成薬K", "合成薬L", "unknown"),
    ("合成薬Kを昨日中止し、合成薬Lを服用しています。", "合成薬L", "unknown"),
])
def test_a_stop_belongs_only_to_the_drug_it_is_written_of(body, other, expected):
    using = _fact(1, "2026-10-01", USING)
    later = ([_fact(2, "2026-10-10", body)] if "合成薬K" in body else []) + [_fact(2, "2026-10-10", body, other or "合成薬L")]
    assert _groups(using, *later)[0][using["id"]] == expected
    if other == "合成薬L" and expected == "current":
        assert _groups(using, later[-1])[0][using["id"]] == "current"


@pytest.mark.parametrize("name", ["合成薬Ｋ", "合成薬K錠", "合成薬K5mg"])
def test_a_stop_with_a_variant_name_questions_but_does_not_replace_the_older_use(name):
    using = _fact(1, "2026-10-01", USING)
    stop = _fact(2, "2026-10-10", f"本人は{name}を本日から中止しました。", name)
    for reports in permutations((using, stop)):
        groups, relations = _groups(*reports)
        assert groups == {using["id"]: "unknown", stop["id"]: "current"}
        assert relations == [{"type": "use_questioned", "source_fact_id": stop["id"], "target_fact_id": using["id"]}]


def test_form_and_strength_do_not_hide_the_same_medication():
    using = _fact(1, "2026-10-01", "本人は合成薬K錠5mgを服用しています。", "合成薬K錠5mg")
    assert _groups(using, _fact(2, "2026-10-10", "本人は合成薬Kを本日中止しました。"))[0][using["id"]] == "unknown"
    tape = _fact(2, "2026-10-10", "本人は合成薬Kテープを昨日中止しました。", "合成薬Kテープ")
    assert _groups(using, tape)[0][using["id"]] == "current"


def test_reported_stop_is_questioned_only_by_a_correction():
    stop = _fact(1, "2026-10-01", "本人は合成薬Kを本日中止しました。")
    assert _groups(stop, _fact(2, "2026-10-10", "合成薬Kは先週から休薬中です。"))[0][stop["id"]] == "current"
    for body in ("合成薬Kの中止の記載は誤りでした。", "合成薬Kの中止を撤回しました。"):
        assert _groups(stop, _fact(2, "2026-10-10", body))[0][stop["id"]] == "unknown"


STOP = "本人は合成薬Kを昨日中止しました。"


def test_a_late_report_of_an_earlier_stop_does_not_displace_a_more_recent_event():
    using = _fact(1, "2026-10-01", USING)
    old = _fact(3, "2026-10-11", "本人は2026年9月1日に合成薬Kを中止しました。")
    future = _fact(4, "2026-10-11", "本人は2026年11月1日に合成薬Kを中止しました。")
    assert _groups(using, old, future)[0][using["id"]] == "current"
    stop = _fact(2, "2026-10-10", STOP)
    for facts in permutations([using, stop, old]):
        groups, relations = _groups(*facts)
        assert groups[using["id"]] == "unknown" and relations[0]["source_fact_id"] == stop["id"]


@pytest.mark.parametrize("quote,body", [
    ("合成薬Kは中止", "合成薬Kは中止、という理解でよいでしょうか。"),
    ("合成薬Kを中止した", "合成薬Kを中止したとの報告はありません。"),
    ("合成薬Kを本日中止しました。", "「合成薬Kを本日中止しました。」の記載は誤りです。"),
    ("合成薬Kを昨日中止しました", "合成薬Kを昨日中止しましたが、本日再開しました。"),
])
def test_clipped_evidence_cannot_turn_the_start_of_a_sentence_into_a_stop(quote, body):
    using = _fact(1, "2026-10-01", USING)
    message = {"project_id": 1, "message_id": 2, "body_text": body, "body_state": "full",
               "posted_at_ts": datetime.fromisoformat("2026-10-10T10:00:00+09:00").timestamp()}
    report = state.clinical_state_fact(message, {"name": "合成薬K", "evidence": quote}, "medications")
    assert report["evidence"] == quote
    assert _groups(using, report)[0][using["id"]] == "current"


@pytest.mark.parametrize("text", [
    "合成薬Kを昨日中止しましたが、再開時期は未定です。",
    "合成薬Kを昨日中止し、再開予定です。",
    "合成薬Kを昨日中止し、本日再開しますか？",
    "合成薬Kを昨日中止したため残薬があります。",
    "合成薬Kを中止しましたので経過を見ています。",
    "合成薬Kを中止したと連絡を受けました。",
    "合成薬Kを昨日中止しましたが、訪問を再開しました。",
])
def test_a_separate_action_or_a_restart_question_does_not_undo_a_stop(text):
    using = _fact(1, "2026-10-01", USING)
    assert _groups(using, _fact(2, "2026-10-10", text))[0][using["id"]] == "unknown"


@pytest.mark.parametrize("restart", ["合成薬Kを再開しました。", "本人は本日合成薬Kの服用を再開しました。"])
def test_an_explicit_restart_cancels_only_the_extra_doubt_on_an_earlier_name_only_report(restart):
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", STOP)
    later = _fact(3, "2026-10-11", restart)
    for facts in permutations([using, stop, later]):
        groups, relations = _groups(*facts)
        assert groups[using["id"]] == "current" and groups[stop["id"]] == "history" and relations == []
    corrected = _fact(4, "2026-10-02", "合成薬Kの服用の記載は誤りでした。")
    assert _groups(using, corrected, stop, later)[0][using["id"]] == "unknown"
    again = _fact(5, "2026-10-12", STOP)
    assert _groups(using, stop, later, again)[0][using["id"]] == "unknown"


@pytest.mark.parametrize("restart", [
    "合成薬Kを再開していません。", "合成薬Kは明日から再開予定です。", "合成薬Kを10/8に再開しました。",
    "合成薬Kを再開しましたか？", "合成薬Kの服薬指導を再開しました。", "母は合成薬Kを再開しました。",
    "合成薬Kを再開したとの連絡はありません。",
])
def test_a_restart_must_belong_to_this_drug_and_postdate_the_stop(restart):
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", STOP)
    assert _groups(using, stop, _fact(3, "2026-10-11", restart))[0][using["id"]] == "unknown"


def test_a_restart_cannot_revive_the_pre_stop_dose_or_survive_its_own_withdrawal():
    text = "本人は合成薬Kを5mg服用中です。"
    message = {"project_id": 1, "message_id": 1, "body_text": text, "body_state": "full",
               "posted_at_ts": datetime.fromisoformat("2026-10-01T10:00:00+09:00").timestamp()}
    dose = state.clinical_state_fact(message, {"name": "合成薬K", "dose": "5mg", "evidence": text}, "medications")
    stop, restart = _fact(2, "2026-10-10", STOP), _fact(3, "2026-10-11", "合成薬Kを再開しました。")
    assert _groups(dose)[0][dose["id"]] == "current"
    assert _groups(dose, stop, restart)[0][dose["id"]] == "unknown"
    using = _fact(1, "2026-10-01", USING)
    withdrawal = _fact(4, "2026-10-12", "投稿#3の「合成薬Kを再開しました。」を撤回しました。")
    assert _groups(using, stop, restart, withdrawal)[0][using["id"]] == "unknown"


def test_withdrawal_without_any_drug_details_keeps_the_older_use_current():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", STOP)
    # The withdrawal names no drug of its own; only its bound target connects it to the stop.
    withdrawal = {**_fact(3, "2026-10-11", f"投稿#2の「{STOP}」を撤回しました。"), "details": []}
    assert _groups(using, stop)[0][using["id"]] == "unknown"
    groups, relations = _groups(using, stop, withdrawal)
    assert groups[using["id"]] == "current" and groups[stop["id"]] == "history" and relations == []


def test_a_stop_that_a_later_post_withdraws_no_longer_questions_the_older_use():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", STOP)
    withdrawal = _fact(3, "2026-10-11", f"合成薬Kについて、投稿#2の「{STOP}」を撤回します。継続しています。")
    assert _groups(using, stop)[0][using["id"]] == "unknown"
    groups, relations = _groups(using, stop, withdrawal)
    assert groups[using["id"]] == "current" and relations == []


@pytest.mark.parametrize("body", [f"投稿#2の「{STOP}」を撤回しました。", f"前回の「{STOP}」は誤りです。"])
def test_a_bound_withdrawal_keeps_the_older_use_unconfirmed_by_the_existing_value_comparison(body):
    # The withdrawal repeats the stop inside its quote and is itself unknown, so the values stay unsettled.
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", STOP)
    groups, relations = _groups(using, stop, _fact(3, "2026-10-11", body))
    assert groups[using["id"]] == "unknown" and groups[stop["id"]] == "history" and relations == []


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
