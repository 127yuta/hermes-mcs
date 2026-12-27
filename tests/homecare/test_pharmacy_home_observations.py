"""患者宅での現物確認。合成の同名薬、訂正、再送、患者境界を実際のルートで検証する。"""
import sqlite3
import time
import uuid

import pytest

import homecare_auth
import homecare_links
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_home_observations as home
import pharmacy_prescriptions
from rx_testkit import line


def _read(db, patient, **kwargs):
    return pharmacy_api.read(db, "home-observations", {"patient": str(patient)}, registry=kit.REGISTRY, **kwargs)


def _write(db, request, **kwargs):
    return pharmacy_api.write(db, "home-observation.save", request, actor=request["actor"], staff_id=request["actor"],
                              registry=kit.REGISTRY, **kwargs)["record"]


def _key():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _case(db):
    actor, patient = kit.staff_and_patient(db)
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                                  "kind": "pharmacy.home_visit", "visit_date": "2026-12-23"}, actor=actor)
    for i in range(2):
        pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-12-21",
            "institution": f"合成医院{i}", "lines": [line("合成錠", days=7, amount=str(i + 1))]}, actor=actor)
    targets = [{k: t[k] for k in (*home._IDS, "digest")} for t in _read(db, patient)["targets"]]
    values = dict(patient_id=patient, visit_id=visit["visit_id"], visit_version=visit["version"], place_kind="calendar",
                  place="居間", timing="morning", starts_on="2026-12-21", ends_on="2026-12-23", result="set",
                  source="direct", precision="minute", observed_at="2026-12-23T10:00", targets=targets)
    return dict(actor=actor, request_key=_key(), values=values, expected_version=0)


def test_home_range_gap_reports_and_unidentified_are_distinct(db):
    request = _case(db)
    values = request["values"]
    patient = values["patient_id"]
    before = db.total_changes
    _read(db, patient)
    assert db.total_changes == before
    first = _write(db, request)
    for fields in [dict(timing="evening", starts_on="2026-12-25", ends_on="2026-12-26"),
                   dict(source="family", result="empty"), dict(place="別室", place_kind="bag", targets=[]),
                   dict(starts_on="", ends_on="", timing="unknown", source="unknown", result="unclear")]:
        _write(db, {**request, "request_key": _key(), "values": {**values, **fields}})
    assert home.history(db, patient, start="2026-12-24", end="2026-12-24") == []
    day = home.history(db, patient, start="2026-12-23", end="2026-12-23")
    assert {t["dosage"]["amount"] for t in day[-1]["targets"]} == {"1", "2"}
    assert len(day) == 3 and [r["observation_id"] for r in day if r["witnessed"]] == [first["observation_id"]]
    assert home.pending_counts(db, [patient]) == {patient: 3}
    assert len(_read(db, patient)["groups"]) == 5
    assert len(home.history(db, patient, prescription=values["targets"][0]["prescription_id"])) == 4
    for other in ("pharmacy_residual_items", "pharmacy_intervention_outcomes", "pharmacy_rx_receipts", "pharmacy_visit_records"):
        assert not db.execute(f"SELECT 1 FROM {other}").fetchone()


def test_home_once_append_and_conflicting_corrections(db):
    request = _case(db)
    patient = request["values"]["patient_id"]
    saved = _write(db, request)
    assert _write(db, request) == saved
    assert set(saved) == {"observation_id", "version", "patient_id"}
    assert "patient_id" not in db.execute("SELECT answer_json FROM write_requests WHERE request_key=?",
                                          (request["request_key"],)).fetchone()[0]
    with pytest.raises(ValueError):
        _write(db, dict(request, values={**request["values"], "place": "別室"}))
    correction = dict(request, request_key=_key(), supersedes=saved["observation_id"], expected_version=1,
                      reason="日付を訂正", values={**request["values"], "observed_at": "2026-12-24T00:05"})
    changed = _write(db, correction)
    with pytest.raises(Conflict):
        _write(db, dict(correction, request_key=_key()))
    with pytest.raises(Conflict):
        home.current(db, patient, saved["observation_id"], 1)
    assert home.current(db, patient, changed["observation_id"], 2)["observed_at"] == "2026-12-24T00:05"
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_home_observations")
    cancel = {k: request["values"][k] for k in ("patient_id", "visit_id", "visit_version")}
    _write(db, dict(request, request_key=_key(), supersedes=changed["observation_id"], expected_version=2,
                    cancelled=True, values=cancel, reason="対象を取り違えた"))
    assert not home.history(db, patient)
    assert len(home.history(db, patient, include_old=True)) == 3


