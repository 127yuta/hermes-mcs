"""モジュールが宣言した数え方（CountRule）で訪問を数える共通の集計。回数か日数を、患者か職員の週・月ごとに出す。"""
import datetime

import homecare_records as records


def by_period(rule, rows, week_first_day=0):
    """The rows the rule counts, grouped as ``{(subject id, first day of the week or month): rows}`` in order.

    Cancelled visits and, for a staff rule, unassigned ones are left out. ``visit_date`` is the start date, so a
    visit that ends the next day belongs to the day, week and month it starts in."""
    groups = {}
    for row in rows:
        subject = row[f"{rule.subject}_id"]
        if row["kind"] not in rule.kinds or row["status"] == "cancelled" or subject is None:
            continue
        day = row["visit_date"]
        first = (records.month_bounds(day[:7])[0] if rule.period == "month"
                 else records.week_start(datetime.date.fromisoformat(day), week_first_day))
        groups.setdefault((subject, first), []).append(row)
    return dict(sorted(groups.items()))


def tally(rule, rows, *, merge_rounds):
    """One group's number in the rule's unit; ``merge_rounds`` counts the visits of a facility round as one."""
    if rule.unit == "days":
        return len({row["visit_date"] for row in rows})
    return len({("round", row["round_id"]) if merge_rounds and row["round_id"] is not None
                else ("visit", row["visit_id"]) for row in rows})
