"""患者宅での現物確認。合成の同名薬、訂正、再送、患者境界を実際のルートで検証する。"""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import sqlite3
import time
import uuid

import pytest

import backup_evidence
import homecare_auth
import homecare_links
from homecare_records import InvalidFields
import homecare_store
from homecare_store import Conflict
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_home_observations as home
import pharmacy_prescriptions
from rx_testkit import line
from site_time import JST


def _read(db, patient, **kwargs):
    return pharmacy_api.read(db, "home-observations", {"patient": str(patient)}, registry=kit.REGISTRY, **kwargs)


def _write(db, request, **kwargs):
    return pharmacy_api.write(db, "home-observation.save", request, actor=request["actor"], staff_id=request["actor"],
                              registry=kit.REGISTRY, **kwargs)["record"]


def _key():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _target(row):
    return {k: row[k] for k in (*home._IDS, "digest")}


def _case(db):
    actor, patient = kit.staff_and_patient(db)
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                                  "kind": "pharmacy.home_visit", "visit_date": "2026-12-23"}, actor=actor)
    for i in range(2):
        pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-12-21",
            "institution": f"合成医院{i}", "lines": [line("合成錠", days=7, amount=str(i + 1))]}, actor=actor)
    targets = [_target(t) for t in _read(db, patient)["targets"]]
    values = dict(patient_id=patient, visit_id=visit["visit_id"], visit_version=visit["version"], place_kind="calendar",
                  place="居間", timing="morning", starts_on="2026-12-21", ends_on="2026-12-23", result="set",
                  source="direct", precision="minute", observed_at="2026-12-23T10:00", targets=targets)
    return dict(actor=actor, request_key=_key(), values=values, expected_version=0)


def _member(target):
    return {k: target.get(k) for k in ("prescription_id", "prescription_version", "position", "instruction_version")}


def _with_packet(request, *members, **changes):
    values = request["values"]
    packet = {"members": [_member(t) for t in members], "starts_on": values["starts_on"], "ends_on": values["ends_on"]}
    return dict(request, request_key=_key(), values=dict(values, packet={**packet, **changes}))


def _revision(request, saved, values, *, cancel=False):
    return dict(request, request_key=_key(), supersedes=saved["observation_id"], expected_version=saved["version"],
                reason="合成の取消" if cancel else "合成の訂正", cancelled=cancel, values=values)


def test_packet_members_are_only_the_observed_subset_in_the_original_instruction_edition(db):
    from test_pharmacy_instructions import _create_confirmed, _crush

    request = _case(db)
    actor, values = request["actor"], request["values"]
    patient = values["patient_id"]
    course = _create_confirmed(db, dict(patient_id=patient, issued_on="2026-12-20", institution="合成医院",
        prescription_kind="regular", instructions=[dict(_crush(1), timings=["evening"])],
        lines=[line("合成" + name, n, days=7, started_on="2026-12-21", per_day=1, one_pack=True)
               for n, name in enumerate(("B", "E", "別包"), 1)]), actor=actor)
    rx_id = course["prescription_id"]
    pharmacy_prescriptions.confirm_periods(db, rx_id, expected_version=1, actor=actor, registry=kit.REGISTRY)
    b, e, separate = sorted((t for t in _read(db, patient)["targets"] if t["prescription_id"] == rx_id),
                            key=lambda t: t["position"])
    assert (b["prescription_version"], b["instruction_version"]) == (2, 1)
    values.update(timing="evening", targets=list(map(_target, (b, e, separate))), ends_on="2026-12-27")
    _write(db, request)
    # 服用回数・一包化の指示・複数選択から実物や包数を推定しない。
    ordinary, = _read(db, patient)["items"]
    assert ordinary["witnessed"] and ordinary["packet"] is None
    for members in ((b, e), (separate,)):
        _write(db, _with_packet(request, *members, packets_per_dose=1, ends_on="2026-12-23"))
    other, pair, _ = _read(db, patient)["items"]
    assert pair["packet"]["members"] == [_member(b), _member(e)]
    assert other["packet"]["members"] == [_member(separate)]
    assert pair["packet"]["packet_id"] != other["packet"]["packet_id"]
    assert all(r["packet"]["packets_per_dose"] == 1 and r["packet"]["ends_on"] == "2026-12-23"
               and r["ends_on"] == "2026-12-27" for r in (pair, other))
    assert all("packet" not in r for r in home.history(db, patient, prescription=rx_id))
    assert all("instruction_version" not in target for row in home.history(db, patient, prescription=rx_id)
               for target in row["targets"])
    with_instructions = home.history(db, patient, prescription=rx_id, include_instruction=True)
    assert any("instruction_version" in target for row in with_instructions for target in row["targets"])
    for forged in (dict(b, instruction_version=None), dict(b, instruction_version=2), dict(b, prescription_version=1)):
        with pytest.raises(Conflict):
            _write(db, _with_packet(request, forged))
    pharmacy_prescriptions.update(db, rx_id, {"note": "合成の変更"}, expected_version=2, actor=actor)
    updated = _read(db, patient)
    assert updated["items"][1]["stale"] and updated["items"][1]["packet"] == pair["packet"]
    with pytest.raises(Conflict):
        _write(db, _with_packet(request, b, e))
    values["targets"] = [_target(t) for t in updated["targets"] if t["prescription_id"] == rx_id]
    with pytest.raises(Conflict):
        _write(db, _with_packet(request, b, e))