def test_home_other_patient_visit_scope_and_edited_line(db):
    request = _case(db)
    actor, v = request["actor"], request["values"]
    pid = v["patient_id"]
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, pid, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, request, allowed={12})
    with pytest.raises(Conflict):
        _write(db, dict(request, values={**v, "patient_id": other}))
    with homecare_auth.bounded("read_only"), pytest.raises(ValueError, match="auth_required"):
        _write(db, request)
    forged = {**v["targets"][0], "digest": v["targets"][1]["digest"]}
    with pytest.raises(Conflict):
        _write(db, dict(request, values={**v, "targets": [forged]}))
    _write(db, request, allowed={11})
    db.execute("UPDATE pharmacy_prescriptions SET version=version+1 WHERE prescription_id=?",
               (v["targets"][0]["prescription_id"],))
    row, = home.history(db, pid)
    assert row["stale"] and not row["witnessed"] and [t["stale"] for t in row["targets"]] == [True, False]
    with pytest.raises(Conflict):
        _write(db, dict(request, request_key=_key()))
    db.execute("UPDATE visits SET staff_id=?,version=version+1", (kit.staff(db, actor)["staff_id"],))
    with pytest.raises(Conflict):
        _write(db, request, allowed={11})
    db.execute("UPDATE visits SET status='cancelled',staff_id=?", (actor,))
    with pytest.raises(Conflict):
        _write(db, dict(request, values={**v, "visit_version": 2}))


def test_home_observation_dates_belong_to_the_visit_version_at_save(db):
    request = _case(db)
    values = request["values"]
    patient, visit = values["patient_id"], values["visit_id"]
    saved = _write(db, request)
    changed = homecare_visits.update(db, kit.REGISTRY, visit, {"visit_date": "2026-12-25"},
                                     expected_version=values["visit_version"], actor=request["actor"])
    old, = _read(db, patient)["items"]
    assert (old["recorded_visit_date"], old["visit_date"]) == ("2026-12-23", "2026-12-25")
    assert old["stale"] and not old["witnessed"]
    with pytest.raises(Conflict):
        home.current(db, patient, saved["observation_id"], saved["version"])
    _write(db, dict(request, request_key=_key(), values=dict(values, visit_version=changed["version"]),
                    expected_version=1, supersedes=saved["observation_id"], reason="訪問日を確認"))
    corrected, old = _read(db, patient)["items"]
    assert corrected["recorded_visit_date"] == "2026-12-25" and corrected["witnessed"]
    assert old["recorded_visit_date"] == "2026-12-23" and not old["current"]


def test_home_display_groups_only_adjacent_identical_places(db):
    request = _case(db)
    values = request["values"]
    for day in (21, 22, 24):
        stamp = f"2026-12-{day}"
        _write(db, {**request, "request_key": _key(), "values": {**values, "starts_on": stamp, "ends_on": stamp}})
    assert [len(g["ids"]) for g in _read(db, values["patient_id"])["groups"]] == [1, 2]


def test_discharges_reference_only_the_selected_version_and_never_another_admission(db):
    import pharmacy_discharge
    from test_pharmacy_discharge import _save as save_discharge

    request = _case(db)
    actor = request["actor"]
    pid = request["values"]["patient_id"]
    assert home.pending_counts(db, [pid], day="2026-12-22") == {}
    first = save_discharge(db, actor, pid, hospital="合成病院")
    second = save_discharge(db, actor, pid, hospital="合成病院")
    observed = _write(db, request)
    target = request["values"]["targets"][0]
    record = dict(state="confirmed", drug="合成錠", evidence="合成の原本", used="使用を確認", use_source="本人",
                  observation_id=observed["observation_id"], observation_version=1,
                  **{k: target[k] for k in ("prescription_id", "prescription_version", "position")})
    save_discharge(db, actor, pid, header=first, **record)
    assert pharmacy_discharge.counts_many(db, [pid])[pid]["pending"] == 0
    with pytest.raises(ValueError):
        save_discharge(db, actor, pid, header=first, **dict(record, used=""))
    with pytest.raises(Conflict):
        save_discharge(db, actor, pid, header=second, **record)
    new = _write(db, dict(request, expected_version=1, request_key=_key(), reason="場所訂正",
                          supersedes=observed["observation_id"], values=dict(request["values"], place="合成別室")))
    assert pharmacy_discharge.counts(db, pid)["pending"] == 1
    with pytest.raises(Conflict):
        save_discharge(db, actor, pid, header=second, **dict(record, observation_id=new["observation_id"], observation_version=2))
    choices = pharmacy_api.read(db, "discharge", {"patient": pid, "observations": second["root_id"], "version": 1},
                                registry=kit.REGISTRY)
    assert not choices["items"]


