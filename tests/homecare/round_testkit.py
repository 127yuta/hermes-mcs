"""受け持ち職員や入力者と実施者を区別した合成の介入回。"""
import homecare_api
import pharmacy_prescriptions as rx
from rx_testkit import line
from wish_testkit import DAY, GoalWorld


class Rounds(GoalWorld):
    def materials(self, ident):
        return self.read("intervention-rounds", inquiry=ident, inquiry_version=2)

    def record(self, ident, uses, *, old=None, supplied=None, **fields):
        data = supplied or self.materials(ident)
        values = dict(state="done", purpose="自己管理の支援", effective_on=DAY, performers=[self.actor],
                      use_ids=[r["outcome_id"] for r in uses])
        if old:
            values["reason"] = "合成の変更"
        values.update(fields)
        return self.save("round.record", patient=self.patient, inquiry=ident, inquiry_version=2,
                         history_version=data["history_version"], expected_version=data["revision"],
                         supersedes=old and old["round_id"], values=values)

    def review(self, *, who=None, **extra):
        params = {"actor": who or self.actor, "from": "2026-12-01", "to": DAY, "as_of": "2026-12-23", **extra}
        return homecare_api.read(self.db, "pharmacy/my-interventions", params, **self._context(who))

    def evaluate(self, ident, use, version, *, result="better", day="2026-12-11", **fields):
        return self.outcome(ident, version, kind="assessment", result=result, use_id=use["outcome_id"],
                            item="準備", value="合成の観察", observed_at=day + "T10:00",
                            prescription=use["prescription_id"], position=use["position"], **fields)

    def four(self):
        rid = rx.create(self.db, {"patient_id": self.patient, "issued_on": DAY,
                                  "lines": [line("合成薬A", days=7), line("合成薬B", days=7)]},
                        actor=self.actor)["prescription_id"]
        first = self.proposal(rid=rid)
        a, b = [self.outcome(first, i, prescription=rid, position=i + 1) for i in range(2)]
        r = self.record(first, [a, b], state="partial")
        goal = self.goal(a)
        self.goal(b, goal="本人が準備する")
        self.report(goal, 0, "patient", "準備しにくい")
        self.evaluate(first, a, 2)
        self.evaluate(first, b, 3, result="worse", day="2026-12-14")
        second = self.proposal()
        c = self.outcome(second)
        self.record(second, [c])
        self.evaluate(second, c, 1, result="uncertain")
        third = self.proposal()
        self.record(third, [self.outcome(third)], closed_on="2026-12-15", effective_on="2026-12-15", closure="hospital")
        fourth = self.proposal()
        self.record(fourth, [self.outcome(fourth)], review_on="2026-12-22")
        return r
