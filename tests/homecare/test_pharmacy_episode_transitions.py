"""Synthetic-only phase and work item transitions: the graph, the pharmacist's confirmation and one transaction (#448)."""
import itertools

import pytest

import homecare_api
import homecare_catalog
import homecare_history
import homecare_records as records
import homecare_store
import homecare_visits as visits
import pharmacy_episodes as episodes

REGISTRY = homecare_catalog.registry(["pharmacy"])
TO_FINISH = ("departed", "onsite", "visit_finished")


class World:
    """One office with a pharmacist, a clerk and a patient; writes go through the same entry as the browser's."""

    def __init__(self, db):
        self.db = db
        self.pharmacist = self.staff("合成 薬剤師", ["pharmacy.pharmacist"])
        self.clerk = self.staff("合成 事務", ["core.clerk"])
        self.patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000-0000-0000"},
                                      actor=self.pharmacist, registry=REGISTRY)["patient_id"]

    def staff(self, name, qualifications):
        first = self.db.execute("SELECT min(staff_id) FROM staff").fetchone()[0]
        return records.create(self.db, "staff", {"name": name, "qualifications": qualifications}, actor=first,
                              registry=REGISTRY)["staff_id"]

    def write(self, op, body, *, actor=None, session=True):
        actor = actor or self.pharmacist
        context = {"staff_id": actor if session else None, "resident": session,
                   "auth_method": "session" if session else "none"}
        return homecare_api.write(self.db, "pharmacy/" + op, {**body, "actor": actor}, registry=REGISTRY, allowed=None,
                                  actor_context=context)["record"]

    def episode(self, *phases, staff=None):
        visit = visits.create(self.db, REGISTRY, {
            "patient_id": self.patient, "kind": "pharmacy.home_visit", "visit_date": "2026-11-24",
            "staff_id": self.pharmacist if staff is None else staff or None}, actor=self.pharmacist)
        row = self.write("episode.create", {"values": {"visit_id": visit["visit_id"]}})
        for phase in phases:
            row = self.move(row, phase)
        return row

    def move(self, row, phase, reason="合成の理由", **who):
        return self.write("episode.transition", {"episode_id": row["episode_id"], "to_phase": phase, "reason": reason,
                                                 "expected_version": row["version"]}, **who)

    def item(self, episode, kind="entry"):
        return self.write("work_item.create", {"values": {"episode_id": episode["episode_id"], "kind": kind,
                                                          "title": "合成の作業"}})

    def turn(self, item, status, reason="合成の理由", **who):
        return self.write("work_item.transition", {"id": item["work_item_id"], "to_status": status, "reason": reason,
                                                   "expected_version": item["version"]}, **who)

    def work(self, episode):
        return {row["kind"]: row["status"] for row in episodes.work_items(self.db, episode_id=episode["episode_id"])}

    def refused(self, code, change, *args, error=ValueError, **who):
        before = "\n".join(self.db.iterdump())
        with pytest.raises(error, match=f"^{code}$"):
            change(*args, **who)
        assert "\n".join(self.db.iterdump()) == before


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield World(db)
    db.close()


PATHS = {"planned": (), "departed": ("departed",), "onsite": ("departed", "onsite"),
         "blocked": ("departed", "blocked"), "visit_finished": TO_FINISH, "cancelled": ("cancelled",)}


@pytest.mark.parametrize("current,target", itertools.product(episodes.PHASES, repeat=2))
def test_only_the_listed_phase_changes_are_saved(world, current, target):
    row = world.episode(*PATHS[current])
    if target in episodes.EPISODE_TRANSITIONS[current]:
        moved = world.move(row, target)
        assert (moved["phase"], moved["version"]) == (target, row["version"] + 1)
        event = episodes.episode_events(world.db, row["episode_id"])[-1]
        assert (event["from_phase"], event["to_phase"], event["reason"], event["actor_staff_id"]) == (
            current, target, "合成の理由", world.pharmacist)
    else:
        code = "episode_closed" if current in ("visit_finished", "cancelled") else "bad_transition"
        world.refused(code, world.move, row, target)


