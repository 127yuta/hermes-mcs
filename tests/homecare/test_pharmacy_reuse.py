"""合成の訪問で、採用する範囲と手書きの欄、宛先ごとの根拠を照合する。"""
import json
import uuid

import pytest

import homecare_api
import homecare_store
import homecare_memos
import pharmacy_reuse
from test_pharmacy_hearings import BODY, kit, post, scene, select, sources


def session(actor):
    return {"resident": True, "auth_method": "session", "staff_id": actor}


def read(db, actor, patient, visit, fact, **params):
    return homecare_api.read(db, "pharmacy/hearing-reuse", {"patient": patient, "visit": visit, "id": fact, **params},
                             registry=kit.REGISTRY, allowed=None, actor_context=session(actor))


def example(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    fact, = post(db, actor, patient, visit, facts=[select(memo, 0, len(BODY), speaker="family",
        purposes=["record", "carryover", "profile", "schedule", "dispensing", "doctor", "care_manager"])])
    return actor, patient, visit, fact


def test_unconfirmed_memo_offers_only_explicit_internal_targets(db):
    args = example(db)
    actor, patient, visit, fact = args
    before = db.total_changes
    response = read(db, *args)
    assert {t["purpose"] for t in response["targets"]} == {"record", "carryover", "profile", "schedule", "dispensing"}
    assert all("token" not in t for t in response["targets"] if t.get("link"))
    assert all(t["ranges"] == [[0, len(BODY)]] and not t["value"] for t in response["targets"] if not t.get("link"))
    assert pharmacy_reuse.decisions(db, patient, [fact]) == {fact: []}
    assert db.total_changes == before
    with pytest.raises(ValueError):
        homecare_api.read(db, "pharmacy/hearing-reuse", {"patient": patient, "visit": visit, "id": fact, "actor": actor},
                          registry=kit.REGISTRY, allowed=None)
    with homecare_store.transaction(db):
        db.execute("UPDATE visits SET visit_date='2026-12-17',version=version+1 WHERE visit_id=?", (visit,))
    with pytest.raises(homecare_store.Conflict):
        read(db, *args)


def choice(db, args, purpose, field=None, **extra):
    actor, patient, visit, ident = args
    data = read(db, *args)
    target = next(t for t in data["targets"] if t["purpose"] == purpose and (not field or t["field"] == field))
    return {"actor": actor, "patient": patient, "visit": visit, "id": ident, "expected_version": data["version"],
            "expected_visit_version": data["visit"]["version"], "operation_id": uuid.uuid4().hex, "target": target["token"],
            "start": 0, "end": len(BODY), "addition": "", "decision": "saved", **extra}


def save(db, body, *, allowed=None):
    return homecare_api.write(db, "pharmacy/hearing-reuse.save", body, registry=kit.REGISTRY, allowed=allowed,
                              actor_context=session(body["actor"]))["record"]


def test_partial_results_replay_scope_and_changed_inputs(db):
    args = example(db)
    for purpose in ("record", "carryover", "profile"):
        body = choice(db, args, purpose)
        assert read(db, *args, operation_id=body["operation_id"])["status"] == "unknown"
        row = save(db, body)
        assert save(db, body) == row
        assert read(db, *args, operation_id=body["operation_id"])["record"] == row
        with pytest.raises(homecare_store.Conflict):
            save(db, dict(body, addition="別の入力"))
        with pytest.raises(homecare_store.Conflict):
            save(db, choice(db, args, purpose))
    assert len(read(db, *args)["history"]) == 3
    assert db.execute("SELECT COUNT(*) FROM visit_carryovers").fetchone()[0] == 1
    refusal = choice(db, args, "record", "guidance", decision="rejected")
    assert save(db, refusal)["status"] == "rejected"
    assert not db.execute("SELECT guidance FROM pharmacy_visit_records").fetchone()[0]
    assert db.execute("SELECT body FROM visit_memos").fetchone()[0] == BODY
    with pytest.raises(ValueError):
        homecare_api.write(db, "pharmacy/hearing-reuse.save", body, registry=kit.REGISTRY, allowed=None,
                           actor_context={"resident": True, "staff_id": body["actor"], "auth_method": "network"})


def reports(db, monkeypatch):
    from test_pharmacy_visit_report import World, copying, records_reports, report_review

    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    world = World(db)
    world.setting("core.office.name", "合成 薬局")
    world.setting("pharmacy.report.document_form", True)
    visit = world.visit()
    world.coverage()
    actor, patient, vid = world.pharmacist, world.pid, visit["visit_id"]
    homecare_memos.add(db, vid, BODY, actor=actor)
    memo, = sources(db, patient, vid)["sources"]
    fact, = post(db, actor, patient, vid, facts=[select(memo, 0, len(BODY), speaker="family",
        purposes=["record", "doctor", "care_manager", "plan", "carryover"])])
    args = actor, patient, vid, fact
    record = world.record(visit, confirm=False)
    save(db, choice(db, args, "record", "consultation", addition="家族の事情"))
    with homecare_store.transaction(db):
        records_reports.confirm_tx(db, kit.REGISTRY, record["record_id"], expected_version=2, actor=actor)
    docs = [world.generate(world.open(visit, rel)) for rel in ("physician", "caremanager")]
    return world, args, docs


def test_private_details_are_not_copied_and_retries_do_not_overwrite_an_edit(db, monkeypatch):
    world, args, docs = reports(db, monkeypatch)
    data = read(db, *args)
    assert all(t["purpose"] != "record" for t in data["targets"])
    assert data["history"][0]["label"] == "相談の事項"
    for doc in docs:
        assert doc["values"]["consultation"] == "合成の相談"
        assert BODY not in json.dumps(doc, ensure_ascii=False)
    doctor = choice(db, args, "doctor", start=BODY.index("来月"))
    manager = choice(db, args, "care_manager", start=BODY.index("朝"))
    proof = save(db, doctor)
    assert read(db, *args, operation_id=manager["operation_id"])["status"] == "unknown"
    world.save(docs[1], {"key_message": "別の職員の追記"})
    with pytest.raises(homecare_store.Conflict):
        save(db, manager)
    manager = choice(db, args, "care_manager", start=BODY.index("朝"))
    proof2 = save(db, manager)
    assert read(db, *args, operation_id=manager["operation_id"])["record"] == proof2
    assert save(db, doctor) == proof
    assert save(db, manager) == proof2
    for doc, text in zip(docs, ["来月から朝の準備が難しい。", "別の職員の追記\n朝の準備が難しい。"]):
        fresh = world.generate(world.get(doc))
        assert fresh["values"]["key_message"] == text
        assert fresh["status"] == "draft"
        assert len(fresh["evidence"]["key_message"]) == 1
    assert db.execute("SELECT COUNT(*) FROM document_provisions").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM pharmacy_hearing_uses").fetchone()[0] == 3


def impacts(db, actor, patient, **params):
    return homecare_api.read(db, "pharmacy/hearing-reuse", {"patient": patient, "impact": "1", **params},
                             registry=kit.REGISTRY, allowed=None, actor_context=session(actor))["items"]


def test_withdrawal_traces_only_adoptions_and_keeps_the_provided_edition(db, monkeypatch):
    import homecare_document_delivery as delivery
    import homecare_document_lifecycle as lifecycle
    import homecare_document_review as review

    world, args, docs = reports(db, monkeypatch)
    actor, patient, visit, fact = args
    for purpose in ("doctor", "care_manager"):
        save(db, choice(db, args, purpose, start=BODY.index("朝")))
    doctor = world.confirm(world.get(docs[0]))
    manager = world.save(docs[1], {"key_message": "合成の手書き追記"})
    key = doctor["document_id"]
    prior = review.read(db, kit.REGISTRY, key, 1)
    with homecare_store.transaction(db):
        delivery.provide_tx(db, kit.REGISTRY, key, 1, {"method": "hand", "provided_on": "2026-12-10"},
                            expected_version=doctor["version"], actor=actor)
    homecare_memos.add(db, visit, BODY + "\n別の話題を追記。", actor=actor)
    assert not pharmacy_reuse.document_reasons(db, patient, {key})
    post(db, actor, patient, visit, op="withdraw", id=fact, expected_version=1, reason="合成の撤回")
    rows = impacts(db, actor, patient, visit=visit, version=1)
    assert len(rows) == 3 and all(row["reasons"] == ["発言が撤回されました"] for row in rows)
    assert [row["purpose"] for row in rows if row.get("provided_on")] == ["doctor"]
    assert [row["purpose"] for row in rows if row["edited"]] == ["care_manager"]
    assert world.get(doctor)["digest"] == doctor["digest"]
    assert world.get(manager)["values"]["key_message"] == "合成の手書き追記"
    with pytest.raises(ValueError):
        world.confirm(manager)
    with pytest.raises(homecare_store.Conflict):
        with homecare_store.transaction(db):
            delivery.output_tx(db, kit.REGISTRY, key, 1, expected_version=doctor["version"],
                               expected_digest=doctor["digest"], actor=actor, expected_check=prior["digest"])
    with homecare_store.transaction(db):
        draft = lifecycle.start_correction_tx(db, kit.REGISTRY, key, "合成の訂正",
                                               expected_version=doctor["version"], actor=actor)
    cleared = world.save(draft, {"key_message": ""})
    assert not pharmacy_reuse.document_reasons(db, patient, {key})
    history, = pharmacy_reuse.document_reasons(db, patient, {key}, history=True)
    assert (history["confirmed_version"], history["provided_on"]) == (1, "2026-12-10")
    assert "key_message" not in cleared["evidence"]


def test_plan_permission_rechecked_after_wish_revocation(db):
    from wish_testkit import World

    world = World(db)
    fact = world.hear(BODY)
    wish = world.wish(fact, sharing="internal", purposes=["plan"])
    visit = world.read()["items"][0]["visit_id"]
    args = world.actor, world.patient, visit, fact
    plan = world.save("care-plan.create", values={"patient_id": world.patient, "policy": "合成の方針"})
    proposal = choice(db, args, "plan", "policy")
    world.wish(None, wish, response="withdrawn")
    with pytest.raises(homecare_store.Conflict):
        save(db, proposal, allowed=world.allowed)
    assert not read(db, *args)["targets"]
    assert db.execute("SELECT policy FROM pharmacy_care_plans WHERE plan_id=?", (plan["plan_id"],)).fetchone()[0] == "合成の方針"


def test_reuse_result_does_not_survive_a_change_of_scope_or_actor(db):
    args = example(db)
    actor, patient, visit, fact = args
    kit.links.link(db, patient, 11, actor=actor)
    op = choice(db, args, "record")
    save(db, op, allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        save(db, op, allowed={12})
    with pytest.raises(ValueError):
        read(db, kit.staff(db, actor)["staff_id"], patient, visit, fact, operation_id=op["operation_id"])
    assert db.execute("SELECT COUNT(*) FROM pharmacy_hearing_uses").fetchone()[0] == 1


def test_previous_visit_without_receipt_can_no_longer_write(db):
    args = example(db)
    actor, patient, visit, fact = args
    earlier = choice(db, args, "record", "consultation")
    applied = save(db, earlier)
    pending = choice(db, args, "record", "support")
    query = dict(patient=patient, actor=str(actor), visit=visit, id=fact, operation_id=pending["operation_id"],
                 version=str(pending["expected_visit_version"]))

    def check(**params):
        return homecare_api.read(db, "pharmacy/hearing-reuse", query | params, registry=kit.REGISTRY,
                                 allowed=None, actor_context=session(actor))

    assert check()["status"] == "unknown"
    kit.visits.update(db, kit.REGISTRY, visit, {"note": "合成の変更"}, expected_version=1, actor=actor)
    before = db.total_changes
    assert check(operation_id=earlier["operation_id"])["record"] == applied
    assert check(version="2")["status"] == "unknown"
    assert read(db, *args, operation_id=pending["operation_id"])["status"] == "unknown"
    proof = check()
    assert proof["record"] is None and proof["visit"]["version"] == 2
    assert (proof["status"], proof["operation_id"], proof["requested_version"], proof["version"]) == (
        "not_applied", pending["operation_id"], 1, 1)
    assert "targets" not in proof and "history" not in proof and BODY not in str(proof)
    assert db.total_changes == before
    with pytest.raises(homecare_store.Conflict):
        save(db, pending)
    with pytest.raises(homecare_store.Conflict):
        save(db, choice(db, args, "record", "consultation"))
    fresh = choice(db, args, "record", "support")
    assert fresh["target"] != pending["target"] and fresh["operation_id"] != pending["operation_id"]
    assert save(db, fresh)["visit_version"] == 2
    assert len(read(db, *args)["history"]) == 2
    homecare_memos.add(db, visit, "根拠が変更された", actor=actor)
    with pytest.raises(homecare_store.Conflict):
        check()


def test_clerk_can_verify_only_their_own_record_request_after_visit_change(db):
    import homecare_auth

    pharmacist, patient, visit, fact = example(db)
    clerk = kit.staff(db, pharmacist)["staff_id"]
    args = clerk, patient, visit, fact
    other = save(db, choice(db, (pharmacist, patient, visit, fact), "record", "consultation"))
    own = save(db, choice(db, args, "record", "guidance"))
    pending = choice(db, args, "record", "support")
    query = dict(patient=patient, visit=visit, id=fact, actor=clerk, version=1, operation_id=pending["operation_id"])

    def check(*, allowed=None, **changes):
        return homecare_api.read(db, "pharmacy/hearing-reuse", query | changes, registry=kit.REGISTRY,
                                 allowed=allowed, actor_context=session(clerk))

    assert check()["status"] == "unknown"
    kit.visits.update(db, kit.REGISTRY, visit, {"note": "合成の変更"}, expected_version=1, actor=pharmacist)
    before = db.total_changes
    assert check(operation_id=own["operation_id"])["record"] == own
    with pytest.raises(homecare_store.Conflict):
        check(operation_id=other["operation_id"])
    with pytest.raises(ValueError):
        check(actor=pharmacist)
    with pytest.raises(ValueError):
        check(allowed=set())
    with homecare_auth.bounded("clinical_draft"), pytest.raises(ValueError):
        check()
    with pytest.raises(ValueError):
        impacts(db, clerk, patient)
    proof = check()
    assert proof == {"patient_id": patient, "visit": {"visit_id": visit, "visit_date": "2026-12-10", "version": 2},
                     "fact_id": fact, "record": None, "status": "not_applied", "operation_id": pending["operation_id"],
                     "requested_version": 1, "version": 1}
    assert db.total_changes == before
    with pytest.raises(homecare_store.Conflict):
        save(db, pending)
    with pytest.raises(homecare_store.Conflict):
        save(db, choice(db, args, "record", "consultation"))
    fresh = choice(db, args, "record", "support")
    assert fresh["operation_id"] != pending["operation_id"]
    assert save(db, fresh)["visit_version"] == 2


@pytest.mark.parametrize("end, period", [("2027-01-31", "2027-01-01から2027-01-31まで適用"), ("", "2027-01-01から適用")])
def test_carryover_can_request_a_future_change_without_applying_it_to_visit(db, end, period):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    fact, = post(db, actor, patient, visit, facts=[select(memo, 0, len(BODY),
        starts_on="2027-01-01", ends_on=end, purposes=["record", "carryover", "schedule"])])
    args = actor, patient, visit, fact
    target, = read(db, *args)["targets"]
    assert target["purpose"] == "carryover" and "2027-01-01" in target["label"]
    assert target["value"] == period
    save(db, choice(db, args, "carryover"))
    assert db.execute("SELECT body FROM visit_carryovers").fetchone()[0] == period + "\n" + BODY


def test_carryover_excludes_expired_fact(db):
    actor, patient, visit = scene(db)
    memo, = sources(db, patient, visit)["sources"]
    fact, = post(db, actor, patient, visit, facts=[select(memo, 0, len(BODY),
        ends_on="2026-12-09", purposes=["carryover"])])
    assert not read(db, actor, patient, visit, fact)["targets"]
