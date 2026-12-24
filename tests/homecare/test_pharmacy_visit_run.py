"""訪問の進みの契約、時刻の省略、後工程、患者・職員の境界。"""
import json
from pathlib import Path

import pytest

import homecare_api
import homecare_external_visits as external
import homecare_organizations as organizations
import homecare_records as records
import homecare_store as store
import homecare_visits as visits
import pharmacy_episodes as episodes
import pharmacy_receipts as receipts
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
        call = external.create_tx(w.db, {"patient_id": w.patient, "organization_id": org["organization_id"],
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
    assert all(set(work) == {"kind", "state", "ids"} and isinstance(work["state"], str) for work in run["followup"])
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
    assert result["run"]["followup"][2]["state"] == "open"
    with pytest.raises(store.Conflict):
        write(w, saved, "finish", values={})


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
    write(w, run, "finish", values={})
    assert {i["kind"]: i["status"] for i in episodes.work_items(w.db)} == {"entry": "cancelled", "delivery": "open"}
    assert not w.db.execute("SELECT 1 FROM audit_events WHERE after_json LIKE '%合成の中断理由%'").fetchone()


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
    assert set(start(w, "online")) == {"supported", "visit"}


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