def test_blocking_and_cancelling_need_a_reason_and_bad_input_saves_nothing(world):
    row = world.episode("departed")
    for reason in (None, "", "  "):
        world.refused("reason_required", world.move, row, "blocked", reason)
        world.refused("reason_required", world.move, row, "cancelled", reason)
    for reason in ("あ" * 501, 5, "合成\x00"):
        world.refused(".*", world.move, row, "blocked", reason, error=records.InvalidFields)
    for phase in ("arrived", None, ["onsite"]):
        world.refused(".*", world.move, row, phase, error=records.InvalidFields)
    world.refused("version_conflict", world.move, {**row, "version": row["version"] - 1}, "onsite",
                  error=homecare_store.Conflict)
    assert world.move(row, "onsite", None)["phase"] == "onsite"


def test_existing_dispensing_work_survives_visit_completion(world):
    row = world.episode("departed", "onsite")
    old = world.item(row, "audit")
    world.move(row, "visit_finished")
    assert world.work(row) == {"entry": "open", "audit": "open", "delivery": "open"}
    assert world.turn(old, "done")["completed_by"] == world.pharmacist


def test_finishing_marks_the_visit_done_and_opens_only_delivery(world):
    row = world.episode("departed", "onsite")
    assert world.work(row) == {"entry": "open"}
    done = world.move(row, "visit_finished")
    assert done["visit_status"] == "done" and done["visit_finished_at"]
    assert world.work(row) == {"entry": "open", "delivery": "open"}
    kinds = [event["kind"] for event in world.db.execute("SELECT kind FROM audit_events ORDER BY event_id")]
    assert kinds.count("visit.update") == 1 and kinds.count("pharmacy.episode.transition") == 3
    assert homecare_history.kind_label("pharmacy.episode.transition") == "薬局の記録の状態の変更"


def test_finishing_needs_a_signed_in_pharmacist_and_a_qualified_visitor(world):
    row = world.episode("departed", "onsite")
    world.refused("auth_required", world.move, row, "visit_finished", session=False)
    world.refused("pharmacist_required", world.move, row, "visit_finished", actor=world.clerk)
    world.refused("visit_not_qualified", world.move, world.episode("departed", "onsite", staff=world.clerk),
                  "visit_finished")
    world.refused(".*", world.move, world.episode("departed", "onsite", staff=0), "visit_finished",
                  error=records.InvalidFields)
    # The other changes are office work: no sign-in, no qualification.
    assert world.move(row, "blocked", actor=world.clerk, session=False)["phase"] == "blocked"


def test_a_visit_already_done_is_left_as_it_was_recorded(world):
    row = world.episode("departed", "onsite")
    visit = visits.visit(world.db, row["visit_id"])
    done = visits.update(world.db, REGISTRY, visit["visit_id"], {"status": "done", "actual_start_time": "10:00"},
                         expected_version=visit["version"], actor=world.pharmacist)
    assert world.move(row, "visit_finished")["phase"] == "visit_finished"
    assert visits.visit(world.db, row["visit_id"]) == done


@pytest.mark.parametrize("phases", [(), ("departed",), ("departed", "blocked")])
def test_an_episode_whose_visit_happened_cannot_be_cancelled(world, phases):
    row = world.episode(*phases)
    world.item(row, "audit")
    visit = visits.visit(world.db, row["visit_id"])
    visits.update(world.db, REGISTRY, visit["visit_id"], {"status": "done"}, expected_version=visit["version"],
                  actor=world.pharmacist)
    world.refused("bad_transition", world.move, row, "cancelled", actor=world.clerk, session=False)


def test_a_restart_keeps_unfinished_work_and_clears_the_old_times(world):
    row = world.episode("departed", "onsite", "blocked")
    assert row["blocked_reason"] == "合成の理由" and row["onsite_at"]
    back = world.move(row, "planned", "")
    assert (back["blocked_reason"], back["departed_at"], back["onsite_at"]) == (None, None, None)
    entry, = episodes.work_items(world.db, episode_id=row["episode_id"])
    world.turn(entry, "blocked")
    assert world.move(back, "departed")["departed_at"]
    assert len(episodes.work_items(world.db, episode_id=row["episode_id"])) == 1


