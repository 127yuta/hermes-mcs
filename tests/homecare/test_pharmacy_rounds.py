"""実施回の四区分、実施者と基準日、集計対象外の境界。"""
import pytest

import homecare_testkit as kit
from round_testkit import Rounds


def test_denominator_is_rounds_not_drugs_goals_or_followups(db):
    w = Rounds(db)
    assert not w.review()["total"]
    w.four()
    before = db.total_changes
    data = w.review()
    assert data["total"] == 4
    assert all(data["counts"][key] == 1 for key in ("assessed", "difficult", "closed", "pending", "overdue", "partial"))
    assert data["counts"]["after_period"] == 2
    assert w.review(as_of="2026-12-10")["counts"]["assessed"] == 0
    assert w.review(as_of="2026-12-22")["counts"]["upcoming"] == 1
    assert db.total_changes == before


def test_joint_performers_and_input_proxy_do_not_leak_other_counts(db):
    w = Rounds(db)
    other = kit.staff(db, w.actor, codes=("pharmacy.pharmacist",))["staff_id"]
    i = w.proposal()
    use = w.outcome(i)
    stale = w.materials(i)
    original = w.record(i, [use], performers=[w.actor, other])
    with pytest.raises(ValueError, match="version_conflict"):
        w.record(i, [use], supplied=stale)
    with pytest.raises(ValueError, match="version_conflict"):
        w.record(i, [use])
    assert w.review(who=other)["total"] == w.review()["total"] == 1
    changed = w.record(i, [use], old=original, effective_on="2026-12-12", performers=[other])
    assert not w.review()["total"] and w.review(as_of="2026-12-11")["total"] == 1
    with pytest.raises(ValueError, match="auth_required"):
        w.review(actor=other)
    w.record(i, [use], old=changed, effective_on="2026-12-15", performers=[other], state="cancelled")
    assert w.review(who=other)["counts"]["cancelled"] == 1
    w.allowed = set()
    assert not w.review(who=other)["counts"]["cancelled"]


def test_period_end_and_assessment_withdrawal(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident, observed_at="2026-11-30T23:55")
    old = w.record(ident, [use], effective_on="2026-11-30")
    event = w.evaluate(ident, use, 1, day="2026-12-01")
    span = {"from": "2026-11-01", "to": "2026-11-30"}
    assert w.review(**span, as_of="2026-11-30")["counts"]["unknown"] == 1
    assert w.review(**span, as_of="2026-12-01")["counts"]["after_period"] == 1
    closed = w.record(ident, [use], old=old, effective_on="2026-12-02", closed_on="2026-12-02", closure="transfer")
    assert w.review(**span)["counts"]["closed_after"] == 1
    w.record(ident, [use], old=closed, effective_on="2026-12-03", excluded_assessments=[event["outcome_id"]])
    assert w.review(**span)["counts"]["pending"] == 1
    assert w.review(**span, as_of="2026-12-02")["counts"]["assessed"] == 1


def test_outside_and_replaced_original(db):
    w = Rounds(db)
    for kind in ("unused", "proposal"):
        w.record(w.proposal(), [], state=kind)
    ident = w.proposal()
    w.record(ident, [w.outcome(ident, observed_at="", precision="unknown")])
    result = w.review()
    assert result["total"] == 0 and all(result["counts"][k] == 1 for k in ("undated", "unused", "proposal"))
    assert not any(k in result for k in ("ratio", "percent"))


def test_assessment_revisions_are_chosen_at_cutoff_even_if_backdated(db):
    w = Rounds(db)
    ident = w.proposal()
    use = w.outcome(ident)
    row = w.record(ident, [use])
    first = w.evaluate(ident, use, 1)

    def correct(old, day, result):
        values = dict(kind="assessment", result=result, item="準備", value="合成の観察", informant="本人",
                      source_kind="direct", evidence="合成の確認", precision="minute", observed_at=day + "T11:30",
                      reason="合成の訂正", use_id=use["outcome_id"])
        return w.save("outcome.record", patient=w.patient, id=ident, inquiry_version=2, expected_version=old["version"],
                      target_version=None, reflection_version=None, supersedes=old["outcome_id"], values=values)

    def verify(day, category, assessment):
        data = w.review(as_of=day)
        assert data["counts"][category] == data["total"] == 1
        detail = w.review(as_of=day, revision=data["revision"], patient=w.patient, detail=row["round_id"])["detail"]
        assert detail["category"] == category
        assert [e["outcome_id"] for e in detail["history"] if e["kind"] == "assessment"] == [assessment["outcome_id"]]

    second = correct(first, "2026-12-14", "uncertain")
    verify("2026-12-12", "assessed", first)
    verify("2026-12-14", "difficult", second)
    third = correct(second, "2026-12-13", "same")
    verify("2026-12-12", "assessed", first)
    verify("2026-12-13", "assessed", third)
    verify("2026-12-14", "assessed", third)


