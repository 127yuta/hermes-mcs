"""次回処方の見込みと実際の差: 終わりの翌日・中央値の幅 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
from rx_separate_testkit import create_separate
from rx_testkit import historical, line

REGISTRY = homecare_catalog.registry(["pharmacy"])
WIDTH_KEYS = {"pairs", "median_gap", "label", "adjusted"}


@pytest.fixture
def world(tmp_path):
    db = homecare_store_connect(tmp_path)
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    yield db, actor, pid
    db.close()


def homecare_store_connect(tmp_path):
    import homecare_store
    return homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)


def _prescription(db, actor, pid, issued_on, days, *, create=prescriptions.create):
    return create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                       "department": "", "prescriber": "合成医", "note": "",
                       "lines": [line("合成薬", days=days, started_on=issued_on)]}, actor=actor)


def test_expected_is_day_after_period_end(world):
    db, actor, pid = world
    _prescription(db, actor, pid, "2026-01-01", 14)
    assert expected.expected_next(db, pid) == "2026-01-15"


def test_variance_from_history(world):
    db, actor, pid = world
    # 14日分を3回。実際は毎回2日早く出ている → 中央値は -2
    _prescription(db, actor, pid, "2026-01-01", 14)
    _prescription(db, actor, pid, "2026-01-13", 14)  # 見込み 01-15 に対して2日早い
    _prescription(db, actor, pid, "2026-01-25", 14)  # 見込み 01-27 に対して2日早い
    width = expected.expected_with_width(db, pid)
    assert width["median_gap"] == -2 and width["pairs"] == 2
    assert width["expected"] == "2026-02-08" and width["adjusted"] == "2026-02-06"


@pytest.mark.parametrize("durations", [(7, 14), (14, 7)])
def test_variance_pairs_distinct_days_using_the_longest_daily_line(world, durations):
    db, actor, pid = world
    _prescription(db, actor, pid, "2026-01-01", durations[0])
    _prescription(db, actor, pid, "2026-01-01", durations[1], create=create_separate)
    _prescription(db, actor, pid, "2026-01-15", 14)
    reading = expected.expected_with_width(db, pid)
    assert reading["expected"] == "2026-01-29" and not WIDTH_KEYS & reading.keys()  # two issue days only
    _prescription(db, actor, pid, "2026-01-29", 14)
    reading = expected.expected_with_width(db, pid)
    assert reading["pairs"] == 2 and reading["median_gap"] == 0


@pytest.mark.parametrize("days", [1, 14])
def test_out_of_range_end_or_following_day_does_not_hide_other_patients(world, days):
    db, actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 別人", "phone": "0"},
                                    actor=actor, registry=REGISTRY)["patient_id"]
    _prescription(db, actor, pid, "9999-12-31", days)
    _prescription(db, actor, other, "2026-01-01", 14)
    readings = expected.expected_with_width_many(db, [pid, other])
    assert readings[pid] is None
    assert readings[other]["expected"] == "2026-01-15"


def test_unrepresentable_width_keeps_the_calculated_expectation(world):
    db, actor, pid = world
    for day in ("2026-01-01", "2026-01-15", "9999-12-29"):
        _prescription(db, actor, pid, day, 1)
    result = expected.expected_with_width(db, pid)
    assert result["expected"] == "9999-12-30" and "adjusted" not in result


def test_no_lines_no_expectation(world):
    db, actor, pid = world
    assert expected.expected_next(db, pid) is None
    assert expected.expected_with_width(db, pid) is None


def test_only_daily_lines_set_the_expectation(world):
    db, actor, pid = world
    start = "2026-01-01"
    prescriptions.create(db, {"patient_id": pid, "issued_on": start, "institution": "合成医院",
                              "lines": [line("合成薬", days=14, started_on=start),
                                        line("合成頓用薬", 2, form="2", times=60, started_on=start),
                                        line("合成外用薬", 3, form="3", unit="g", days=90, started_on=start),
                                        line("合成注射薬", 4, form="5", unit="mL", days=90, started_on=start)]},
                         actor=actor)
    assert expected.expected_next(db, pid) == "2026-01-15"
    # 区分の記録がない行は従来どおり数える
    historical(db, {"patient_id": pid, "issued_on": "2026-01-10", "institution": "合成医院",
                    "lines": [{"drug_name": "合成薬", "started_on": "2026-01-10", "days": 28},
                              {"drug_name": "合成頓用薬", "started_on": "2026-01-10", "days": 90, "line_kind": "prn"}]},
               actor=actor)
    assert expected.expected_next(db, pid) == "2026-02-07"

def test_report_periods_keep_each_same_day_document_and_the_patient_day(world):
    """同日2件の処方は文書件数に2件残し、患者の期限は従来どおり全体の最長終了日に従う。"""
    db, actor, pid = world
    first = _prescription(db, actor, pid, "2026-01-01", 7)
    second = _prescription(db, actor, pid, "2026-01-01", 14, create=create_separate)
    periods = expected.expectation_periods_many(db, [pid])
    rows = {(row["target_id"], row["version"]): row for row in periods["entries"]}
    assert set(rows) == {(first["prescription_id"], 1), (second["prescription_id"], 1)}
    assert rows[first["prescription_id"], 1]["end_date"] == "2026-01-07"
    assert rows[second["prescription_id"], 1]["end_date"] == "2026-01-14"
    assert {row["patient_end_date"] for row in rows.values()} == {"2026-01-14"}
    assert periods["uncomputable"] == []


def test_report_periods_name_an_interval_without_end_instead_of_measuring_zero(world):
    """終了日のない隔日内服は対象外ではなく計算不能。同日に読める処方があっても文書ごとに分ける。"""
    db, actor, pid = world
    spacing = _rx_lines(db, actor, pid, "2026-01-01",
                        [line("合成薬", days=7, started_on="2026-01-01", interval_days=2)])
    periods = expected.expectation_periods_many(db, [pid])
    assert periods["entries"] == []
    assert [(row["target_id"], row["version"]) for row in periods["uncomputable"]] == [(spacing["prescription_id"], 1)]

    countable = _prescription(db, actor, pid, "2026-01-01", 7, create=create_separate)
    periods = expected.expectation_periods_many(db, [pid])
    assert [(row["target_id"], row["end_date"]) for row in periods["entries"]] == [(countable["prescription_id"], "2026-01-07")]
    assert [(row["target_id"], row["version"]) for row in periods["uncomputable"]] == [(spacing["prescription_id"], 1)]


def test_report_periods_name_the_unreadable_same_day_document(world):
    """同日に読める処方があっても、読めない1件がある日は全体を計算不能にし、その文書を特定する。"""
    db, actor, pid = world
    historical(db, {"patient_id": pid, "issued_on": "2026-01-01",
                    "lines": [{"drug_name": "合成薬", "started_on": "2026-01-01", "days": 7}]}, actor=actor)
    unreadable = historical(db, {"patient_id": pid, "issued_on": "2026-01-01",
                                 "lines": [{"drug_name": "合成薬", "started_on": "9999-12-31", "days": 2}]}, actor=actor)
    periods = expected.expectation_periods_many(db, [pid])
    assert periods["entries"] == []
    assert [(row["target_id"], row["version"]) for row in periods["uncomputable"]] == [(unreadable["prescription_id"], 1)]


def test_report_periods_separate_uncomputable_and_voided_current_work(world):
    """読めない現行処方は実測0ではなく計算不能。取消し済みは現在業務にも文書にも残らない。"""
    db, actor, pid = world
    historical(db, {"patient_id": pid, "issued_on": "2026-01-01",
                    "lines": [{"drug_name": "合成薬", "started_on": "9999-12-31", "days": 2}]}, actor=actor)
    periods = expected.expectation_periods_many(db, [pid])
    assert periods["entries"] == []
    assert [(row["patient_id"], row["target_id"], row["version"]) for row in periods["uncomputable"]] == [(pid, 1, 1)]

    other = homecare_records.create(db, "patient", {"name": "合成 別人", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    rx = _prescription(db, actor, other, "2026-01-01", 14)
    prescriptions.void(db, rx["prescription_id"], "entry_error", "合成取消", expected_version=rx["version"], actor=actor)
    periods = expected.expectation_periods_many(db, [other])
    assert periods == {"entries": [], "uncomputable": []}


def _rx_lines(db, actor, pid, issued_on, lines):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "", "lines": lines},
                                actor=actor)



def test_provenance_names_the_prescription_and_the_derivation(world):
    """見込み日の出典: どの処方の、いつまでの服用期間か、終わりはどう決まったかが分かる（#624）。"""
    db, actor, pid = world
    rx = _rx_lines(db, actor, pid, "2026-01-01", [line("合成薬", days=28, started_on="2026-01-03")])
    width = expected.expected_with_width(db, pid)
    assert width["basis"]["prescription_id"] == rx["prescription_id"]
    assert width["basis"]["institution"] == "合成医院" and width["basis"]["issued_on"] == "2026-01-01"
    assert width["basis"]["end"] == "2026-01-30" and width["basis"]["derivation"] == "started_days"
    assert width["basis"]["days"] == 28


