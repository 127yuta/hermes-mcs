"""訪問の進みの契約、時刻の省略、後工程、患者・職員の境界。"""
import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

import homecare_api
import homecare_catalog
import homecare_external_visits as external
import homecare_modules
import homecare_organizations as organizations
import homecare_records as records
import homecare_store as store
import homecare_visits as visits
import pharmacy_episodes as episodes
import pharmacy_prescriptions as prescriptions
import pharmacy_receipts as receipts
import pharmacy_visit_run as visit_run
from rx_testkit import line
from test_pharmacy_episode_transitions import REGISTRY, World


@pytest.fixture
def desk(tmp_path):
    db = store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield World(db)
    db.close()


def start(w, kind="home_visit"):
    row = visits.create(w.db, REGISTRY, {"patient_id": w.patient, "staff_id": w.pharmacist,
                        "kind": "pharmacy." + kind, "visit_date": "2026-11-24"}, actor=w.pharmacist)
    return read(w, row["visit_id"])


def read(w, vid):
    return homecare_api.read(w.db, "pharmacy/visit-run", {"visit": str(vid), "patient": str(w.patient)},
                             registry=REGISTRY, allowed=None)


def write(w, run, action, actor=None, **body):
    actor = actor or w.pharmacist
    request = dict(actor=actor, visit=run["visit"]["visit_id"], expected_visit_version=run["visit"]["version"],
                   expected_patient_version=run["visit"]["patient_version"],
                   expected_episode_version=run["episode"] and run["episode"]["version"], **body)
    return homecare_api.write(w.db, "pharmacy/visit-run." + action, request, registry=REGISTRY, allowed=None,
                              actor_context={"staff_id": actor, "resident": True, "auth_method": "session"})


def shape(value):
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(v) for v in value]
    return type(value)


def test_run_reply_matches_the_screen_contract(desk):
    w = desk
    org = organizations.create(w.db, {"kind": "medical", "name": "合成 医院"}, actor=w.pharmacist)
    with store.transaction(w.db):
        call = external.create_tx(w.db, REGISTRY, {"patient_id": w.patient, "organization_id": org["organization_id"],
                                  "kind": "house_call", "start_date": "2026-11-17", "rule": "weekly", "weekday": 1,
                                  "start_time": "13:30", "end_time": "14:00"}, actor=w.pharmacist)
    run = start(w)
    assert run["planned_calls"][0]["external_id"] == call["external_id"]
    run = write(w, run, "progress", to="departed")["run"]
    run = write(w, run, "save", accompany={"state": "yes", "doctor": "合成 一郎",
                "external_id": call["external_id"], "house_call_time": "13:30", "joined_time": "13:35"})["run"]
    run = write(w, run, "progress", to="onsite")["run"]
    sample = json.loads((Path(__file__).parents[1] / "fixtures/visit_run_reply.json").read_text())
    for work, example in zip(run["followup"], sample["followup"], strict=True):
        assert work["kind"] == example["kind"]
        assert all(type(key) is int for key in work["ids"])
        assert type(example["ids"]) is type(work["ids"]) is list
    assert shape(run | {"followup": []}) == shape(sample | {"followup": []})
    assert all(set(work) == {"kind", "state", "ids", "reason"} and isinstance(work["state"], str) for work in run["followup"])
    assert run["accompany"] == sample["accompany"] | {"external_id": call["external_id"],
                                                     "organization_id": org["organization_id"]}
    assert run["missing"] == ["receipt"]
    assert not w.db.execute("SELECT 1 FROM audit_events WHERE after_json LIKE '%合成 一郎%'").fetchone()


@pytest.mark.parametrize("kind", episodes.EPISODE_KINDS)
def test_finish_without_departure_leaves_unobserved_times_empty(desk, kind):
    w = desk
    run = start(w, kind.split(".")[1])
    with pytest.raises(records.InvalidFields) as problem:
        write(w, run, "finish", values={})
    assert set(problem.value.fields) == set(run["missing"])
    assert read(w, run["visit"]["visit_id"])["episode"] is None
    saved = write(w, run, "save", receipt="no", accompany={"state": "yes", "doctor": "合成 医師"})["run"]
    with pytest.raises(store.Conflict):
        write(w, run, "save", receipt="unknown")
    with pytest.raises(ValueError, match="pharmacist_required"):
        write(w, saved, "finish", actor=w.clerk, values={})
    result = write(w, saved, "finish", values={"staff_id": w.pharmacist, "actual_start_time": "10:00"})
    assert result["record"]["status"] == "done" and result["record"]["actual_start_time"] == "10:00"
    episode = result["run"]["episode"]
    assert episode["phase"] == "visit_finished" and episode["departed_at"] is episode["onsite_at"] is None
    assert result["run"]["followup"][2] == {"kind": "delivery", "state": "none", "ids": [], "reason": "no_delivery_work"}
    with pytest.raises(store.Conflict):
        write(w, saved, "finish", values={})


