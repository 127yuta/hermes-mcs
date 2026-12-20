"""次回処方の見込みと実際の差: 終わりの翌日・中央値の幅 — 完全合成。"""
import pytest

import homecare_catalog
import homecare_records
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions

REGISTRY = homecare_catalog.registry(["pharmacy"])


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


def _prescription(db, actor, pid, issued_on, days):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "",
                                     "lines": [{"drug_name": "合成薬", "code_system": "", "drug_code": "",
                                                "dose": "", "usage": "", "days": days, "started_on": issued_on,
                                                "ended_on": "", "timings": []}]}, actor=actor)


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
    stats = expected.variance(db, pid)
    assert stats["median_gap"] == -2 and stats["pairs"] == 2
    width = expected.expected_with_width(db, pid)
    assert width["expected"] == "2026-02-08" and width["adjusted"] == "2026-02-06"


@pytest.mark.parametrize("durations", [(7, 14), (14, 7)])
def test_variance_pairs_distinct_days_using_the_longest_daily_line(world, durations):
    db, actor, pid = world
    for days in durations:
        _prescription(db, actor, pid, "2026-01-01", days)
    _prescription(db, actor, pid, "2026-01-15", 14)
    assert expected.variance(db, pid) is None  # two issue days only
    _prescription(db, actor, pid, "2026-01-29", 14)
    stats = expected.variance(db, pid)
    assert stats["pairs"] == 2 and stats["median_gap"] == 0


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
    assert expected.variance(db, pid) is None


def test_only_daily_lines_set_the_expectation(world):
    db, actor, pid = world
    line = {"drug_name": "合成薬", "dose": "", "usage": "", "started_on": "2026-01-01", "timings": []}
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-01", "institution": "合成医院",
                              "lines": [{**line, "days": 14, "line_kind": "regular"},
                                        {**line, "drug_name": "合成頓用薬", "days": 60, "line_kind": "prn"},
                                        {**line, "drug_name": "合成外用薬", "days": 90, "line_kind": "topical"},
                                        {**line, "drug_name": "合成注射薬", "days": 90, "line_kind": "injection"}]},
                         actor=actor)
    assert expected.expected_next(db, pid) == "2026-01-15"
    # 区分の記録がない行は従来どおり数える
    prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-01-10", "institution": "合成医院",
                              "lines": [{**line, "started_on": "2026-01-10", "days": 28},
                                        {**line, "drug_name": "合成頓用薬", "started_on": "2026-01-10", "days": 90,
                                         "line_kind": "prn"}]}, actor=actor)
    assert expected.expected_next(db, pid) == "2026-02-07"

def _rx_lines(db, actor, pid, issued_on, lines):
    return prescriptions.create(db, {"patient_id": pid, "issued_on": issued_on, "institution": "合成医院",
                                     "department": "", "prescriber": "合成医", "note": "", "lines": lines},
                                actor=actor)


def _full_line(drug_name, days, started_on, ended_on="", line_kind="regular"):
    return {"drug_name": drug_name, "code_system": "", "drug_code": "", "dose": "", "usage": "",
            "days": days, "started_on": started_on, "ended_on": ended_on, "timings": [], "line_kind": line_kind}


def test_provenance_names_the_prescription_and_the_derivation(world):
    """見込み日の出典: どの処方の、いつまでの服用期間か、終わりはどう決まったかが分かる（#624）。"""
    db, actor, pid = world
    rx = _rx_lines(db, actor, pid, "2026-01-01", [_full_line("合成薬", 28, "2026-01-03")])
    width = expected.expected_with_width(db, pid)
    assert width["basis"]["prescription_id"] == rx["prescription_id"]
    assert width["basis"]["institution"] == "合成医院" and width["basis"]["issued_on"] == "2026-01-01"
    assert width["basis"]["end"] == "2026-01-30" and width["basis"]["derivation"] == "started_days"
    assert width["basis"]["days"] == 28


def test_provenance_marks_issue_day_substitution_and_entered_end(world):
    """開始日のない行は交付日の代用と分かり、終了日の入力は入力と分かる。黙って代用しない。"""
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [_full_line("合成薬", 7, "")])
    width = expected.expected_with_width(db, pid)
    assert width["basis"]["derivation"] == "issue_day_substituted" and width["basis"]["end"] == "2026-01-07"
    other = homecare_records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=world[1],
                                    registry=REGISTRY)["patient_id"]
    _rx_lines(db, actor, other, "2026-01-01", [_full_line("合成薬", 14, "2026-01-01", ended_on="2026-01-05")])
    width = expected.expected_with_width(db, other)
    assert width["basis"]["derivation"] == "entered_end" and width["basis"]["end"] == "2026-01-05"


def test_provenance_follows_the_longest_counted_line(world):
    """7日と28日の混在では28日の行が出典になる。頓服の長い行は出典にならない。"""
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [_full_line("合成薬7日", 7, "2026-01-01"),
                                             _full_line("合成薬28日", 28, "2026-01-01"),
                                             _full_line("合成頓服60日", 60, "2026-01-01", line_kind="prn")])
    width = expected.expected_with_width(db, pid)
    assert width["expected"] == "2026-01-29"
    assert width["basis"]["days"] == 28 and width["basis"]["end"] == "2026-01-28"


def test_holiday_prep_rows_carry_the_provenance(world):
    """休日準備・期限超過の一覧の行にも出典が乗る。出典なしの見込み日を出さない。"""
    import pharmacy_holiday_prep as prep
    db, actor, pid = world
    _rx_lines(db, actor, pid, "2026-01-01", [_full_line("合成薬", 28, "2026-01-01")])
    rows = prep.overdue(db, "2026-02-10")["patients"]
    assert rows and rows[0]["basis"]["end"] == "2026-01-28"
    assert rows[0]["basis"]["derivation"] == "started_days"
    due = prep.due_during(db, "2026-01-20", "2026-02-05")["patients"]
    assert due and due[0]["basis"]["prescription_id"] == rows[0]["basis"]["prescription_id"]

