"""日付の文字のコードによる解決（#713）— 完全合成。"""
from datetime import date

from clinical_relative_dates import resolve

POST = date(2026, 6, 3)  # 水曜日


def test_simple_relative():
    assert resolve("明日往診します", POST)["date"] == date(2026, 6, 4)
    assert resolve("今日の予定", POST)["date"] == POST
    assert resolve("明後日に", POST)["date"] == date(2026, 6, 5)


def test_next_week_weekday():
    # 2026-06-03(水)の来週月曜 = 2026-06-08
    assert resolve("来週月曜日に訪問", POST)["date"] == date(2026, 6, 8)
    assert resolve("来週の金曜に", POST)["date"] == date(2026, 6, 12)


def test_full_dates_and_wareki():
    assert resolve("2026年6月10日に外泊", POST)["date"] == date(2026, 6, 10)
    assert resolve("令和8年6月10日", POST)["date"] == date(2026, 6, 10)
    assert resolve("6月10日に外泊", POST)["date"] == date(2026, 6, 10)


def test_weekday_mismatch_is_empty():
    # 2026-06-10 は水曜日。木曜と書いてあれば食い違い
    found = resolve("6月10日(木)に変更", POST)
    assert found["date"] is None and found["reason"] == "weekday_mismatch"
    ok = resolve("6月10日(水)に変更", POST)
    assert ok["date"] == date(2026, 6, 10)


def test_year_rollover_is_empty():
    # 投稿は12月。1月5日は来年に読むほかないが、年をまたぐ読みは解かない
    found = resolve("1月5日に退院", date(2026, 12, 20))
    assert found["date"] is None and found["reason"] == "year_rollover"


def test_ambiguous_and_multiple_are_empty():
    assert resolve("月曜日に変更", POST)["reason"] == "ambiguous_weekday"
    assert resolve("6月10日か6月12日に", POST)["reason"] == "multiple_dates"
    assert resolve("明日か6月12日に", POST)["reason"] == "multiple_dates"
    assert resolve("13月40日", POST)["reason"] == "impossible_date"
    assert resolve("日付なしの文", POST)["reason"] == "unresolvable"


def test_original_text_preserved():
    found = resolve("来週火曜に往診", POST)
    assert found["written"] and found["date"] == date(2026, 6, 9)
