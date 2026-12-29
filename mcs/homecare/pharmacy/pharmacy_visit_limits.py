"""訪問日の回数・間隔の目安。制度上の算定可否は決めない。"""
from __future__ import annotations

from dataclasses import dataclass

import homecare_visit_limits as visit_limits

_DEFAULT_GROUP = "pharmacy.monthly"
_DEFAULT_SOURCE = "まちそいの従来の目安（#646・#442）"


@dataclass(frozen=True)
class Rule(visit_limits.Rule):
    group: str = _DEFAULT_GROUP
    source: str = _DEFAULT_SOURCE


RULES = (
    Rule("medical_weekly", "week", 1, "medical"),
    Rule("care_six_days", "gap", 6, "care"),
    Rule("six_days", "gap", 6, "office", source="事業所の設定（#679）"),
    Rule("exception", "week", 2, exception=True),
    Rule("monthly", "month", 4),
    Rule("monthly_exception", "month", 8, exception=True),
    Rule("staff_weekly", "staff", 40),
)


def applicable(period, day, *, coverage="", exception=False, group=_DEFAULT_GROUP):
    """Choose the last effective revision, including a change between gap and weekly checks."""
    return visit_limits.applicable(RULES, period, day, coverage=coverage, exception=exception, group=group)


# A patient's periods are non-overlapping. Read the two facts on the same date as each visit,
# without a query per patient, per day, or per rule.
VISIT_FACTS = """
    (SELECT kind FROM patient_coverages c WHERE c.patient_id=v.patient_id
     AND c.started_on<=v.visit_date AND (c.ended_on='' OR c.ended_on>=v.visit_date)
     ORDER BY c.started_on DESC LIMIT 1) AS coverage_kind,
    EXISTS (SELECT 1 FROM pharmacy_count_exceptions e WHERE e.patient_id=v.patient_id
     AND e.started_on<=v.visit_date AND (e.ended_on='' OR e.ended_on>=v.visit_date)) AS has_exception"""
