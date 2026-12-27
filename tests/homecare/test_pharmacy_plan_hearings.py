"""計画の引用だけを再点検し、当時の確定・発行と職員の加筆を残す合成例。"""
import pytest

import homecare_memos
import homecare_store
import pharmacy_care_plans as plans
import pharmacy_plan_document as paper
import pharmacy_report_review
from test_pharmacy_reuse import BODY, choice, impacts, kit, save
from wish_testkit import World


@pytest.mark.parametrize("revoke", ["wish", "fact"])
def test_plan_rechecks_used_field_before_confirm_and_recreation(db, monkeypatch, revoke):
    monkeypatch.setattr(pharmacy_report_review, "recogniser", lambda: None)
    world = World(db)
    actor, patient = world.actor, world.patient
    fact = world.hear(BODY)
    wish = world.wish(fact, sharing="internal", purposes=["plan"])
    visit = world.read()["items"][0]["visit_id"]
    plan = world.save("care-plan.create", values={"patient_id": patient, "management": "元の管理", "guidance": "別の欄"})
    key = plan["plan_id"]
    target = {"id": key, "patient": patient}
    save(db, choice(db, (actor, patient, visit, fact), "plan", "management", addition="合成の加筆"), allowed=world.allowed)
    world.save("care-plan.confirm", expected_version=2, **target)
    history, = plans.revisions(db, key)
    original = plans.revision(db, key, history["revision_id"])
    homecare_memos.add(db, visit, BODY + "\n無関係な追記", actor=actor)
    scope = {"plan_id": key, "expected_version": 3, "allowed": world.allowed}

    def issue(preview):
        return paper.issue(db, kit.REGISTRY, patient, **scope, actor=actor, expected_digest=preview["digest"],
                           expected_check=preview["digest"], issue_key=preview["issue_key"])

    printed = issue(paper.render_html(db, kit.REGISTRY, patient, **scope))
    pending = paper.render_html(db, kit.REGISTRY, patient, **scope)
    if revoke == "wish":
        world.wish(None, wish, response="withdrawn")
    else:
        world.save("hearing.withdraw", patient=patient, visit=visit, id=fact, expected_visit_version=1,
                   expected_version=1, reason="合成の撤回")
    before = db.total_changes
    with pytest.raises(homecare_store.Conflict):
        issue(pending)
    with pytest.raises(homecare_store.Conflict):
        paper.render_html(db, kit.REGISTRY, patient, **scope)
    output, = paper.revision_outputs(db, original)
    assert output["output_id"] == printed["output_id"]
    item, = plans.of_patient(db, patient)[0]["hearing_review"]
    assert item["field"] == "management" and item["length"] == len(BODY)
    assert db.total_changes == before
    world.save("care-plan.revise", **target, expected_version=3, values={"guidance": "職員の追記"}, reviewed_fields=["guidance"])
    with pytest.raises(homecare_store.Conflict):
        world.save("care-plan.confirm", expected_version=4, **target)
    with pytest.raises(homecare_store.Conflict):
        world.save("care-plan.revise", expected_version=3, **target, values={"guidance": "旧タブ"})
    world.save("care-plan.update", **target, expected_version=4, values={"management": "元の管理\n合成の加筆"},
               reviewed_fields=["management"])
    assert not plans.of_patient(db, patient)[0].get("hearing_review")
    confirmed = world.save("care-plan.confirm", expected_version=5, **target)
    assert confirmed["guidance"] == "職員の追記" and confirmed["management"] == "元の管理\n合成の加筆"
    assert plans.revision(db, key, history["revision_id"]) == original
    assert len(plans.revisions(db, key)) == 2
    detached, = impacts(db, actor, patient, visit=visit, version=1)
    assert detached["status"] == "removed" and detached["value"] == ""
    assert detached["reasons"] == ["見直しで引用を外しました。"]
