"""Later posts that mention, but do not stop, a current medication, on fully synthetic reports."""
from datetime import datetime

import pytest

import patient_context_projection as state

USING = "本人は合成薬Kを服用しています。"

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
    # A quoted or asked stop, a restart in the same post, another owner, or a heading.
    "「合成薬K中止」の指示は出ていません。",
    "合成薬Kは中止、という理解でよいでしょうか。",
    "合成薬Kは中止したそうですか？",
    "合成薬Kを昨日中止しましたが、主治医の指示で本日再開しました。",
    "デイサービスは合成薬Kの副作用が疑われたため中止となりました。",
    "【保留】合成薬K、増量の件",
]


def _fact(mid, day, body, name="合成薬K"):
    message = {"project_id": 1, "message_id": mid, "content_hash": str(mid) * 64, "body_text": body,
               "body_state": "full", "posted_at": day,
               "posted_at_ts": datetime.fromisoformat(day + "T10:00:00+09:00").timestamp()}
    return state.clinical_state_fact(message, {"name": name, "evidence": body}, "medications")


def _groups(*facts):
    return {fid: group for group, ids in state.project(list(facts))["groups"].items() for fid in ids}


@pytest.mark.parametrize("later", KEEPS_USE)
def test_later_mention_without_a_stop_of_this_drug_keeps_the_current_use(later):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    assert _groups(using, report)[using["id"]] == "current"


def test_stop_reported_from_today_still_replaces_the_older_use():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", "本人は合成薬Kを本日から中止しました。")
    assert _groups(using, stop) == {using["id"]: "history", stop["id"]: "current"}


def test_use_reported_after_the_stop_stays_current():
    stop, using = _fact(1, "2026-10-01", "本人の合成薬Kは中止になりました。"), _fact(2, "2026-10-10", USING)
    assert _groups(stop, using)[using["id"]] == "current"


@pytest.mark.parametrize("later,own_group", [
    ("本人の合成薬Kは先週中止になりました。", "history"),
    ("本人は合成薬Kを休薬中です。", "unknown"),
    ("合成薬Kを5mgから10mgへ増量しました。", "unknown"),
])
def test_later_report_keeps_its_own_period(later, own_group):
    using, report = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", later)
    assert _groups(using, report)[report["id"]] == own_group


@pytest.mark.parametrize("body", ["本人は合成薬Lを昨日中止しました。", "合成薬Kは継続し、合成薬Lを昨日中止しました。"])
def test_a_stop_of_another_drug_keeps_the_current_use(body):
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-10", body, "合成薬L")
    assert _groups(using, stop)[using["id"]] == "current"


def test_use_and_stop_of_the_same_day_are_a_conflict():
    using, stop = _fact(1, "2026-10-01", USING), _fact(2, "2026-10-01", "本人は合成薬Kを本日から中止しました。")
    assert _groups(using, stop) == {using["id"]: "conflict", stop["id"]: "conflict"}
