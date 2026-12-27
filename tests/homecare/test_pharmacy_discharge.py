"""退院の延期・再入院・同名薬の引継ぎ（#929）。記録はすべて合成。"""
import sqlite3

import pytest

import homecare_auth
import homecare_links
import homecare_store
import homecare_testkit as kit
import pharmacy_api
import pharmacy_discharge as discharge
import pharmacy_prescriptions
import pharmacy_previsit
from rx_testkit import line


def _save(db, actor, patient, previous=None, *, header=None, allowed=None, **values):
    if header:
        values = {"state": "unchecked", "transition_id": header["root_id"], "transition_version": header["version"], **values}
    return pharmacy_api.write(db, "discharge.save", {
        "values": {"patient_id": patient, **values}, "root": previous and previous["root_id"],
        "expected_version": previous["version"] if previous else 0},
        actor=actor, registry=kit.REGISTRY, allowed=allowed)["record"]


def _read(db, patient, **params):
    return pharmacy_api.read(db, "discharge", {"patient": patient, **params}, registry=kit.REGISTRY)


def test_d01_d03_schedule_is_versioned_and_readmission_is_separate(db):
    actor, pid = kit.staff_and_patient(db)
    values = dict(hospital="合成病院", planned_on="2026-12-22", received_on="2026-12-20", document="合成指示", document_version=1)
    first = _save(db, actor, pid, **values)
    medicine = _save(db, actor, pid, header=first, drug="合成錠", state="excluded", reason="持参していない")
    assert discharge.counts(db, pid)["pending"] == 0
    second = _save(db, actor, pid, first, **(values | dict(document_version=2, planned_on="2026-12-24")))
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, **values)
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, medicine, header=first, drug="合成錠")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, first, **values)
    third = _save(db, actor, pid, second, **(values | dict(document_version=2, planned_on="2026-12-24", readmitted_on="2026-12-25")))
    new = _save(db, actor, pid, hospital="合成病院")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, medicine, header=new, drug="合成錠")
    _save(db, actor, pid, header=new, drug="合成錠")
    rows = _read(db, pid)["items"]
    assert {r["transition_id"] for r in rows if r["transition_id"]} == {first["root_id"], new["root_id"]}
    assert [row["stale"] for row in rows if row["transition_id"] == first["root_id"]] == [1]
    assert [r["version"] for r in _read(db, pid, history=third["root_id"])["history"]] == [3, 2, 1]
    assert discharge.counts(db, pid) == {"pending": 2, "unassigned": 2}


def test_d02_d04_d05_unanswered_then_answered_is_not_resolution(db):
    actor, pid = kit.staff_and_patient(db)
    clerk = kit.staff(db, actor)["staff_id"]
    header = _save(db, clerk, pid, hospital="合成病院", family_wish="合成の希望")
    paper = _save(db, clerk, pid, header=header, drug="合成錠")
    values = dict(drug="合成錠", instruction="合成新規格", evidence="合成資料 第2版", observed="合成旧規格",
                  observed_source="合成薬剤師の訪問", used="未使用", use_source="家族の申告", remaining="0", unit="錠",
                  contact="合成病院に電話、不通", difference="規格が異なる", state="inquiring")
    with pytest.raises(ValueError, match="pharmacist_required"):
        _save(db, clerk, pid, paper, header=header, **values)
    query = _save(db, actor, pid, paper, header=header, **values)
    assert pharmacy_previsit.sheet(db, pid)["discharge"] == {"pending": 1, "unassigned": 1}
    values.update(answer="合成の回答", owner_id=actor)
    answered = _save(db, actor, pid, query, header=header, **values)
    assert _read(db, pid)["counts"] == {"pending": 1, "unassigned": 0}
    values.update(state="confirmed")
    with pytest.raises(ValueError, match="invalid_fields"):
        _save(db, actor, pid, answered, header=header, **values)
    values.update(reflection="合成の記録")
    with homecare_auth.bounded("nonclinical_write"), pytest.raises(ValueError, match="auth_required"):
        _save(db, actor, pid, answered, header=header, **values)
    confirmed = _save(db, actor, pid, answered, header=header, **values)
    assert discharge.counts(db, pid) == {"pending": 0, "unassigned": 0}
    history = _read(db, pid, history=confirmed["root_id"])["history"]
    assert history[0]["details"]["remaining"] == "0" and history[-1]["details"]["remaining"] == ""
    assert history[1]["previous_id"] == query["entry_id"]
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_discharge_entries")
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.discharge.save'").fetchone()[0] == 5