def test_cancelling_cancels_only_unfinished_work_and_takes_no_more(world):
    row = world.episode("departed")
    entry, = episodes.work_items(world.db, episode_id=row["episode_id"])
    world.turn(entry, "done")
    world.turn(world.item(row, "set"), "blocked")
    world.item(row, "delivery")
    world.move(row, "cancelled")
    assert world.work(row) == {"entry": "done", "set": "cancelled", "delivery": "cancelled"}
    world.refused("episode_closed", world.item, row)


@pytest.mark.parametrize("change,code", [({"status": "cancelled"}, "visit_cancelled"),
                                         ({"kind": "pharmacy.delivery"}, "invalid_visit_kind")])
@pytest.mark.parametrize("phases,forward,closing", [
    (("departed",), "onsite", ("cancelled",)), (("departed", "onsite"), "visit_finished", ("blocked", "cancelled")),
    (("departed", "blocked"), "planned", ("cancelled",))])
def test_an_episode_whose_visit_was_cancelled_or_became_another_kind_can_only_be_closed(
        world, phases, forward, closing, change, code):
    row = world.episode(*phases)
    entry, = episodes.work_items(world.db, episode_id=row["episode_id"])
    visit = visits.visit(world.db, row["visit_id"])
    visits.update(world.db, REGISTRY, visit["visit_id"], change, expected_version=visit["version"],
                  actor=world.pharmacist)
    world.refused(code, world.move, row, forward)
    world.refused(code, world.turn, entry, "done")
    for phase in closing:
        row = world.move(row, phase)
    assert row["phase"] == "cancelled"
    assert world.work(row) == {"entry": "cancelled"}


@pytest.mark.parametrize("current,target", itertools.product(episodes.WORK_ITEM_STATUSES, repeat=2))
def test_only_the_listed_work_item_changes_are_saved(world, current, target):
    item = world.item(world.episode())
    if current != "open":
        item = world.turn(item, current)
    if target in episodes.WORK_ITEM_TRANSITIONS[current]:
        moved = world.turn(item, target)
        assert (moved["status"], moved["version"]) == (target, item["version"] + 1)
        assert moved["blocked_reason"] == ("合成の理由" if target == "blocked" else None)
        assert (moved["completed_by"], bool(moved["completed_at"])) == (
            (world.pharmacist, True) if target == "done" else (None, False))
    else:
        world.refused("bad_transition", world.turn, item, target)


@pytest.mark.parametrize("kind", episodes.WORK_ITEM_KINDS)
def test_completing_clinical_work_needs_a_signed_in_pharmacist(world, kind):
    item = world.item(world.episode(), kind)
    clerk = {"actor": world.clerk, "session": False}
    if kind in ("audit", "drug_history", "report"):
        world.refused("auth_required", world.turn, item, "done", **clerk)
        world.refused("pharmacist_required", world.turn, item, "done", actor=world.clerk)
        item = world.turn(item, "in_progress", **clerk)
        assert world.turn(item, "done")["completed_by"] == world.pharmacist
    else:
        assert world.turn(item, "done", **clerk)["completed_by"] == world.clerk


def test_work_item_changes_check_the_reason_and_the_version(world):
    item = world.item(world.episode())
    for status in ("blocked", "cancelled"):
        world.refused("reason_required", world.turn, item, status, " ")
    world.refused(".*", world.turn, item, "finished", error=records.InvalidFields)
    world.refused("version_conflict", world.turn, {**item, "version": 9}, "done", error=homecare_store.Conflict)


def test_a_failure_part_way_leaves_the_visit_and_the_work_untouched(world, monkeypatch):
    row = world.episode("departed", "onsite")

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(episodes, "_open_phase_work", fail)
    world.refused("synthetic", world.move, row, "visit_finished", error=RuntimeError)
