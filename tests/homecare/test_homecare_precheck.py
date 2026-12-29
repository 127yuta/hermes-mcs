"""合成の書面で、記録と突き合わせる位置と対象を確かめる。"""
import pytest

import homecare_precheck as check

A = check.Drug("合成薬A錠", ("5mg",), ("1錠",), ("2回",), ("7日",), daily_dose=("2錠",))
OLD = check.Drug("合成薬A錠", ("3mg",), previous=True)
B = check.Drug("合成薬B錠", ("8mg",))
NOTE = "合成の連絡では青い目印を使う"
DATA = check.Material((A, OLD, B), (("訪問", "2026-05-03"), ("開始日", "2026-05-03"), ("次回", "2026-05-03")), ("合成 花子", "合成 一郎"),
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


@pytest.mark.parametrize("value", ["処方変更 1回1/2錠", "開始 １／２ 包", "処方 1/2カプセル", "変更 1/2mg",
                                   "1回半錠を服用", "1日一錠を服用", "粘着テープを使う",
                                   "医療用粘着テープを使う", "サージカルテープを使う"])
def test_dose_words_are_neither_dates_nor_drug_names(value):
    result = run(value)
    assert not result.issues and result.unread_dates == 0


@pytest.mark.parametrize("value", ["残薬は7日分", "残り7日分", "血糖120mg/dL", "血糖１２０ｍｇ／ｄＬ",
                                   "残薬は約7日分", "残りおよそ7日分", "残薬があと7日分",
                                   "1回量10mg", "1日量20mg", "20mg/日", "血糖120mg/L", "10mg/kg"])
def test_amounts_with_different_roles(value):
    drug = check.Drug("合成薬A錠", ("5mg",), ("10mg",), days=("14日",), daily_dose=("20mg",))
    assert not run("合成薬A錠、" + value, check.Material((drug,))).issues


def test_compare_dose_in_its_own_unit():
    issue, = run("合成薬A錠、1回量10mg").issues
    assert issue.found == "10mg" and "1錠" in issue.against and "換算していません" in issue.against
    drug = check.Drug("合成薬A錠", ("5mg",), ("10mg",), daily_dose=("20mg",))
    result = run("合成薬A錠、1回量5mg、1日量5mg", check.Material((drug,)))
    assert [issue.against for issue in result.issues] == ["10mg", "20mg"]


def test_daily_dose_after_slash_is_not_a_lab_value():
    drug = check.Drug("合成薬A錠", ("5mg",), daily_dose=("20mg",))
    issue, = run("合成薬A錠40mg/日", check.Material((drug,))).issues
    assert (issue.found, issue.against) == ("40mg/日", "20mg")


@pytest.mark.parametrize("start", ["朝", "12月20日", "20日"])
def test_time_of_day_does_not_admit_old_strength(start):
    issue, = run(f"合成薬A錠3mgを{start}から服用").issues
    assert (issue.found, issue.against) == ("3mg", "5mg")
    assert not run("合成薬A錠３ ｍｇから５ｍｇ").issues


def test_drug_names_are_prepared_once_and_missing_master_is_explained(monkeypatch):
    calls = []
    original = check.medication.medication_surface

    def count(name):
        calls.append(name)
        return original(name)

    monkeypatch.setattr(check.medication, "medication_surface", count)
    data = check.Material((check.Drug("合成薬A錠5mg"),))
    result = run("合成薬A錠5mg。合成薬A錠8mg。", data)
    assert len(calls) == 1
    assert [issue.against for issue in result.issues] == ["5mg"]
    assert result.notices == ("医薬品マスターが使えないため、文中の薬の名前は一部だけ照合しています。",)


@pytest.mark.parametrize("label", ["計", "合計", "全部で", "総数", "全量"])
def test_explicit_total(label):
    drug = check.Drug("合成薬A錠", total=("28錠",))
    for gap in ("、", "\r\n"):
        value = f"合成薬A錠{gap}{label} ８２錠"
        issue, = run(value, check.Material((drug,))).issues
        assert issue.found == value[issue.start:issue.end] == "８２錠"
        assert issue.against == "28錠"


@pytest.mark.parametrize("value", ["82錠", "残薬は計82錠", "計28錠", "計82錠/日",
                                   "合成薬B錠、合計82錠", "\n\n計82錠", "\n備考\n計82錠"])
def test_no_ambiguous_total(value):
    data = check.Material((check.Drug("合成薬A錠", total=("28錠",)), check.Drug("合成薬B錠", total=("2錠",))))
    assert not run("合成薬A錠、" + value, data).issues


@pytest.mark.parametrize("text", ["訪問日：5/4", "訪問日は 5月4日", "5/4に訪問", "5/4 訪問"])
def test_attached_date_uses_only_its_role(text):
    data = check.Material(dates=(("訪問日", "2026-05-03"), ("処方日", "2026-05-04")))
    issue, = run(text, data).issues
    assert "訪問日" in issue.against and "処方日" not in issue.against
    assert not run("訪問の相談、5/4。調剤日5/4。", data).issues


@pytest.mark.parametrize("role", ["調剤日", "処方日", "開始", "終了", "変更", "次回訪問日"])
def test_roles_cannot_borrow_the_visit_date(role):
    data = check.Material(dates=(("訪問日", "2026-05-03"), (role, "2026-05-04")))
    issue, = run(role + "5/3", data).issues
    assert "2026-05-04" in issue.against
    assert not run(role + "5/4", data).issues


@pytest.mark.parametrize("text", ["前回訪問日5/1。", "前回の訪問（5/1）から残薬が減った。", "前回（5/1）の処方と同じ。"])
def test_a_previous_date_is_not_compared_with_this_visit(text):
    data = check.Material(dates=(("訪問日", "2026-05-03"), ("処方日", "2026-05-02")))
    assert not run(text, data).issues


@pytest.mark.parametrize("label", ["次の訪問は", "次回訪問予定日は", "次回の訪問予定は"])
def test_the_next_visit_is_compared_with_the_next_plan_only(label):
    data = check.Material(dates=(("訪問日", "2026-05-03"), ("次回訪問日", "2026-05-17")))
    assert not run(label + "5/17", data).issues
    issue, = run(label + "5/3", data).issues
    assert "2026-05-17" in issue.against


@pytest.mark.parametrize("text", ["残薬：合成薬A錠、計82錠", "残り：合成薬A錠\n計82錠",
                                  "合成薬A錠、小計82錠", "合成薬A錠、累計82錠"])
def test_subtotals_and_remaining_stock_are_not_course_totals(text):
    assert not run(text, check.Material((check.Drug("合成薬A錠", total=("28錠",)),))).issues


def test_two_courses_of_the_same_drug_do_not_identify_a_total():
    data = check.Material((check.Drug("合成薬A錠", total=("28錠",)), check.Drug("合成薬A錠", total=("14錠",))))
    assert not run("合成薬A錠、計82錠", data).issues


@pytest.mark.parametrize(("label", "count"), [
    ("1日計", 4), ("１日合計", 4), ("1日の合計", 4), ("1日量の合計", 4), ("1回計", 2), ("1回の合計", 2), ("合計", 56)])
def test_dose_sums_have_their_own_quantity(label, count):
    drug = check.Drug("合成薬A錠", per_dose=("2錠",), daily_dose=("4錠",), total=("56錠",))
    data = check.Material((drug,))
    assert not run(f"合成薬A錠 {label}{count}錠", data).issues
    issue, = run(f"合成薬A錠 {label}8錠", data).issues
    assert (issue.kind, issue.found, issue.against) == ("amount", "8錠", f"{count}錠")


@pytest.mark.parametrize("label", ["朝夕計", "朝昼夕計", "朝・夕合計", "朝と寝る前計", "朝食後合計", "朝夕の合計"])
def test_partial_timing_sum_is_not_a_daily_or_course_total(label):
    data = check.Material((check.Drug("合成薬A錠", daily_dose=("6錠",), total=("84錠",)),))
    assert not run(f"合成薬A錠 {label}4錠", data).issues


@pytest.mark.parametrize("text", ["前回訪問時（11/10）", "前回の訪問時(11/10)", "前々回（11/3）",
                                  "前回処方時の11/10", "前回受診時（11/10）"])
def test_previous_dates_in_a_sentence_with_this_visit(text):
    data = check.Material(dates=(("訪問日", "2026-11-17"), ("処方日", "2026-11-16")))
    issue, = run(text + "と今回の訪問日11/16を比較", data).issues
    assert issue.found == "11/16" and "2026-11-17" in issue.against


@pytest.mark.parametrize("text", ["訪問時に半錠(1/2)", "訪問時に半包（１／２）", "訪問時に半錠 （ 1/2 ）",
                                  "訪問時に半錠(1/32)"])
def test_fraction_in_parentheses_after_a_dose_unit_is_not_a_date(text):
    result = run(text)
    assert not result.issues and result.unread_dates == 0


@pytest.mark.parametrize("text", ["訪問(1/2)", "（1/2）に訪問"])
def test_visit_date_inside_parentheses_is_still_checked(text):
    issue, = run(text).issues
    assert issue.kind == "date" and issue.found == "1/2"


def test_explicit_unit_changes_need_review_but_unreadable_doses_are_explained():
    med = check.Drug("合成薬A錠", per_dose=("0.5錠",), total=("28錠",))
    data = check.Material((med,))
    assert not run("合成薬A錠1回０．５錠", data).issues
    for text, expected in (("1回5錠", "0.5錠"), ("1回0.5mg", "0.5錠"), ("合計28枚", "28錠")):
        issue, = run("合成薬A錠 " + text, data).issues
        assert issue.kind == "amount" and expected in issue.against
    for text in ("1回0.5", "1回量 5不明"):
        result = run("合成薬A錠 " + text, data)
        assert not result.issues and any("単位" in note for note in result.notices)
    unknown = check.Material((check.Drug("合成薬A錠", per_dose=("5",)),))
    result = run("合成薬A錠 1回5錠", unknown)
    assert not result.issues and any("記録の単位" in note for note in result.notices)


def test_output_declarations_bind_allowed_kinds_and_reject_unknown():
    assert set(check.OUTPUT_DECLARATIONS) >= {
        "document", "daily-visits", "schedule-patient", "schedule-facility", "schedule-organization",
    }
    schedule_spec = check.declaration("schedule-patient")
    assert schedule_spec.kinds == ("date", "party") and schedule_spec.tracks_source_change is True
    daily_spec = check.declaration("daily-visits")
    assert daily_spec.kinds == ("date", "party", "amount")
    with pytest.raises(ValueError, match="unknown_output_kind"):
        check.declaration("unknown-output")
    # Schedule declarations exclude drug checks, so drug mentions do not emit drug issues or master notices.
    result = check.compare_output(
        "schedule-patient",
        [check.Text("row.0", "1行目", "訪問 2026-05-04（月） 合成薬C錠5mg 合成 花子")],
        DATA,
    )
    assert {issue.kind for issue in result.issues} == {"date", "party"}
    assert result.notices == ()
