"""1人の患者の月のカレンダーの印と、見込み日の補正の版の照合（#628） — 完全合成。"""
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_links as links
import homecare_modules
import homecare_outlook
import homecare_visits as visits
import pharmacy_api
import pharmacy_expected
import pharmacy_notices
import pharmacy_prescriptions as prescriptions
import pharmacy_supply
from homecare_testkit import REGISTRY, patient, staff_and_patient
from rx_testkit import historical

TODAY = "2028-02-10"


@pytest.fixture
def world(db, monkeypatch):
    monkeypatch.setattr(visits, "site_today", lambda: TODAY)
    return db, *staff_and_patient(db)


def _issue(db, actor, pid, issued_on, days, hospital="合成医院", **attrs):
    return historical(db, {"patient_id": pid, "institution": hospital, "issued_on": issued_on, "prescription_kind": "regular",
                           "lines": [{"drug_name": "合成薬", "days": days}], **attrs}, actor=actor)


def _visit(db, actor, pid, day, status="planned"):
    row = visits.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": day,
                                       "start_time": "10:00", "staff_id": actor}, actor=actor)
    db.execute("UPDATE visits SET status=? WHERE visit_id=?", (status, row["visit_id"]))
    db.commit()


def _read(db, pid, start="2028-02-01", end="2028-03-31", *, registry=REGISTRY, allowed=None):
    return homecare_api.read(db, "marks", {"patient": str(pid), "from": start, "to": end}, registry=registry, allowed=allowed)


def _signs(answer):
    return [(row["date"], row["sign"]) for row in answer["marks"]]


def _adjust(db, actor, pid, rx, day, kind="next", **attrs):
    return pharmacy_api.write(db, "supply.adjust", {
        "patient": pid, "kind": kind, "date": day, "reason": "合成の残薬", "basis_prescription": rx["prescription_id"],
        "expected_basis_version": rx["version"], **attrs}, actor=actor, registry=REGISTRY)["record"]


def _correctable(db, pid):
    return pharmacy_api.read(db, "expected-next", {"patient_id": str(pid)}, registry=REGISTRY)["correctable"]


def test_the_review_of_one_patient_names_the_first_runout_of_every_source(world):
    db, actor, pid = world

    def earliest():
        return pharmacy_api.read(db, "expected-next", {"patient_id": str(pid)}, registry=REGISTRY)["earliest_runout"]

    assert earliest() is None
    _issue(db, actor, pid, "2028-02-01", 14, hospital="合成B院")  # 2/15
    first = _issue(db, actor, pid, "2028-02-02", 28, hospital="合成A院")  # 3/1
    _adjust(db, actor, pid, first, "2028-03-10", kind="runout")
    assert earliest() == {"date": "2028-02-15", "institution": "合成B院", "department": ""}