def test_same_day_reassignment_rejects_stale_progress_and_finish_retry(desk):
    other = start(desk)
    current = start(desk)
    target = current["visit"]["visit_id"]
    staff = desk.staff("合成 代行", ["pharmacy.pharmacist"])
    visits.update(desk.db, REGISTRY, target, {"staff_id": staff}, expected_version=current["visit"]["version"],
                  actor=desk.pharmacist)
    with pytest.raises(store.Conflict, match="version_conflict"):
        write(desk, current, "progress", to="departed")
    fresh = read(desk, target)
    assert fresh["visit"]["staff_id"] == staff and fresh["episode"] is None
    ready = write(desk, fresh, "save", receipt="no", accompany={"state": "no", "absence": "schedule"})["run"]
    done = write(desk, ready, "finish", values={"staff_id": staff})["run"]
    assert done["visit"]["staff_id"] == staff and done["episode"]["phase"] == "visit_finished"
    total = desk.db.total_changes
    with pytest.raises(store.Conflict, match="version_conflict"):
        write(desk, ready, "finish", values={"staff_id": staff})
    assert desk.db.total_changes == total
    assert read(desk, other["visit"]["visit_id"]) == other


@pytest.mark.parametrize(("action", "values"), [
    ("progress", {"to": "departed"}), ("progress", {"to": "onsite"}),
    ("save", {"receipt": "no"}), ("block", {"reason": "合成の中断"}), ("finish", {"values": {}}),
])
def test_patient_only_change_refuses_visit_writes_until_reread(desk, action, values):
    run = start(desk)
    if values.get("to") != "departed":
        run = write(desk, run, "progress", to="departed")["run"]
    if action == "finish":
        run = write(desk, run, "save", receipt="no", accompany={"state": "no", "absence": "schedule"})["run"]
    visit = run["visit"]
    updated = records.update(desk.db, "patient", desk.patient, {"caution_note": "合成の注意事項"},
                             expected_version=visit["patient_version"], actor=desk.pharmacist, registry=REGISTRY)
    before = desk.db.total_changes
    with pytest.raises(store.Conflict, match="version_conflict"):
        write(desk, run, action, **values)
    assert desk.db.total_changes == before
    fresh = read(desk, visit["visit_id"])
    assert fresh == run | {"visit": visit | {"patient_version": updated["version"]}}
    assert write(desk, fresh, action, **values)["run"]["visit"]["patient_version"] == updated["version"]


def test_old_client_and_invalid_patient_versions_cannot_create_progress(desk):
    visit = start(desk)["visit"]
    legacy = dict(actor=desk.pharmacist, visit=visit["visit_id"], expected_visit_version=visit["version"],
                  expected_episode_version=None, to="departed")
    before = desk.db.total_changes
    for extra in [{}, *({"expected_patient_version": value} for value in (None, 0, True, 1.0, "1"))]:
        with pytest.raises(store.Conflict, match="version_conflict"):
            homecare_api.write(desk.db, "pharmacy/visit-run.progress", legacy | extra, registry=REGISTRY, allowed=None,
                               actor_context={"staff_id": desk.pharmacist, "resident": True, "auth_method": "session"})
    assert desk.db.total_changes == before
    assert read(desk, visit["visit_id"])["episode"] is None


def test_followup_is_read_once_after_each_change_and_failure_rolls_back(desk):
    run = start(desk)
    vid = run["visit"]["visit_id"]
    with patch.object(visit_run, "_followup", wraps=visit_run._followup) as followup:
        with pytest.raises(records.InvalidFields):
            write(desk, run, "finish", values={})
        followup.assert_not_called()
        for action, values in (("progress", {"to": "departed"}), ("block", {"reason": "合成の中断"}),
                               ("progress", {"to": "departed"}), ("progress", {"to": "onsite"}),
                               ("save", {"receipt": "no", "accompany": {"state": "no", "absence": "schedule"}})):
            run = write(desk, run, action, **values)["run"]
            followup.assert_called_once()
            followup.reset_mock()

    before = list(desk.db.iterdump())
    with patch.object(visit_run, "_followup", side_effect=sqlite3.OperationalError("synthetic")):
        with pytest.raises(sqlite3.OperationalError, match="synthetic"):
            write(desk, run, "finish", values={})
    assert list(desk.db.iterdump()) == before
    assert read(desk, vid) == run
    with patch.object(visit_run, "_followup", wraps=visit_run._followup) as followup:
        finished = write(desk, run, "finish", values={})["run"]
        followup.assert_called_once()
    assert read(desk, vid) == finished


