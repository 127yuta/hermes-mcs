"""訪問で確かめた残りの日数と、そこから数える見込み日（#638） — 完全合成。"""
import json
import sqlite3

import pytest

import homecare_records
import homecare_visits as visits
from homecare_testkit import REGISTRY, patient, staff, staff_and_patient
import pharmacy_api
import pharmacy_expected as expected
import pharmacy_holiday_prep as prep
import pharmacy_notices as notices
import pharmacy_outlook as outlook
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
import pharmacy_visit_candidates as candidates
from rx_testkit import historical, line
from test_write_levels import NORMAL, session, write

START = "2026-01-05"
TODAY = "2026-01-10"


@pytest.fixture
def world(db):
    return db, *staff_and_patient(db)


def _issue(db, actor, pid, day=START, days=14, *, hospital="合成医院", lines=None):
    return historical(db, {"patient_id": pid, "issued_on": day, "institution": hospital, "prescription_kind": "regular",
                           "lines": lines or [{"drug_name": "合成薬", "days": days, "started_on": day}]}, actor=actor)


def _visit(db, actor, pid, day=START, status="done", **attrs):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "status": status, **attrs}, actor=actor)


def _save(db, actor, visit, rx, days=7, *, includes=True, covers="previous", confirm=True, version=0, **values):
    known = days is not None
    return pharmacy_api.write(db, "supply-observation.save", {
        "expected_version": version, "expected_basis_version": rx["version"], "confirm": confirm and known,
        "values": {"patient_id": visit["patient_id"], "visit_id": visit["visit_id"],
                   "basis_prescription_id": rx["prescription_id"], "remaining_days": days,
                   "includes_visit_day": includes if known else None, "covers": covers if known else None, **values}},
        actor=actor, registry=REGISTRY)["record"]


def _source(db, pid):
    source, = expected.correctable(db, pid)
    return source


def _dates(db, pid):
    return _source(db, pid)["observed"]["dates"]


def _adjust(db, actor, rx, day, observed, kind="runout", **attrs):
    return pharmacy_api.write(db, "supply.adjust", {
        "patient": rx["patient_id"], "kind": kind, "date": day, "reason": "合成の残薬",
        "basis_prescription": rx["prescription_id"], "expected_basis_version": rx["version"],
        "observation": observed["observation_id"], "expected_observation_version": observed["version"], **attrs},
        actor=actor, registry=REGISTRY)["record"]


def _in_use(db, pid):
    """Every date the lists, notices, calendar and route suggestions work from."""
    calculated = [{key: value for key, value in row.items() if key not in ("observed", "waiting")}
                  for row in expected.correctable(db, pid)]
    return json.dumps([expected.expected_with_width_many(db, [pid]), expected.reception_many(db, [pid]),
                       expected.cycles_many(db, [pid]), calculated, outlook.rows(db, [pid], TODAY),
                       outlook.calendar(db, pid, "2026-01-01", "2026-12-31", TODAY),
                       notices.runout_rows(db, TODAY, [pid]), candidates.route_needs(db, [pid]),
                       prep.overdue(db, TODAY)], ensure_ascii=False, sort_keys=True, default=str)