def test_provenance_marks_issue_day_substitution_and_entered_end(world):
    """開始日のない行は交付日の代用と分かり、終了日の入力は入力と分かる。黙って代用しない。"""
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [line("合成薬", days=7, started_on="")])
    width = expected.expected_with_width(db, pid)
    assert width["basis"]["derivation"] == "issue_day_substituted" and width["basis"]["end"] == "2026-01-07"
    other = homecare_records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=world[1],
                                    registry=REGISTRY)["patient_id"]
    _rx_lines(db, actor, other, "2026-01-01", [line("合成薬", days=14, started_on="2026-01-01", ended_on="2026-01-05")])
    width = expected.expected_with_width(db, other)
    assert width["basis"]["derivation"] == "entered_end" and width["basis"]["end"] == "2026-01-05"


def test_provenance_follows_the_longest_counted_line(world):
    """7日と28日の混在では28日の行が出典になる。頓服の長い行は出典にならない。"""
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [line("合成薬7日", days=7, started_on="2026-01-01"),
                                             line("合成薬28日", 2, days=28, started_on="2026-01-01"),
                                             line("合成頓服60回", 3, form="2", times=60, started_on="2026-01-01")])
    width = expected.expected_with_width(db, pid)
    assert width["expected"] == "2026-01-29"
    assert width["basis"]["days"] == 28 and width["basis"]["end"] == "2026-01-28"