def test_finish_keeps_the_reason_for_an_unconfirmed_contact(desk):
    w = desk
    run = write(w, start(w), "save", receipt="no", accompany={"state": "yes", "doctor": "合成 医師"})["run"]
    with pytest.raises(records.InvalidFields):
        write(w, run, "finish", values={}, contact_skip="合成")
    assert read(w, run["visit"]["visit_id"])["visit"]["status"] == "planned"
    assert write(w, run, "finish", values={}, contact_skip="urgent")["record"]["status"] == "done"
    (kept,) = w.db.execute("SELECT entity_id FROM audit_events WHERE kind='visit_contact.skip'").fetchall()
    assert kept["entity_id"] == run["visit"]["visit_id"]


def test_block_resume_and_cancel_untouched_entry(desk):
    w = desk
    run = write(w, start(w), "progress", to="onsite")["run"]
    assert run["episode"]["departed_at"] is None
    run = write(w, run, "block", reason="合成の中断理由")["run"]
    assert read(w, run["visit"]["visit_id"]) == run
    run = write(w, run, "progress", to="departed")["run"]
    run = write(w, run, "save", receipt="no", accompany={"state": "no", "absence": "other"})["run"]
    assert run["missing"] == ["absence"]
    run = write(w, run, "save", accompany={"absence_note": "合成の理由"})["run"]
    finished = write(w, run, "finish", values={})["run"]
    assert finished["followup"][2] == {"kind": "delivery", "state": "none", "ids": [], "reason": "no_delivery_work"}
    assert {i["kind"]: i["status"] for i in episodes.work_items(w.db)} == {"entry": "cancelled", "delivery": "cancelled"}
    assert not w.db.execute("SELECT 1 FROM audit_events WHERE after_json LIKE '%合成の中断理由%'").fetchone()


@pytest.mark.parametrize("phase", ["departed", "onsite"])
def test_an_interrupted_visit_goes_on_only_through_a_new_departure(desk, phase):
    w = desk
    run = write(w, start(w), "progress", to="departed")["run"]
    if phase == "onsite":
        run = write(w, run, "progress", to="onsite")["run"]
    with pytest.raises(ValueError, match="reason_required"):
        write(w, run, "block", reason="　 ")
    assert read(w, run["visit"]["visit_id"]) == run
    held = write(w, run, "block", reason=" 合成の中断理由 ")["run"]
    assert (held["episode"]["phase"], held["episode"]["blocked_reason"]) == ("blocked", "合成の中断理由")
    assert held["episode"]["version"] == run["episode"]["version"] + 1 and held["visit"] == run["visit"]
    held = write(w, held, "save", receipt="no", accompany={"state": "no", "absence": "no_house_call"})["run"]
    for action, values in (("progress", {"to": "onsite"}), ("block", {"reason": "合成の二度目"}), ("finish", {"values": {}})):
        with pytest.raises(ValueError, match="bad_transition"):
            write(w, held, action, **values)
        assert read(w, held["visit"]["visit_id"]) == held
    again = write(w, held, "progress", to="departed")["run"]["episode"]
    assert again["version"] == held["episode"]["version"] + 2
    assert (again["phase"], again["blocked_reason"], again["onsite_at"]) == ("departed", None, None)
    assert again["departed_at"] > run["episode"]["departed_at"]


@pytest.mark.parametrize("departed", [False, True])
def test_late_receipts_after_finish_open_only_one_entry(desk, departed):
    w = desk
    run = start(w)
    if departed:
        run = write(w, run, "progress", to="departed")["run"]
    run = write(w, run, "save", receipt="no", accompany={"state": "no", "absence": "no_house_call"})["run"]
    run = write(w, run, "finish", values={})["run"]
    vid = run["visit"]["visit_id"]
    for channel in ("visit_physician", "visit_family"):
        with store.transaction(w.db):
            receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": channel,
                                      "received_at": "2026-11-24T16:00"}, actor=w.clerk)
    items = episodes.work_items(w.db)
    assert [item["kind"] for item in items if item["status"] != "cancelled"] == ["entry"]
    assert read(w, vid)["receipt"] == {"state": "yes", "count": 2, "waiting": 2}
    assert sum(item["status"] == "cancelled" for item in items) == 1 + departed


def test_receipt_without_episode_and_rejected_no(desk):
    w = desk
    vid = start(w)["visit"]["visit_id"]
    with store.transaction(w.db):
        receipt = receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                                     "received_at": "2026-11-24T09:00"}, actor=w.pharmacist)
    run = read(w, vid)
    assert run["receipt"] == {"state": "yes", "count": 1, "waiting": 1}
    assert run["followup"][0]["ids"] == [receipt["receipt_id"]]
    with pytest.raises(records.InvalidFields):
        write(w, run, "save", receipt="no")
    assert read(w, vid)["episode"] is None
    run = write(w, run, "save", accompany={"state": "no", "absence": "no_house_call"})["run"]
    finished = write(w, run, "finish", values={})["run"]
    assert finished["followup"][2]["state"] == "open"
    assert set(start(w, "online")) == {"supported", "visit"}


