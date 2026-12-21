"""A create resent with the same request key after a lost answer is stored once (synthetic data only)."""
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store
import homecare_write_requests as write_requests
import local_chat_homecare

REGISTRY = homecare_catalog.registry(["pharmacy"])
KEY = "synthetic-request-key-0001"


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


def _setup(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    return actor, patient


def _write(db, op, body, staff_id=None):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=None, mcs_patients=lambda: [],
                              actor_context={"staff_id": staff_id})


def _count(db, table):
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_resent_create_returns_the_first_answer_without_a_second_record(db):
    actor, patient = _setup(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    audits = _count(db, "audit_events")
    first = _write(db, "condition.create", body, staff_id=actor)
    again = _write(db, "condition.create", dict(body), staff_id=actor)
    assert again == first
    assert _count(db, "patient_conditions") == 1
    assert _count(db, "audit_events") == audits + 1
    assert _count(db, "write_requests") == 1


def test_a_key_is_bound_to_its_request(db):
    actor, patient = _setup(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    _write(db, "condition.create", body, staff_id=actor)
    for op, changed, staff in (("condition.create", {**body, "values": {"name": "別の合成疾患", "source": "other"}}, actor),
                               ("condition.create", body, actor + 1000),
                               ("allergy.create", {**body, "values": {"kind": "allergy", "name": "合成物質"}}, actor)):
        with pytest.raises(records.InvalidFields) as error:
            _write(db, op, changed, staff_id=staff)
        assert error.value.fields == ["request_key"]
    assert _count(db, "patient_conditions") == 1


def test_a_refused_create_stores_no_key_and_can_be_corrected(db):
    actor, patient = _setup(db)
    _write(db, "condition.create", {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor})
    duplicate = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    with pytest.raises(records.InvalidFields):
        _write(db, "condition.create", duplicate)
    assert _count(db, "write_requests") == 0
    fixed = {**duplicate, "values": {"name": "別の合成疾患", "source": "other"}}
    assert _write(db, "condition.create", fixed)["record"]["name"] == "別の合成疾患"
    assert _count(db, "patient_conditions") == 2


def test_keys_are_validated_pruned_and_listed_for_the_forms(db):
    actor, patient = _setup(db)
    for bad in ("short", 12345678901234567, "合成" * 10):
        with pytest.raises(records.InvalidFields):
            _write(db, "condition.create", {"patient": patient, "values": {"name": "合成疾患", "source": "other"},
                                            "actor": actor, "request_key": bad})
    with homecare_store.transaction(db):
        db.execute("INSERT INTO write_requests(request_key,op,digest,answer_json,at) VALUES(?,?,?,?,?)",
                   ("synthetic-old-request-key", "condition.create", "0" * 64, "{}", 0))
    _write(db, "condition.create", {"patient": patient, "values": {"name": "合成疾患", "source": "other"},
                                    "actor": actor, "request_key": KEY})
    assert [row[0] for row in db.execute("SELECT request_key FROM write_requests")] == [KEY]
    meta = homecare_api.read(db, "meta", {}, registry=REGISTRY, mcs_patients=lambda: [])
    assert meta["request_key_ops"] == sorted(write_requests.OPS)
    assert set(write_requests.OPS) <= set(homecare_api.WRITES)


def test_only_a_refusal_from_the_create_itself_says_the_key_is_unused(db):
    actor, patient = _setup(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    with pytest.raises(records.InvalidFields) as refused:
        _write(db, "condition.create", {**body, "values": {"source": "other"}}, staff_id=actor)
    assert homecare_api.error_body(refused.value)["request_key_unused"] is True
    _write(db, "condition.create", body, staff_id=actor)
    # The key is taken by a stored create: a different request under it stores nothing, but the key is not free.
    with pytest.raises(records.InvalidFields) as taken:
        _write(db, "condition.create", body, staff_id=actor + 1000)
    assert taken.value.fields == ["request_key"]
    assert "request_key_unused" not in homecare_api.error_body(taken.value)
    with pytest.raises(records.InvalidFields) as malformed:
        _write(db, "condition.create", {**body, "request_key": "short"}, staff_id=actor)
    assert "request_key_unused" not in homecare_api.error_body(malformed.value)


def _stored_answer(db, key, at):
    with homecare_store.transaction(db):
        db.execute("INSERT INTO write_requests(request_key,op,digest,answer_json,at) VALUES(?,?,?,?,?)",
                   (key, "condition.create", "0" * 64, '{"record": {"name": "合成 花子"}}', at))


def test_expired_answers_are_never_returned_and_the_server_loop_deletes_them(db, tmp_path):
    actor, patient = _setup(db)
    expired = time.time() - write_requests.RETENTION_S - 60
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    _stored_answer(db, KEY, expired)
    # A day-old answer is gone before the lookup: the key no longer stands for anything.
    assert _write(db, "condition.create", body, staff_id=actor)["record"]["name"] == "合成疾患"
    assert [row[0] for row in db.execute("SELECT request_key FROM write_requests")] == [KEY]

    old, recent = "synthetic-old-request-key", "synthetic-recent-request-key"
    _stored_answer(db, old, expired)
    _stored_answer(db, recent, time.time() - 60)
    assert write_requests.prune(db, now=expired + write_requests.RETENTION_S - 1) == 0
    # Nobody registers anything: the server loop still deletes the expired answer at start and then hourly.
    server = SimpleNamespace(snapshot=tmp_path / "no-snapshot.db", allowed=None, homecare=tmp_path / "homecare.db",
                             homecare_registry=REGISTRY, read_only=False)
    watcher = local_chat_homecare.PatientImport(server)
    watcher.refresh()
    assert {row[0] for row in db.execute("SELECT request_key FROM write_requests")} == {KEY, recent}
    _stored_answer(db, old, expired)
    watcher.next_check = 0
    watcher.refresh()
    assert {row[0] for row in db.execute("SELECT request_key FROM write_requests")} == {KEY, recent, old}
    watcher.next_check = watcher.next_expiry = 0
    watcher.refresh()
    assert {row[0] for row in db.execute("SELECT request_key FROM write_requests")} == {KEY, recent}


def _write_scoped(db, op, body, staff_id=None, allowed=None):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed, mcs_patients=lambda: [],
                              actor_context={"staff_id": staff_id})


def _setup_scoped(db):
    """The patient is linked to room 1, so the launch scopes below that hold room 1 reach them (#1206)."""
    actor, patient = _setup(db)
    links.link(db, patient, 1, actor=actor)
    return actor, patient


def test_a_replay_is_refused_when_the_viewers_scope_shrank(db):
    """Finding: the stored answer may only replay while the viewer's scope still covers the create's scope."""
    actor, patient = _setup_scoped(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    first = _write_scoped(db, "condition.create", body, staff_id=actor, allowed={1, 2})
    # Same scope and a wider scope both replay the first answer without a second record.
    assert _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1, 2}) == first
    assert _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed=None) == first
    assert _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1, 2, 3}) == first
    # A narrower scope no longer covers the create: refuse, and never run the create again.
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1})
    assert _count(db, "patient_conditions") == 1
    # Widening back re-enables the same replay.
    assert _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1, 2}) == first


