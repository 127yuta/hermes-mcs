"""構造化薬歴と報告: 下書き・確定の権限・必須・訂正版・提供の記録 — 完全合成。"""
import json
import math

import pytest

import homecare_api
import homecare_catalog
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_records_reports as records_reports

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                         actor=None, registry=REGISTRY)["staff_id"]
    clerical = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                       actor=pharmacist, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=pharmacist, registry=REGISTRY)["patient_id"]
    visit = homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": pharmacist, "kind": "pharmacy.home_visit",
                                                  "visit_date": "2026-12-10", "start_time": "10:00", "status": "done"},
                                   actor=pharmacist)
    return db, pharmacist, clerical, pid, visit["visit_id"]


def test_draft_confirm_requires_patient_specific_and_pharmacist(world):
    db, pharmacist, clerical, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "adherence": "飲めている"}, actor=clerical)
    # patient_specific がないと確定できない
    with pytest.raises(homecare_records.InvalidFields):
        with homecare_store.transaction(db):
            records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=pharmacist)
    with homecare_store.transaction(db):
        rec = records_reports.update_tx(db, rec["record_id"], {"patient_specific": "合成の確認結果"}, 
                                        expected_version=rec["version"], actor=clerical)
    # 薬剤師以外は確定できない
    with pytest.raises(ValueError, match="pharmacist_required"):
        with homecare_store.transaction(db):
            records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=clerical)
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=pharmacist)
    assert confirmed["status"] == "confirmed"


def test_visit_selection_is_unique_and_checks_version_at_each_write(world):
    db, pharmacist, clerical, pid, visit_id = world
    visit = homecare_visits.visit(db, visit_id)
    values = {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の確認"}
    moved = homecare_visits.update(db, REGISTRY, visit_id, {"start_time": "13:45"},
                                  expected_version=visit["version"], actor=pharmacist)
    with pytest.raises(homecare_store.Conflict), homecare_store.transaction(db):
        records_reports.create_tx(db, values, actor=clerical, expected_visit_version=visit["version"])
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, values, actor=clerical, expected_visit_version=moved["version"])
    with pytest.raises(homecare_store.Conflict), homecare_store.transaction(db):
        records_reports.create_tx(db, values, actor=clerical)
    with pytest.raises(homecare_store.Conflict), homecare_store.transaction(db):
        records_reports.update_tx(db, rec["record_id"], values, expected_version=rec["version"],
                                  expected_visit_version=visit["version"], actor=clerical)
    with pytest.raises(homecare_store.Conflict), homecare_store.transaction(db):
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"],
                                   expected_visit_version=visit["version"], actor=pharmacist)
    with homecare_store.transaction(db):
        saved = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"],
                                           expected_visit_version=moved["version"], actor=pharmacist)
    with pytest.raises(homecare_store.Conflict), homecare_store.transaction(db):
        records_reports.correct_tx(db, rec["record_id"], values, expected_version=saved["version"], reason="訂正",
                                   expected_visit_version=visit["version"], actor=pharmacist)
    [listed] = records_reports.of_patient(db, pid)
    assert listed["visit_created_at"] == visit["created_at"]
    assert listed["visit_version"] == moved["version"] and listed["start_time"] == "13:45"
    assert not records_reports.revisions(db, rec["record_id"])


def test_correction_keeps_revision(world):
    db, pharmacist, clerical, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "元の確認"}, actor=pharmacist)
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=pharmacist)
    with homecare_store.transaction(db):
        records_reports.correct_tx(db, rec["record_id"], {"patient_specific": "直した確認"}, reason="書き誤り",
                                   expected_version=confirmed["version"], actor=pharmacist)
    versions = records_reports.revisions(db, rec["record_id"])
    assert len(versions) == 1 and versions[0]["reason"] == "書き誤り"
    with pytest.raises(Exception):
        db.execute("DELETE FROM pharmacy_visit_record_revisions WHERE record_id=?", (rec["record_id"],))


def test_report_flow_and_provision(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-12")
    db, pharmacist, clerical, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "確認"}, actor=pharmacist)
    with homecare_store.transaction(db):
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=pharmacist)
    # 医師とケアマネジャー、同じ表で相手の区分つき
    with homecare_store.transaction(db):
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", recipient="合成 ケアマネ", actor=clerical)
    doc = records_reports.render_report_html(db, report["report_id"])
    assert "下書き" in doc["html"] and "ケアマネジャー宛" in doc["html"]
    with homecare_store.transaction(db):
        confirmed_report = records_reports.confirm_report_tx(db, REGISTRY, report["report_id"],
                                                             expected_version=report["version"], actor=pharmacist)
    doc = records_reports.render_report_html(db, report["report_id"])
    assert doc["watermark"] == ""
    with homecare_store.transaction(db):
        provided = records_reports.record_provided_tx(db, report["report_id"],
                                                      {"provided_method": "fax", "provided_on": "2026-12-11"},
                                                      expected_version=confirmed_report["version"], actor=clerical)
    assert provided["provided_method"] == "fax"