def test_seven_days_left_on_the_start_day_move_the_runout_only_once_a_pharmacist_corrects_it(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    visit = _visit(db, actor, pid, status="planned")
    _visit(db, actor, pid, "2026-01-28", status="planned")
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
               "VALUES(?,'pharmacy','true',NULL,1,1)", (notices.SWITCHES[notices.RUNOUT],))
    db.commit()
    before = _in_use(db, pid)
    _save(db, actor, visit, rx)
    assert "observed" not in _source(db, pid), "a planned visit holds the count without using it"
    visits.update(db, REGISTRY, visit["visit_id"], {"status": "done"}, expected_version=visit["version"], actor=actor)
    source = _source(db, pid)
    assert source["dates"]["runout"]["calculated"] == "2026-01-19"
    assert source["observed"]["dates"] == {"next": "2026-01-26", "runout": "2026-01-26"}
    assert source["observed"]["derivation"] == "remaining" and source["observed"]["visit_id"] == visit["visit_id"]
    assert _in_use(db, pid) == before
    _adjust(db, actor, rx, "2026-01-26", source["observed"])
    assert expected.expected_with_width(db, pid)["first_runout"]["date"] == "2026-01-26"
    kept = json.loads(db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.supply.adjust'").fetchone()[0])
    assert (kept["observation_id"], kept["observation_version"], kept["observation_visit_id"]) == (
        source["observed"]["observation_id"], 1, visit["visit_id"])
    row = db.execute("SELECT observation_id,observation_version FROM pharmacy_supply_adjustments").fetchone()
    assert tuple(row) == (source["observed"]["observation_id"], 1)


def _corrected(db, pid):
    """The state of the runout correction's count, its date, and the date the count in use gives now."""
    source = expected.correctable(db, pid)[0]
    correction = source["dates"]["runout"]["correction"]
    return (correction.get("observation_state"), correction["adjusted_on"],
            source["observed"]["dates"]["runout"] if "observed" in source else None)


@pytest.fixture
def corrected(world):
    """The runout corrected to 1/26 from the seven days left on the start day."""
    db, actor, pid = world
    rx, visit = _issue(db, actor, pid), _visit(db, actor, pid)
    _save(db, actor, visit, rx, 7)
    _adjust(db, actor, rx, "2026-01-26", _source(db, pid)["observed"])
    assert _corrected(db, pid) == (None, "2026-01-26", "2026-01-26")
    return db, actor, pid, rx, visit


def test_expected_next_reads_the_history_once_for_all_sources_and_the_correction(corrected):
    db, actor, pid, _, _ = corrected
    latest = _issue(db, actor, pid, day="2026-01-06", hospital="合成第二医院")
    _, readings = expected.reception_many(db, [pid])[pid]
    reference = {"patient_id": pid, "expected": expected.expected_with_width(db, pid),
                 "comparison_basis": {"prescription_id": latest["prescription_id"], "version": latest["version"]},
                 "correctable": expected.correctable(db, pid),
                 "earliest_runout": expected.earliest_runout(readings)}
    assert len(reference["correctable"]) == 2
    queries = []
    db.set_trace_callback(queries.append)
    try:
        result = pharmacy_api.read(db, "expected-next", {"patient_id": pid}, registry=REGISTRY)
    finally:
        db.set_trace_callback(None)
    assert result == reference
    assert sum("from pharmacy_prescription_lines l" in sql.lower() for sql in queries) == 1


def test_a_recount_is_named_on_the_correction_and_never_moves_it(corrected):
    db, actor, pid, rx, visit = corrected
    _save(db, actor, visit, rx, 7, version=1)
    assert _corrected(db, pid) == ("recounted", "2026-01-26", "2026-01-26")
    _save(db, actor, visit, rx, 2, version=2)
    assert _corrected(db, pid) == ("recounted", "2026-01-26", "2026-01-21")
    assert expected.expected_with_width(db, pid)["first_runout"]["date"] == "2026-01-26"
    _save(db, actor, _visit(db, actor, pid, "2026-01-08"), rx, 0)
    assert _corrected(db, pid) == ("recounted", "2026-01-26", "2026-01-22"), "another visit's count is in use"


@pytest.mark.parametrize("how", ["not checked", "visit cancelled", "waits for a pharmacist"])
def test_a_count_no_longer_in_use_is_named_on_the_correction(corrected, how):
    db, actor, pid, rx, visit = corrected
    if how == "visit cancelled":
        db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (visit["visit_id"],))
        db.commit()
    else:
        _save(db, actor, visit, rx, None if how == "not checked" else 2, confirm=False, version=1)
    assert _corrected(db, pid) == ("withdrawn", "2026-01-26", None)


def test_a_pharmacists_own_date_and_another_sources_count_name_nothing(corrected):
    db, actor, pid, _rx, _visit_row = corrected
    other = _issue(db, actor, pid, "2026-01-06", hospital="別の合成医院")
    visit = _visit(db, actor, pid, "2026-01-07")
    _save(db, actor, visit, other, 3)
    assert _corrected(db, pid) == (None, "2026-01-26", "2026-01-26")
    _adjust(db, actor, other, "2026-01-15", {"observation_id": None, "version": None})
    _save(db, actor, visit, other, 1, version=1)
    own = next(row for row in expected.correctable(db, pid) if row["prescription_id"] == other["prescription_id"])
    assert own["dates"]["runout"]["correction"].keys() == {"adjustment_id", "version", "adjusted_on", "reason"}