def test_followup_reasons_distinguish_receipt_states(desk):
    """#2042 手入力済・受取未確認・受取なし明記で、旧 none/open のままでは分からない理由を分ける。"""
    w = desk
    # 受取未確認: 何も保存していない訪問では、入力の理由は受取未確認で「なし」とは読めない。
    run = start(w)
    entry, dispensing, delivery = read(w, run["visit"]["visit_id"])["followup"][:3]
    assert entry["reason"] == "receipt_unconfirmed"
    assert dispensing["reason"] == "no_dispensing_target"
    assert delivery["reason"] == "no_delivery_work"
    # 受取なし明記: 入力の対象がないのは明記によるもので、未確認とは分かれる。
    declared = write(w, run, "save", receipt="no", accompany={"state": "no", "absence": "no_house_call"})["run"]
    assert declared["followup"][0]["reason"] == "no_receipt_declared"
    # 受取あり・入力はまだ: 原本は受け取っているのに指図がなければ「対象なし」ではなく未対応。
    vid = run["visit"]["visit_id"]
    with store.transaction(w.db):
        receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                                  "received_at": "2026-11-24T09:00"}, actor=w.pharmacist)
    waiting = read(w, vid)["followup"]
    assert waiting[0]["reason"] == "entry_partial"
    assert waiting[1]["reason"] == "order_not_linked"


def test_unfinished_board_filters_before_paging(desk):
    w = desk
    run = write(w, start(w, "emergency_visit"), "progress", to="departed")["run"]

    def items(day="2026-11-24", **filters):
        return homecare_api.read(w.db, "pharmacy/work-items", dict(through=day, **filters),
                                 allowed=None, registry=REGISTRY)["items"]

    assert not items("2026-11-23")
    item, = items(assignee="none")
    assert item["visit_date"] == "2026-11-24" and item["visit_id"] == run["visit"]["visit_id"]
    assigned = w.write("work_item.assign", dict(id=item["work_item_id"], staff_id=w.clerk, expected_version=1))
    assert not items(assignee="none") and items(assignee=str(w.clerk)) == [assigned]
    w.turn(assigned, "done")
    assert items() == []


def board(w, **params):
    return homecare_api.read(w.db, "pharmacy/work-items", params, allowed=None, registry=REGISTRY)


def test_board_orders_by_priority_then_due_date_and_counts_what_needs_a_look(desk):
    w = desk
    episode = write(w, start(w), "progress", to="departed")["run"]["episode"]["episode_id"]

    def add(title, **values):
        return w.write("work_item.create", {"values": {"episode_id": episode, "kind": "entry", "title": title, **values}})

    late = add("期限超過", due_date="2026-11-20", assignee_staff_id=w.clerk)
    add("期限なし", assignee_staff_id=w.clerk)
    stopped = add("高い", priority="high", due_date="2026-11-30", assignee_staff_id=w.clerk)
    w.turn(stopped, "blocked", reason="合成の中断")
    urgent = add("至急", priority="urgent")
    w.turn(add("終わった作業"), "done")

    first = board(w, through="2026-11-24", order="due")
    titles = [row["title"] for row in first["items"]]
    assert titles == ["至急", "高い", "期限超過", "入力", "期限なし"]
    assert first["totals"] == {"count": 5, "overdue": 1, "unassigned": 2, "blocked": 1}
    assert "next_before" not in first
    for params, ids in (({"overdue": "1"}, [late]), ({"status": "blocked"}, [stopped])):
        rows = board(w, through="2026-11-24", order="due", **params)
        assert [row["work_item_id"] for row in rows["items"]] == [row["work_item_id"] for row in ids]
        assert rows["totals"] == first["totals"], "絞り込んでも全体の件数は変わらない"
    assert [row["title"] for row in board(w, through="2026-11-24", order="due", assignee="none")["items"]] == ["至急", "入力"]
    assert [row["title"] for row in board(w, through="2026-11-24", order="due", offset="3")["items"]] == titles[3:]
    newest = board(w, through="2026-11-24")
    assert newest["items"][0]["work_item_id"] == urgent["work_item_id"] and "totals" not in newest


def test_board_lists_what_was_finished_on_one_day_in_japan(desk):
    w = desk
    episode = write(w, start(w), "progress", to="departed")["run"]["episode"]["episode_id"]
    done = [w.turn(w.write("work_item.create", {"values": {"episode_id": episode, "kind": "entry", "title": title}}), "done")
            for title in ("前日", "始まり", "終わり", "翌日")]
    # 2026-11-24 00:00 JST
    midnight = 1795446000
    for row, moment in zip(done, (midnight - 1, midnight, midnight + 86399, midnight + 86400), strict=True):
        w.db.execute("UPDATE pharmacy_work_items SET completed_at=? WHERE work_item_id=?", (moment, row["work_item_id"]))
    w.db.commit()
    found = board(w, completed_on="2026-11-24")
    assert [row["title"] for row in found["items"]] == ["終わり", "始まり"] and "next_before" not in found
    assert board(w, completed_on="2026-11-24", assignee=str(w.clerk))["items"] == []