def test_report_preview_matches_the_printed_draft_without_writing(world):
    import homecare_settings

    db, pharmacist, clerk, pid, visit_id = world
    visit = homecare_visits.visit(db, visit_id)
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, pharmacist, [
            {"key": "pharmacy.report.footer_note", "expected_version": 0, "value": "合成の注記"}],
            admin=True, resident=True, reason="合成変更")
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成 <確認>",
                                            "leftover_none": 1, "leftover": "合成の補足", "contact_team": "合成の内部連絡"},
                                        actor=clerk)
        key = rec["record_id"]
        records_reports.confirm_tx(db, REGISTRY, key, expected_version=1, actor=pharmacist)
    changes = db.total_changes
    with homecare_store.read_snapshot(db):
        preview = records_reports.preview_report(db, key, patient_id=pid, expected_record_version=2,
                                                 expected_visit_version=visit["version"], allowed=None)
    params = {"preview": "1", "actor": str(clerk), "record_id": str(key), "patient_id": str(pid),
              "record_version": "2", "visit_version": str(visit["version"])}
    assert homecare_api.read(db, "pharmacy/reports", params, registry=REGISTRY) == {"preview": preview}
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.read(db, "pharmacy/reports", params, registry=REGISTRY,
                          actor_context={"auth_method": "session", "staff_id": pharmacist})
    with pytest.raises(ValueError, match="auth_required"):
        homecare_api.read(db, "pharmacy/reports", params, registry=REGISTRY,
                          actor_context={"auth_method": "none", "resident": False})
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "pharmacy/reports", params, registry=REGISTRY, allowed=set())
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        homecare_api.read(db, "pharmacy/reports", {**params, "record_version": "1"}, registry=REGISTRY)
    assert db.total_changes == changes
    assert records_reports.reports_of_patient(db, pid) == []
    with homecare_store.transaction(db):
        report = records_reports.draft_report_tx(db, REGISTRY, key, "physician", actor=clerk)
    saved = records_reports.render_report_html(db, report["report_id"])
    assert preview == {"patient_id": pid, "record_id": key, "record_version": 2, "visit_id": visit_id,
                       "visit_version": visit["version"], "visit_created_at": visit["created_at"],
                       "fields": saved["fields"], "watermark": "下書き"}
    assert preview["fields"][:2] == [("患者", "合成 患者"), ("宛先", "—")]
    assert ("残薬の状況", "残薬なし　合成の補足") in preview["fields"]
    assert preview["fields"][-1] == ("事業所からの連絡・注記", "合成の注記")
    assert "合成の内部連絡" not in str(preview)


def test_report_preview_requires_the_selected_confirmed_record_and_current_visit(world):
    import homecare_settings

    db, pharmacist, clerk, pid, visit_id = world
    visit = homecare_visits.visit(db, visit_id)
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の確認"},
                                        actor=clerk)
    key = rec["record_id"]
    selected = dict(patient_id=pid, record_id=key, expected_record_version=2,
                    expected_visit_version=visit["version"], allowed=None)

    def preview(**changes):
        return records_reports.preview_report(db, **{**selected, **changes})

    with pytest.raises(homecare_store.Conflict, match="not_confirmed"):
        preview(expected_record_version=1)
    with homecare_store.transaction(db):
        records_reports.confirm_tx(db, REGISTRY, key, expected_version=1, actor=pharmacist)
    for bad in ({"patient_id": pid + 1}, {"patient_id": True}, {"record_id": True}, {"record_id": key + 1}):
        with pytest.raises(ValueError, match="not_found"):
            preview(**bad)
    with pytest.raises(ValueError, match="project_not_allowed"):
        preview(allowed=set())
    for field in ("expected_record_version", "expected_visit_version"):
        for value in (None, True, selected[field] + 1):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                preview(**{field: value})
    cancelled = homecare_visits.update(db, REGISTRY, visit_id, {"status": "cancelled"},
                                      expected_version=visit["version"], actor=pharmacist)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        preview()
    with pytest.raises(homecare_store.Conflict, match="visit_not_done"):
        preview(expected_visit_version=cancelled["version"])
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, pharmacist, [
            {"key": "pharmacy.report.document_form", "expected_version": 0, "value": True}],
            admin=True, resident=True, reason="合成変更")
    with pytest.raises(homecare_store.Conflict, match="report_form_replaced"):
        preview(expected_visit_version=cancelled["version"])


def test_report_preview_excludes_recipient_specific_quotes_and_rejects_unsafe_copies(db, monkeypatch):
    from test_pharmacy_record_disclosure import QUOTE, SAFE, register, setup_record
    from test_pharmacy_visit_report import World

    w = World(db)
    visit, key = setup_record(w)
    register(w, visit, "doctor")
    w.setting("pharmacy.report.document_form", False)
    selected = dict(patient_id=w.pid, expected_record_version=2, expected_visit_version=visit["version"], allowed=None)
    preview = records_reports.preview_report(db, key, **selected)
    assert ("相談の事項", SAFE) in preview["fields"]
    assert QUOTE not in str(preview)
    # Even if the automatic filter misses a quote, a recipient is not authorized by previewing the form.
    monkeypatch.setattr(records_reports, "report_fields", lambda db, key, source: source)
    with pytest.raises(homecare_store.Conflict, match="evidence_missing"):
        records_reports.preview_report(db, key, **selected)


