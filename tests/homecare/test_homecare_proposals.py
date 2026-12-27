"""訪問の予定の提案 — 完全合成。外のサービスは一切使わない。"""
import hashlib
import json
from pathlib import Path

import pytest

import homecare_catalog
import homecare_proposals as proposals
import homecare_records
import homecare_store
import homecare_testkit

REGISTRY = homecare_catalog.registry(["pharmacy"])
# The replies the planner's screen check is run on (checkVisitPlanFromDirectory in local_chat_dom/suites/coordination.js).
REPLIES = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "urgent_plan_replies.json").read_text("utf-8"))


@pytest.fixture
def world(db):
    return db, *homecare_testkit.staff_and_patient(db)


def _patient(db, actor, name, lat=None, lon=None):
    address = "合成市1-2"
    pid = homecare_records.create(db, "patient", {"name": name, "phone": "0", "address": address},
                                  actor=actor, registry=REGISTRY)["patient_id"]
    if lat is not None:
        db.execute("INSERT INTO patient_locations(patient_id,address_sha256,lon,lat,located_at) VALUES(?,?,?,?,?)",
                   (pid, hashlib.sha256(address.encode()).hexdigest(), lon, lat, 0.0))
    return pid


@pytest.mark.parametrize("address", ["合成市9-9", ""])
def test_changed_or_cleared_address_blocks_old_point_on_proposal_and_confirm(world, address):
    db, actor, _ = world
    first = _patient(db, actor, "合成 一", 34.0, 135.0)
    moved = _patient(db, actor, "合成 二", 34.001, 135.001)
    args = (db, REGISTRY, "2026-01-12", [first, moved], actor, "pharmacy.home_visit")
    before = proposals.propose(*args)
    assert [item["start_time"] for item in before["items"]] == ["09:00", "10:05"]
    homecare_records.update(db, "patient", moved, {"address": address}, expected_version=1,
                            actor=actor, registry=REGISTRY)
    writes = db.total_changes
    current = proposals.propose(*args)
    assert db.total_changes == writes
    assert [item["patient_id"] for item in current["items"]] == [first]
    excluded, = current["unplaceable"]
    assert excluded["patient_id"] == moved and [r["code"] for r in excluded["reasons"]] == ["no_location"]
    # An older client may have used the old point even after loading the new patient version.
    for plan in ({**before, "versions": current["versions"]}, {k: v for k, v in before.items() if k != "versions"}):
        with pytest.raises(homecare_store.Conflict, match="batch_stale"):
            proposals.confirm(db, REGISTRY, plan, actor=actor)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0


def test_meeting_after_proposal_stops_the_entire_batch(world):
    import homecare_meetings
    db, actor, pid = world
    patients = [_patient(db, actor, "合成 訪問", 34.001, 135.001) for _ in range(2)]
    monday = "2026-01-12"
    proposed = proposals.propose(db, REGISTRY, monday, patients, actor, "pharmacy.home_visit")
    assert "追加した順" in proposed["ordering_note"] and len(proposed["items"]) == 2
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, pid, {"kind": "core.discharge_conference", "meeting_date": monday,
                                                       "start_time": "10:30", "end_time": "11:30", "staff_ids": [actor]},
                                    actor=actor)
    for plan in (proposed, {k: v for k, v in proposed.items() if k != "versions"}):
        with pytest.raises(homecare_store.Conflict, match="batch_stale"):
            proposals.confirm(db, REGISTRY, plan, actor=actor)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0
    current = proposals.propose(db, REGISTRY, monday, patients, actor, "pharmacy.home_visit")
    assert current["items"][1]["start_time"] == "11:30"
    homecare_records.update(db, "patient", patients[0], {"name": "合成 更新"}, expected_version=1,
                            actor=actor, registry=REGISTRY)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        proposals.confirm(db, REGISTRY, current, actor=actor)


def test_visit_proposal_honors_scope_on_read_and_confirm(world):
    import homecare_api
    db, actor, pid = world
    other = _patient(db, actor, "合成 候補", 34.0, 135.0)
    body = {"actor": actor, "day": "2026-01-12", "staff": actor, "kind": "pharmacy.home_visit", "patient_ids": [other]}
    with pytest.raises(ValueError, match="bad_scope"):
        homecare_api.write(db, "visit-proposal.preview", {**body, "scope": f"person:{pid}"}, registry=REGISTRY, allowed=None)
    proposed = homecare_api.write(db, "visit-proposal.preview", body, registry=REGISTRY, allowed=None)["proposal"]
    with pytest.raises(ValueError, match="bad_scope"):
        homecare_api.write(db, "visit-proposal.confirm", {"actor": actor, "proposal": proposed, "scope": f"person:{pid}"},
                           registry=REGISTRY, allowed=None, mcs_patients=list)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 0