@pytest.mark.parametrize("params", [
    {"order": "due"}, {"overdue": "1"}, {"through": "2026-11-24", "order": "newest"},
    {"through": "2026-11-24", "overdue": "0"}, {"through": "2026-11-24", "order": "due", "before": "3"},
    {"through": "2026-11-24", "completed_on": "2026-11-24"}, {"completed_on": "2026-11-31"},
    {"unrecorded": "1"}, {"through": "2026-11-24", "unrecorded": "0"}, {"completed_on": "2026-11-24", "unrecorded": "1"},
    {"through": "2026-11-24", "unrecorded": "1", "order": "due"}, {"through": "2026-11-24", "unrecorded": "1", "status": "open"},
    {"through": "2026-11-24", "unrecorded": "1", "before": "3"},
    {"completed_on": "2026-11-24", "order": "due"}, {"completed_on": "2026-11-24", "before": "3"},
])
def test_board_refuses_mixed_or_unknown_filters(desk, params):
    with pytest.raises(ValueError, match="^bad_request$"):
        board(desk, **params)


def test_finished_visits_without_confirmed_records_are_derived_not_stored(desk):
    w = desk
    plain, tracked, online, later = (start(w, kind)["visit"]["visit_id"] for kind in
                                     ("home_visit", "emergency_visit", "online", "home_visit"))
    episode = w.write("episode.create", {"values": {"visit_id": tracked}})
    w.item(episode, "report")
    w.db.execute("UPDATE visits SET status='done'")
    w.db.execute("UPDATE visits SET visit_date='2026-11-25' WHERE visit_id=?", (later,))
    w.db.execute("INSERT INTO pharmacy_visit_records(visit_id,patient_id,status,created_at,updated_at,confirmed_by,confirmed_at) "
                 "VALUES (?,?,'confirmed',1,1,?,1)", (plain, w.patient, w.pharmacist))
    w.db.commit()

    def derived(**params):
        rows = board(w, through="2026-11-24", unrecorded="1", **params)
        assert rows["more"] is False
        return {row["visit_id"]: row["missing"] for row in rows["items"]}

    before = "\n".join(w.db.iterdump())
    assert derived() == {plain: ["report"], tracked: ["drug_history"]}, "作業がある工程は作業の行だけに出す"
    assert derived(assignee=str(w.pharmacist)) == derived() and derived(assignee="none") == {}
    assert "\n".join(w.db.iterdump()) == before, "読むだけで作業を作らない"
    assert online not in derived()


def test_every_finished_visit_without_records_can_be_paged_to(desk):
    w = desk
    ids = [start(w)["visit"]["visit_id"] for _ in range(episodes.PAGE_SIZE + 2)]
    w.db.execute("UPDATE visits SET status='done'")
    w.db.execute("UPDATE visits SET visit_date='2025-01-06' WHERE visit_id=?", (ids[-1],))
    w.db.commit()
    first = board(w, through="2026-11-24", unrecorded="1")
    rest = board(w, through="2026-11-24", unrecorded="1", offset=str(len(first["items"])))
    assert (len(first["items"]), first["more"], rest["more"]) == (episodes.PAGE_SIZE, True, False)
    assert [row["visit_id"] for row in first["items"] + rest["items"]] == [*reversed(ids[:-1]), ids[-1]]
    assert first["history_revision"] == rest["history_revision"] and "next_before" not in first


def test_board_query_accepts_every_filter_at_once():
    import local_chat_homecare
    query = "through=2026-11-24&scope=mine&actor=1&order=due&assignee=none&offset=50"
    assert len(local_chat_homecare._read_params("pharmacy/work-items", query)) == 6
    with pytest.raises(ValueError):
        local_chat_homecare._read_params("pharmacy/work-items", query + "&other=1")


def test_day_board_names_every_visit_and_shows_how_far_it_got(desk):
    w = desk
    plain, away, online = (start(w, kind)["visit"]["visit_id"] for kind in ("home_visit", "emergency_visit", "online"))
    write(w, read(w, away), "progress", to="departed")

    def rows():
        found = homecare_api.read(w.db, "schedule", {"date": "2026-11-24", "view": "board"}, registry=REGISTRY, allowed=None)
        return {row["visit_id"]: row for row in found["visits"]}

    before = rows()
    assert before[plain]["progress"] is None and "progress" not in before[online]
    assert before[away]["progress"]["phase"] == "departed"
    assert {row["staff_name"] for row in before.values()} == {"合成 薬剤師"}
    shown = before[away]["patient_version"]
    assert shown == read(w, away)["visit"]["patient_version"] == day_rows(w)[away]["patient_version"]
    patient = records.update(w.db, "patient", w.patient, {"caution_note": "合成の更新"}, expected_version=shown,
                             actor=w.pharmacist, registry=REGISTRY)
    assert rows()[away]["patient_version"] == day_rows(w)[away]["patient_version"] == patient["version"] > shown
    w.db.execute("UPDATE visits SET status='done' WHERE visit_id=?", (plain,))
    w.db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (online,))
    w.db.commit()
    after = rows()
    assert set(after) == {plain, away} and after[plain]["patient_name"] == "合成 花子"
    assert not {"address", "note", "caution_note", "allergies"} & set(after[plain])


