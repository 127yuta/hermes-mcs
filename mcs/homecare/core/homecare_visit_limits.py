"""適用開始日つきの訪問上限・間隔ルール表を扱う共通エンジン。制度上の算定可否は決めない。"""
from __future__ import annotations

from dataclasses import dataclass

import homecare_records as records

# ルールの種別（間隔・週・月・職員・日）と数え方の単位（回数・日数、#1187 対応）。
RULE_UNITS = ("gap", "week", "month", "staff", "day")
COUNT_UNITS = ("visits", "days")


@dataclass(frozen=True)
class Rule:
    """適用開始日つきの訪問回数・間隔の目安。算定可否の決定には使わない。"""
    name: str
    unit: str
    value: int
    coverage: str = ""
    exception: bool = False
    group: str = ""
    # None means the inherited software baseline, not a claimed statutory start date.
    since: str | None = None
    source: str = ""
    count_unit: str = "visits"

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name
                or self.unit not in RULE_UNITS
                or type(self.value) is not int or self.value < 1
                or not isinstance(self.coverage, str)
                or type(self.exception) is not bool
                or not isinstance(self.group, str)
                or self.since is not None and not records.calendar_date(self.since)
                or not isinstance(self.source, str)
                or self.count_unit not in COUNT_UNITS):
            raise ValueError("malformed visit limit rule")

    def evidence(self):
        out = {"name": self.name, "unit": self.unit, "value": self.value,
               "since": self.since, "source": self.source}
        if self.count_unit != "visits":
            out["count_unit"] = self.count_unit
        return out


def applicable(rules, period, day, *, coverage="", exception=False, group="", count_unit=None):
    """Choose the last effective revision on ``day``, including a change between gap and weekly checks."""
    units = ("gap", "week") if period == "spacing" else (period,)
    candidates = [
        rule for rule in rules
        if rule.group == group and rule.unit in units
        and rule.coverage == coverage and rule.exception == exception
        and (count_unit is None or rule.count_unit == count_unit)
        and (rule.since is None or rule.since <= day)
    ]
    if not candidates:
        raise ValueError("no_applicable_rule")
    return max(candidates, key=lambda rule: rule.since or "")


def count_for_rule(rule, rows, *, merge_rounds=False):
    """Count ``rows`` in ``rule.count_unit``: distinct visit dates for ``days``, or visits/rounds for ``visits``."""
    if rule.count_unit == "days":
        return len({row["visit_date"] for row in rows})
    return len({("round", row["round_id"]) if merge_rounds and row.get("round_id") is not None
                else ("visit", row["visit_id"]) for row in rows})
