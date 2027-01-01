"""The shared post import on a synthetic module's own tables, without the pharmacy module (#1019 stage 2)."""
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
import time

import pytest

import homecare_links
import homecare_modules
import homecare_post_imports as post_imports
import homecare_records
import homecare_store
import ledger as mcs_ledger
from run_stage_budget import _run_stage
import sql_deadline

NOW = 1700000000
SQL = """
CREATE TABLE nursing_orders(
  order_id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  request_message_id INTEGER NOT NULL, answer_message_id INTEGER);
CREATE TABLE nursing_posts(
  event_id INTEGER PRIMARY KEY, case_id INTEGER REFERENCES nursing_orders(order_id),
  patient_id INTEGER REFERENCES patients(patient_id), project_id INTEGER NOT NULL, message_id INTEGER NOT NULL UNIQUE,
  template_no INTEGER NOT NULL, event_kind TEXT NOT NULL, match_state TEXT NOT NULL, parent_id INTEGER, sender_id INTEGER,
  sender_name TEXT NOT NULL, organization TEXT NOT NULL, posted_at TEXT NOT NULL, posted_at_ts INTEGER,
  body_text TEXT NOT NULL, parsed_json TEXT NOT NULL, imported_at REAL NOT NULL, source_karte_id INTEGER,
  source_shared INTEGER NOT NULL DEFAULT 0);
CREATE TABLE nursing_posts_pending(
  message_id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL,
  source_karte_id INTEGER, source_shared INTEGER NOT NULL DEFAULT 0);
CREATE TABLE nursing_posts_state(
  state_id INTEGER PRIMARY KEY CHECK (state_id = 1), last_message_id INTEGER NOT NULL,
  last_acquisition_seq INTEGER NOT NULL, legacy_message_id INTEGER NOT NULL, updated_at REAL NOT NULL);
CREATE VIEW nursing_posts_waiting AS
  SELECT e.event_id,e.project_id,e.message_id,e.parent_id,e.sender_id,e.posted_at,e.parsed_json,
         COALESCE(e.source_karte_id,parent.source_karte_id) AS required_chart, parent.patient_id AS parent_patient_id
    FROM nursing_posts e
    LEFT JOIN nursing_posts parent ON parent.project_id=e.project_id AND parent.message_id=e.parent_id
   WHERE e.match_state='unlinked' AND e.patient_id IS NULL AND e.source_shared=0 AND COALESCE(parent.source_shared,0)=0
     AND (parent.source_karte_id IS NULL OR e.source_karte_id IS NULL OR parent.source_karte_id=e.source_karte_id);
"""
KINDS = {"合成の指示": (1, "order"), "合成の返事": (2, "answer"), "合成の集計": (3, "summary")}


def parse(body):
    found = KINDS.get(body.splitlines()[0])
    return None if found is None else {"template_no": found[0], "event_kind": found[1], "refused": "適用不可" in body}


def apply(db, registry, patient_id, parsed, source, now):
    if parsed["event_kind"] == "order":
        order = db.execute("INSERT INTO nursing_orders(patient_id,request_message_id) VALUES(?,?)",
                           (patient_id, source["message_id"])).lastrowid
        if parsed["refused"]:
            raise ValueError("synthetic refusal")
        return order
    row = db.execute("SELECT order_id FROM nursing_orders WHERE patient_id=? AND request_message_id=?",
                     (patient_id, source["parent_id"])).fetchone()
    if row is None:
        return None
    db.execute("UPDATE nursing_orders SET answer_message_id=? WHERE order_id=?", (source["message_id"], row["order_id"]))
    return row["order_id"]


SPEC = post_imports.PostImport(
    events="nursing_posts", waiting_events="nursing_posts_waiting", pending_messages="nursing_posts_pending",
    import_state="nursing_posts_state", markers=("合成の",), parse=parse, apply=apply,
    patientless_kinds=frozenset({"summary"}), reply_kinds=frozenset({"answer"}), request_kind="order",
    system_actor="nursing.post_import", audit_prefix="nursing.post", relink_limit=2)


