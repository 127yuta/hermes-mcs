"""同じ原文をS4と課題の両方から照合できる合成の閲覧経路。"""
from __future__ import annotations

import homecare_api
from state_review_testkit import REGISTRY, World


class Candidates(World):
    def __init__(self, db):
        super().__init__(db)
        self.reader.patient_posts = self._posts
        self.problem = self.create("合成の課題")

    def _posts(self, patient, pairs=None, *, full=False):
        if not self.available or patient != self.patient or 11 not in self.allowed:
            return {"state": "missing", "posts": []}
        result = {}
        for row in self.posts:
            source = row["source"]
            key = (source["project_id"], source["message_id"])
            if pairs is not None and key not in pairs:
                continue
            binding, digest = source["source_version"].split(":")
            result.setdefault(key, dict(project_id=key[0], message_id=key[1], content_hash=digest, binding=binding,
                                        posted_at_ts=row["recorded_at"], text=""))
            result[key]["text"] += row["text"]
        return {"state": "ok", "posts": list(result.values())}

    def _args(self, actor=None):
        return dict(registry=REGISTRY, allowed=self.allowed, care_events=self.reader,
                    actor_context={"staff_id": actor or self.actor, "auth_method": "session", "resident": True})

    def save(self, op, *, actor=None, **values):
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": actor or self.actor, **values},
                                  **self._args(actor))["record"]

    def create(self, title):
        return self.save("problem.create", patient_id=self.patient,
                         values=dict(title=title, assessment="合成の評価", started_on="2026-01-01",
                                     precision="day", assignee=self.actor))

    def query(self, *, problem=None, kind="post", **params):
        p = problem or self.problem
        return homecare_api.read(self.db, "pharmacy/problem-candidates",
                                 dict(patient=self.patient, problem=p["problem_id"], version=p["version"], kind=kind, **params),
                                 **self._args())

    def timeline(self):
        return homecare_api.read(self.db, "pharmacy/problem", dict(patient=self.patient, id=self.problem["problem_id"]),
                                 **self._args())["items"]

    def choose(self, row, decision, *, problem=None, actor=None):
        p = problem or self.problem
        saved = self.save("problem.decide", actor=actor, patient=self.patient, problem=p["problem_id"], version=p["version"],
                          expected_version=row["version"], decision=decision, kind=row["source"]["kind"], key=row["key"])
        if decision == "adopt":
            p["version"] += 1
        return saved