def test_report_review_is_bound_to_the_record_and_keeps_the_original_text(world):
    import pharmacy_api
    db, pharmacist, clerk, pid, visit_id = world
    visit_version = db.execute("SELECT version FROM visits WHERE visit_id=?", (visit_id,)).fetchone()[0]
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成 <旧>",
                                            "leftover_none": 1, "leftover": "補足"}, actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)

    def draft(**changes):
        selected = dict(patient_id=pid, expected_record_version=2, expected_visit_version=visit_version)
        with homecare_store.transaction(db):
            return records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", actor=clerk,
                                                   recipient="合成 <宛先>", **{**selected, **changes})

    with pytest.raises(homecare_store.Conflict):
        draft(expected_visit_version=visit_version + 1)
    with pytest.raises(homecare_store.Conflict):
        draft(expected_record_version=True)
    with pytest.raises(ValueError, match="not_found"):
        draft(patient_id=pid + 1)
    report = draft()
    params = {"id": str(report["report_id"]), "patient_id": str(pid), "version": "1"}

    def read(**changes):
        return pharmacy_api.read(db, "report-document", {**params, **changes}, registry=REGISTRY)["document"]

    with pytest.raises(ValueError, match="not_found"):
        read(patient_id=str(pid + 1))
    with pytest.raises(homecare_store.Conflict):
        read(version="2")
    before = read()
    assert not before["source_changed"] and before["source_version"] == 2
    assert "合成 &lt;旧&gt;" in before["html"] and "合成 &lt;宛先&gt;" in before["html"]
    assert "残薬なし" in before["html"] and "補足" in before["html"]
    summary = pharmacy_api.read(db, "reports", {"patient_id": str(pid), "summary": "1"}, registry=REGISTRY)
    assert "snapshot_json" not in summary["reports"][0]
    assert summary["reports"][0]["visit_id"] == visit_id
    assert before["visit"]["created_at"] == summary["reports"][0]["visit_created_at"]
    assert before["visit"]["status"] == summary["reports"][0]["visit_status"]
    assert summary["reports"][0]["staff_id"] == records_reports.of_patient(db, pid)[0]["staff_id"]
    assert summary["reports"][0]["visit_created_at"] == records_reports.of_patient(db, pid)[0]["visit_created_at"]
    assert "snapshot_json" in records_reports.reports_of_patient(db, pid)[0]
    with homecare_store.transaction(db):
        records_reports.correct_tx(db, rec["record_id"], {"patient_specific": "合成の訂正"},
                                   reason="合成の理由", expected_version=2, actor=pharmacist)
    with pytest.raises(homecare_store.Conflict):
        draft()
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            records_reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=1,
                                               expected_record_version=before["source_version"], actor=pharmacist)
    after = read()
    assert after["source_changed"] and after["source_version"] == 3 and after["fields"] == before["fields"]


def test_report_draft_rejects_a_reused_visit_id_at_the_same_versions(world):
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成確認"},
                                        actor=pharmacist)
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    visit = homecare_visits.visit(db, visit_id)
    body = {"actor": clerk, "record_id": rec["record_id"], "patient_id": pid, "recipient_kind": "physician",
            "expected_visit_version": visit["version"], "expected_record_version": confirmed["version"]}

    def draft(created_at):
        return homecare_api.write(db, "pharmacy/report.draft", {**body, "expected_visit_created_at": created_at},
                                  registry=REGISTRY, allowed=None)["record"]

    # Same IDs and versions, even the smallest representable change in creation time must stop a stale save.
    current = math.nextafter(visit["created_at"], math.inf)
    db.execute("UPDATE visits SET created_at=? WHERE visit_id=?", (current, visit_id))
    for wrong in (visit["created_at"], None, str(current), True, []):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            draft(wrong)
    assert records_reports.reports_of_patient(db, pid) == []
    assert draft(current)["record_id"] == rec["record_id"]


def test_report_draft_checks_the_count_seen_for_this_record_and_recipient_kind(world):
    import pharmacy_api
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成確認"},
                                        actor=pharmacist)
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    visit = homecare_visits.visit(db, visit_id)
    reviewed = {"record_id": rec["record_id"], "patient_id": pid, "expected_visit_version": visit["version"],
                "expected_record_version": confirmed["version"], "recipient_kind": "physician", "recipient": "合成医院",
                "expected_report_count": 0}

    def draft(actor, **changes):
        return pharmacy_api.write(db, "report.draft", reviewed | changes, actor=actor, registry=REGISTRY)["record"]

    first = draft(pharmacist)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        draft(clerk)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        draft(clerk, expected_report_count=True)
    assert len(records_reports.reports_of_patient(db, pid)) == 1
    other = draft(clerk, recipient_kind="caremanager", recipient="合成ケア")
    extra = draft(clerk, expected_report_count=1, recipient="合成第二医院")
    assert len({first["report_id"], other["report_id"], extra["report_id"]}) == 3