def house_call(w, name, patient=None):
    org = organizations.create(w.db, {"kind": "medical", "name": name}, actor=w.pharmacist)
    with store.transaction(w.db):
        return external.create_tx(w.db, REGISTRY, {"patient_id": patient or w.patient, "organization_id": org["organization_id"],
                                        "kind": "house_call", "start_date": "2026-11-24"}, actor=w.pharmacist)


@pytest.mark.parametrize("change", [{"active": False}, {"start_date": "2026-11-25"}])
def test_edit_saved_accompaniment_after_call_removed_from_day(desk, change):
    w = desk
    call = house_call(w, "合成 第一医院")
    other = records.create(w.db, "patient", {"name": "合成 別人", "phone": "000"},
                           actor=w.pharmacist, registry=REGISTRY)
    foreign = house_call(w, "合成 第二医院", other["patient_id"])
    run = write(w, start(w), "save", accompany={"state": "yes", "external_id": call["external_id"]})["run"]
    with store.transaction(w.db):
        external.update_tx(w.db, REGISTRY, call["external_id"], change, expected_version=call["version"], actor=w.pharmacist)
    current = read(w, run["visit"]["visit_id"])
    assert not current["planned_calls"]
    edited = dict(current["accompany"], left_time="14:00")
    saved = write(w, current, "save", accompany=edited)["run"]
    assert saved["accompany"] == edited
    saved = write(w, saved, "save", accompany={"doctor": "合成 医師"})["run"]
    assert saved["accompany"] == dict(edited, doctor="合成 医師")
    for key in (99999, foreign["external_id"], True):
        with pytest.raises(records.InvalidFields) as problem:
            write(w, saved, "save", accompany={"external_id": key})
        assert problem.value.fields == ["external_id"]
    assert read(w, run["visit"]["visit_id"]) == saved


def test_switching_call_also_switches_the_organization_unless_named(desk):
    first = house_call(desk, "合成 第一医院")
    second = house_call(desk, "合成 第二医院")
    run = write(desk, start(desk), "save", accompany={"state": "yes", "external_id": first["external_id"]})["run"]
    run = write(desk, run, "save", accompany={"external_id": second["external_id"]})["run"]
    assert run["accompany"]["organization_id"] == second["organization_id"]
    assert run["accompany"]["organization"] == "合成 第二医院"
    run = write(desk, run, "save", accompany={"external_id": first["external_id"], "organization": "合成 分院"})["run"]
    assert run["accompany"]["organization"] == "合成 分院"


def day_rows(w, registry=REGISTRY, route="schedule"):
    rows = homecare_api.read(w.db, route, {"date": "2026-11-24"}, registry=registry, allowed=None)
    return {row["visit_id"]: row for row in rows["visits" if route == "schedule" else "items"]}


def test_day_list_shows_recorded_progress_with_one_read(desk):
    w = desk
    plain, away, online = (start(w, kind)["visit"]["visit_id"] for kind in ("home_visit", "emergency_visit", "online"))
    write(w, read(w, away), "progress", to="departed")

    def reads():
        queries = []
        w.db.set_trace_callback(queries.append)
        try:
            rows = day_rows(w)
        finally:
            w.db.set_trace_callback(None)
        return rows, sum("pharmacy_visit_episodes" in query for query in queries)

    rows, few = reads()
    assert rows[plain]["progress"] is None and "progress" not in rows[online]
    progress = rows[away]["progress"]
    assert set(progress) == {"phase", "departed_at", "onsite_at", "version"}
    assert progress["phase"] == "departed" and progress["departed_at"] and progress["onsite_at"] is None
    assert day_rows(w, route="visits")[away]["progress"] == progress
    for _ in range(5):
        start(w)
    rows, many = reads()
    assert len(rows) == 8 and few == many == 1


def test_day_list_without_the_module_is_unchanged(desk):
    vid = start(desk)["visit"]["visit_id"]
    write(desk, read(desk, vid), "progress", to="departed")
    assert "progress" not in day_rows(desk, homecare_modules.Registry([], bundled=homecare_catalog.AVAILABLE.values()))[vid]