def test_the_directory_carries_the_version_a_proposal_is_checked_against(world):
    """#1575: the screen compares the directory's version with the proposal's, so both come from the server as they are."""
    import homecare_api
    db, actor, unlocated = world
    target = _patient(db, actor, "合成 対象", 34.01, 135.01)
    homecare_records.update(db, "patient", target, {"caution_note": "合成の注意"}, expected_version=1,
                            actor=actor, registry=REGISTRY)

    def directory():
        return homecare_api.read(db, "patients", {"directory": "1"}, registry=REGISTRY, mcs_patients=list)

    def preview():
        return homecare_api.write(db, "visit-proposal.preview", {
            "actor": actor, "day": "2026-01-12", "depart_time": "09:00", "staff": actor, "minutes": 60,
            "kind": "pharmacy.home_visit", "patient_ids": [target, unlocated]}, registry=REGISTRY, allowed=None)

    shown, proposed = directory(), preview()
    assert shown == REPLIES["directory"] and proposed == REPLIES["preview"]
    staff, = homecare_api.read(db, "staff", {}, registry=REGISTRY)["items"]
    assert [{key: staff[key] for key in REPLIES["staff"][0]}] == REPLIES["staff"]
    assert {str(row["patient_id"]): row["version"] for row in shown["items"]} == proposed["proposal"]["versions"]["patients"]

    # Someone else changes the patient: the screen's row no longer matches a new proposal, and the server refuses the old one.
    homecare_records.update(db, "patient", target, {"caution_note": "合成の別の注意"}, expected_version=2,
                            actor=actor, registry=REGISTRY)
    held = {row["patient_id"]: row["version"] for row in shown["items"]}
    assert preview()["proposal"]["versions"]["patients"][str(target)] == held[target] + 1
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        homecare_api.write(db, "visit-proposal.confirm", {"actor": actor, "proposal": proposed["proposal"]},
                           registry=REGISTRY, allowed=None, mcs_patients=list)
    assert not db.execute("SELECT 1 FROM visits").fetchone()


def test_preview_uses_the_post_body_and_records_no_coordinates_or_sequence(world):
    import homecare_api
    import local_chat_homecare

    db, actor, _ = world
    target = _patient(db, actor, "合成 対象", 34.01, 135.01)
    for query in ("patients=1,2", "origin_lat=34.01&origin_lon=135.01"):
        with pytest.raises(ValueError, match="^stale_client$"):
            local_chat_homecare._read_params("visit-proposal", query)
    body = {"actor": actor, "day": "2026-01-12", "staff": actor, "kind": "pharmacy.home_visit",
            "patient_ids": [target], "origin_lat": 34.00001, "origin_lon": 135.00002}
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.write(db, "visit-proposal.preview", body, registry=REGISTRY, allowed=set())
    answer = homecare_api.write(db, "visit-proposal.preview", body, registry=REGISTRY, allowed=None)
    assert answer["proposal"]["items"][0]["patient_id"] == target
    rows = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='visit-proposal.preview'").fetchall()
    assert [tuple(row) for row in rows] == [(None, '{"patients": 1}')]
    assert not db.execute("SELECT 1 FROM visits").fetchone()