def test_a_correction_names_only_the_count_in_use_and_its_own_date(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    visit = _visit(db, actor, pid)
    _save(db, actor, visit, rx)
    shown = _source(db, pid)["observed"]
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _adjust(db, actor, rx, "2026-01-27", shown)
    assert refused.value.fields == ["observation_id"]
    with pytest.raises(homecare_records.InvalidFields):
        _adjust(db, actor, rx, "2026-01-26", {**shown, "observation_id": 999})
    _save(db, actor, visit, rx, 7, version=1)
    with pytest.raises(ValueError, match="version_conflict"):
        _adjust(db, actor, rx, "2026-01-26", shown)
    assert not db.execute("SELECT 1 FROM pharmacy_supply_adjustments").fetchone()


@pytest.mark.parametrize("day,days,includes,covers,runout", [
    ("2026-01-08", 0, True, "all", "2026-01-08"),        # 訪問日の分もない
    ("2026-01-08", 0, False, "all", "2026-01-09"),
    ("2026-01-08", 5, True, "all", "2026-01-13"),        # 処方の日数は足さない
    ("2026-01-08", 5, False, "previous", "2026-01-28"),  # 残りは 1/13 まで。その後に14日分
    (START, 0, True, "previous", "2026-01-19"),          # 前の薬がなければ計算値と同じ
])
def test_the_remainder_is_counted_from_the_visit_day(world, day, days, includes, covers, runout):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    _save(db, actor, _visit(db, actor, pid, day), rx, days, includes=includes, covers=covers)
    assert _dates(db, pid)["runout"] == runout


def test_a_course_that_starts_after_the_remainder_is_not_moved(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, lines=[{"drug_name": "合成薬", "days": 14, "started_on": "2026-01-20"}])
    _save(db, actor, _visit(db, actor, pid), rx, 7)
    assert _dates(db, pid) == {"next": "2026-02-03", "runout": "2026-02-03"}


def test_none_left_and_not_checked_are_different_and_saving_again_never_adds_up(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    visit = _visit(db, actor, pid)
    _save(db, actor, visit, rx, 7)
    none = _save(db, actor, visit, rx, 0, version=1)
    assert none["remaining_days"] == 0 and _source(db, pid)["observed"]["remaining_days"] == 0
    empty = _save(db, actor, visit, rx, None, version=2)
    assert (empty["remaining_days"], empty["confirmed_by"], empty["version"]) == (None, None, 3)
    assert "observed" not in _source(db, pid)
    assert db.execute("SELECT COUNT(*) FROM pharmacy_supply_observations").fetchone()[0] == 1
    with pytest.raises(ValueError, match="version_conflict"):
        _save(db, actor, visit, rx, 7, version=2)
    kinds = [row[0] for row in db.execute("SELECT kind FROM audit_events WHERE kind LIKE 'pharmacy.supply%'")]
    assert kinds == ["pharmacy.supply-observation.save"] * 3


def test_stale_prescription_cannot_replace_or_confirm_the_count(world):
    db, actor, pid = world
    rx = prescriptions.create(db, {"patient_id": pid, "issued_on": START, "institution": "合成医院",
                                   "lines": [line("合成薬", days=14, started_on=START)]}, actor=actor)
    visit = _visit(db, actor, pid)
    held = _save(db, actor, visit, rx, 4, confirm=False)
    updated = prescriptions.update(db, rx["prescription_id"], {"prescriber": "合成の訂正"},
                                   expected_version=rx["version"], actor=actor)
    for days in (4, 0, None):
        with pytest.raises(ValueError, match="version_conflict"):
            _save(db, actor, visit, rx, days, version=held["version"])
    saved, = db.execute("SELECT remaining_days,version,confirmed_by,basis_version FROM pharmacy_supply_observations")
    assert tuple(saved) == (4, held["version"], None, rx["version"])
    confirmed = _save(db, actor, visit, updated, 4, version=held["version"])
    assert (confirmed["basis_version"], confirmed["confirmed_by"]) == (updated["version"], actor)


def test_an_office_clerks_count_waits_for_a_pharmacist(world):
    db, actor, pid = world
    clerk = staff(db, actor)["staff_id"]
    rx = _issue(db, actor, pid)
    first, second = _visit(db, actor, pid), _visit(db, actor, pid, "2026-01-08")
    _save(db, actor, first, rx, 7)
    with pytest.raises(ValueError, match="pharmacist_required"):
        _save(db, clerk, second, rx, 3)
    _save(db, clerk, second, rx, 3, confirm=False)
    source = _source(db, pid)
    assert source["observed"]["visit_id"] == first["visit_id"] and source["waiting"]["visit_id"] == second["visit_id"]
    confirmed = _save(db, actor, second, rx, 3, version=1)
    assert (confirmed["recorded_by"], confirmed["confirmed_by"]) == (clerk, actor), "the one who counted stays"
    source = _source(db, pid)
    assert source["observed"]["visit_id"] == second["visit_id"] and "waiting" not in source
    recounted = _save(db, actor, second, rx, 4, version=2)
    assert (recounted["recorded_by"], recounted["confirmed_by"]) == (actor, actor)


def test_confirming_a_count_needs_a_session(world):
    db, actor, pid = world
    rx, visit = _issue(db, actor, pid), _visit(db, actor, pid)
    body = {"expected_version": 0, "expected_basis_version": rx["version"], "confirm": True,
            "values": {"patient_id": pid, "visit_id": visit["visit_id"], "basis_prescription_id": rx["prescription_id"],
                       "remaining_days": 7, "includes_visit_day": True, "covers": "previous"}}
    op = "pharmacy/supply-observation.save"
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, op, body, NORMAL)
    assert not db.execute("SELECT 1 FROM pharmacy_supply_observations").fetchone()
    draft = write(db, actor, op, {**body, "confirm": False}, NORMAL)["record"]
    assert draft["confirmed_by"] is None
    saved = write(db, actor, op, {**body, "expected_version": draft["version"]}, session(actor))["record"]
    assert saved["confirmed_by"] == actor


def test_the_latest_visit_of_a_day_is_used_and_a_newer_prescription_ends_the_count(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    late, early = _visit(db, actor, pid, start_time="15:00"), _visit(db, actor, pid, start_time="09:00")
    _save(db, actor, late, rx, 4)
    _save(db, actor, early, rx, 6)
    assert _source(db, pid)["observed"]["remaining_days"] == 4
    untimed = _visit(db, actor, pid)
    _save(db, actor, untimed, rx, 5)
    assert _source(db, pid)["observed"]["remaining_days"] == 5, "without a start time the later entry is used"
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (untimed["visit_id"],))
    db.commit()
    assert _source(db, pid)["observed"]["remaining_days"] == 4
    other = _issue(db, actor, pid, "2026-01-12", hospital="別の合成医院")
    held = {row["prescription_id"]: "observed" in row for row in expected.correctable(db, pid)}
    assert held == {rx["prescription_id"]: True, other["prescription_id"]: False}
    _issue(db, actor, pid, "2026-01-12")
    assert not any("observed" in row for row in expected.correctable(db, pid))
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _save(db, actor, late, rx, 4, version=1)
    assert refused.value.fields == ["basis_prescription_id"]


def test_a_source_merge_keeps_one_row_for_the_visit(world):
    db, actor, pid = world
    old, rx = _issue(db, actor, pid, hospital="合成旧医院"), _issue(db, actor, pid, "2026-01-06")
    visit = _visit(db, actor, pid, "2026-01-07")
    _save(db, actor, visit, old, 3)
    version = db.execute("SELECT version FROM pharmacy_rx_sources WHERE source_id=?", (old["source_id"],)).fetchone()[0]
    sources.merge(db, old["source_id"], rx["source_id"], "合成", expected_version=version, actor=actor)
    assert "observed" not in _source(db, pid)
    saved = _save(db, actor, visit, rx, 5, version=1)
    assert (saved["version"], saved["basis_prescription_id"]) == (2, rx["prescription_id"])
    assert _source(db, pid)["observed"]["remaining_days"] == 5


def test_lines_that_cannot_be_counted_are_named(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, lines=[
        {"drug_name": "合成薬", "days": 14, "started_on": START},
        {"drug_name": "合成頓用", "days": 90, "started_on": START, "line_kind": "prn"},
        {"drug_name": "合成外用", "days": 90, "started_on": START, "line_kind": "topical"},
        {"drug_name": "合成未定", "days": 60},
        {"drug_name": "合成日数なし", "started_on": START},
        {"drug_name": "合成隔日", "days": 60, "started_on": START, "ended_on": "2026-06-01", "interval_days": 2}])
    _save(db, actor, _visit(db, actor, pid), rx, 20)
    observed = _source(db, pid)["observed"]
    assert observed["dates"] == {"next": "2026-02-08", "runout": "2026-02-08"}
    assert observed["skipped"] == {"not_daily": 2, "no_start": 1, "no_days": 1, "spacing": 1}
    assert observed["over_days"] is True


@pytest.mark.parametrize("line,runout", [
    ({"days": 3}, None),                         # 開始日がなく、早ければ 1/10 に切れる
    ({"days": 14}, "2026-01-21"),                # 開始日が遅くても 1/21 より前には切れない
    ({"ended_on": "2026-01-18"}, None),          # 終了日は残りの分だけ延びるとは限らない
    ({"days": 2, "started_on": START, "ended_on": "2026-01-08", "interval_days": 2}, None),
])
def test_a_line_left_out_never_makes_the_runout_later(world, line, runout):
    db, actor, pid = world
    rx = _issue(db, actor, pid, lines=[{"drug_name": "合成薬", "days": 14, "started_on": START},
                                       {"drug_name": "合成の別の薬", **line}])
    visit = _visit(db, actor, pid)
    _save(db, actor, visit, rx, 2)
    observed = _source(db, pid)["observed"]
    assert observed["dates"] == {"next": "2026-01-21", "runout": runout}
    if runout is None:
        with pytest.raises(homecare_records.InvalidFields):
            _adjust(db, actor, rx, "2026-01-21", observed)
    _save(db, actor, visit, rx, 2, covers="all", version=1)
    assert _dates(db, pid)["runout"] == "2026-01-07", "a count of everything at hand needs no line"


def test_a_prescription_without_a_start_gives_no_date(world):
    db, actor, pid = world
    rx = _issue(db, actor, pid, lines=[{"drug_name": "合成未定", "days": 14}])
    visit = _visit(db, actor, pid)
    _save(db, actor, visit, rx, 7)
    observed = _source(db, pid)["observed"]
    assert observed["dates"] is None and observed["skipped"] == {"no_start": 1}
    shown, = pharmacy_api.read(db, "residuals", {"patient": pid, "visit": visit["visit_id"], "supply": "1"},
                               registry=REGISTRY)["supply"]
    assert shown["countable"] is False and shown["observation"]["remaining_days"] == 7


@pytest.mark.parametrize("values,field", [
    ({"days": 366}, "remaining_days"), ({"days": -1}, "remaining_days"),
    ({"days": 1.5}, "remaining_days"), ({"days": True}, "remaining_days"),
    ({"includes_visit_day": None}, "includes_visit_day"), ({"covers": "both"}, "covers"), ({"tablets": 3}, "values"),
])
def test_an_unclear_count_is_refused(world, values, field):
    db, actor, pid = world
    rx = _issue(db, actor, pid)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        _save(db, actor, _visit(db, actor, pid), rx, **values)
    assert refused.value.fields == [field]
    assert not db.execute("SELECT 1 FROM pharmacy_supply_observations").fetchone()


def test_a_cancelled_visit_a_voided_prescription_and_another_patient_are_refused(world):
    db, actor, pid = world
    other = patient(db, actor, name="合成 別人")["patient_id"]
    rx, visit = _issue(db, actor, pid), _visit(db, actor, pid)
    with pytest.raises(homecare_records.InvalidFields):
        _save(db, actor, _visit(db, actor, other), rx)
    with pytest.raises(homecare_records.InvalidFields):
        _save(db, actor, visit, _issue(db, actor, other))
    saved = _save(db, actor, visit, rx)
    with pytest.raises(sqlite3.IntegrityError, match="patient_mismatch"):
        db.execute("UPDATE pharmacy_supply_observations SET patient_id=? WHERE observation_id=?",
                   (other, saved["observation_id"]))
    db.rollback()
    prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=rx["version"], actor=actor)
    with pytest.raises(ValueError, match="prescription_voided"):
        _save(db, actor, visit, {**rx, "version": rx["version"] + 1}, version=1)
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (visit["visit_id"],))
    db.commit()
    with pytest.raises(ValueError, match="visit_cancelled"):
        _save(db, actor, visit, _issue(db, actor, pid), version=1)


def test_fifty_and_three_hundred_patients_cost_the_same_number_of_queries(world):
    db, actor, _pid = world

    def queries(count):
        ids = []
        for number in range(count):
            pid = patient(db, actor, name=f"合成 {count}-{number}")["patient_id"]
            _save(db, actor, _visit(db, actor, pid), _issue(db, actor, pid))
            ids.append(pid)
        asked = []
        db.set_trace_callback(asked.append)
        try:
            found = expected.correctable_many(db, ids)
        finally:
            db.set_trace_callback(None)
        assert {row["observed"]["dates"]["runout"] for rows in found.values() for row in rows} == {"2026-01-26"}
        assert len(found) == count
        return len(asked)

    assert queries(50) == queries(300)