def test_holiday_prep_rows_carry_the_provenance(world):
    """休日準備・期限超過の一覧の行にも出典が乗る。出典なしの見込み日を出さない。"""
    import pharmacy_holiday_prep as prep
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [line("合成薬", days=28, started_on="2026-01-01")])
    rows = prep.overdue(db, "2026-02-10")["patients"]
    assert rows and rows[0]["basis"]["end"] == "2026-01-28"
    assert rows[0]["basis"]["derivation"] == "started_days"
    due = prep.due_during(db, "2026-01-20", "2026-02-05")["patients"]
    assert due and due[0]["basis"]["prescription_id"] == rows[0]["basis"]["prescription_id"]



def _bare(**fields):
    row = {"line_kind": "regular", "started_on": None, "ended_on": None, "days": None, "interval_days": None,
           "direction": None}
    return {**row, **fields}


@pytest.mark.parametrize(("fields", "want"), [
    ({"started_on": "2026-01-31", "days": 14}, {"mark": "period", "start": "2026-01-31", "derivation": "started_days"}),
    ({"days": 14}, {"mark": "period", "start": "2026-01-10", "derivation": "issue_day_substituted"}),
    ({"started_on": "2026-01-12", "ended_on": "2026-01-20"}, {"mark": "period", "start": "2026-01-12",
                                                               "derivation": "entered_end"}),
    ({"line_kind": "prn", "times": 10}, {"mark": "point", "start": "2026-01-10"}),
    ({"line_kind": "topical", "days": 30}, {"mark": "point", "start": "2026-01-10"}),
    ({"line_kind": "injection", "days": 7}, {"mark": "point", "start": "2026-01-10"}),
    ({"started_on": "2026-01-10"}, {"mark": "unknown", "reason": "no_days"}),
    ({"started_on": "2026-01-10", "days": 14, "interval_days": 2}, {"mark": "unknown", "reason": "spacing"}),
    ({"started_on": "2026-01-10", "days": 14, "unreadable_direction": True}, {"mark": "unknown", "reason": "unreadable"}),
    ({"started_on": "9999-12-31", "days": 2}, {"mark": "unknown", "reason": "out_of_range"}),
    ({"started_on": "9999-12-30", "days": 2}, {"mark": "unknown", "reason": "out_of_range"}),
])
def test_line_period_names_every_outcome(fields, want):
    found = expected.line_period(_bare(**fields), "2026-01-10")
    assert {key: found[key] for key in want} == want
    if found["mark"] == "unknown":
        assert set(found) == {"mark", "reason"}


def test_line_period_crosses_month_and_leap_day():
    found = expected.line_period(_bare(started_on="2028-02-20", days=14), "2028-02-20")
    assert found["end"].isoformat() == "2028-03-04"


def test_only_unreadable_or_out_of_range_lines_stop_the_whole_expectation():
    good = {**_bare(started_on="2026-01-10", days=14), "drug_name": "合成薬A", "position": 1}
    skipped = [{**_bare(started_on="2026-01-10"), "drug_name": "合成薬B", "position": 2},
               {**_bare(started_on="2026-01-10", days=28, interval_days=2), "drug_name": "合成薬C", "position": 3}]
    assert expected.expected_after([good, *skipped], "2026-01-10") == "2026-01-24"
    for reason, stopper in (("unreadable", _bare(started_on="2026-01-10", days=7, unreadable_direction=True)),
                            ("out_of_range", _bare(started_on="9999-12-31", days=2))):
        assert reason in expected.WHOLE_UNKNOWN
        assert expected.expected_after([good, {**stopper, "drug_name": "合成薬D", "position": 4}], "2026-01-10") is None