def test_only_one_actual_provision_of_a_confirmed_report(world, monkeypatch):
    db, pharmacist, clerk, pid, visit_id = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-12")
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の記録"},
                                        actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", actor=clerk)

    def provide(version, actor=clerk, **changes):
        values = {"provided_method": "fax", "provided_on": "2026-12-11", **changes}
        with homecare_store.transaction(db):
            return records_reports.record_provided_tx(db, report["report_id"], values, expected_version=version, actor=actor)

    with pytest.raises(homecare_store.Conflict, match="not_confirmed"):
        provide(1)
    with homecare_store.transaction(db):
        records_reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=1, actor=pharmacist)
    with pytest.raises(ValueError, match="actor_required"):
        provide(2, actor=None)
    for bad in ({"provided_on": "2026-12-13"}, {"provided_on": "2026-02-29"}, {"provided_method": ""},
                {"provided_on": 1}, {"provided_method": []}, {"provided_note": "長" * 201}):
        with pytest.raises(homecare_records.InvalidFields):
            provide(2, **bad)
    result = provide(2, provided_note="合成の記録")
    with pytest.raises(homecare_store.Conflict, match="already_provided"):
        provide(result["version"], provided_method="hand")
    saved = records_reports.reports_of_patient(db, pid)[0]
    assert saved["provided_note"] == "合成の記録" and saved["provided_method"] == "fax"


def test_a_repeated_provision_reaches_the_screen_as_already_provided(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-12")
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の記録"},
                                        actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", actor=clerk)
        report = records_reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=report["version"],
                                                   actor=pharmacist)

    def provide(version):
        return homecare_api.write(db, "pharmacy/report.provided", {
            "actor": clerk, "id": report["report_id"], "expected_version": version,
            "values": {"provided_method": "fax", "provided_on": "2026-12-10"}}, registry=REGISTRY, allowed=None)["record"]

    provided = provide(report["version"])
    with pytest.raises(homecare_store.Conflict) as refused:
        provide(provided["version"])
    assert homecare_api.error_body(refused.value) == {"error": "already_provided"}


def test_field_limits_follow_the_ledger(world):
    db, pharmacist, clerical, pid, visit_id = world
    # storage は 500 字まで（台帳の CHECK と同じ）: 501 字は入力の誤りとして返り、500 にはならない
    with pytest.raises(homecare_records.InvalidFields) as refused:
        with homecare_store.transaction(db):
            records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "storage": "あ" * 501,
                                           "guidance": "い" * 1000}, actor=pharmacist)
    assert refused.value.fields == ["storage"]
    for field, limit in records_reports.TEXT_LIMITS.items():
        with homecare_store.transaction(db):
            rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, field: "う" * limit},
                                            actor=pharmacist)
            db.execute("DELETE FROM pharmacy_visit_records WHERE record_id=?", (rec["record_id"],))
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "確認"},
                                        actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    with pytest.raises(homecare_records.InvalidFields) as refused:
        with homecare_store.transaction(db):
            records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", recipient="え" * 101,
                                            actor=clerical)
    assert refused.value.fields == ["recipient"]


def test_the_visit_must_be_this_patients_pharmacy_visit(world):
    db, pharmacist, clerical, pid, visit_id = world
    other = homecare_records.create(db, "patient", {"name": "合成 別患者", "phone": "0"}, actor=pharmacist,
                                    registry=REGISTRY)["patient_id"]
    for values in ({"visit_id": visit_id, "patient_id": other}, {"visit_id": 9999, "patient_id": pid}):
        with pytest.raises(homecare_records.InvalidFields) as refused:
            with homecare_store.transaction(db):
                records_reports.create_tx(db, values, actor=pharmacist)
        assert refused.value.fields == ["visit_id"]
    with pytest.raises(homecare_records.InvalidFields):
        with homecare_store.transaction(db):
            records_reports.create_tx(db, ["not", "a", "dict"], actor=pharmacist)


