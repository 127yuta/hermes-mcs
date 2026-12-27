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
