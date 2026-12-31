"""合成台帳で、日と月の報告の読取り・版・提供・閲覧範囲を確かめる。"""
import pytest

import homecare_api
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_links
import homecare_outputs
import homecare_store
import homecare_visits
import pharmacy_records_reports as reports
import pharmacy_visit_report
from test_pharmacy_visit_report import RECORD, REGISTRY, TODAY, VISIT_DAY, drafted, world as world


def read(w, start=VISIT_DAY, end=VISIT_DAY, allowed=None):
    return homecare_api.read(w.db, "pharmacy/report-status", {"from": start, "to": end},
                             registry=REGISTRY, allowed=allowed)


def test_month_counts_visits_and_only_visible_confirmed_records(world):
    visit = world.visit()
    world.record(visit)
    world.record(world.visit("2026-12-11"), confirm=False)
    homecare_links.link(world.db, world.pid, 11, actor=world.pharmacist)
    month = read(world, "2026-12-01", "2026-12-31", {11})
    assert len(month["items"]) == month["missing_visit_count"] == 1
    assert month["items"][0]["message"] == "報告書が見つかりません"
    world.open(visit)
    world.open(visit, "caremanager")
    day = read(world)
    assert day["missing_visit_count"] == 1
    assert {row["organization_id"] for row in day["items"]} == {world.physician, world.manager}
    assert [row["state"] for row in day["items"]] == ["draft", "draft"]
    hidden = read(world, allowed={12})
    assert hidden["items"] == [] and hidden["missing_visit_count"] == 0


@pytest.mark.parametrize("start,end", [("2026-12-01", "2027-01-01"), ("2026-02-01", "2026-03-01"),
                                      ("2026-12-01", "2026-11-30"), ("2026-02-29", TODAY), (None, TODAY)])
def test_invalid_or_overlong_period(world, start, end):
    with pytest.raises(ValueError, match="bad_request"):
        read(world, start, end)