def test_confirmed_stays_confirmed_and_corrections_keep_the_patient_finding(world):
    db, pharmacist, clerical, pid, visit_id = world
    other_pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師2", "qualifications": ["pharmacy.pharmacist"]},
                                               actor=pharmacist, registry=REGISTRY)["staff_id"]
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "確認"},
                                        actor=pharmacist)
    for call in (lambda: records_reports.update_tx(db, rec["record_id"], {"patient_specific": "x"}, expected_version=1, actor=None),
                 lambda: records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=None)):
        with pytest.raises(ValueError, match="actor_required"):
            with homecare_store.transaction(db):
                call()
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    # re-confirming does not rewrite who confirmed
    with pytest.raises(homecare_store.Conflict, match="already_confirmed"):
        with homecare_store.transaction(db):
            records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=confirmed["version"],
                                       actor=other_pharmacist)
    assert records_reports.of_patient(db, pid)[0]["confirmed_by"] == pharmacist
    with pytest.raises(homecare_records.InvalidFields) as refused:
        with homecare_store.transaction(db):
            records_reports.correct_tx(db, rec["record_id"], {"adherence": "直し"}, reason="書き誤り",
                                       expected_version=confirmed["version"], actor=pharmacist)
    assert refused.value.fields == ["patient_specific"]
    assert records_reports.revisions(db, rec["record_id"]) == []
    with pytest.raises(ValueError, match="actor_required"):
        with homecare_store.transaction(db):
            records_reports.correct_tx(db, rec["record_id"], {"patient_specific": "直し"}, reason="書き誤り",
                                       expected_version=confirmed["version"], actor=None)
    with homecare_store.transaction(db):
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", actor=clerical)
        done = records_reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=1, actor=pharmacist)
    with pytest.raises(homecare_store.Conflict, match="already_confirmed"):
        with homecare_store.transaction(db):
            records_reports.confirm_report_tx(db, REGISTRY, report["report_id"], expected_version=done["version"],
                                              actor=other_pharmacist)



def test_record_writes_check_visit_then_version_then_status(world):
    db, pharmacist, clerical, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成"},
                                        actor=clerical)
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    stale_visit = homecare_visits.visit(db, visit_id)["version"] + 1
    calls = {
        "update": lambda **kw: records_reports.update_tx(db, rec["record_id"], {"patient_specific": "合成"},
                                                         actor=clerical, **kw),
        "confirm": lambda **kw: records_reports.confirm_tx(db, REGISTRY, rec["record_id"], actor=pharmacist, **kw),
        "correct": lambda **kw: records_reports.correct_tx(db, rec["record_id"], {"patient_specific": "合成"},
                                                           reason="合成", actor=clerical, **kw),
    }
    # A stale visit wins over a stale record, and a stale record over the wrong status.
    for call in calls.values():
        for kwargs in ({"expected_version": 1, "expected_visit_version": stale_visit}, {"expected_version": 1}):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                with homecare_store.transaction(db):
                    call(**kwargs)
    for name in ("update", "confirm"):
        with pytest.raises(homecare_store.Conflict, match="already_confirmed"):
            with homecare_store.transaction(db):
                calls[name](expected_version=confirmed["version"])
    with homecare_store.transaction(db):
        corrected = calls["correct"](expected_version=confirmed["version"])
    assert corrected["version"] == confirmed["version"] + 1
    assert records_reports.revisions(db, rec["record_id"])[0]["version"] == confirmed["version"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        with homecare_store.transaction(db):
            calls["correct"](expected_version=confirmed["version"])


def test_record_writes_take_only_an_integer_version(world):
    """JSON の true や 2.0 は版として通さず、監査記録にも小数の版を残さない。"""
    db, pharmacist, clerical, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成"},
                                        actor=clerical)
    calls = (
        lambda version: records_reports.update_tx(db, rec["record_id"], {"patient_specific": "合成"},
                                                  expected_version=version, actor=clerical),
        lambda version: records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=version,
                                                   actor=pharmacist),
    )
    for call in calls:
        for version in (True, 1.0, None, "1"):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                with homecare_store.transaction(db):
                    call(version)
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
    for version in (True, float(confirmed["version"])):
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            with homecare_store.transaction(db):
                records_reports.correct_tx(db, rec["record_id"], {"patient_specific": "合成"}, reason="合成",
                                           expected_version=version, actor=clerical)
    assert records_reports.revisions(db, rec["record_id"]) == []
    assert records_reports.of_patient(db, pid)[0]["version"] == confirmed["version"]


@pytest.mark.parametrize("value", [None, "", "0", "-1", "abc"])
def test_visit_record_revisions_reject_an_id_that_names_no_record(world, value):
    import pharmacy_api
    db = world[0]
    params = {} if value is None else {"id": value}
    with pytest.raises(ValueError) as exc:
        pharmacy_api.read(db, "visit-record-revisions", params, registry=REGISTRY)
    assert str(exc.value) == "bad_request"


@pytest.mark.parametrize("value", ["0", "-1", "abc", "1.5"])
def test_expected_next_rejects_a_patient_id_that_is_not_a_positive_integer(world, value):
    import pharmacy_api
    db = world[0]
    with pytest.raises(ValueError) as exc:
        pharmacy_api.read(db, "expected-next", {"patient_id": value}, registry=REGISTRY)
    assert str(exc.value) == "bad_request"


