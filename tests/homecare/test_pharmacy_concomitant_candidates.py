"""併用薬の候補（#718）— 完全合成。"""
from datetime import date

import pharmacy_concomitant_candidates as cc

TODAY = date(2026, 6, 1)


def test_group_by_dispense_day():
    text = "調剤 2026年3月1日\n薬A 14日分\n調剤 2026年5月10日\n薬B 7日分"
    groups = cc.group_by_dispense_day(text)
    assert len(groups) == 2
    assert groups[0]["day_text"] == "2026年3月1日" and groups[1]["day_text"] == "2026年5月10日"


def test_elapsed_fact_only_when_computable():
    assert cc.days_passed_fact("2026年3月1日", 14, TODAY) == "調剤日から日数が過ぎています"
    assert cc.days_passed_fact("2026年5月30日", 7, TODAY) is None  # まだ期間内
    assert cc.days_passed_fact(None, 14, TODAY) is None  # 日付が読めない
    assert cc.days_passed_fact("2026年3月1日", None, TODAY) is None  # 日数なし。推測しない


def test_ledger_drugs_excluded_by_default_but_visible():
    items = [{"name_text": "アムロジピン錠5mg", "day_text": "2026年5月1日", "days": 14},
             {"name_text": "ビタミンC", "day_text": None, "days": None}]
    found = cc.candidates(items, {"アムロジピン錠5mg"}, master_names=["アムロジピン錠5mg"], today=TODAY)
    first, second = found["items"]
    assert first["in_ledger"] is True and first["excluded_by_default"] is True  # 開けば見える
    assert second["in_ledger"] is False and second["excluded_by_default"] is False


def test_unmatched_still_candidate_no_judgment_text():
    items = [{"name_text": "健康食品X", "day_text": None, "days": None}]
    found = cc.candidates(items, set(), master_names=[], today=TODAY)
    item = found["items"][0]
    assert item["verification"] == "unmatched"  # 読んだ文字のまま候補
    assert "相互作用" not in str(item) and "重複" not in str(item.get("note") or "")
    assert "判定はしません" in found["note"]
    assert "同一視しません" in found["note"]
    assert "自動では登録しません" in found["note"]


def test_master_unavailable_marked_unverified():
    found = cc.candidates([{"name_text": "薬A"}], set(), master_names=None, today=TODAY)
    assert found["items"][0]["verification"] == "unverified"