def test_packet_limits_the_observation_clock_but_not_future_dose_dates(db, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == JST
            return cls(2026, 12, 20, 23, 59, tzinfo=tz)

    monkeypatch.setattr(home, "datetime", Clock)
    request = _case(db)
    packet = _with_packet(request, *request["values"]["targets"])
    for precision, when in (("day", "2026-12-21"), ("minute", "2026-12-21T00:00")):
        with pytest.raises(InvalidFields):
            _write(db, dict(packet, values=dict(packet["values"], observed_at=when, precision=precision)))
    for precision, when in (("day", "2026-12-20"), ("minute", "2026-12-20T23:59")):
        values = dict(packet["values"], observed_at=when, precision=precision)
        _write(db, dict(packet, request_key=_key(), values=values))
    rows = _read(db, request["values"]["patient_id"])["items"]
    assert len(rows) == 2 and all(row["witnessed"] and row["packet"]["starts_on"] == "2026-12-21" for row in rows)


def test_packet_rejects_unknown_scope_invalid_counts_and_unselected_lines(db):
    request = _case(db)
    values = request["values"]
    first, second = values["targets"]
    packet_request = _with_packet(request, first, second)
    for changes in (dict(source="self"), dict(source="family"), dict(source="facility"), dict(result="empty"),
                    dict(result="unclear"), dict(place="不明"), dict(place=" "), dict(timing="prn"), dict(timing="unknown"),
                    dict(place="未観察"), dict(place="観察なし"), dict(place="記録なし"), dict(place="Unknown"),
                    dict(precision="unknown", observed_at=""), dict(starts_on="", ends_on=""), dict(targets=[])):
        with pytest.raises(InvalidFields):
            _write(db, dict(packet_request, values={**packet_request["values"], **changes}))
    for count in (0, -1, True, False, 1.0, 1.5, "1", 21):
        with pytest.raises(InvalidFields):
            _write(db, _with_packet(request, first, packets_per_dose=count))
    for changes in (dict(starts_on="2026-12-23", ends_on="2026-12-22"), dict(starts_on="2026-12-20"),
                    dict(ends_on="2026-12-24"), dict(starts_on="2026-02-30"), dict(packet_id="forged"),
                    dict(members=[]), dict(members=[first]), dict(members=[dict(_member(first), position=True)]),
                    dict(members=[dict(_member(first), instruction_version=True)])):
        with pytest.raises(InvalidFields):
            _write(db, _with_packet(request, first, **changes))
    with pytest.raises(Conflict):
        _write(db, _with_packet(request, first, first))
    values["targets"] = [first]
    for unselected in (second, dict(first, position=2)):
        with pytest.raises(Conflict):
            _write(db, _with_packet(request, unselected))
    assert not _read(db, values["patient_id"])["items"]
    _write(db, _with_packet(request, first, packets_per_dose=20))
    assert _read(db, values["patient_id"])["items"][0]["packet"]["packets_per_dose"] == 20


def test_packet_uses_the_stored_position_even_with_a_gap(db):
    request = _case(db)
    values = request["values"]
    rx_id = values["targets"][0]["prescription_id"]
    db.execute("UPDATE pharmacy_prescription_lines SET position=6 WHERE prescription_id=?", (rx_id,))
    selected, = [t for t in _read(db, values["patient_id"])["targets"] if t["prescription_id"] == rx_id]
    values["targets"] = [_target(selected)]
    with pytest.raises(Conflict):
        _write(db, _with_packet(request, dict(selected, position=1)))
    _write(db, _with_packet(request, selected))
    row, = _read(db, values["patient_id"])["items"]
    assert row["packet"]["members"] == [dict(_member(selected), position=6)]


def test_packet_does_not_expand_patient_or_staff_access_or_change_balances(db):
    request = _case(db)
    actor, values = request["actor"], request["values"]
    patient, other = values["patient_id"], kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    pharmacy_prescriptions.create(db, dict(patient_id=other, issued_on="2026-12-20", lines=[line("合成錠", days=7)]),
                                  actor=actor)
    outside, = _read(db, other)["targets"]
    with pytest.raises(Conflict):
        _write(db, _with_packet(request, outside), allowed={11})
    with pytest.raises(Conflict):
        _write(db, _with_packet(dict(request, values=dict(values, targets=[_target(outside)])), outside), allowed={11})
    pharmacy_api.write(db, "residual.save", {"values": dict(patient_id=patient, drug_name="合成錠", quantity=9, unit="錠")},
                       actor=actor)
    item, = [t for t in _read(db, patient)["targets"] if t["item_key"]]
    values["targets"].append(_target(item))
    with pytest.raises(InvalidFields):
        _write(db, _with_packet(request, item))
    packet_request = _with_packet(request, values["targets"][0], packets_per_dose=2)
    tables = ("pharmacy_residual_items", "pharmacy_residual_uses", "pharmacy_intervention_outcomes", "pharmacy_life_events",
              "pharmacy_supply_observations", "pharmacy_supply_adjustments", "pharmacy_rx_receipts", "pharmacy_visit_records")

    def balances():
        return {name: db.execute(f"SELECT * FROM {name}").fetchall() for name in tables}

    before = balances()
    with homecare_auth.bounded("nonclinical_write"):
        saved = _write(db, packet_request, allowed={11})
    assert balances() == before
    with homecare_auth.bounded("read_only"), pytest.raises(ValueError, match="auth_required"):
        _write(db, packet_request, allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, packet_request, allowed={12})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, patient, allowed={12})
    assert not _read(db, other, allowed={12})["items"]
    clerk = kit.staff(db, actor)["staff_id"]
    db.execute("UPDATE visits SET staff_id=?,version=version+1 WHERE visit_id=?", (clerk, values["visit_id"]))
    revised = _revision(request, saved, dict(packet_request["values"], visit_version=2))
    with pytest.raises(ValueError, match="pharmacist_required"):
        _write(db, dict(revised, actor=clerk))


