"""同梱の電子処方箋用法マスタについて、現行版の収録範囲と検索・照合を確かめる。"""
from collections import Counter

import pharmacy_usage_master as master


def test_current_sheet_only():
    assert master.EDITION == "20251101"
    entries = [master.get(code) for code in master._index()]
    assert len(entries) == 1803
    assert all(row["start"] <= "20261220" <= row["end"] for row in entries)
    assert Counter(row["site"] for row in entries) == {0: 706, 1: 640, 2: 156, 3: 301}
    for key, count in {"guide": 101, "condition": 121, "timing": 0, "clock": 40, "interval": 0}.items():
        assert all(type(row[key]) is bool for row in entries)
        assert sum(row[key] for row in entries) == count
    assert master.get("3211100000000000") is None  # 2026-07-31終了
    assert master.DUMMY_CODE == "0X0XXXXXXXXX0000"
    assert master.get(master.DUMMY_CODE) is None
    assert master.search(master.DUMMY_CODE) == []


def test_official_fields_and_supplement_flags():
    row = master.get("1050W10000000000")
    assert row["name"] == "必要時　服用" and row["kana"] == "ヒツヨウジ　フクヨウ"
    assert row["condition"] and not row["guide"]
    assert master.get("2G50660000000000")["site"] == 2
    guide = master.get("137Z000000000000")
    assert guide["guide"] and guide["start"] == "20251101"
    assert not any(guide[k] for k in ("condition", "timing", "clock", "interval"))
    assert master.get("1050w10000000000") is None
    assert master.get(None) is None
    row["name"] = "変更"
    assert master.get("1050W10000000000")["name"] == "必要時　服用"


def test_lookup_normalization_and_limits():
    for query in ("1050w1", "１０５０Ｗ１００００００００００", "ﾋﾂﾖｳｼﾞ ﾌｸﾖｳ", "ひつようじ　ふくよう", "必要 時服用"):
        assert master.search(query, 1)[0]["code"] == "1050W10000000000"
    for query in ("", "　 ", None, [], "該当しない用法"):
        assert master.search(query) == []
    assert len(master.search("食")) == 12
    assert len(master.search("食", 1000)) == 50
    assert master.search("食", 0) == master.search("食", -1) == []
    hits = master.search("服用 朝食後")
    assert hits and all("服用" in row["name"] and "朝食後" in row["name"] for row in hits)
    hits[0]["code"] = ""
    assert master.search("朝食後")[0]["code"] == "1011000400000000"


def test_office_terms_help_lookup_but_do_not_select_or_match_for_writing():
    for text in ("毎食後", "１日３回 毎食後", "寝る前"):
        rows = master.search(text, form="1")
        assert rows and all("1" in row["forms"] for row in rows)
        assert master.match_name(text) is None
    assert master.search("毎食後", form="1")[0]["code"] == "1013044400000000"
    assert master.search("疼痛時", form="1") == []
    assert master.search("疼痛時", form="2")[0]["code"] == "1050110000000000"
    # Still show an exact but incompatible code, so it can be reported as a conflict.
    assert master.search("1050110000000000", form="1")[0]["name"] == "疼痛時　服用"


def test_exact_guide_match_and_standard_priority():
    guide = master.search("1日3回決まった時刻に服用")[0]
    assert guide["code"] == "1033Z00000000000" and guide["clock"] and guide["guide"]
    rows = master.search("服用", 50)
    assert rows and not rows[0]["guide"]


def test_fixed_daily_counts_are_explicit_in_the_official_name():
    normalized = set()
    for code in master._index():
        row = master.get(code)
        normalized.add(master.match_name(row["name"])["code"])
        if row["per_day"]:
            assert not row["variable"] and not row["specify_count"]
            assert row["name"].startswith("１日")
    assert normalized == set(master._index())
    assert master.match_name("1日3回朝昼夕食後 服用")["per_day"] == 3
    assert master.match_name("1日○回 うがい")["specify_count"]
    assert master.match_name("必要時 服用")["per_day"] is None
    assert master.match_name("必要時") is None