def test_discharge_prescription_revisions_scope_and_other_patient(db):
    actor, pid = kit.staff_and_patient(db)
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    header = _save(db, actor, pid, hospital="合成病院")
    rx = pharmacy_prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-12-15",
                                             "lines": [line("合成錠", days=14)]}, actor=actor)
    link = dict(prescription_id=rx["prescription_id"], prescription_version=rx["version"], position=1)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _save(db, actor, pid, header=header, drug="合成錠", allowed={12}, **link)
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "discharge", {"patient": pid}, allowed={12}, registry=kit.REGISTRY)
    assert not _read(db, other, history=header["root_id"])["history"]
    foreign = _save(db, actor, other, hospital="合成病院")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, other, header=foreign, drug="合成錠", **link)
    _save(db, actor, pid, header=header, drug="合成錠", state="excluded", reason="重複", **link)
    assert discharge.counts(db, pid)["pending"] == 0
    pharmacy_prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=rx["version"], actor=actor)
    assert discharge.counts(db, pid)["pending"] == 1
    assert _read(db, pid)["items"][0]["stale"]


def test_discharge_migration_reopen_and_rollback(tmp_path):
    core, module = kit.REGISTRY.modules
    older = kit.through(module, "discharge_entries", tmp_path / "previous", before=True)
    path = tmp_path / "synthetic.db"
    db = homecare_store.connect(path, (core, older))
    actor, pid = kit.staff_and_patient(db)
    db.close()
    cut = kit.through(module, "discharge_entries", tmp_path / "bad")
    migration = cut.migrations / "0053_discharge_entries.sql"
    migration.write_text(migration.read_text() + "\nINSERT INTO nonexistent VALUES(1);\n")
    with pytest.raises(sqlite3.Error):
        homecare_store.connect(path, (core, cut))
    with sqlite3.connect(path) as held:
        assert not held.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_discharge_entries'").fetchone()
    db = homecare_store.connect(path, kit.REGISTRY.modules)
    _save(db, actor, pid, hospital="合成病院")
    db.close()
    db = homecare_store.connect(path, kit.REGISTRY.modules)
    assert len(_read(db, pid)["items"]) == 1
    db.close()


def test_conference_and_post_are_version_bound_and_do_not_load_with_sheet(db):
    from types import SimpleNamespace

    import homecare_meetings

    actor, pid = kit.staff_and_patient(db)
    with homecare_store.transaction(db):
        meeting = homecare_meetings.create_tx(db, kit.REGISTRY, pid, {
            "kind": "core.discharge_conference", "meeting_date": "2026-12-21",
            "discharge_planned_on": "2026-12-23"}, actor=actor)
    calls = []
    binding = "synthetic-edition"

    def posts(patient, pairs, *, full=False):
        assert patient == pid and pairs in (None, [(11, 7)])
        calls.append(full)
        return {"state": "ok", "posts": [dict(project_id=11, message_id=7, binding=binding, content_hash="synthetic",
                posted_at_ts=1798359000, text="合成の原文" if full else "合成の抜粋")]}

    context = dict(registry=kit.REGISTRY, care_events=SimpleNamespace(patient_posts=posts))

    def save(**values):
        return pharmacy_api.write(db, "discharge.save", dict(values=dict(patient_id=pid, **values),
                                  expected_version=0), actor=actor, **context)["record"]

    def read(**params):
        return pharmacy_api.read(db, "discharge", dict(patient=pid, **params), **context)

    options = read(sources="1")
    assert options["meetings"][0]["meeting_id"] == meeting["meeting_id"]
    source = options["posts"]["items"][0]
    ref = {k: source[k] for k in ("kind", "source_id", "row_key", "source_version")}
    header = save(hospital="合成病院", meeting_id=meeting["meeting_id"], meeting_version=meeting["version"], post=ref)
    line = dict(transition_id=header["root_id"], transition_version=1, state="excluded", reason="合成対象外", drug="合成薬")
    save(**line)
    calls.clear()
    assert pharmacy_previsit.sheet(db, pid)["discharge"] == {"pending": 0, "unassigned": 0, "verify_posts": 1}
    assert not calls
    assert read()["counts"]["pending"] == 0
    assert read(post=header["root_id"], version=1)["text"] == "合成の原文"
    binding = "synthetic-correction"
    revised = read()
    assert revised["counts"]["pending"] == 1
    assert "post" not in revised["items"][-1]["details"]
    with pytest.raises(homecare_store.Conflict):
        save(**line)
    with pytest.raises(homecare_store.Conflict):
        read(post=header["root_id"], version=1)
    binding = "synthetic-edition"
    with homecare_store.transaction(db):
        homecare_meetings.update_tx(db, kit.REGISTRY, meeting["meeting_id"], {"discharge_planned_on": "2026-12-27"},
                                    expected_version=meeting["version"], actor=actor)
    assert read()["counts"]["pending"] == discharge.counts(db, pid)["pending"] == 1
    with pytest.raises(homecare_store.Conflict):
        save(**line)
    with pytest.raises(ValueError, match="actor_required"):
        pharmacy_api.write(db, "discharge.save", dict(values=dict(patient_id=pid, hospital="合成病院"),
                           expected_version=0), actor=actor, staff_id=actor + 1, **context)
