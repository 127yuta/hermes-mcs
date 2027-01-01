"""入力担当の受取残件の合成検査: 担当・再照合・ページ・版を受取ID単位で確かめる。"""
import time

import pytest

import homecare_links
import homecare_records
import homecare_testkit as kit
import homecare_visits
from homecare_store import Conflict
import pharmacy_api
import pharmacy_episodes as episodes
import pharmacy_prescriptions as prescriptions
from rx_testkit import line

DAY = "2026-12-10"


def session(staff):
    return {"auth_method": "session", "resident": True, "staff_id": staff}


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    actor, patient = kit.staff_and_patient(db)
    clerk = kit.staff(db, actor)["staff_id"]
    other_staff = kit.staff(db, actor, name="合成 交代")["staff_id"]
    other_patient = kit.patient(db, actor, name="合成 患者")["patient_id"]
    for patient_id, project in ((patient, 11), (other_patient, 12)):
        homecare_links.link(db, patient_id, project, actor=actor)
    yield db, actor, clerk, other_staff, patient, other_patient
    db.close()


def read(db, staff, params=None, *, allowed=None):
    return pharmacy_api.read(db, "receipts.entry-backlog", {"actor": staff, **(params or {})},
                             allowed=allowed, actor_context=session(staff))


def record(db, actor, patient, at="2026-12-10T09:00", **values):
    return pharmacy_api.write(db, "receipt.record", {"values": {
        "patient_id": patient, "channel": "fax", "received_at": at, **values}}, actor=actor)["record"]


def prescription(db, actor, patient):
    return prescriptions.create(db, {"patient_id": patient, "issued_on": DAY,
                                     "lines": [line("合成薬A", days=7)]}, actor=actor)


def link(db, actor, receipt, rx_id):
    return pharmacy_api.write(db, "receipt.link", {"id": receipt["receipt_id"], "prescription": rx_id,
                                                   "expected_version": receipt["version"]}, actor=actor)["record"]


def episode_with_entry(db, actor, patient, *, assignee=None, duplicates=()):
    visit = homecare_visits.create(db, kit.REGISTRY, {"kind": "pharmacy.home_visit", "patient_id": patient,
                                   "visit_date": DAY, "staff_id": actor}, actor=actor)
    episode = episodes.create_episode(db, {"visit_id": visit["visit_id"]}, actor=actor)
    items = [episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry",
                                            "title": "合成の入力", "assignee_staff_id": assignee}, actor=actor)]
    for duplicate in duplicates:
        items.append(episodes.create_work_item(db, {"episode_id": episode["episode_id"], "kind": "entry",
                                                    "title": "合成の入力作業", "assignee_staff_id": duplicate}, actor=actor))
    return visit, episode, items


def test_matching_visit_receipts_use_entry_assignment_and_complete_only_after_the_last_link(world):
    db, actor, clerk, other_staff, patient, other_patient = world
    visit, _episode, items = episode_with_entry(db, actor, patient, assignee=clerk)
    first = record(db, actor, patient, channel="visit_family", visit_id=visit["visit_id"])
    second = record(db, actor, patient, at="2026-12-10T09:05", channel="visit_family", visit_id=visit["visit_id"])
    no_visit = record(db, actor, patient, at="2026-12-10T09:10")
    other_visit, _other_episode, _other_items = episode_with_entry(db, actor, other_patient, assignee=other_staff)
    other = record(db, actor, other_patient, at="2026-12-10T09:15", channel="visit_physician", visit_id=other_visit["visit_id"])

    before_changes = db.total_changes
    shown = read(db, clerk)
    assert db.total_changes == before_changes
    rows = {row["receipt_id"]: row for row in shown["items"]}
    assert rows[first["receipt_id"]]["assignment"] == rows[second["receipt_id"]]["assignment"] == "mine"
    assert rows[first["receipt_id"]]["assignee_staff_id"] == clerk
    assert rows[no_visit["receipt_id"]]["assignment"] == "no_visit"
    assert rows[other["receipt_id"]]["assignment"] == "other_staff"
    assert rows[other["receipt_id"]]["assignee_staff_id"] == other_staff
    assert shown["counts"]["receipts"] == 4
    assert (shown["counts"]["patients"], shown["counts"]["work_items"], shown["counts"]["mine"]) == (2, 2, 2)
    assert (shown["counts"]["no_visit"], shown["counts"]["other_staff"], shown["counts"]["unlinked"]) == (1, 1, 4)
    pending = pharmacy_api.read(db, "receipts.pending", {})
    assert [row["receipt_id"] for row in pending["items"]] == [row["receipt_id"] for row in shown["items"]]
    for row in shown["items"]:
        assert not {"note", "file_id", "residual_instruction"} & row.keys()

    rx = prescription(db, actor, patient)
    linked_first = link(db, actor, first, rx["prescription_id"])
    assert read(db, clerk)["counts"]["mine"] == 1
    link(db, actor, second, rx["prescription_id"])
    current = read(db, clerk)
    assert (current["counts"]["mine"], current["counts"]["receipts"]) == (0, 2)
    assert db.execute("SELECT status FROM pharmacy_work_items WHERE work_item_id=?",
                      (items[0]["work_item_id"],)).fetchone()[0] == "done"
    assert linked_first["receipt_id"] not in {row["receipt_id"] for row in current["items"]}


