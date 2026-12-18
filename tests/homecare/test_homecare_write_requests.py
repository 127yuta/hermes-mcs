"""A create resent with the same request key after a lost answer is stored once (synthetic data only)."""
import pytest

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_write_requests as write_requests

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