def test_report_confirmation_checks_the_name_and_footer_seen_by_the_pharmacist(world):
    import homecare_settings
    import pharmacy_api

    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成所見"},
                                        actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=pharmacist)
        report = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", actor=clerk)

    def read():
        return pharmacy_api.read(db, "report-document", {"id": report["report_id"]}, registry=REGISTRY)["document"]

    def confirm(doc):
        return pharmacy_api.write(db, "report.confirm", {
            "id": report["report_id"], "expected_version": doc["version"], "expected_record_version": doc["source_version"],
            "expected_digest": doc["digest"]}, actor=pharmacist, registry=REGISTRY)["record"]

    original = read()
    with homecare_store.transaction(db):
        db.execute("UPDATE patients SET name=? WHERE patient_id=?", ("合成 新氏名", pid))
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        confirm(original)
    renamed = read()
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, pharmacist, [
            {"key": "pharmacy.report.footer_note", "expected_version": 0, "value": "合成の注記"}],
            admin=True, resident=True, reason="合成変更")
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        confirm(renamed)
    current = read()
    assert current["version"] == 1 and current["status"] == "draft"
    assert len({original["digest"], renamed["digest"], current["digest"]}) == 3
    assert confirm(current)["status"] == "confirmed"


def test_report_review_uses_the_live_visit_without_changing_the_document(world, monkeypatch):
    import pharmacy_api

    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-16")
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成所見"},
                                           actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=1, actor=pharmacist)
        report = records_reports.draft_report_tx(db, REGISTRY, record["record_id"], "physician", actor=clerk)
    report_id = report["report_id"]

    def read(version):
        params = {"id": str(report_id), "patient_id": str(pid), "version": str(version)}
        return pharmacy_api.read(db, "report-document", params, registry=REGISTRY)["document"]

    def write(action, seen, **extra):
        return pharmacy_api.write(db, action, {
            "id": report_id, "expected_version": seen["version"], "expected_visit_version": seen["visit"]["version"],
            **extra}, actor=pharmacist, registry=REGISTRY)["record"]

    legacy = pharmacy_api.read(db, "report-document", {"id": str(report_id)}, registry=REGISTRY)["document"]
    assert "visit" not in legacy
    original = read(1)
    assert original == {**legacy, "visit": original["visit"]}
    assert original["visit"]["visit_id"] == visit_id
    current = original
    for change in ({"actual_start_time": "23:40", "actual_end_time": "00:20", "actual_end_next_day": True},
                   {"status": "cancelled"}, {"status": "planned", "visit_date": "2026-12-15"}):
        homecare_visits.update(db, REGISTRY, visit_id, change,
                               expected_version=current["visit"]["version"], actor=pharmacist)
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            write("report.confirm", current, expected_record_version=current["source_version"],
                  expected_digest=current["digest"])
        current = read(1)
        assert current == {**legacy, "visit": current["visit"]}
        listed = records_reports.reports_of_patient(db, pid, summary=True)[0]
        assert listed["visit_status"] == current["visit"]["status"]
        assert listed["visit_date"] == current["visit"]["visit_date"]
        assert all(current["visit"][k] == v for k, v in change.items())
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='report.confirm'").fetchone()
    assert write("report.confirm", current, expected_record_version=2, expected_digest=legacy["digest"])["status"] == "confirmed"
    printed = read(2)
    homecare_visits.update(db, REGISTRY, visit_id, {"status": "done"},
                           expected_version=printed["visit"]["version"], actor=pharmacist)
    assert printed["provision_target_date"] == "2026-12-15"
    values = {"provided_method": "hand", "provided_on": "2026-12-15"}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("report.provided", printed, values=values)
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='report.provided'").fetchone()
    refreshed = read(2)
    assert printed["visit"]["version"] < refreshed["visit"]["version"]
    assert printed["html"] == refreshed["html"] and printed["digest"] == refreshed["digest"]
    assert write("report.provided", refreshed, values=values)["version"] == 3


def test_report_confirmation_and_provision_reject_a_reused_visit_at_the_same_version(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-12")
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        record = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成所見"},
                                           actor=pharmacist)
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=1, actor=pharmacist)
        report = records_reports.draft_report_tx(db, REGISTRY, record["record_id"], "physician", actor=clerk)

    def read(version):
        params = {"id": str(report["report_id"]), "patient_id": str(pid), "version": str(version)}
        return homecare_api.read(db, "pharmacy/report-document", params, registry=REGISTRY)["document"]

    def write(action, body, created_at):
        request = {**body, "expected_visit_created_at": created_at}
        return homecare_api.write(db, "pharmacy/" + action, request, registry=REGISTRY, allowed=None)["record"]

    for action, version in (("report.confirm", 1), ("report.provided", 2)):
        doc = read(version)
        visit = doc["visit"]
        body = {"id": report["report_id"], "expected_version": version, "expected_visit_version": visit["version"]}
        if action == "report.confirm":
            body.update(actor=pharmacist, expected_record_version=doc["source_version"], expected_digest=doc["digest"])
        else:
            body.update(actor=clerk, values={"provided_method": "hand", "provided_on": "2026-12-11"})
        # Only the visit's creation time changes. The printed document and its digest still match.
        current = math.nextafter(visit["created_at"], math.inf)
        db.execute("UPDATE visits SET created_at=? WHERE visit_id=?", (current, visit_id))
        assert read(version) == {**doc, "visit": {**visit, "created_at": current}}
        for invalid in (visit["created_at"], None, True, str(current)):
            with pytest.raises(homecare_store.Conflict, match="version_conflict"):
                write(action, body, invalid)
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            write(action, {**body, "expected_visit_version": None}, None)
        assert not db.execute("SELECT 1 FROM audit_events WHERE kind=?", (action,)).fetchone()
        assert write(action, body, current)["version"] == version + 1