def test_a_manual_reception_time_matching_the_receipt_is_not_receipt_provenance(world):
    db, actor, clerk, _other_staff, patient, _other_patient = world
    row = record(db, actor, patient)
    rx = prescriptions.create(db, {"patient_id": patient, "issued_on": DAY, "received_at": row["received_at"],
                                   "lines": [line("合成薬A", days=7)]}, actor=actor)
    linked = link(db, actor, row, rx["prescription_id"])
    assert db.execute("SELECT reception_source FROM pharmacy_rx_receipts WHERE receipt_id=?",
                      (row["receipt_id"],)).fetchone()[0] == 0

    pharmacy_api.write(db, "receipt.unlink", {"id": row["receipt_id"], "expected_version": linked["version"],
                                              "reason": "合成の解除"}, actor=clerk)
    assert prescriptions.prescription(db, rx["prescription_id"])["received_at"] == row["received_at"]


def test_voided_link_duplicate_assignments_conflict_and_cancellation_are_separate(world):
    db, actor, clerk, other_staff, patient, _other_patient = world
    visit, _episode, items = episode_with_entry(db, actor, patient, assignee=clerk, duplicates=(other_staff,))
    row = record(db, actor, patient, channel="visit_family", visit_id=visit["visit_id"])
    shown = read(db, clerk)
    item = shown["items"][0]
    assert item["assignment"] == "assignment_conflict"
    assert len(item["work_items"]) == 2
    assert shown["counts"]["receipts"] == 1

    episode_with_entry(db, actor, patient, assignee=clerk)
    assert read(db, clerk)["counts"]["receipts"] == 1
    cancelled_visit, cancelled_episode, _cancelled_items = episode_with_entry(db, actor, patient, assignee=clerk)
    cancelled_receipt = record(db, actor, patient, channel="visit_family", visit_id=cancelled_visit["visit_id"])
    episodes.transition_episode(db, kit.REGISTRY, cancelled_episode["episode_id"], "cancelled", reason="合成の取消",
                                expected_version=cancelled_episode["version"], actor=actor)
    after_cancel = read(db, clerk)
    cancelled_row = next(row for row in after_cancel["items"] if row["receipt_id"] == cancelled_receipt["receipt_id"])
    assert cancelled_row["assignment"] == "no_work"
    assert cancelled_row["episode_id"] is None
    assert after_cancel["counts"]["receipts"] == 2

    conflict_less = episodes.assign_work_item(db, items[1]["work_item_id"], clerk, expected_version=1, actor=actor)
    assert conflict_less["version"] == 2
    assert read(db, clerk)["items"][0]["assignment"] == "mine"

    rx = prescription(db, actor, patient)
    linked = link(db, actor, row, rx["prescription_id"])
    current_rx = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=current_rx["version"], actor=actor)
    returned = read(db, clerk)
    returned_row = next(row for row in returned["items"] if row["receipt_id"] == linked["receipt_id"])
    assert returned_row["match"] == "voided_prescription"
    assert returned["counts"]["voided_prescription"] == 1
    before = returned["history_revision"]
    pharmacy_api.write(db, "receipt.cancel", {"id": linked["receipt_id"], "expected_version": linked["version"],
                                              "reason": "合成の取消"}, actor=actor)
    after = read(db, clerk)
    assert after["counts"]["receipts"] == 1
    assert all(row["receipt_id"] != linked["receipt_id"] for row in after["items"])
    assert after["history_revision"] != before


