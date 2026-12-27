"""希望、目標、介入の結合試験で同じ合成患者と署名済みの読み書きを使う。"""
from __future__ import annotations

import homecare_api
import homecare_memos
import homecare_testkit as kit
import pharmacy_hearings

DAY = "2026-12-10"


class World:
    def __init__(self, db):
        self.db = db
        self.actor, self.patient = kit.staff_and_patient(db)
        kit.links.link(db, self.patient, 11, actor=self.actor)
        self.allowed = {11}

    def _context(self, who):
        return {"registry": kit.REGISTRY, "allowed": self.allowed,
                "actor_context": {"staff_id": who or self.actor, "auth_method": "session", "resident": True}}

    def read(self, route="wishes", *, who=None, **params):
        return homecare_api.read(self.db, "pharmacy/" + route, {"patient": self.patient, **params}, **self._context(who))

    def save(self, op, *, who=None, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": who or self.actor, **body},
                                  **self._context(who))["record"]

    def hear(self, words, *, speaker="patient", name="", subject="patient", reported=False, **fields):
        visit = kit.visits.create(self.db, kit.REGISTRY, {"patient_id": self.patient, "kind": "pharmacy.home_visit",
                                  "visit_date": DAY, "status": "done", "staff_id": self.actor}, actor=self.actor)
        homecare_memos.add(self.db, visit["visit_id"], words, actor=self.actor)
        material = self.read("hearings", visit=visit["visit_id"], sources="1")
        original, = material["sources"]
        fact = {key: original[key] for key in pharmacy_hearings.ORIGIN}
        fact.update(start=0, end=len(words), speaker=speaker, speaker_name=name, subject=subject, kind="statement",
                    subject_name=name if subject == "family" else "", certainty="reported" if reported else "direct",
                    observed_on=DAY, purposes=["profile", "plan", "doctor", "organize"])
        fact.update(fields)
        result = self.save("hearing.save", patient=self.patient, visit=visit["visit_id"],
                           expected_visit_version=material["visit"]["version"], facts=[fact])
        return result["fact_ids"][0]

    def wish(self, fact_id, previous=None, *, revision=None, **values):
        if fact_id:
            values.update(fact_id=fact_id, fact_version=1)
        if previous:
            values["reason"] = "合成の再確認"
        return self.save("wish.record", patient=self.patient, expected_version=self.read()["revision"] if revision is None else revision,
                         supersedes=previous, values={"response": "stated", **values})["wish_id"]


class GoalWorld(World):
    def __init__(self, db):
        super().__init__(db)
        self.wish_id = self.wish(self.hear("自分で服薬したい"), sharing="internal", purposes=["plan"])
        self.problem = self.save("problem.create", patient_id=self.patient, values={
            "title": "合成の服薬管理", "assessment": "合成の課題", "assignee": self.actor, "precision": "unknown"})
        draft = self.save("care-plan.create", values={"patient_id": self.patient, "policy": "自己管理の継続"})
        self.plan = self.save("care-plan.confirm", patient=self.patient, id=draft["plan_id"], expected_version=draft["version"])
        self.revision = self.read("care-plan-revisions", id=self.plan["plan_id"])["revisions"][0]
        self.scope = {"problem": self.problem["problem_id"], "version": self.problem["version"]}

    def proposal(self, *, rid=None):
        ident = self.save("inquiry.save", values={
            "patient_id": self.patient, "prescription_id": rid, "kind": "proposal", "category": "support",
            "target_drug": "合成薬A", "content": "自己管理の支援", "rationale": "合成の希望",
            "channel": "phone", "to_whom": "合成医"})["inquiry_id"]
        self.save("inquiry.send", id=ident, expected_version=1, sent_at=DAY + "T09:00")
        return ident

    def outcome(self, ident, version=0, *, prescription=None, **values):
        data = dict(kind="use", result="used", informant="本人", source_kind="direct", precision="minute",
                    observed_at=DAY + "T10:30", evidence="合成の実施確認", prescription_id=prescription)
        data.update(values)
        return self.save("outcome.record", patient=self.patient, id=ident, expected_version=version, inquiry_version=2,
                         target_version=1 if prescription else None, reflection_version=None, values=data)

    def goals(self, **params):
        return self.read("wish-goals", **(params or self.scope))

    def goal(self, use=None, *, old=None, **values):
        fields = dict(wish_id=self.wish_id, wish_version=1, problem_id=self.problem["problem_id"],
                      problem_version=self.problem["version"], revision_id=self.revision["revision_id"],
                      plan_version=self.revision["version"], goal="自分で薬を準備する", review_on="2026-12-24")
        if use:
            fields.update(use_id=use["outcome_id"], use_version=use["version"])
        if old:
            fields.update(reason="合成の訂正")
        fields.update(values)
        return self.save("goal.record", patient=self.patient, expected_version=self.goals()["revision"],
                         supersedes=old, values=fields)["goal_id"]

    def report(self, goal, version, source, text, **extra):
        return self.save("goal.report", patient=self.patient, goal_id=goal, goal_version=1, expected_version=version,
                         values=dict(respondent=source, words=text, observed_on="2026-12-11", **extra))