def test_packet_receipt_failure_rolls_back_and_only_one_revision_wins(db):
    request = _case(db)
    values = request["values"]
    patient = values["patient_id"]
    first, second = values["targets"]
    new = _with_packet(request, first, packets_per_dose=1)
    db.execute("CREATE TEMP TRIGGER fail_receipt BEFORE INSERT ON write_requests "
               "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic"):
        _write(db, new)
    assert not db.execute("SELECT 1 FROM pharmacy_home_observations").fetchone()
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='pharmacy.home-observation.save'").fetchone()
    assert not db.execute("SELECT 1 FROM write_requests WHERE request_key=?", (new["request_key"],)).fetchone()
    db.execute("DROP TRIGGER fail_receipt")
    saved = _write(db, new)
    assert _write(db, new) == saved
    with pytest.raises(InvalidFields):
        _write(db, dict(new, values=_with_packet(request, second)["values"]))
    with pytest.raises(ValueError, match="stale_client"):
        _write(db, _revision(request, saved, values))
    with pytest.raises(Conflict):
        _write(db, _revision(request, saved, dict(new["values"], targets=[second])))
    clear = _revision(request, saved, dict(values, packet=None, targets=[second]))
    changed = _write(db, clear)
    assert _write(db, clear) == changed
    with pytest.raises(Conflict):
        _write(db, _revision(request, saved, _with_packet(request, second)["values"]))
    current, old = _read(db, patient)["items"]
    assert current["current"] and current["packet"] is None
    assert not old["current"] and old["packet"]["members"] == [_member(first)]
    audit = [json.loads(r[0]) for r in db.execute("SELECT after_json FROM audit_events "
             "WHERE kind='pharmacy.home-observation.save' ORDER BY event_id")]
    assert [r["observation_id"] for r in audit] == [saved["observation_id"], changed["observation_id"]]
    assert audit[1]["supersedes"] == saved["observation_id"]
    assert all("packet" not in r[0] for r in db.execute("SELECT answer_json FROM write_requests"))