def test_visits_and_pharmacy_dates_share_a_day_over_the_month_and_the_leap_day(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2028-02-01", 28)  # 服用は 2/28 まで。見込みは 2/29
    _visit(db, actor, pid, "2028-02-29")
    _visit(db, actor, pid, "2028-02-03", "done")
    _visit(db, actor, pid, "2028-03-01", "cancelled")
    answer = _read(db, pid)
    assert _signs(answer) == [("2028-02-01", "処"), ("2028-02-03", "済"), ("2028-02-29", "予"), ("2028-02-29", "見"),
                              ("2028-02-29", "切"), ("2028-03-01", "中")]
    assert answer["unavailable"] == [] and answer["patient_id"] == pid
    assert [row["label"] for row in answer["marks"]][-1] == "訪問の中止", "a cancelled visit is not shown as planned"
    assert _signs(_read(db, pid, "2028-02-29", "2028-02-29")) == _signs(answer)[2:5], "both ends belong to the period"


def test_only_the_visits_are_marked_without_a_module(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2028-02-01", 28)
    _visit(db, actor, pid, "2028-02-29")
    assert _signs(_read(db, pid, registry=homecare_modules.Registry([]))) == [("2028-02-29", "予")]


def test_a_correction_shows_beside_the_calculated_day_and_agrees_with_the_patient_list(world):
    db, actor, pid = world
    first = _issue(db, actor, pid, "2028-02-01", 28)
    second = _issue(db, actor, pid, "2028-02-02", 14, hospital="別の合成医院")  # 2/16
    _adjust(db, actor, pid, first, "2028-03-04")
    row = _adjust(db, actor, pid, second, "2028-02-20")
    marks = [(mark["date"], mark["sign"], mark["detail"]) for mark in _read(db, pid)["marks"]
             if mark["kind"] == "pharmacy.rx_expected"]
    assert marks == [("2028-02-16", "計", "別の合成医院"), ("2028-02-20", "補", "別の合成医院"),
                     ("2028-02-29", "計", "合成医院"), ("2028-03-04", "補", "合成医院")]
    listed, _ = homecare_outlook.for_patients(db, REGISTRY, [pid], TODAY)
    assert "2028-02-20" in {item["date"] for item in listed[pid]["outlook"]}
    # 補正を取り消すと計算値に戻る。もう片方の処方元の補正は残る。
    pharmacy_api.write(db, "supply.clear", {"id": row["adjustment_id"], "expected_version": row["version"]},
                       actor=actor, registry=REGISTRY)
    assert [(mark["date"], mark["sign"]) for mark in _read(db, pid)["marks"] if mark["kind"] == "pharmacy.rx_expected"] == [
        ("2028-02-16", "見"), ("2028-02-29", "計"), ("2028-03-04", "補")]


def test_the_runout_of_another_source_stays_beside_a_corrected_one(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2028-02-01", 14, hospital="別の合成医院")
    corrected = _issue(db, actor, pid, "2028-02-02", 28)
    _issue(db, actor, pid, "2028-02-03", None, hospital="日数なしの合成医院")
    _adjust(db, actor, pid, corrected, "2028-03-10", "runout")
    assert [(mark["date"], mark["sign"], mark["detail"]) for mark in _read(db, pid)["marks"]
            if mark["kind"] == "pharmacy.runout"] == [
        ("2028-02-15", "切", "別の合成医院"), ("2028-03-01", "計", "合成医院"), ("2028-03-10", "補", "合成医院")]
    assert {(mark["date"], mark["detail"]) for mark in _read(db, pid)["marks"] if mark["sign"] == "見"} == {
        ("2028-02-15", "別の合成医院"), ("2028-03-01", "合成医院")}


def test_a_day_moved_by_the_trend_stands_beside_the_calculated_day(world):
    db, actor, pid = world
    for issued_on in ("2027-11-01", "2027-12-02", "2028-01-02", "2028-02-02"):  # 28日分を、計算日の3日後ごとに受け取る
        _issue(db, actor, pid, issued_on, 28)
    assert [(mark["date"], mark["sign"], mark["label"]) for mark in _read(db, pid)["marks"]
            if mark["kind"] == "pharmacy.rx_expected"] == [
        ("2028-03-01", "計", "次回処方の計算日"), ("2028-03-04", "見", "次回処方の見込み（傾向で補正）")]


def test_the_notified_runout_is_marked_without_calculating_other_patients(world, monkeypatch):
    db, actor, pid = world
    other = patient(db, actor, name="合成 別の患者")["patient_id"]
    for person in (pid, other):
        _issue(db, actor, person, "2028-02-01", 7)  # 薬切れの見込み 2/8。次の処方より前
        _issue(db, actor, person, "2028-02-09", 28, hospital="別の合成医院")
        _visit(db, actor, person, "2028-02-20")
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
               "VALUES(?,'pharmacy','true',NULL,1,1)", (pharmacy_notices.SWITCHES[pharmacy_notices.RUNOUT],))
    db.commit()
    asked, calculate = [], pharmacy_expected.cycles_many
    monkeypatch.setattr(pharmacy_expected, "cycles_many", lambda db, ids: asked.append(set(ids)) or calculate(db, ids))
    assert ("2028-02-08", "切") in _signs(_read(db, pid))
    assert asked == [{pid}]


def test_every_sources_correction_can_be_read_with_its_version(world):
    db, actor, pid = world
    first, second = (_issue(db, actor, pid, "2028-02-01", days, hospital=name)
                     for name, days in (("合成医院", 28), ("別の合成医院", 14)))
    for rx, day in ((first, "2028-03-04"), (second, "2028-02-20")):
        _adjust(db, actor, pid, rx, day)
    found = {row["prescription_id"]: row for row in _correctable(db, pid)}
    assert {key: (row["version"], row["dates"]["next"]["calculated"], row["dates"]["next"]["correction"]["adjusted_on"],
                  row["dates"]["next"]["correction"]["version"], row["dates"]["runout"]["correction"])
            for key, row in found.items()} == {
        first["prescription_id"]: (first["version"], "2028-02-29", "2028-03-04", 1, None),
        second["prescription_id"]: (second["version"], "2028-02-15", "2028-02-20", 1, None)}


def test_a_temporary_or_uncountable_prescription_cannot_be_corrected(world):
    db, actor, pid = world
    _issue(db, actor, pid, "2028-02-01", None)
    _issue(db, actor, pid, "2028-02-02", 5, hospital="臨時の合成医院", prescription_kind="temporary")
    assert _correctable(db, pid) == []
    assert [(row["sign"], row["label"]) for row in _read(db, pid)["marks"]] == [("処", "処方日"), ("処", "処方日（臨時）")]


@pytest.mark.parametrize("version", [None, "1", True, 99])
def test_a_correction_of_a_prescription_changed_since_it_was_shown_is_not_saved(world, version):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2028-02-01", 28)
    with pytest.raises(ValueError, match="version_conflict" if version == 99 else "invalid_fields"):
        _adjust(db, actor, pid, rx, "2028-03-04", expected_basis_version=version)
    assert db.execute("SELECT COUNT(*) FROM pharmacy_supply_adjustments").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind LIKE 'pharmacy.supply%'").fetchone()[0] == 0


def test_a_voided_prescription_is_reported_as_changed(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, "2028-02-01", 28)
    prescriptions.void(db, rx["prescription_id"], "other", "合成の取消し", expected_version=rx["version"], actor=actor)
    with pytest.raises(ValueError, match="version_conflict"):
        _adjust(db, actor, pid, rx, "2028-03-04")


@pytest.mark.parametrize("version", [None, 2])
def test_a_correction_is_not_taken_back_with_another_version(world, version):
    db, actor, pid = world
    row = _adjust(db, actor, pid, _issue(db, actor, pid, "2028-02-01", 28), "2028-03-04")
    with pytest.raises(ValueError, match="version_conflict"):
        pharmacy_api.write(db, "supply.clear", {"id": row["adjustment_id"], "expected_version": version},
                           actor=actor, registry=REGISTRY)
    assert pharmacy_supply.get_adjustment(db, row["adjustment_id"])["cancelled_at"] is None


def test_a_patient_outside_the_launch_gets_no_mark(world):
    db, actor, pid = world
    outside = patient(db, actor, name="合成 範囲外")["patient_id"]
    links.link(db, pid, 11, actor=actor)
    links.link(db, outside, 12, actor=actor)
    _visit(db, actor, outside, "2028-02-29")
    assert _signs(_read(db, pid, allowed={11})) == []
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, outside, allowed={11})


@pytest.mark.parametrize("start,end,error", [
    ("2028-02-30", "2028-03-31", "bad_request"), ("2028-03-01", "2028-02-01", "bad_request"),
    ("", "2028-02-01", "bad_request"), ("2028-01-01", "2028-04-03", "period_too_long")])
def test_the_period_is_a_real_one_of_at_most_three_months(world, start, end, error):
    db, _actor, pid = world
    with pytest.raises(ValueError, match=error):
        _read(db, pid, start, end)
    assert _read(db, pid, "2028-01-01", "2028-04-02")["marks"] == []


GOOD = {"date": "2028-02-05", "kind": "nursing.care", "sign": "看", "label": "合成の印", "detail": "", "forecast": False}


def _failing(*_args):
    raise RuntimeError("synthetic")


@pytest.mark.parametrize("hook,signs", [
    (lambda *_args: [GOOD], [("2028-02-05", "看")]),
    (_failing, None),
    (lambda *_args: [GOOD, {**GOOD, "kind": "pharmacy.care"}], [("2028-02-05", "看")]),
    (lambda *_args: [{**GOOD, "date": "2028-04-01"}], None),
    (lambda *_args: [{**GOOD, "sign": "長い"}], None)])
def test_a_module_that_cannot_answer_is_named_and_the_visits_stay(world, hook, signs):
    db, actor, pid = world
    _visit(db, actor, pid, "2028-02-29")
    registry = homecare_modules.Registry([homecare_modules.Module(
        "nursing", "合成職種", api=SimpleNamespace(calendar_marks=hook, WRITES={}))])
    answer = _read(db, pid, registry=registry)
    assert _signs(answer) == [*(signs or []), ("2028-02-29", "予")]
    assert answer["unavailable"] == ([] if signs and len(hook()) == 1 else ["合成職種"])