def test_page_order_scope_auth_revision_and_constant_query_count(world):
    db, actor, clerk, other_staff, patient, other_patient = world
    for index in range(49):
        target = patient if index % 2 == 0 else other_patient
        record(db, actor, target, at=f"2026-12-10T08:{index % 60:02d}")
    visit, _episode, items = episode_with_entry(db, actor, patient)
    boundary = record(db, actor, patient, at="2026-12-10T09:00", channel="visit_family", visit_id=visit["visit_id"])
    last = record(db, actor, patient, at="2026-12-10T09:30")
    for _ in range(10):
        kit.patient(db, actor, name="合成 非対象")

    def select_count():
        statements = []
        db.set_trace_callback(statements.append)
        try:
            read(db, clerk)
        finally:
            db.set_trace_callback(None)
        return len([sql for sql in statements if sql.lstrip().upper().startswith("SELECT")])

    base_queries = select_count()
    for _ in range(20):
        kit.patient(db, actor, name="合成 別人")
    assert select_count() == base_queries

    first_page = read(db, clerk)
    assert len(first_page["items"]) == 50 and first_page["more"] and first_page["limit"] == 50
    second_page = read(db, clerk, {"offset": 50})
    assert len(second_page["items"]) == 1 and not second_page["more"]
    keys = [(row["received_at"], row["receipt_id"]) for row in first_page["items"] + second_page["items"]]
    assert keys == sorted(keys) and len({row["receipt_id"] for row in first_page["items"] + second_page["items"]}) == 51

    scoped = read(db, clerk, allowed={11})
    assert {row["patient_id"] for row in scoped["items"]} == {patient}
    assert scoped["counts"]["patients"] == 1
    assert read(db, clerk, allowed=set())["items"] == []
    person_scope = read(db, clerk, {"scope": "person:" + str(patient)})
    assert len(person_scope["items"]) == 27 and not person_scope["more"]
    assert {row["patient_id"] for row in person_scope["items"]} == {patient}
    other_scope = read(db, clerk, {"scope": "person:" + str(other_patient)})
    assert other_scope["items"] and {row["patient_id"] for row in other_scope["items"]} == {other_patient}

    unassigned = read(db, clerk)
    assert unassigned["items"][49]["receipt_id"] == boundary["receipt_id"]
    assert unassigned["items"][49]["assignment"] == "unassigned"
    episodes.assign_work_item(db, items[0]["work_item_id"], clerk, expected_version=1, actor=actor)
    assigned = read(db, clerk)
    assert assigned["items"][49]["assignment"] == "mine"
    assert assigned["history_revision"] != unassigned["history_revision"]
    mine = read(db, clerk, {"assignment": "mine"})
    assert [row["receipt_id"] for row in mine["items"]] == [boundary["receipt_id"]]
    assert mine["counts"]["receipts"] == assigned["counts"]["receipts"]
    no_visit = read(db, clerk, {"assignment": "no_visit"})
    assert len(no_visit["items"]) == 50 and not no_visit["more"]
    assert read(db, clerk, {"assignment": "unassigned"})["items"] == []
    with pytest.raises(ValueError, match="bad_request"):
        read(db, clerk, {"assignment": "unexpected"})

    rx = prescription(db, actor, patient)
    linked_last = link(db, actor, last, rx["prescription_id"])
    linked_revision = read(db, clerk)["history_revision"]
    assert linked_revision != assigned["history_revision"]
    current_rx = prescriptions.prescription(db, rx["prescription_id"])
    prescriptions.void(db, rx["prescription_id"], "duplicate", "", expected_version=current_rx["version"], actor=actor)
    refetched = read(db, clerk, {"offset": 50})
    assert refetched["history_revision"] != linked_revision
    assert refetched["items"][-1]["receipt_id"] == linked_last["receipt_id"]
    assert refetched["items"][-1]["match"] == "voided_prescription"

    with pytest.raises(ValueError, match="auth_required"):
        pharmacy_api.read(db, "receipts.entry-backlog", {"actor": clerk})
    with pytest.raises(ValueError, match="auth_required"):
        read(db, clerk, {"actor": other_staff})
    with pytest.raises(ValueError, match="bad_request"):
        read(db, clerk, {"unexpected": 1})
    homecare_records.update(db, "staff", clerk, {"active": False}, expected_version=1, actor=actor, registry=kit.REGISTRY)
    with pytest.raises(ValueError, match="actor_required"):
        read(db, clerk)
    homecare_records.update(db, "staff", clerk, {"active": True}, expected_version=2, actor=actor, registry=kit.REGISTRY)
    assert boundary["receipt_id"] in {row["receipt_id"] for row in read(db, clerk)["items"]}


def create_linked(db, actor, patient, receipt, suffix, received_at="__receipt__", **extra):
    key = str(int(time.time() * 1000)) + "-synthetic-" + suffix + "-receipt-link"
    if received_at == "__receipt__":
        received_at = receipt["received_at"]
    return pharmacy_api.write(db, "prescription.create", {
        "values": {"patient_id": patient, "issued_on": DAY, "received_at": received_at,
                   "lines": [line("合成薬A", days=7)]},
        "request_key": key, "receipt": receipt["receipt_id"], "expected_receipt_version": receipt["version"],
        **extra}, actor=actor, registry=kit.REGISTRY)