def test_a_field_added_to_the_record_leaves_old_form_reports_as_they_were(world):
    """訪問記録に欄が増えても、旧い様式の報告の写し・本文・digest・元との違いは11欄のまま。"""
    db, pharmacist, clerk, pid, visit_id = world
    with homecare_store.transaction(db):
        rec = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の確認",
                                            "adherence": "合成の服用"}, actor=pharmacist)
        rec = records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=rec["version"], actor=pharmacist)
        saved = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "physician", actor=clerk)
    before = records_reports.render_report_html(db, saved["report_id"])
    snapshot = db.execute("SELECT snapshot_json FROM pharmacy_reports WHERE report_id=?", (saved["report_id"],)).fetchone()[0]
    assert set(json.loads(snapshot)) == set(records_reports.REPORT_FIELDS) | {"leftover_none"}
    with homecare_store.transaction(db):
        rec = records_reports.correct_tx(db, rec["record_id"],
                                         {"patient_specific": "合成の確認", "adherence": "合成の服用",
                                          "contact_team": "合成の連絡", "contact_physician": "合成の提案",
                                          "adverse_event": "unknown", "leftover_adjustment": "needed"},
                                         reason="合成の理由", expected_version=rec["version"], actor=pharmacist)
    assert rec["contact_team"] == "合成の連絡"
    after = records_reports.render_report_html(db, saved["report_id"])
    assert before["html"] == after["html"]
    assert snapshot == db.execute("SELECT snapshot_json FROM pharmacy_reports WHERE report_id=?",
                                  (saved["report_id"],)).fetchone()[0]
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_report_tx(db, REGISTRY, saved["report_id"], expected_version=1,
                                                     expected_digest=before["digest"], actor=pharmacist)
    assert confirmed["status"] == "confirmed"
    assert (after["fields"], after["digest"], after["source_changed"]) == (before["fields"], before["digest"], False)
    with homecare_store.transaction(db):
        fresh = records_reports.draft_report_tx(db, REGISTRY, rec["record_id"], "caremanager", actor=clerk)
    stored = db.execute("SELECT snapshot_json FROM pharmacy_reports WHERE report_id=?", (fresh["report_id"],)).fetchone()
    assert sorted(json.loads(stored[0])) == sorted((*records_reports.REPORT_FIELDS, "leftover_none"))
    assert "合成の連絡" not in records_reports.render_report_html(db, fresh["report_id"])["html"]


def test_old_editors_preserve_new_fields_and_corrections_keep_the_original(world):
    db, pharmacist, clerk, pid, visit_id = world
    extra = {"contact_physician": "合成の提案", "contact_team": "合成の連絡",
             "adverse_event": "unknown", "leftover_adjustment": "needed"}
    old = {"patient_specific": "合成の確認"}
    with homecare_store.transaction(db):
        draft = records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, **extra}, actor=clerk)
        key = draft["record_id"]
        edited = records_reports.update_tx(db, key, old, expected_version=1, actor=clerk)
        confirmed = records_reports.confirm_tx(db, REGISTRY, key, expected_version=2, actor=pharmacist)
        fixed = records_reports.correct_tx(db, key, {"patient_specific": "合成の再確認"}, reason="合成の訂正",
                                           expected_version=3, actor=pharmacist)
        cleared = records_reports.correct_tx(db, key, {**old, **dict.fromkeys(extra, "")}, reason="合成の取消",
                                             expected_version=4, actor=pharmacist)
    for row in (draft, edited, confirmed, fixed):
        assert {k: row[k] for k in extra} == extra
    assert all(cleared[k] == "" for k in extra)
    revisions = db.execute("SELECT snapshot_json FROM pharmacy_visit_record_revisions WHERE record_id=?", (key,)).fetchall()
    assert len(revisions) == 2
    for revision in revisions:
        assert extra.items() <= json.loads(revision[0]).items()


@pytest.mark.parametrize("key,value", [("adverse_event", "none"), ("adverse_event", False),
                                       ("leftover_adjustment", "no"), ("leftover_adjustment", None),
                                       ("contact_team", "あ" * 1001), ("contact_physician", "あ" * 1001)])
def test_invalid_record_fields_are_refused_before_storage(world, key, value):
    db, _pharmacist, clerk, pid, visit_id = world
    with pytest.raises(homecare_records.InvalidFields) as error, homecare_store.transaction(db):
        records_reports.create_tx(db, {"visit_id": visit_id, "patient_id": pid, key: value}, actor=clerk)
    assert error.value.fields == [key]