def test_assessment_and_round_revisions_are_independent_and_scoped(db):
    import pharmacy_prescriptions as rx
    from rx_testkit import line

    w = Rounds(db)
    day = "2026-12-10"

    def snapshot():
        # Day and symptom windows can legitimately contain different events.
        daily = w.read("life-timeline", day=day)
        symptoms = w.read("symptoms", **{"from": "2026-12-11", "to": "2026-12-12"})
        assert daily["outcome_revision"] == symptoms["outcome_revision"]
        return daily["outcome_revision"]

    empty = snapshot()
    rid = rx.create(db, {"patient_id": w.patient, "issued_on": day,
                         "lines": [line("合成薬A", days=7)]}, actor=w.actor)["prescription_id"]
    ident = w.proposal(rid=rid)
    use = w.outcome(ident, prescription=rid, position=1)
    observed = snapshot()
    assert observed != empty
    first = w.record(ident, [use], review_on="2026-12-12")
    original, = w.read("outcomes", id=ident)["items"]
    assert original["round_revision"] == w.materials(ident)["round_revision"]
    w.record(ident, [use], old=first, review_on="2026-12-16")
    current = w.materials(ident)
    assert original["version"] == current["history_version"]
    assert original["round_revision"] != current["round_revision"]
    assert snapshot() == observed
    clerk = kit.staff(db, w.actor, codes=("core.clerk",))["staff_id"]
    assert "round_revision" not in w.read("outcomes", who=clerk, id=ident)["items"][0]
    w.evaluate(ident, use, 1)
    assert snapshot() != observed
    assert current["round_revision"] == w.materials(ident)["round_revision"]
    rx.void(db, rid, "duplicate", "", expected_version=1, actor=w.actor)
    assert snapshot() == empty
    assert "round_revision" not in w.read("outcomes", id=ident)["items"][0]


def test_confirmed_visit_record_rounds_enforce_state_and_append_only(db):
    import sqlite3
    import homecare_store
    import homecare_visits
    import pharmacy_records_reports as records_reports

    w = Rounds(db)
    with homecare_store.transaction(db):
        visit = homecare_visits.create_tx(db, kit.REGISTRY, {
            "patient_id": w.patient, "staff_id": w.actor, "visit_date": "2026-12-10",
            "kind": "pharmacy.home_visit", "start_time": "10:00", "status": "done",
        }, actor=w.actor)
        draft = records_reports.create_tx(db, {
            "patient_id": w.patient, "visit_id": visit["visit_id"],
            "patient_specific": "合成の確認", "guidance": "合成の指導",
        }, actor=w.actor)
        confirmed = records_reports.confirm_tx(db, kit.REGISTRY, draft["record_id"],
                                               expected_version=draft["version"], actor=w.actor)
    use = w.save("outcome.record", patient=w.patient, record_id=confirmed["record_id"],
                 record_version=confirmed["version"], expected_version=0,
                 values=dict(kind="use", result="used", source_kind="direct", observed_at="2026-12-10T10:30",
                             precision="minute", informant="本人", evidence="合成の確認", drug_name="合成外用薬X"))
    mat = w.read("intervention-rounds", record=confirmed["record_id"], record_version=confirmed["version"])
    assert mat["record_id"] == confirmed["record_id"] and len(mat["uses"]) == 1
    with pytest.raises(ValueError, match="invalid_fields"):
        w.save("round.record", patient=w.patient, record=confirmed["record_id"],
               record_version=confirmed["version"], history_version=mat["history_version"],
               expected_version=mat["revision"],
               values=dict(state="proposal", purpose="提案不可", effective_on="2026-12-10",
                           performers=[w.actor], use_ids=[]))
    saved = w.save("round.record", patient=w.patient, record=confirmed["record_id"],
                   record_version=confirmed["version"], history_version=mat["history_version"],
                   expected_version=mat["revision"],
                   values=dict(state="done", purpose="合成の指導実施", effective_on="2026-12-10",
                               performers=[w.actor], use_ids=[use["outcome_id"]], review_on="2026-12-16"))
    assert saved["record_id"] == confirmed["record_id"] and saved["round_id"] > 0
    planned = w.read("outcomes", source="record", planned="previsit")
    assert planned["items"][0]["history"][0]["round_review_on"] == "2026-12-16"
    assert w.review()["total"] == 1
    assert w.review()["counts"]["overdue"] == 1
    inquiry = w.proposal()
    other = w.record(inquiry, [w.outcome(inquiry)])
    assert other["round_id"] == saved["round_id"]
    w.save("outcome.record", patient=w.patient, record_id=confirmed["record_id"],
           record_version=confirmed["version"], expected_version=use["version"],
           values=dict(kind="assessment", result="same", observed_at="2026-12-17T10:30",
                       precision="minute", informant="本人", evidence="合成の再評価", drug_name="合成外用薬X",
                       use_id=use["outcome_id"], item="合成項目", value="合成値"))
    data = w.review()
    assert data["total"] == 2 and data["counts"]["assessed"] == data["counts"]["pending"] == 1
    assert w.review(as_of="2026-12-11")["counts"]["pending"] == 2
    assert w.review(aggregate="1")["total"] == 2
    query = dict(patient=w.patient, revision=data["revision"], detail=saved["round_id"])
    assert w.review(**query)["detail"]["inquiry_id"] == inquiry
    detail = w.review(**query, source="record")["detail"]
    assert detail["record_id"] == confirmed["record_id"] and detail["record_version"] == confirmed["version"]
    assert [e["result"] for e in detail["history"]] == ["used", "same"]
    assert not detail["goals"] and not detail["reasons"]
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_record_intervention_rounds")