def test_departure_after_linked_receipts_needs_entry_only_on_unlink(desk):
    w = desk
    vid = start(w)["visit"]["visit_id"]
    rid = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                      "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]
    with store.transaction(w.db):
        row = receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                                       "received_at": "2026-11-24T09:00"}, actor=w.clerk)
        linked = receipts.link_tx(w.db, row["receipt_id"], rid, expected_version=1, actor=w.clerk)
    write(w, read(w, vid), "progress", to="departed")
    assert not episodes.work_items(w.db)
    with store.transaction(w.db):
        receipts.change_tx(w.db, "receipt.unlink", {"id": row["receipt_id"], "expected_version": linked["version"],
                                                    "reason": "合成の訂正"}, actor=w.clerk)
    entry, = episodes.work_items(w.db)
    assert (entry["visit_id"], entry["kind"], entry["status"]) == (vid, "entry", "open")


def test_linking_the_last_receipt_completes_the_entry_and_unlinking_reopens_it(desk):
    w = desk
    run = write(w, start(w), "progress", to="departed")["run"]
    vid = run["visit"]["visit_id"]
    rx = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                     "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]

    def receive():
        with store.transaction(w.db):
            return receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                                      "received_at": "2026-11-24T09:00"}, actor=w.clerk)

    def change(op, row, **body):
        with store.transaction(w.db):
            return receipts.change_tx(w.db, "receipt." + op, {"id": row["receipt_id"], "expected_version": row["version"],
                                                              **body}, actor=w.clerk)

    def entries():
        return [(row["status"], row["completed_by"]) for row in reversed(episodes.work_items(w.db)) if row["kind"] == "entry"]

    first, second = receive(), receive()
    first = change("link", first, prescription=rx)
    assert entries() == [("open", None)], "another receipt still waits"
    change("link", second, prescription=rx)
    assert entries() == [("done", w.clerk)]
    first = change("unlink", first, reason="合成の訂正")
    assert entries() == [("done", w.clerk), ("open", None)]
    change("link", first, prescription=rx)
    assert entries() == [("done", w.clerk)] * 2
    third = receive()
    receive()
    assert entries() == [("done", w.clerk)] * 2 + [("open", None)], "receipts added later wait in one new entry"
    change("link", third, prescription=rx)
    assert entries()[-1] == ("open", None)


@pytest.mark.parametrize("linked, expected", [(True, "done"), (False, "open")])
def test_cancelling_the_last_waiting_receipt_completes_the_entry_only_when_another_is_linked(desk, linked, expected):
    w = desk
    vid = write(w, start(w), "progress", to="departed")["run"]["visit"]["visit_id"]
    rx = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                     "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]
    with store.transaction(w.db):
        first, second = [receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                         "received_at": "2026-11-24T09:00"}, actor=w.clerk) for _ in range(2)]
        if linked:
            receipts.link_tx(w.db, first["receipt_id"], rx, expected_version=1, actor=w.clerk)
        for row in (second,) if linked else (first, second):
            assert [x["status"] for x in episodes.work_items(w.db) if x["kind"] == "entry"] == ["open"]
            receipts.change_tx(w.db, "receipt.cancel", {"id": row["receipt_id"], "expected_version": 1,
                                                        "reason": "合成の誤記録"}, actor=w.clerk)
    assert [x["status"] for x in episodes.work_items(w.db) if x["kind"] == "entry"] == [expected]


@pytest.mark.parametrize("declared", ["unknown", "no"])
def test_cancelling_both_receipts_keeps_only_an_explicit_no_and_the_entry_history(desk, declared):
    w = desk
    run = write(w, start(w), "progress", to="departed")["run"]
    if declared == "no":
        run = write(w, run, "save", receipt="no")["run"]
    vid = run["visit"]["visit_id"]
    rid = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                      "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]

    def check(state, ids, waiting, entry):
        current = read(w, vid)
        assert current["receipt"] == {"state": state, "count": len(ids), "waiting": waiting}
        assert ("receipt" in current["missing"]) == (state == "unknown")
        reason = ("entry_partial" if waiting else "entered") if ids else (
            "no_receipt_declared" if state == "no" else "receipt_unconfirmed")
        assert current["followup"][0] == {"kind": "entry", "state": entry, "ids": ids, "reason": reason}

    def cancel(row):
        w.write("receipt.cancel", {"id": row["receipt_id"], "expected_version": row["version"],
                                   "reason": "合成の重複受取"}, actor=w.clerk)

    first, second = [w.write("receipt.record", {"values": {"patient_id": w.patient, "visit_id": vid,
                             "channel": channel, "received_at": "2026-11-24T10:20"}}, actor=w.clerk)
                     for channel in ("visit_physician", "visit_family")]
    ids = [first["receipt_id"], second["receipt_id"]]
    check("yes", ids, 2, "open")
    linked = w.write("receipt.link", {"id": ids[0], "expected_version": 1, "prescription": rid}, actor=w.clerk)
    check("yes", ids, 1, "open")
    cancel(second)
    check("yes", ids[:1], 0, "done")
    assert prescriptions.prescription(w.db, rid)["received_at"] == first["received_at"]
    cancel(linked)
    check(declared, [], 0, "none")
    assert prescriptions.prescription(w.db, rid)["received_at"] is None
    assert [row["status"] for row in episodes.work_items(w.db) if row["kind"] == "entry"] == ["done"]
    history = w.db.execute("SELECT channel,cancelled_at FROM pharmacy_rx_receipts WHERE visit_id=? ORDER BY receipt_id", (vid,))
    assert [(channel, bool(at)) for channel, at in history] == [("visit_physician", True), ("visit_family", True)]


