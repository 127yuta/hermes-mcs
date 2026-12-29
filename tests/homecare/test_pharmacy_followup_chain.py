"""同じ合成患者の処方変更から再評価まで、各記録の確定範囲が混ざらないことを確認する。"""
import homecare_links
import homecare_store
import homecare_visits
import pharmacy_api
import pharmacy_care_plans as plans
import test_pharmacy_outcomes as outcomes
import test_pharmacy_visit_report_set as reports
from rx_testkit import line
from test_pharmacy_visit_report_set import REGISTRY, world  # noqa: F401


def test_visit_plan_recipient_drafts_and_later_assessment_are_independent(world):  # noqa: F811
    db, actor, pid = world.db, world.pharmacist, world.pid
    homecare_links.link(db, pid, 11, actor=actor)
    world.coverage()
    old = world.rx("2026-12-01", line("合成薬A", days=7))
    with homecare_store.transaction(db):
        plan = plans.create_tx(db, {"patient_id": pid, "management": "合成の管理方法",
                                    "frequency": "週1回"}, actor=actor)
        plan_id = plan["plan_id"]
        plans.confirm_tx(db, REGISTRY, plan_id, expected_version=plan["version"], actor=actor)
    revision, = plans.revisions(db, plan_id)
    original = plans.revision(db, plan_id, revision["revision_id"])

    new = world.rx(outcomes.DAY, line("合成薬A", days=7), line("合成薬B", days=7))
    rid = new["prescription_id"]
    visit = world.visit(day=outcomes.DAY, status="planned")
    before = db.total_changes
    sheet = pharmacy_api.read(db, "previsit-sheet", {"patient": pid}, registry=REGISTRY)["sheet"]
    diff = sheet["prescription_diff"]
    assert diff["state"] == "ok"
    assert [row["prescription_id"] for row in diff["evidence"]] == [rid, old["prescription_id"]]
    assert db.total_changes == before
    done = homecare_visits.update(db, REGISTRY, visit["visit_id"], {"status": "done"},
                                  expected_version=visit["version"], actor=actor)
    record = world.record(done)
    assert record["visit_id"] == visit["visit_id"]
    inquiry = outcomes.proposal(db, actor, pid, rid)
    case = actor, pid, rid, inquiry
    before = db.total_changes
    review = pharmacy_api.read(db, "care-plan-review", {"id": str(plan_id)}, registry=REGISTRY)
    assert review["base"]["plan_id"] == plan_id
    assert db.total_changes == before and reports.count(world) == 0
    drafts = reports.prepare(world, record)
    assert reports.states(drafts) == {"physician": "created", "caremanager": "created"}
    assert len({row["document_id"] for row in drafts["results"]}) == 2
    versions = reports.versions(world)
    assert outcomes.read(db, pid, filter="pending")["count"] == 1
    use = outcomes.append(db, case, 0, outcomes.USE)
    assert outcomes.read(db, pid, filter="pending")["count"] == 1
    outcomes.append(db, case, 1, dict(outcomes.REVIEW, use_id=use["outcome_id"]))
    assert outcomes.read(db, pid, filter="pending")["count"] == 0
    assert outcomes.read(db, pid, filter="worse")["count"] == 1
    assert reports.versions(world) == versions and reports.count(world) == 2
    assert plans.revisions(db, plan_id) == [revision]
    assert plans.revision(db, plan_id, revision["revision_id"]) == original