def test_proposal_orders_by_distance_and_writes_nothing(world):
    db, actor, pid = world
    near = _patient(db, actor, "合成 近い", 34.01, 135.01)
    far = _patient(db, actor, "合成 遠い", 34.10, 135.10)
    mid = _patient(db, actor, "合成 中間", 34.05, 135.05)
    monday = "2026-01-12"  # 月曜
    before = db.execute("SELECT COUNT(*) AS c FROM visits").fetchone()["c"]
    result = proposals.propose(db, REGISTRY, monday, [far, near, mid], actor, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    order = [item["patient_id"] for item in result["items"]]
    assert order == [near, mid, far]
    assert result["ordering_note"]
    times = [item["start_time"] for item in result["items"]]
    assert times == sorted(times) and times[0] >= "09:00"
    assert db.execute("SELECT COUNT(*) AS c FROM visits").fetchone()["c"] == before


def test_exclusions_carry_reasons(world):
    db, actor, pid = world
    located = _patient(db, actor, "合成 あり", 34.01, 135.01)
    unlocated = _patient(db, actor, "合成 なし")
    db.execute("INSERT INTO patient_absences(patient_id,kind,started_on,created_at,updated_at) VALUES(?,?,?,?,?)",
               (located, "hospital", "2026-01-01", 0, 0))
    monday = "2026-01-12"
    result = proposals.propose(db, REGISTRY, monday, [located, unlocated], actor, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    assert result["items"] == []
    codes = {p["patient_id"]: [r["code"] for r in p["reasons"]] for p in result["unplaceable"]}
    assert "patient_absent" in codes[located]
    assert "no_location" in codes[unlocated]


def test_time_insufficient_overflow(world):
    db, actor, pid = world
    patients = [_patient(db, actor, f"合成 {i}", 34.0 + i * 0.01, 135.0) for i in range(1, 10)]
    monday = "2026-01-12"
    result = proposals.propose(db, REGISTRY, monday, patients, actor, "pharmacy.home_visit",
                               depart_time="16:00", origin=(34.0, 135.0))
    placed = len(result["items"])
    assert placed < len(patients)
    assert any(r["code"] == "time_insufficient" for p in result["unplaceable"] for r in p["reasons"])


def test_confirm_writes_one_batch(world):
    db, actor, pid = world
    near = _patient(db, actor, "合成 近い", 34.01, 135.01)
    far = _patient(db, actor, "合成 遠い", 34.10, 135.10)
    monday = "2026-01-12"
    result = proposals.propose(db, REGISTRY, monday, [near, far], actor, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    written = proposals.confirm(db, REGISTRY, result, actor=actor)
    assert written["batch"]["kind"] == "core.proposal"
    assert len(written["visits"]) == 2
    for visit_row in written["visits"]:
        assert visit_row["status"] == "planned" and visit_row["visit_date"] == monday
        # 1件ずつ手で作った場合と同じ記録: 患者・職員・種類・日付・時刻が入っている
        assert visit_row["staff_id"] == actor and visit_row["kind"] == "pharmacy.home_visit"
    # 確定の後は同じ日に予定があるので再提案では外れる
    again = proposals.propose(db, REGISTRY, monday, [near, far], actor, "pharmacy.home_visit",
                              depart_time="09:00", origin=(34.0, 135.0))
    assert again["items"] == []
    assert all("already_planned" in [r["code"] for r in p["reasons"]] for p in again["unplaceable"])


def test_unqualified_staff_excludes(world):
    db, actor, pid = world
    clerical = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                       actor=actor, registry=REGISTRY)["staff_id"]
    located = _patient(db, actor, "合成 あり", 34.01, 135.01)
    monday = "2026-01-12"
    result = proposals.propose(db, REGISTRY, monday, [located], clerical, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    assert result["items"] == []
    assert "staff_unqualified" in [r["code"] for r in result["unplaceable"][0]["reasons"]]

def test_proposal_steps_around_existing_visits(world):
    import homecare_visits
    db, actor, pid = world
    near = _patient(db, actor, "合成 近い", 34.01, 135.01)
    far = _patient(db, actor, "合成 遠い", 34.02, 135.02)
    monday = "2026-01-12"
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": monday, "start_time": "10:00", "status": "planned"}, actor=actor)
    result = proposals.propose(db, REGISTRY, monday, [near, far], actor, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    for item in result["items"]:
        start = int(item["start_time"][:2]) * 60 + int(item["start_time"][3:5])
        end = start + 60
        assert end <= 600 or start >= 660, f"既存の 10:00-11:00 の訪問と重なる: {item}"

def test_skipped_patient_does_not_consume_travel_time(world):
    import homecare_preferences as preferences
    db, actor, pid = world
    first = _patient(db, actor, "合成 見送り", 34.01, 135.01)
    second = _patient(db, actor, "合成 置ける", 34.01, 135.01)
    with homecare_store.transaction(db):
        preferences.set_tx(db, first, {"preferred_weekdays": "", "preferred_start": "", "preferred_end": "09:30",
                                       "avoid_note": ""}, expected_version=0, actor=actor)
    monday = "2026-01-12"
    result = proposals.propose(db, REGISTRY, monday, [first, second], actor, "pharmacy.home_visit",
                               depart_time="09:00", origin=(34.0, 135.0))
    assert [item["patient_id"] for item in result["items"]] == [second]
    # 見送った患者への移動は進めない: 出発地からの5分だけ
    assert result["items"][0]["start_time"] == "09:05"


def test_skipped_patient_does_not_change_the_next_nearest_visit(world):
    import homecare_preferences as preferences
    db, actor, _ = world
    skipped = _patient(db, actor, "合成 見送り", 34.01, 135.0)
    far = _patient(db, actor, "合成 遠方", 34.03, 135.0)
    near = _patient(db, actor, "合成 近隣", 33.98, 135.0)
    with homecare_store.transaction(db):
        for pid, end in ((skipped, "09:30"), (near, "10:30")):
            preferences.set_tx(db, pid, {"preferred_weekdays": "", "preferred_start": "",
                                         "preferred_end": end, "avoid_note": ""}, expected_version=0, actor=actor)
    args = (db, REGISTRY, "2026-01-12", [skipped, far, near], actor, "pharmacy.home_visit")
    result = proposals.propose(*args, origin=(34.0, 135.0))
    # From the skipped address the far patient looks closer, costing the near patient their window.
    assert [item["patient_id"] for item in result["items"]] == [near, far]
    assert [item["patient_id"] for item in result["unplaceable"]] == [skipped]
    assert [item["patient_id"] for item in proposals.propose(*args)["items"]] == [far]



def test_proposal_retry_must_match_the_confirmed_visits_and_actor(world):
    db, actor, _ = world
    first = _patient(db, actor, "合成 甲", 34.01, 135.01)
    other = _patient(db, actor, "合成 乙", 34.01, 135.01)
    colleague = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=actor, registry=REGISTRY)["staff_id"]
    proposal = proposals.propose(db, REGISTRY, "2026-01-12", [first], actor, "pharmacy.home_visit")

    def send(who=actor, **changes):
        item = {**proposal["items"][0], **changes}
        return proposals.confirm(db, REGISTRY, {**proposal, "items": [item]}, actor=who, request_key="synthetic-retry")

    original = send()
    assert send()["reused"] is True
    for changes in ({"patient_id": other}, {"start_time": "10:00"}, {"who": colleague}):
        with pytest.raises(homecare_records.InvalidFields) as error:
            send(**changes)
        assert error.value.fields == ["request_key"]
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 1
    proposals.batches.revert(db, REGISTRY, original["batch"]["batch_id"], actor=actor)
    with pytest.raises(homecare_store.Conflict, match="batch_stale"):
        send()


@pytest.mark.parametrize("lat, lon", [("NaN", "135"), ("34", "Infinity"), ("91", "135"), ("34", ""), ("34", "-181")])
def test_invalid_origin_is_not_used_for_a_proposal(world, lat, lon):
    import homecare_api
    db, actor, pid = world
    body = {"actor": actor, "day": "2026-01-12", "staff": actor, "kind": "pharmacy.home_visit", "patient_ids": [pid],
            "origin_lat": lat, "origin_lon": lon}
    with pytest.raises(ValueError, match="bad_request"):
        homecare_api.write(db, "visit-proposal.preview", body, registry=REGISTRY, allowed=None)


@pytest.mark.parametrize("held, wanted, blocked", [
    ("pharmacy.home_visit", "pharmacy.emergency_visit", True), ("pharmacy.task.collection", "pharmacy.home_visit", False),
    ("pharmacy.home_visit", "pharmacy.task.collection", False), ("pharmacy.task.contract", "pharmacy.task.collection", False),
    ("pharmacy.task.collection", "pharmacy.task.collection", True)])
def test_an_errand_takes_the_day_only_from_the_same_errand(world, held, wanted, blocked):
    import homecare_visits
    db, actor, _ = world
    pid = _patient(db, actor, "合成 あり", 34.01, 135.01)
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "kind": held, "visit_date": "2026-01-12"}, actor=actor)
    plan = proposals.propose(db, REGISTRY, "2026-01-12", [pid], actor, wanted)
    reasons = [reason["code"] for item in plan["unplaceable"] for reason in item["reasons"]]
    assert reasons == (["already_planned"] if blocked else [])
    assert [item["patient_id"] for item in plan["items"]] == ([] if blocked else [pid])