def test_memo_request_bound_to_staff_visit_and_success(world):
    import json
    import homecare_memos
    import pharmacy_memo_draft

    db, pharmacist, clerk, patient, visit = world
    other = homecare_visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": pharmacist,
        "kind": "pharmacy.home_visit", "visit_date": "2026-12-11", "start_time": "10:00"}, actor=pharmacist)
    memo = homecare_memos.add(db, visit, "合成メモ", actor=clerk)
    with homecare_store.transaction(db):
        homecare_store.audit(db, clerk, "inference.request", memo["memo_id"], None,
                             {"purpose": pharmacy_memo_draft.CODE})
        request = db.execute("SELECT last_insert_rowid()").fetchone()[0]

    def create(actor, target):
        return homecare_api.write(db, "pharmacy/visit-record.create",
            {"actor": actor, "inference_request": request, "values": {"patient_id": patient, "visit_id": target,
             "patient_specific": "合成確認"}}, registry=REGISTRY, allowed=None)["record"]

    with pytest.raises(homecare_records.InvalidFields):
        create(clerk, visit)
    with homecare_store.transaction(db):
        homecare_store.audit(db, clerk, "inference.result", memo["memo_id"], None,
                             {"request": request, "state": "done"})
    for actor, target in ((pharmacist, visit), (clerk, other["visit_id"])):
        with pytest.raises(homecare_records.InvalidFields):
            create(actor, target)
    record = create(clerk, visit)
    with homecare_store.transaction(db):
        records_reports.update_tx(db, record["record_id"], record, expected_version=1, actor=clerk,
                                  inference_request=request)
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=2, actor=pharmacist)
    events = [json.loads(r[0]) for r in db.execute(
        "SELECT after_json FROM audit_events WHERE kind LIKE 'visit_record.%' ORDER BY event_id")]
    assert [e["inference_request"] for e in events[:2]] == [request, request]
    assert events[-1]["inference_requests"] == [request]


def test_visit_draft_decisions_bound_once_without_text(world):
    import homecare_memos

    db, actor, other, patient, visit = world
    memo = homecare_memos.add(db, visit, "合成のメモ", actor=actor)

    def completed(purpose, target):
        homecare_store.audit(db, actor, "inference.request", target, None, {"purpose": purpose})
        key = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        homecare_store.audit(db, actor, "inference.result", target, None, {"request": key, "state": "done"})
        return key

    with homecare_store.transaction(db):
        first = completed("pharmacy.visit_memo", memo["memo_id"])
        second = completed("pharmacy.visit_conversation", visit)
        wrong = completed("pharmacy.visit_conversation", visit + 1)
        decisions = [{"request": first, "fields": {"storage": "edited"}},
                     {"request": second, "fields": {"storage": "accepted", "points": "rejected"}}]
        values = {"visit_id": visit, "patient_id": patient, "patient_specific": "合成の確認", "storage": "合成の本文"}
        for who, items in ((other, decisions), (actor, [dict(decisions[1], request=wrong)]),
                           (actor, [decisions[1]] * 2), (actor, [dict(decisions[1], text="混入")]),
                           (actor, [dict(decisions[0], inserted=True)]),
                           (actor, [dict(decisions[1], inserted=1)]),
                           (actor, [dict(decisions[1], inserted=False)]),
                           (actor, [dict(decisions[1], fields={"interactions": "accepted"})])):
            with pytest.raises(homecare_records.InvalidFields):
                records_reports.create_tx(db, values, actor=who, inference_request=items)
        record = records_reports.create_tx(db, values, actor=actor, inference_request=decisions)
        records_reports.update_tx(db, record["record_id"], values, expected_version=1, actor=actor,
                                  inference_request=decisions)
        records_reports.confirm_tx(db, REGISTRY, record["record_id"], expected_version=2, actor=actor)
    events = [json.loads(r[0]) for r in db.execute(
        "SELECT after_json FROM audit_events WHERE kind LIKE 'visit_record.%' ORDER BY event_id")]
    assert events[0]["inference_decisions"] == {"pharmacy.visit_memo": decisions[0],
                                                "pharmacy.visit_conversation": decisions[1]}
    assert "inference_decisions" not in events[1]
    assert events[-1]["inference_requests"] == [first, second]
    assert "合成の本文" not in str(events)


def test_declined_draft_does_not_count_as_used(world):
    db, actor, _, patient, visit = world
    with homecare_store.transaction(db):
        homecare_store.audit(db, actor, "inference.request", visit, None, {"purpose": "pharmacy.visit_conversation"})
        key = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        homecare_store.audit(db, actor, "inference.result", visit, None, {"request": key, "state": "done"})
        rec = records_reports.create_tx(db, {"visit_id": visit, "patient_id": patient, "patient_specific": "合成確認"},
                                        actor=actor, inference_request=[{"request": key, "fields": {"points": "rejected"}}])
        records_reports.confirm_tx(db, REGISTRY, rec["record_id"], expected_version=1, actor=actor)
    events = [json.loads(r[0]) for r in db.execute(
        "SELECT after_json FROM audit_events WHERE kind LIKE 'visit_record.%' ORDER BY event_id")]
    assert "inference_decisions" in events[0] and "inference_request" not in events[0]
    assert "inference_requests" not in events[-1]
