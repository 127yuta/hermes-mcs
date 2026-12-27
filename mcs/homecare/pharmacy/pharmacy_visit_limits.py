"""訪問日の回数・間隔の目安。制度上の算定可否は決めない。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    name: str
    unit: str
    value: int
    coverage: str = ""
    exception: bool = False
    group: str = "pharmacy.monthly"
    # None means the inherited software baseline, not a claimed statutory start date.
    since: str | None = None
    source: str = "まちそいの従来の目安（#646・#442）"

    def evidence(self):
        return {"name": self.name, "unit": self.unit, "value": self.value,
                "since": self.since, "source": self.source}


RULES = (
    Rule("medical_weekly", "week", 1, "medical"),
    Rule("care_six_days", "gap", 6, "care"),
    Rule("six_days", "gap", 6, "office", source="事業所の設定（#679）"),
    Rule("exception", "week", 2, exception=True),
    Rule("monthly", "month", 4),
    Rule("monthly_exception", "month", 8, exception=True),
    Rule("staff_weekly", "staff", 40),
)


def applicable(period, day, *, coverage="", exception=False, group="pharmacy.monthly"):
    """Choose the last effective revision, including a change between gap and weekly checks."""
    units = ("gap", "week") if period == "spacing" else (period,)
    return max((rule for rule in RULES if rule.group == group and rule.unit in units
                and rule.coverage == coverage and rule.exception == exception
                and (rule.since is None or rule.since <= day)), key=lambda rule: rule.since or "")


# A patient's periods are non-overlapping. Read the two facts on the same date as each visit,
# without a query per patient, per day, or per rule.
VISIT_FACTS = """
    (SELECT kind FROM patient_coverages c WHERE c.patient_id=v.patient_id
     AND c.started_on<=v.visit_date AND (c.ended_on='' OR c.ended_on>=v.visit_date)
     ORDER BY c.started_on DESC LIMIT 1) AS coverage_kind,
    EXISTS (SELECT 1 FROM pharmacy_count_exceptions e WHERE e.patient_id=v.patient_id
     AND e.started_on<=v.visit_date AND (e.ended_on='' OR e.ended_on>=v.visit_date)) AS has_exception"""