def test_an_unscoped_create_does_not_replay_into_a_scoped_launch(db):
    actor, patient = _setup_scoped(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    _write_scoped(db, "condition.create", body, staff_id=actor, allowed=None)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1, 2})
    assert _count(db, "patient_conditions") == 1


def test_answers_stored_before_the_scope_recording_still_replay(db):
    """Rows written by the previous version carry no scope envelope; they expire within a day."""
    actor, patient = _setup_scoped(db)
    body = {"patient": patient, "values": {"name": "合成疾患", "source": "other"}, "actor": actor, "request_key": KEY}
    first = _write_scoped(db, "condition.create", body, staff_id=actor, allowed={1, 2})
    # Strip the envelope so the row looks exactly like a pre-upgrade one: bare answer JSON.
    answer = db.execute("SELECT answer_json FROM write_requests WHERE request_key=?", (KEY,)).fetchone()[0]
    import json as _json
    envelope = _json.loads(answer)
    assert isinstance(envelope, list) and len(envelope) == 2, "the new rows carry the scope envelope"
    with homecare_store.transaction(db):
        db.execute("UPDATE write_requests SET answer_json=? WHERE request_key=?",
                   (_json.dumps(envelope[0], ensure_ascii=False), KEY))
    replayed = _write_scoped(db, "condition.create", dict(body), staff_id=actor, allowed={1})
    assert replayed == first
    assert _count(db, "patient_conditions") == 1