def test_prescription_create_links_the_origin_receipt_atomically_and_replays_without_duplicates(world):
    db, actor, clerk, _other_staff, patient, _other_patient = world
    first = record(db, actor, patient)
    second = record(db, actor, patient, at="2026-12-10T09:05")
    def counts():
        return tuple(db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                     for table in ("pharmacy_prescriptions", "pharmacy_rx_receipts", "audit_events"))

    with pytest.raises(homecare_records.InvalidFields) as missing_key:
        pharmacy_api.write(db, "prescription.create", {
            "values": {"patient_id": patient, "issued_on": DAY, "lines": [line("合成薬A", days=7)]},
            "receipt": first["receipt_id"], "expected_receipt_version": first["version"]}, actor=clerk)
    assert getattr(missing_key.value, "fields", None) == ["request_key"]
    before = counts()
    malformed_key = str(int(time.time() * 1000)) + "-synthetic-malformed"
    with pytest.raises(homecare_records.InvalidFields) as malformed:
        pharmacy_api.write(db, "prescription.create", {
            "values": {"patient_id": patient, "issued_on": DAY, "lines": [line("合成薬A", days=7)]},
            "request_key": malformed_key, "receipt": 0, "expected_receipt_version": first["version"]}, actor=clerk, registry=kit.REGISTRY)
    assert getattr(malformed.value, "fields", None) == ["receipt"]
    assert counts() == before

    first_key = str(int(time.time() * 1000)) + "-synthetic-first-receipt-link"
    saved_answer = create_linked(db, clerk, patient, first, "unused", request_key=first_key)
    saved = saved_answer["record"]
    linked = saved_answer["linked_receipt"]
    assert (linked["receipt_id"], linked["patient_id"], linked["prescription_id"], linked["version"]) == (
        first["receipt_id"], patient, saved["prescription_id"], first["version"] + 1)
    assert linked["received_at"] == first["received_at"] == saved["received_at"]
    stored = db.execute("SELECT prescription_id,version,reception_source FROM pharmacy_rx_receipts WHERE receipt_id=?",
                        (first["receipt_id"],)).fetchone()
    assert tuple(stored) == (saved["prescription_id"], first["version"] + 1, 1)
    assert all(row["receipt_id"] != first["receipt_id"] for row in read(db, clerk)["items"])
    assert [row["receipt_id"] for row in read(db, clerk)["items"]] == [second["receipt_id"]]

    replayed = create_linked(db, clerk, patient, first, "unused", request_key=first_key)
    assert replayed == saved_answer
    prescription_count = db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0]
    assert prescription_count == 1
    with pytest.raises(Conflict, match="version_conflict"):
        create_linked(db, clerk, patient, first, "second")
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == prescription_count
    with pytest.raises(Conflict, match="bad_transition"):
        create_linked(db, clerk, patient, first, "linked-current", expected_receipt_version=first["version"] + 1)
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == prescription_count

    with pytest.raises(Conflict, match="version_conflict"):
        create_linked(db, clerk, patient, second, "stale", expected_receipt_version=second["version"] + 1)
    assert db.execute("SELECT count(*) FROM pharmacy_prescriptions").fetchone()[0] == prescription_count
    row = db.execute("SELECT prescription_id,version FROM pharmacy_rx_receipts WHERE receipt_id=?",
                     (second["receipt_id"],)).fetchone()
    assert tuple(row) == (None, second["version"])
    assert second["receipt_id"] in {row["receipt_id"] for row in read(db, clerk)["items"]}

    third = record(db, actor, patient, at="2026-12-10T09:10")
    third_key = str(int(time.time() * 1000)) + "-synthetic-third-receipt-link"
    blank_answer = create_linked(db, clerk, patient, third, "unused", received_at="", request_key=third_key)
    assert blank_answer["record"]["received_at"] is None
    assert blank_answer["linked_receipt"]["received_at"] == third["received_at"]
    assert db.execute("SELECT reception_source FROM pharmacy_rx_receipts WHERE receipt_id=?",
                      (third["receipt_id"],)).fetchone()[0] == 0
    assert create_linked(db, clerk, patient, third, "unused", received_at="", request_key=third_key) == blank_answer

    pharmacy_api.write(db, "receipt.unlink", {"id": first["receipt_id"], "expected_version": first["version"] + 1,
                                              "reason": "合成の解除"}, actor=clerk)
    assert prescriptions.prescription(db, saved["prescription_id"])["received_at"] is None
    assert db.execute("SELECT reception_source FROM pharmacy_rx_receipts WHERE receipt_id=?",
                      (first["receipt_id"],)).fetchone()[0] == 0
