"""合成の書面で、記録と突き合わせる位置と対象を確かめる。"""
import pytest

import homecare_precheck as check

A = check.Drug("合成薬A錠", ("5mg",), ("1錠",), ("2回",), ("7日",), daily_dose=("2錠",))
OLD = check.Drug("合成薬A錠", ("3mg",), previous=True)
B = check.Drug("合成薬B錠", ("8mg",))
NOTE = "合成の連絡では青い目印を使う"
DATA = check.Material((A, OLD, B), (("訪問", "2026-05-03"),), ("合成 花子", "合成 一郎"),
                      ("合成一郎",), ("合成医院",), (NOTE + "。短い。",))


def run(value, material=DATA):
    return check.compare([check.Text("memo", "メモ", value)], material)


@pytest.mark.parametrize("text", [
    "", "合成薬Ａ錠５．０ ｍｇ １回１錠、１日２回、７日分。残薬5錠。",
    "合成薬A錠5㎎、残薬5錠。合成薬B錠8mg", "合成薬A錠3mgから5mgに変更",
    "訪問は令和8年5月3日（日）。次回5/3。訪問2026-05-03。訪問５月３日",
    "合成医院 御中\n合成 一郎。短い。5/4。", "合成薬A錠 1日2錠",
    "あ" * check.MAX_SOURCE_CHARS])
def test_equivalent_or_out_of_scope(text):
    assert not run(text).issues


@pytest.mark.parametrize(("text", "found", "kind", "against"), [
    ("前文。合成薬Ａ錠８ｍｇ、合成薬B錠8mg", "８ｍｇ", "amount", "5mg"),
    ("合成薬A錠1回2錠", "2錠", "amount", "1錠"),
    ("合成薬A錠1日3回", "3回", "amount", "2回"),
    ("合成薬A錠2日分", "2日分", "amount", "7日"),
    ("合成薬A錠1日4錠", "4錠", "amount", "2錠"),
    ("合成薬C錠5mg", "合成薬C錠", "drug", "合成薬A錠"),
    ("次回5/3（月）", "5/3（月）", "date", "日"),
    ("開始5月4日", "5月4日", "date", "2026-05-03"),
    ("患者は合成　花子です", "合成　花子", "party", "氏名"),
    ("合成別院 御中", "合成別院 御中", "party", "合成医院"),
    (NOTE, NOTE, "party", "内部"),
])
def test_exact_source_span(text, found, kind, against):
    issue, = run(text).issues
    assert issue.found == text[issue.start:issue.end] == found
    assert issue.kind == kind and against in issue.against and issue.item == "memo"


def test_invalid_dates_and_disabled_kinds():
    result = run("訪問 2/30、開始 2026年13月2日")
    assert result.unread_dates == 2 and not result.issues
    assert not check.compare([check.Text("other", "併用薬", "合成薬C錠5mg", ("party",))], DATA).issues
    with pytest.raises(ValueError, match="invalid_fields"):
        run("あ" * (check.MAX_SOURCE_CHARS + 1))