class World:
    """One synthetic MCS ledger and one home-care ledger whose only occupation module is the synthetic one."""

    def __init__(self, ledger, db, registry):
        self.ledger, self.db, self.registry = ledger, db, registry
        self.staff = homecare_records.create(db, "staff", {"name": "合成 職員"}, actor=None, registry=registry)["staff_id"]
        self.room(22)

    def room(self, project, *, kind="patient", chart=None):
        with self.ledger:
            self.ledger.execute("INSERT INTO patients(project_id,karte_id,project_type,patient_name) "
                                "VALUES(?,?,?,'合成 検証') ON CONFLICT(project_id) DO UPDATE SET "
                                "karte_id=excluded.karte_id,project_type=excluded.project_type", (project, chart, kind))

    def patient(self, project=None):
        patient_id = homecare_records.create(self.db, "patient", {"name": "合成 検証", "phone": "000"},
                                             actor=self.staff, registry=self.registry)["patient_id"]
        if project is not None:
            homecare_links.link(self.db, patient_id, project, actor=self.staff)
        return patient_id

    def post(self, message_id, body="合成の指示", *, project=22, parent=None, state="full"):
        with self.ledger:
            self.ledger.execute("INSERT INTO messages(message_id,project_id,parent_id,posted_at_ts,body_text,body_state,"
                                "content_hash) VALUES(?,?,?,?,?,?,?)",
                                (message_id, project, parent, NOW, body, state, f"{message_id:064x}"))

    def complete(self, message_id):
        with self.ledger:
            self.ledger.execute("UPDATE messages SET body_state='full' WHERE message_id=?", (message_id,))

    def remove(self, message_id):
        with self.ledger:
            self.ledger.execute("DELETE FROM message_acquisition WHERE message_id=?", (message_id,))
            self.ledger.execute("DELETE FROM messages WHERE message_id=?", (message_id,))

    def scan(self, *, spec=SPEC, limit=200, now=NOW):
        return post_imports.scan_messages(spec, self.ledger, self.db, self.registry, limit=limit, now=now)

    def events(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT message_id,patient_id,match_state FROM nursing_posts ORDER BY message_id")]

    def orders(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT patient_id,request_message_id,answer_message_id FROM nursing_orders ORDER BY order_id")]

    def pending(self):
        return [row[0] for row in self.db.execute("SELECT message_id FROM nursing_posts_pending ORDER BY message_id")]

    def audits(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT kind,system_code FROM audit_events WHERE kind LIKE 'nursing.%' ORDER BY event_id")]


@pytest.fixture
def world(tmp_path):
    migrations = tmp_path / "nursing"
    migrations.mkdir()
    (migrations / "0001_posts.sql").write_text(SQL, encoding="utf-8")
    registry = homecare_modules.Registry([homecare_modules.Module(
        "nursing", "合成職種", migrations=migrations,
        system_actors={"nursing.post_import": homecare_modules.SystemActor("合成の取込", ("nursing.post.",))})])
    with closing(mcs_ledger.Ledger(str(tmp_path / "source.db"))) as source, \
            closing(homecare_store.connect(tmp_path / "care.db", registry.modules)) as db:
        yield World(source.db, db, registry)


def test_posts_are_copied_and_applied_to_the_modules_own_tables(world):
    patient = world.patient(22)
    world.post(1)
    world.post(2, "合成の返事", parent=1)
    world.post(3, "合成の集計")
    world.post(4, "普通の投稿")
    assert world.scan() == {"done": 4, "imported": 3, "unlinked": 0, "relinked": 0, "pending": 0,
                            "last_message_id": 4, "left": 0}
    assert world.events() == [(1, patient, "linked"), (2, patient, "linked"), (3, None, "not_patient")]
    assert world.orders() == [(patient, 1, 2)]
    assert world.audits() == [("nursing.post.import", "nursing.post_import")] * 3
    assert world.scan()["done"] == 0


def test_a_late_body_holds_the_later_posts_of_its_room_only(world):
    patient = world.patient(22)
    world.room(33)
    other = world.patient(33)
    world.post(1, state="snippet")
    world.post(2)
    world.post(3, project=33)
    first = world.scan()
    assert (first["imported"], first["pending"], first["last_message_id"]) == (1, 2, 3)
    assert world.pending() == [1, 2] and world.events() == [(3, other, "linked")]
    world.complete(1)
    assert world.scan()["imported"] == 2
    assert world.pending() == [] and world.orders() == [(other, 3, None), (patient, 1, None), (patient, 2, None)]


def test_a_reply_waits_until_its_request_arrives(world):
    patient = world.patient(22)
    world.post(5, "合成の返事", parent=4)
    assert world.scan()["pending"] == 1 and world.events() == []
    world.post(4)
    world.scan()
    world.scan()
    assert world.pending() == [] and world.orders() == [(patient, 4, 5)]


def test_incomplete_bodies_take_turns_in_the_retry_window(world):
    world.patient(22)
    for message_id in (1, 2, 3):
        world.post(message_id, state="snippet")
    world.scan()
    world.complete(3)
    # The window holds one row at this limit, so the third body is reached only when the oldest try goes first.
    for step in range(1, 4):
        world.scan(limit=2, now=NOW + step)
    seen = [row[0] for row in world.db.execute(
        "SELECT last_seen_at FROM nursing_posts_pending ORDER BY message_id")]
    assert seen == [NOW + 1, NOW + 2, NOW + 3]


def test_a_waiting_post_that_left_the_ledger_stops_holding_its_room(world):
    patient = world.patient(22)
    world.post(1, state="snippet")
    world.post(2)
    assert world.scan()["pending"] == 2
    world.remove(1)
    world.scan()
    assert world.pending() == [] and world.orders() == [(patient, 2, None)]


def test_posts_of_an_unlinked_room_are_applied_in_batches_after_the_link(world):
    for message_id in (1, 2, 3):
        world.post(message_id)
    assert world.scan()["unlinked"] == 3 and world.orders() == []
    patient = world.patient(22)
    assert [world.scan()["relinked"] for _ in range(3)] == [2, 1, 0]  # SPEC.relink_limit
    assert world.orders() == [(patient, 1, None), (patient, 2, None), (patient, 3, None)]
    assert world.audits()[-3:] == [("nursing.post.link", "nursing.post_import")] * 3


def test_a_new_post_queues_behind_the_older_posts_the_relink_limit_left(world):
    for message_id in (1, 2, 3):
        world.post(message_id)
    world.scan()
    patient = world.patient(22)
    world.post(4)
    outcome = world.scan()
    assert (outcome["relinked"], outcome["imported"], outcome["unlinked"]) == (2, 1, 1)
    assert world.orders() == [(patient, 1, None), (patient, 2, None)]
    assert world.scan()["relinked"] == 2
    assert world.orders() == [(patient, message_id, None) for message_id in (1, 2, 3, 4)]


def test_a_shared_rooms_posts_never_reach_a_patient(world):
    world.patient(22)
    world.room(22, kind="group")
    world.post(1)
    assert world.scan()["unlinked"] == 1
    world.room(22)
    assert world.scan()["relinked"] == 0
    assert world.events() == [(1, None, "unlinked")] and world.orders() == []


def test_a_post_first_seen_in_a_shared_room_stays_unlinked_after_the_room_becomes_a_patients(world):
    patient = world.patient(22)
    world.room(22, kind="group")
    world.post(1, state="snippet")
    assert world.scan()["pending"] == 1
    world.room(22)
    world.complete(1)
    world.post(2)
    assert world.scan()["imported"] == 2
    assert world.scan()["relinked"] == 0
    # The later post shows that the room itself reaches the patient again.
    assert world.events() == [(1, None, "unlinked"), (2, patient, "linked")]
    assert world.orders() == [(patient, 2, None)]


def test_a_reply_to_the_previous_patients_request_stays_unlinked_after_the_room_moves(world):
    first = world.patient(22)
    world.post(1)
    world.scan()
    homecare_links.unlink(world.db, first, 22, actor=world.staff)
    second = world.patient(22)
    world.post(2, "合成の返事", parent=1)
    world.post(3)
    world.scan()
    assert world.scan()["relinked"] == 0
    assert world.events() == [(1, first, "linked"), (2, None, "unlinked"), (3, second, "linked")]
    assert world.orders() == [(first, 1, None), (second, 3, None)]


def test_a_post_that_cannot_be_applied_is_kept_without_its_writes(world):
    patient = world.patient(22)
    world.post(1, "合成の指示\n適用不可")
    world.post(2)
    outcome = world.scan()
    assert (outcome["imported"], outcome["unlinked"], outcome["last_message_id"]) == (2, 1, 2)
    assert world.events() == [(1, patient, "unlinked"), (2, patient, "linked")]
    assert world.orders() == [(patient, 2, None)]
    failure, = world.db.execute("SELECT after_json FROM audit_events WHERE kind='nursing.post.apply_failed'")
    assert json.loads(failure[0]) == {"patient_id": patient, "error": "ValueError", "match_state": "unlinked"}


def test_a_scan_the_run_deadline_interrupts_leaves_its_posts_to_the_next_run(world, monkeypatch):
    patient = world.patient(22)
    world.post(1)
    world.post(2, "雑談")
    world.post(3, "合成の返事", parent=2)        # its parent is looked up in the MCS ledger while the post is handled
    world.post(4)
    clock, stop_at = [1000.0], sql_deadline.stop_at
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sql_deadline, "stop_at", lambda db, deadline, *, clock: stop_at(db, deadline, steps=1, clock=clock))

    def slow_parse(body):
        if body == "合成の返事":
            clock[0] += 60                      # the deadline passes just before that lookup
        return parse(body)

    result = {"errors": []}
    assert _run_stage(result, "import", 1030.0, world.scan, spec=replace(SPEC, parse=slow_parse),
                      stop_sql=world.ledger) is None
    assert result["deferred_stages"] == ["import"] and result["errors"] == ["deadline_deferred:import"]
    assert world.events() == world.orders() == world.pending() == world.audits() == []
    assert world.db.execute("SELECT COUNT(*) FROM nursing_posts_state").fetchone()[0] == 0
    assert not world.db.in_transaction

    outcome = _run_stage({"errors": []}, "import", clock[0] + 30, world.scan, stop_sql=world.ledger)
    assert (outcome["imported"], outcome["last_message_id"], outcome["left"]) == (3, 4, 0)
    assert world.events() == [(1, patient, "linked"), (3, patient, "linked"), (4, patient, "linked")]


@pytest.mark.parametrize("error", [ValueError("合成の不備"), sqlite3.OperationalError("合成の失敗")])
def test_a_post_that_fails_for_another_reason_does_not_stop_the_later_ones(world, error):
    patient = world.patient(22)
    world.post(1, "合成の集計")
    world.post(2)

    def failing_parse(body):
        if body == "合成の集計":
            raise error
        return parse(body)

    outcome = world.scan(spec=replace(SPEC, parse=failing_parse))
    assert (outcome["imported"], outcome["last_message_id"], outcome["left"]) == (1, 2, 0)
    assert world.events() == [(2, patient, "linked")]
    assert [kind for kind, _ in world.audits()].count("nursing.post.import_failed") == 1


@pytest.mark.parametrize("field", ["events", "waiting_events", "pending_messages", "import_state"])
@pytest.mark.parametrize("name", ["", "nursing posts", "nursing_posts;--", "nursing_posts\n", "Nursing", None])
def test_a_relation_name_that_is_not_an_identifier_is_refused(field, name):
    with pytest.raises(ValueError, match="not a table name"):
        replace(SPEC, **{field: name})
def test_a_post_reacquired_by_the_ledger_is_never_applied_twice(world):
    """#1019 stage 3: fetching the same post again changes neither the stored event nor the records."""
    world.patient(22)
    world.post(1)
    world.post(2, "合成の返事", parent=1)
    world.scan()
    before = (world.events(), world.orders(), world.audits())
    with world.ledger:  # the collector rewrites the same row when it fetches the post again
        world.ledger.execute("UPDATE messages SET posted_at_ts=?, body_text=body_text WHERE message_id IN (1,2)",
                             (NOW + 5,))
    assert world.scan()["done"] == 0
    world.post(3, "合成の集計")  # a fresh patientless post shows the scan still works past the reacquired rows
    assert world.scan()["imported"] == 1
    first_events, first_orders = before[0], before[1]
    assert world.events() == first_events + [(3, None, "not_patient")]
    assert world.orders() == first_orders  # the reacquired posts added no row anywhere
    assert world.scan()["done"] == 0
    assert world.orders() == first_orders and world.events() == first_events + [(3, None, "not_patient")]


def test_a_failed_application_is_never_retried_into_a_second_write(world):
    """#1019 stage 3: a post whose application failed waits for a person; no scan applies it again."""
    patient = world.patient(22)
    world.post(1, "合成の指示\n適用不可")
    world.scan()
    assert world.orders() == []
    for _ in range(3):  # retries of the scan, a relink batch included, never reapply the failed post
        outcome = world.scan()
        assert (outcome["relinked"], outcome["imported"], outcome["done"]) == (0, 0, 0)
    assert world.events() == [(1, patient, "unlinked")] and world.orders() == []
    failures = world.db.execute("SELECT COUNT(*) FROM audit_events WHERE kind='nursing.post.apply_failed'").fetchone()[0]
    assert failures == 1  # the failure is audited once, not once per scan
    homecare_links.unlink(world.db, patient, 22, actor=world.staff)  # even the room moving away and back
    world.patient(22)                                                # must not apply the failed post to anyone
    assert world.scan()["relinked"] == 0
    assert world.orders() == [] and world.events() == [(1, patient, "unlinked")]


def test_one_patients_failed_post_neither_writes_nor_mixes_into_the_other_patients_records(world):
    """#1019 stage 3: one side's failed import leaves the other patient's records exactly as they were."""
    first = world.patient(22)
    world.room(33)
    second = world.patient(33)
    world.post(1, "合成の指示\n適用不可")           # room 22: fails inside apply after opening its case row
    world.post(2, project=33)                       # room 33: an ordinary order
    world.post(3, "合成の返事", parent=2, project=33)
    outcome = world.scan()
    assert (outcome["imported"], outcome["unlinked"]) == (3, 1)
    assert world.events() == [(1, first, "unlinked"), (2, second, "linked"), (3, second, "linked")]
    # Nothing of the failed post survives in either patient's records, and the other patient is unaffected.
    assert world.orders() == [(second, 2, 3)]
    assert world.db.execute("SELECT COUNT(*) FROM nursing_orders WHERE patient_id=?", (first,)).fetchone()[0] == 0
    failure, = world.db.execute("SELECT after_json FROM audit_events WHERE kind='nursing.post.apply_failed'")
    assert json.loads(failure[0])["patient_id"] == first  # the audit names only the failing post's patient
    before = world.orders()
    for _ in range(2):
        world.scan()
    assert world.orders() == before  # later scans write nothing more for either patient
