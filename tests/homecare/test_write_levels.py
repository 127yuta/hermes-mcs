"""What a launch without a staff sign-in may write (#452). Synthetic temporary ledger only."""
from __future__ import annotations

import pytest

import homecare_api
import homecare_auth
import homecare_registry
import homecare_scope
import homecare_settings
import homecare_store
import homecare_testkit
import pharmacy_api
from homecare_testkit import REGISTRY

NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}
LEVEL_KEY = "core.security.normal_mode_write_level"


@pytest.fixture
def world(tmp_path):
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    pharmacist = homecare_testkit.first_staff(db)["staff_id"]
    pid = homecare_testkit.patient(db, pharmacist)["patient_id"]
    yield db, pharmacist, pid
    db.close()


def write(db, actor, op, body, context):
    return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=None,
                              actor_context=context)


def session(actor):
    return {"staff_id": actor, "resident": True, "auth_method": "session"}


def level(db, actor, value):
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, actor, [{"key": LEVEL_KEY, "value": value, "expected_version": 0}],
                                    reason="合成の理由", admin=True, resident=True)


def visit(actor, pid, status):
    return {"values": {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                       "visit_date": "2026-11-20", "status": status}}


def test_a_done_clinical_visit_needs_a_session_to_create_change_or_cancel(world):
    db, actor, pid = world
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "visit.create", visit(actor, pid, "done"), NORMAL)
    assert db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0
    write(db, actor, "visit.create", visit(actor, pid, "planned"), NORMAL)
    planned = dict(db.execute("SELECT visit_id, version FROM visits").fetchone())
    change = {"id": planned["visit_id"], "expected_version": planned["version"], "values": {"status": "done"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "visit.update", change, NORMAL)
    done = write(db, actor, "visit.update", change, session(actor))["record"]
    assert done["status"] == "done"
    for values in ({"note": "合成の追記"}, {"status": "cancelled"}):
        with pytest.raises(ValueError, match="^auth_required$"):
            write(db, actor, "visit.update",
                  {"id": done["visit_id"], "expected_version": done["version"], "values": values}, NORMAL)
    assert tuple(db.execute("SELECT status, version FROM visits").fetchone()) == ("done", done["version"])


def test_clinical_drafts_follow_the_setting_and_confirmation_never_does(world):
    db, actor, pid = world
    visit_id = write(db, actor, "visit.create", visit(actor, pid, "done"), session(actor))["record"]["visit_id"]
    record = {"choices": {"support": ["family"]}, "values": {"visit_id": visit_id, "patient_id": pid, "patient_specific": "合成の確認"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "pharmacy/visit-record.create", record, NORMAL)
    level(db, actor, "clinical_draft")
    draft = write(db, actor, "pharmacy/visit-record.create", record, NORMAL)["record"]
    confirm = {"id": draft["record_id"], "expected_version": draft["version"]}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "pharmacy/visit-record.confirm", confirm, NORMAL)
    confirmed = write(db, actor, "pharmacy/visit-record.confirm", confirm, session(actor))["record"]
    assert confirmed["status"] == "confirmed"
    with pytest.raises(ValueError, match="^auth_required$"):  # correcting a confirmed record is a confirmation too
        write(db, actor, "pharmacy/visit-record.correct",
              {"id": confirmed["record_id"], "expected_version": confirmed["version"], "reason": "合成の理由",
               "values": {"patient_specific": "合成の書き換え"}}, NORMAL)


def test_read_only_stops_every_write_of_a_launch_without_a_session(world):
    db, actor, _pid = world
    level(db, actor, "read_only")
    body = {"values": {"name": "合成 太郎", "phone": "000-0000-0000"}}
    with pytest.raises(ValueError, match="^auth_required$"):
        write(db, actor, "patient.create", body, NORMAL)
    write(db, actor, "patient.create", body, session(actor))
    assert db.execute("SELECT COUNT(*) FROM patients").fetchone()[0] == 2


def test_the_launch_level_never_reaches_confirmation_without_a_session(world):
    db, actor, _pid = world

    def shown(context):
        return homecare_api.read(db, "meta", {}, registry=REGISTRY, actor_context=context)["write_level"]

    assert shown(NORMAL) == "nonclinical_write"
    assert shown(session(actor)) == "clinical_confirm"
    assert homecare_api.launch_level(db, REGISTRY, NORMAL) == "nonclinical_write"
    assert homecare_api.launch_level(db, REGISTRY, session(actor)) == "clinical_confirm"
    level(db, actor, "read_only")
    assert shown(NORMAL) == "read_only"
    assert homecare_api.launch_level(db, REGISTRY, NORMAL) == "read_only"


# The permission table (#457): every write not named here is non-clinical. A new or moved op changes this pin.
CLINICAL_DRAFT = {"pharmacy/visit-report.prepare", "pharmacy/visit-record.create", "pharmacy/visit-record.update", "pharmacy/report.draft",
                  "pharmacy/care-plan.create", "pharmacy/care-plan.update",
                  "pharmacy/hearing.save", "pharmacy/hearing.withdraw", "pharmacy/hearing-reuse.save",
                  "pharmacy/transcript-claim.resolve", "pharmacy/transcript-facts.batch",
                  "pharmacy/transcript-followup.promise", "pharmacy/transcript-followup.question",
                  "pharmacy/transcript-followup.reconfirm", "pharmacy/transcript-night-link.save",
                  "audio.start", "audio.piece", "inference.start", "inference.cancel",
                  "document.save", "document.generate", "document.suggest", "document.discard"}
CLINICAL_CONFIRM = {"pharmacy/visit-run.finish", "pharmacy/checklist.decide", "pharmacy/visit-record.confirm", "pharmacy/visit-record.correct", "pharmacy/report.confirm",
                    "pharmacy/care-plan.confirm", "pharmacy/care-plan.revise", "pharmacy/prescription.confirm-periods",
                    "pharmacy/residual.preview", "pharmacy/residual.use", "pharmacy/residual.cancel-use",
                    "pharmacy/inquiry.send", "pharmacy/inquiry.resolve",
                    "pharmacy/zero-dispense.save", "pharmacy/zero-dispense.cancel", "pharmacy/zero-dispense.review",
                    "pharmacy/matching.review", "pharmacy/outcome.record",
                    "pharmacy/problem.create", "pharmacy/problem.update", "pharmacy/problem.close",
                    "pharmacy/problem.reopen", "pharmacy/problem.link", "pharmacy/problem.unlink",
                    "pharmacy/supply.adjust", "pharmacy/supply.clear",
                    "pharmacy/drug-link.create", "pharmacy/drug-link.remove",
                    "pharmacy/change-cause.create", "pharmacy/change-cause.remove",
                    "pharmacy/change-reason.create", "pharmacy/change-reason.remove",
                    "pharmacy/goal.record", "pharmacy/goal.report", "pharmacy/onsite.save",
                    "pharmacy/problem.decide", "pharmacy/round.record", "pharmacy/wish.record",
                    "pharmacy/state.baseline", "pharmacy/state.confirm", "pharmacy/state.resolve", "pharmacy/state.review",
                    "pharmacy/transcript-followup.reuse", "pharmacy/transcript_candidate.decide",
                    "document.confirm", "document.correct", "document.correct-cancel"}


def declared_writes():
    return {**{op: spec["level"] for op, spec in homecare_api.WRITES.items()},
            **{f"pharmacy/{op}": spec["level"] for op, spec in pharmacy_api.WRITES.items()}}


def test_every_write_declares_the_level_in_the_permission_table():
    table = declared_writes()
    assert table["pharmacy/prep-default.save"] == "nonclinical_write"
    assert table["pharmacy/dispensing.schedule"] == "nonclinical_write"
    assert table["visit_carryover.add"] == table["visit_carryover.mark"] == table["visit.update"]
    for op in ("contact.topics", "pharmacy/home-observation.save", "pharmacy/life-rule.save",
               "pharmacy/life-event.save", "pharmacy/life-exception.save",
               "pharmacy/report-copy.mark", "pharmacy/report-copy.reverse"):
        assert table[op] == "nonclinical_write"
    assert {op for op, value in table.items() if value == "clinical_draft"} == CLINICAL_DRAFT
    assert {op for op, value in table.items() if value == "clinical_confirm"} == CLINICAL_CONFIRM
    assert {value for op, value in table.items()
            if op not in CLINICAL_DRAFT | CLINICAL_CONFIRM} == {"nonclinical_write"}


@pytest.mark.parametrize("bound", ["read_only", "nonclinical_write", "clinical_draft"])
def test_every_write_above_the_launch_bound_is_refused_without_writing(world, bound):
    db, actor, _pid = world
    level(db, actor, bound)
    before = db.total_changes
    above = [op for op, value in declared_writes().items()
             if homecare_auth.LEVELS.index(value) > homecare_auth.LEVELS.index(bound)]
    assert above
    for op in above:
        with pytest.raises(ValueError, match="^auth_required$"):
            write(db, actor, op, {}, NORMAL)
    assert db.total_changes == before


def test_a_write_cannot_be_registered_without_a_known_level():
    with pytest.raises(TypeError):
        homecare_registry.write(print)
    with pytest.raises(ValueError):
        homecare_registry.write(print, level="clinical")


def test_a_module_op_without_a_declaration_never_reaches_the_module(world, monkeypatch):
    db, actor, _pid = world
    monkeypatch.setattr(homecare_scope, "write_module", lambda *args, **kwargs: pytest.fail("the module was reached"))
    with pytest.raises(ValueError, match="^bad_request$"):
        write(db, actor, "pharmacy/undeclared.op", {}, session(actor))