def test_output_and_provision_are_separate_and_follow_the_version(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doc = world.confirm(drafted(world)[2])
    did = doc["document_id"]

    def item():
        return read(world)["items"][0]

    def output(number):
        scope = {"document_id": did, "confirmed_version": number, "patient_id": world.pid,
                 "kind": pharmacy_visit_report.KIND, "digest": doc["digest"]}
        with homecare_store.transaction(world.db):
            homecare_outputs.record_output(world.db, world.clerk, "document", scope, "print", "document", 1)

    assert item()["state"] == "unrecorded"
    assert item()["digest"] == doc["digest"]
    with homecare_store.transaction(world.db):
        held = delivery.provide_tx(world.db, REGISTRY, did, 1, {"method": "hand", "provided_on": TODAY},
                                   expected_version=doc["version"], actor=world.clerk)
    assert item()["state"] == "provided" and item()["output_version"] is None
    assert item()["provision_events"] == 1
    assert item()["message"] == "出力の記録が見つかりません"
    with homecare_store.transaction(world.db):
        delivery.reverse_provision_tx(world.db, REGISTRY, held["provision_id"], actor=world.clerk)
    assert item()["state"] == "unrecorded"
    assert item()["provision_events"] == 2
    output(1)
    assert item()["state"] == "output"
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(world.db, REGISTRY, did, "合成の訂正", actor=world.pharmacist,
                                                    expected_version=doc["version"], today=TODAY)
    assert item()["state"] == "draft"
    doc = world.confirm(correction)
    assert item()["state"] == "previous_output"
    assert item()["provision_events"] == 0
    assert item()["message"] == "訂正後の版の出力の記録と提供の記録が見つかりません"
    output(2)
    assert item()["output_version"] == 2 and read(world)["missing_visit_count"] == 1
    assert item()["message"] == "提供の記録が見つかりません"
    with homecare_store.transaction(world.db):
        delivery.provide_tx(world.db, REGISTRY, did, 2, {"method": "hand", "provided_on": TODAY},
                            expected_version=doc["version"], actor=world.clerk)
    assert not item()["message"] and read(world)["missing_visit_count"] == 0


def test_existing_date_mismatch_is_a_date_check_not_valid_delivery_evidence(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    doc = world.confirm(drafted(world)[2])
    world.db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
                     " VALUES(?,?,?,?,?,NULL,?,?)",
                     (doc["document_id"], 1, "fax", "2026-12-09", "", world.clerk, 1.0))
    item = read(world)["items"][0]
    assert (item["state"], item["provided_on"], item["recorded_provided_on"]) == ("date_check", None, "2026-12-09")
    assert item["message"].startswith("日付の確認が必要")
    assert (item["provision_target_date"], item["provided_date_state"]) == (VISIT_DAY, "before_visit")


def test_visit_set_includes_legacy_before_completion_without_changing_daily_output(world):
    import local_chat_homecare

    visit = world.visit(status="planned")
    record = world.record(visit)
    with homecare_store.transaction(world.db):
        old = reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician",
                                      recipient="", actor=world.clerk)
    other = world.visit(start_time="14:00")
    world.record(other)
    homecare_links.link(world.db, world.pid, 11, actor=world.pharmacist)
    route = "pharmacy/report-status"
    params = local_chat_homecare._read_params(
        route, f"from={VISIT_DAY}&to={VISIT_DAY}&scope=all&patient_id={world.pid}&visit_id={visit['visit_id']}")

    def selected(allowed=None, **overrides):
        return homecare_api.read(world.db, route, {**params, **overrides}, registry=REGISTRY, allowed=allowed)["items"]

    row, = selected({11})
    assert (row["report_id"], row["document_id"], row["organization_id"]) == (old["report_id"], None, None)
    assert row["visit_created_at"] == visit["created_at"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        selected({12})
    assert selected(patient_id=world.pid + 1) == []
    daily = read(world)["items"]
    assert [r["visit_id"] for r in daily] == [other["visit_id"]]
    assert "visit_created_at" not in daily[0]
    for key in ("patient_id", "visit_id"):
        broken = {k: v for k, v in params.items() if k != key}
        with pytest.raises(ValueError, match="bad_request"):
            homecare_api.read(world.db, route, broken, registry=REGISTRY)


def test_visit_set_excludes_new_form_batch_actions_after_returning_to_planned(world):
    visit, _record, _document = drafted(world)
    homecare_visits.update(world.db, REGISTRY, visit["visit_id"], {"status": "planned"},
                           expected_version=homecare_visits.visit(world.db, visit["visit_id"])["version"],
                           actor=world.pharmacist)
    params = {"from": VISIT_DAY, "to": VISIT_DAY, "patient_id": world.pid, "visit_id": visit["visit_id"]}
    assert homecare_api.read(world.db, "pharmacy/report-status", params, registry=REGISTRY)["items"] == []
    assert not read(world)["items"]


def test_legacy_provision_does_not_cover_a_document_with_the_same_recipient_name(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    visit = world.visit()
    record = world.record(visit)
    with homecare_store.transaction(world.db):
        old = reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician",
                                      recipient="合成 医院", actor=world.clerk)
    assert read(world)["items"][0]["state"] == "draft"
    with homecare_store.transaction(world.db):
        old = reports.confirm_report_tx(world.db, REGISTRY, old["report_id"], expected_version=old["version"],
                                        actor=world.pharmacist)
    assert read(world)["items"][0]["state"] == "legacy_unrecorded"
    with homecare_store.transaction(world.db):
        reports.record_provided_tx(world.db, old["report_id"], {"provided_method": "hand", "provided_on": TODAY},
                                   expected_version=old["version"], actor=world.clerk)
    assert read(world)["missing_visit_count"] == 0
    world.open(visit)
    result = read(world)
    assert {row["state"] for row in result["items"]} == {"legacy_provided", "draft"}
    assert result["missing_visit_count"] == 1


def test_copy_status_applies_to_the_record_and_respects_the_selected_scope(world):
    from datetime import datetime

    import pharmacy_chart_copy as copies

    visit, record, _ = drafted(world)
    world.open(visit, "caremanager")
    rid = record["record_id"]
    assert all(row["chart_copied"] is False for row in read(world)["items"])
    with homecare_store.transaction(world.db):
        mark = copies.mark_tx(world.db, rid, expected_version=record["version"],
                              expected_digest=copies.state(world.db, rid)["digest"], actor=world.pharmacist)
    day = datetime.fromtimestamp(mark["created_at"], homecare_visits.SITE_TIME).date().isoformat()
    items = read(world)["items"]
    assert len(items) == 2 and all(row["chart_copied"] and row["chart_copied_on"] == day for row in items)
    with homecare_store.transaction(world.db):
        reports.correct_tx(world.db, rid, {**RECORD, "points": "合成の訂正"}, reason="合成の理由",
                           expected_version=record["version"], actor=world.pharmacist)
    assert all(not row["chart_copied"] and row["chart_copied_on"] is None for row in read(world)["items"])
    result = homecare_api.read(world.db, "pharmacy/report-status",
                               {"from": VISIT_DAY, "to": VISIT_DAY, "scope": "mine", "actor": world.clerk},
                               registry=REGISTRY)
    assert result["items"] == [] and result["missing_visit_count"] == 0
    with homecare_store.transaction(world.db):
        copies.reverse_tx(world.db, mark["copy_id"], actor=world.pharmacist)
    assert all(row["chart_copied"] is False and row["chart_copied_on"] is None for row in read(world)["items"])
    world.db.execute("DROP TABLE pharmacy_chart_copies")
    assert all(row["chart_copied"] is None for row in read(world)["items"])


def test_worklist_preserves_both_recipients_of_one_changed_prescription(world, monkeypatch):
    import pharmacy_prescriptions
    from rx_testkit import line

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    rx = world.rx(VISIT_DAY)
    visit = world.visit()
    world.record(visit)
    physician = world.confirm(world.generate(world.open(visit)))
    manager = world.confirm(world.generate(world.open(visit, "caremanager")))
    with homecare_store.transaction(world.db):
        delivery.provide_tx(world.db, REGISTRY, physician["document_id"], 1, {"method": "hand", "provided_on": TODAY},
                            expected_version=physician["version"], actor=world.clerk)
    before = read(world)
    pharmacy_prescriptions.update(world.db, rx["prescription_id"], {
        "lines": [line("合成薬A錠5mg", days=3)], "mixes": [], "prep_groups": []}, actor=world.pharmacist,
        expected_version=1)
    rows = homecare_api.read(world.db, "pharmacy/change-worklist", {"date": TODAY, "actor": world.pharmacist},
                             registry=REGISTRY, actor_context={
                                 "auth_method": "session", "staff_id": world.pharmacist, "resident": True})["items"]
    assert [(row["id"], row["organization"], row["label"]) for row in rows] == [
        (physician["document_id"], world.physician, "提供先の再確認"),
        (manager["document_id"], world.manager, "文書の処方を再確認")]
    assert [(row["provided_on"], row["provision_events"]) for row in rows] == [(TODAY, 1), (None, 0)]
    assert read(world) == before


def test_provided_physician_report_does_not_hide_the_missing_care_manager(world, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    world.coverage()
    visit, _, draft = drafted(world)
    doc = world.confirm(draft)
    did = doc["document_id"]
    scope = {"document_id": did, "patient_id": world.pid, "confirmed_version": 1,
             "kind": pharmacy_visit_report.KIND, "digest": doc["digest"]}
    with homecare_store.transaction(world.db):
        homecare_outputs.record_output(world.db, world.clerk, "document", scope, "print", "document", 1)
        delivery.provide_tx(world.db, REGISTRY, did, 1, {"method": "hand", "provided_on": TODAY},
                            expected_version=doc["version"], actor=world.clerk)
    month = read(world, "2026-12-01", "2026-12-31")
    physician, = month["items"]
    assert not physician["message"] and physician["provided_on"] == TODAY and physician["output_version"] == 1
    assert physician["recipient_check"] == {"reason": "care_insurance", "missing": ["caremanager"]}
    assert month["missing_visit_count"] == 1
    world.open(visit, "caremanager")
    day = read(world)
    assert day["missing_visit_count"] == 1  # the new draft still needs attention
    assert all("recipient_check" not in row for row in day["items"])


@pytest.mark.parametrize("kind, insurance, reason, missing", [
    ("pharmacy.home_visit", "medical", "medical_insurance", ["physician"]),
    ("pharmacy.home_visit", None, "no_coverage", []),
    ("pharmacy.emergency_visit", "care", "emergency_visit", []),
    ("pharmacy.transition_initial", None, "transition_initial", ["physician", "caremanager"]),
])
def test_missing_roles_follow_the_visit_date_and_never_guess_an_emergency_recipient(
        world, kind, insurance, reason, missing):
    if insurance:
        world.coverage(insurance, "")
    world.record(world.visit(kind=kind))
    row, = read(world)["items"]
    assert row["recipient_check"] == {"reason": reason, "missing": missing}
    assert not row["document_id"] and not row["report_id"]
