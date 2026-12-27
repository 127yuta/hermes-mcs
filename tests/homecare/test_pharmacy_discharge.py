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


def test_late_reply_and_cancelled_schedule_do_not_resolve_next_transition(db):
    import homecare_visits

    actor, pid = kit.staff_and_patient(db)

    def inquiry(op, **payload):
        return pharmacy_api.write(db, "inquiry." + op, payload, actor=actor, staff_id=actor,
                                  registry=kit.REGISTRY)["record"]

    hospital = "合成病院"
    initial = _save(db, actor, pid, hospital=hospital, planned_on="2026-12-21")
    draft = inquiry("save", values=dict(patient_id=pid, kind="inquiry", category="other", target_drug="合成錠A",
                     content="旧規格の扱い", rationale="合成の根拠", channel="phone", to_whom="合成の第一病棟"))
    asked = inquiry("send", id=draft["inquiry_id"], expected_version=draft["version"], sent_at="2026-12-20T10:00")
    first = _save(db, actor, pid, header=initial, drug="合成錠A", state="inquiring", difference="旧規格が自宅に残る",
                  inquiry_id=asked["inquiry_id"], inquiry_version=asked["version"])
    postponed = _save(db, actor, pid, initial, hospital=hospital, planned_on="2026-12-23")
    cancelled = _save(db, actor, pid, postponed, hospital=hospital, planned_on="2026-12-23", cancelled_on="2026-12-22")
    with pytest.raises(ValueError, match="invalid_fields"):
        _save(db, actor, pid, cancelled, hospital=hospital, cancelled_on="2026-12-22", discharged_on="2026-12-23")
    later = _save(db, actor, pid, hospital=hospital, discharged_on="2026-12-26")
    homecare_visits.create(db, kit.REGISTRY, dict(patient_id=pid, staff_id=actor, kind="pharmacy.home_visit",
                           visit_date="2026-12-26", status="done"), actor=actor)
    second = _save(db, actor, pid, header=later, drug="合成錠A", state="different",
                   difference="残数が異なる", contact="合成の第二病棟")

    def current():
        return {r["root_id"]: r for r in _read(db, pid)["items"]}

    original = current()
    inquiry("answer", id=asked["inquiry_id"], expected_version=asked["version"], answered_at="2026-12-27T09:00",
            answer="最初の退院への回答", answer_source="合成の第一病棟")
    revised = current()
    old, new = revised[first["root_id"]], revised[second["root_id"]]
    assert old["stale"] and old["inquiry_target"] == "合成の第一病棟" and not old["inquiry_answer"]
    assert old["details"]["difference"] == "旧規格が自宅に残る"
    assert new == original[second["root_id"]] and new["state"] == "different" and not new["inquiry_id"]
    assert discharge.counts(db, pid) == {"pending": 2, "unassigned": 2}
    history = _read(db, pid, history=initial["root_id"])["history"]
    assert [(r["details"]["planned_on"], r["details"]["cancelled_on"]) for r in history] == [
        ("2026-12-23", "2026-12-22"), ("2026-12-23", ""), ("2026-12-21", "")]
    assert _read(db, pid, history=first["root_id"])["history"][0]["inquiry_target"] == "合成の第一病棟"
    confirm = dict(drug="合成錠A", instruction="合成指示", evidence="合成資料", observed="旧規格", observed_source="職員",
                   used="未使用", use_source="家族", reflection="元の記録", state="confirmed",
                   inquiry_id=asked["inquiry_id"], inquiry_version=asked["version"] + 1)
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, header=later, **confirm)
    assert current()[second["root_id"]] == new
    owners = _read(db, pid, observations=later["root_id"], version=1)["inquiry_owners"]
    assert owners == [dict(inquiry_id=asked["inquiry_id"], transition_id=initial["root_id"], root_id=first["root_id"])]
    # A superseded link still belongs to the original row. It cannot be transferred by detaching it.
    _save(db, actor, pid, first, header=cancelled, state="different", drug="合成錠A", difference="退院を延期")
    with pytest.raises(homecare_store.Conflict):
        _save(db, actor, pid, second, header=later, **confirm)
    # A duplicate saved by an earlier build remains in history, without borrowing the other row's answer.
    db.execute("""INSERT INTO pharmacy_discharge_entries(patient_id,original_id,previous_id,version,transition_id,
        transition_version,state,inquiry_id,inquiry_version,details,actor_staff_id,created_at)
        VALUES(?,?,?,2,?,1,'confirmed',?,?,'{}',?,1)""",
        (pid, second["root_id"], second["entry_id"], later["root_id"], asked["inquiry_id"], confirm["inquiry_version"], actor))
    wrong = current()[second["root_id"]]
    assert wrong["inquiry_mismatch"] and wrong["stale"] and not wrong["inquiry_answer"]
    assert discharge.counts(db, pid)["pending"] == 2