def test_discharge_counts_reopen_after_the_observation_visit_moves(db):
    import pharmacy_discharge
    from test_pharmacy_discharge import _save as save_discharge

    request = _case(db)
    actor, values = request["actor"], request["values"]
    patient = values["patient_id"]
    header = save_discharge(db, actor, patient, hospital="合成病院")
    observed = _write(db, request)
    target = values["targets"][0]
    save_discharge(db, actor, patient, header=header, state="confirmed", drug="合成錠", evidence="合成の指示",
                   used="使用を確認", use_source="本人", observation_id=observed["observation_id"], observation_version=1,
                   **{k: target[k] for k in ("prescription_id", "prescription_version", "position")})
    for expected in (0, 1):
        if expected:
            homecare_visits.update(db, kit.REGISTRY, values["visit_id"], {"visit_date": "2026-12-25"},
                                   expected_version=values["visit_version"], actor=actor)
        detail = pharmacy_api.read(db, "discharge", {"patient": patient}, registry=kit.REGISTRY)
        assert detail["counts"]["pending"] == expected
        assert pharmacy_discharge.counts_many(db, [patient])[patient]["pending"] == expected
        assert next(item for item in detail["items"] if item["transition_id"])["stale"] == expected


def test_moved_visit_keeps_recheck_on_original_day_in_schedule_and_onsite(db):
    import homecare_api
    import test_pharmacy_onsite_checks as onsite

    request = _case(db)
    actor, values = request["actor"], request["values"]
    patient, origin = values["patient_id"], values["visit_id"]
    values["targets"] = values["targets"][:1]
    _write(db, request)

    def check(day, expected):
        visit = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor,
                                        visit_date=day, kind="pharmacy.home_visit"), actor=actor)
        params = dict(patient=patient, actor=actor, visit=visit["visit_id"], version=visit["version"], scope="all")
        page = homecare_api.read(db, "schedule", {"date": day}, **onsite._context(params))
        card = next(v for v in page["visits"] if v["visit_id"] == visit["visit_id"])
        items = [r for r in onsite._read(db, params)["items"] if r["source"] == "observation"]
        assert (card["visit_history"]["work"]["physical"], len(items)) == (expected, expected)
        if items:
            row, = items
            assert row["stale"] and row["origin"] == origin and row["origin_day"] == "2026-12-23"
            assert row["current_visit_day"] == "2026-12-25" and row["current_visit_version"] == 2
            assert not row.get("action")

    check("2026-12-24", 0)
    changed = homecare_visits.update(db, kit.REGISTRY, origin, {"visit_date": "2026-12-25"},
                                     expected_version=values["visit_version"], actor=actor)
    check("2026-12-22", 0)
    check("2026-12-23", 1)
    check("2026-12-24", 1)
    check("2026-12-25", 1)
    active = set()
    assert home.pending_counts(db, [patient], day="2026-12-24", current=active) == {patient: 1}
    assert not active
    homecare_visits.update(db, kit.REGISTRY, origin, {"status": "cancelled"},
                           expected_version=changed["version"], actor=actor)
    check("2026-12-24", 0)


def test_unknown_original_visit_day_is_not_replaced_by_the_current_day(db):
    import pharmacy_onsite_sources as sources

    request = _case(db)
    _write(db, request)
    row, = home.history(db, request["values"]["patient_id"])
    row.update(recorded_visit_date=None, stale=True, witnessed=False, visit_date="2026-12-26")
    assert not home.needs_review(row, "2026-12-20")
    assert home.needs_review(row, "2026-12-24")
    items = list(sources._observations([row], "2026-12-24"))
    assert len(items) == 2 and all(item["origin_day"] is None for item in items)
    row.update(recorded_visit_date="2026-12-25", visit_date="2026-12-22")
    assert not home.needs_review(row, "2026-12-24")
    assert not list(sources._observations([row], "2026-12-24"))