def test_packet_migration_reopen_correction_cancellation_and_restore(tmp_path):
    path, restored = tmp_path / "old.db", tmp_path / "restored.db"
    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "transcript_candidates", tmp_path / "0085")
    with closing(homecare_store.connect(path, [core, old])) as db:
        request = _case(db)
        values = request["values"]
        patient = values["patient_id"]
        # Digest from the original query, before the catalog exposed the instruction pointer.
        targets = []
        for row in db.execute("""SELECT p.patient_id,p.version AS prescription_version,p.institution,p.issued_on,l.*
                FROM pharmacy_prescriptions p JOIN pharmacy_prescription_lines l USING(prescription_id)
                WHERE p.patient_id=? ORDER BY p.prescription_id""", (patient,)):
            digest = hashlib.sha256(json.dumps(dict(row), sort_keys=True).encode()).hexdigest()
            targets.append(dict(prescription_id=row["prescription_id"], prescription_version=1, position=row["position"],
                                item_key=None, item_version=None, digest=digest, drug_name=row["drug_name"]))
        db.execute("""INSERT INTO pharmacy_home_observations(patient_id,visit_id,visit_version,version,actor_staff_id,
            observed_at,precision,created_at,source,place_kind,place,starts_on,ends_on,timing,result,note,reason,
            cancelled,targets,recorded_visit_date) VALUES(?,?,1,1,?,'2026-12-23','day',1,'direct','calendar','居間',
            '2026-12-21','2026-12-23','morning','set','','',0,?,'2026-12-23')""",
                   (patient, values["visit_id"], request["actor"], json.dumps(targets)))
        db.commit()
    for _ in range(2):
        with closing(kit.connect(path)) as db:
            row, = _read(db, patient)["items"]
            assert row["witnessed"] and row["packet"] is None
            assert all("instruction_version" not in t for t in row["targets"])
    with closing(kit.connect(path)) as db:
        _write(db, request)
        first, second = values["targets"]
        saved = _write(db, _with_packet(request, first, second))
        corrected = _revision(request, saved, _with_packet(request, second, packets_per_dose=1)["values"])
        changed = _write(db, corrected)
        cancel = _revision(request, changed, {k: values[k] for k in ("patient_id", "visit_id", "visit_version")}, cancel=True)
        assert _write(db, cancel) == _write(db, cancel)
        items = _read(db, patient)["items"]
        cancelled, revised, original, ordinary, legacy = items
        assert cancelled["cancelled"] and cancelled["packet"] == revised["packet"]
        assert revised["packet"]["packet_id"] != original["packet"]["packet_id"]
        assert revised["packet"]["members"] == [_member(second)] and original["packet"]["packets_per_dose"] is None
        assert ordinary["packet"] is legacy["packet"] is None and not any(r["current"] for r in items[:3])
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute("UPDATE pharmacy_home_observations SET packet=NULL")
        db.rollback()
        with closing(sqlite3.connect(restored)) as copy:
            db.backup(copy)
    assert backup_evidence.homecare_inventory_matches(restored, backup_evidence.homecare_inventory_snapshot(path))
    with closing(kit.connect(restored)) as db:
        assert _read(db, patient)["items"] == items
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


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
    # 明示した包の範囲を隣の日に広げない。
    values.update(starts_on="2026-12-23", ends_on="2026-12-23")
    _write(db, _with_packet(request, values["targets"][0]))
    assert [len(g["ids"]) for g in _read(db, values["patient_id"])["groups"]] == [1, 1, 2]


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