@pytest.mark.parametrize("state", ["no_episode", "blocked_entry", "cancelled_visit"])
def test_linking_a_receipt_succeeds_where_no_entry_can_be_completed(desk, state):
    w = desk
    run = start(w)
    vid = run["visit"]["visit_id"]
    if state != "no_episode":
        run = write(w, run, "progress", to="departed")["run"]
    with store.transaction(w.db):
        row = receipts.record_tx(w.db, {"patient_id": w.patient, "visit_id": vid, "channel": "visit_family",
                                 "received_at": "2026-11-24T09:00"}, actor=w.clerk)
    if state == "blocked_entry":
        w.turn(episodes.work_items(w.db)[0], "blocked")
    if state == "cancelled_visit":
        visits.update(w.db, REGISTRY, vid, {"status": "cancelled"}, actor=w.pharmacist, expected_version=1)
    before = episodes.work_items(w.db)
    rx = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                     "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]
    with store.transaction(w.db):
        linked = receipts.link_tx(w.db, row["receipt_id"], rx, expected_version=1, actor=w.clerk)
    assert linked["prescription_id"] == rx and episodes.work_items(w.db) == before


def test_day_work_read_does_not_start_or_complete_reassigned_visits(desk):
    initial = start(desk)
    row = visits.visit(desk.db, initial["visit"]["visit_id"])
    second = start(desk)["visit"]
    actor = desk.staff("合成 代行", ["pharmacy.pharmacist"])
    visits.update(desk.db, REGISTRY, row["visit_id"], {"staff_id": actor}, expected_version=row["version"],
                  actor=desk.pharmacist)
    before = read(desk, row["visit_id"])
    version = desk.db.total_changes
    result = homecare_api.read(desk.db, "pharmacy/change-worklist", {
        "actor": actor, "date": row["visit_date"], "visits": f'{row["visit_id"]},{second["visit_id"]}'},
        registry=REGISTRY, actor_context={"staff_id": actor, "auth_method": "session", "resident": True})
    assert result["visits"] == 2 and result["items"] == []
    assert desk.db.total_changes == version and read(desk, row["visit_id"]) == before


def test_void_and_restore_reconcile_active_receipts_without_rewriting_their_history(desk):
    w = desk
    rid = prescriptions.create(w.db, {"patient_id": w.patient, "issued_on": "2026-11-24",
                                      "lines": [line("合成薬A", days=7)]}, actor=w.clerk)["prescription_id"]
    vid = write(w, start(w), "progress", to="departed")["run"]["visit"]["visit_id"]
    rows = [w.write("receipt.record", {"values": {"patient_id": w.patient, "visit_id": vid,
                    "channel": channel, "received_at": "2026-11-24T10:20"}}, actor=w.clerk)
            for channel in ("visit_physician", "visit_family", "visit_family")]
    linked = [w.write("receipt.link", {"id": row["receipt_id"], "expected_version": 1, "prescription": rid},
                      actor=w.clerk) for row in rows]
    w.write("receipt.cancel", {"id": linked[-1]["receipt_id"], "expected_version": linked[-1]["version"],
                               "reason": "合成の重複受取"}, actor=w.clerk)

    def history():
        return [tuple(row) for row in w.db.execute("SELECT * FROM pharmacy_rx_receipts ORDER BY receipt_id")]

    def check(waiting, states):
        run = read(w, vid)
        assert run["receipt"] == {"state": "yes", "count": 2, "waiting": waiting}
        assert run["followup"][0]["state"] == ("open" if waiting else "done")
        assert sorted(r["status"] for r in episodes.work_items(w.db) if r["kind"] == "entry") == states
        pending = receipts.listing(w.db, {}, allowed=None, pending=True)["items"]
        assert [r["receipt_id"] for r in pending] == [r["receipt_id"] for r in linked[:waiting]]
        assert all(r["prescription_id"] == rid and r["voided_at"] for r in pending)
        assert history() == original

    original = history()
    check(0, ["done"])
    voided = prescriptions.void(w.db, rid, "duplicate", "", expected_version=2, actor=w.clerk)
    check(2, ["done", "open"])
    with pytest.raises(store.Conflict):
        prescriptions.restore(w.db, rid, "合成の復元", expected_version=2, actor=w.clerk)
    check(2, ["done", "open"])
    prescriptions.restore(w.db, rid, "合成の復元", expected_version=voided["version"], actor=w.clerk)
    check(0, ["done", "done"])
