"""旧版の予定と現物記録から、一包化後の変更で見直す範囲だけを返す。"""
from collections import defaultdict
from datetime import date
from operator import itemgetter
from typing import NamedTuple

from homecare_records import calendar_date
from mcs_util import positive
import pharmacy_directions
import pharmacy_expected as expected
from pharmacy_instructions import course_line_keys, positions
from pharmacy_medication_changes import SLOTS
from pharmacy_state_comparisons import unobserved

_edition = itemgetter("prescription_id", "version")


class Reference(NamedTuple):
    change: tuple[int, int]
    origin: tuple[int, int]
    observation: tuple[int, int]
    moment: tuple[str | None, str]
    place: tuple[str, str]


def _changes(old, change):
    retained = None
    for item in change.get("medication_changes", ()):
        prior = item.get("previous") or {}
        number = prior.get("position")
        if not positive(number) or item["relation"] not in ("stop", "hold", "replace", "switch", "total", "unknown"):
            continue
        local = prior.keys() == {"position"}
        source = _edition(change) if local else (prior.get("prescription_id"), prior.get("version"))
        if source == _edition(old):
            yield number, item
        elif local and source[0] == old["prescription_id"] and source[1] > old["version"]:
            if retained is None:
                original = {key: n for n, key in enumerate(course_line_keys(old["lines"]), 1)}
                retained = {n: original.get(key) for n, key in enumerate(course_line_keys(change.get("lines", ())), 1)}
            yield retained.get(number), item


def _spans(old, number, slot, start, end):
    """同じ服用時点の指示を個別に照合し、指示の合間を旧行の期間で埋めない。"""
    line = old["lines"][number - 1] if positive(number) and number <= len(old["lines"]) else None
    slots = expected.line_timings(line) if line else []
    if slots and slot not in slots:
        return
    if not line or not start or not end:
        yield start, end, False
        return
    rules = [r for r in expected.line_schedules(old.get("instructions"), number, line.get("rp_no"))
             if r["status"] not in ("none", "not_applicable") and slot in (r.get("timings") or SLOTS)]
    for rule in rules or [{}]:
        course = dict(line, schedule_instructions=[dict(rule, timings=[])] if rule else [])
        period, boundary = expected.course_bounds(course, old["issued_on"])
        first, last = rule.get("starts_on", line["started_on"]), rule.get("ends_on", line["ended_on"])
        if not period.get("start_substituted") and period["mark"] != "point":
            first = period.get("start", None if rule.get("status") == "confirmed" else first)
            last = boundary.isoformat() if boundary else last
        lower, upper = max(start, first or start), min(end, last or end)
        if lower <= upper:
            daily = (period["mark"] == "period" and not period.get("start_substituted") and not period.get("non_daily")
                     and slot in slots and not old.get("unreadable_targets") and line["line_kind"] == "regular"
                     and not any(pharmacy_directions.spacing(line)))
            yield lower, upper, daily


def _days(old, number, item, row):
    """服用時点ごとに対象日を絞り、日付不明にまとめる前に未確認の重なりを反映する。"""
    dates, pending = set(), []
    for slot in item.get("timings") or SLOTS:
        if row["timing"] not in (slot, "unknown"):
            continue
        for start, end, daily in _spans(old, number, slot, row["starts_on"], row["ends_on"]):
            if not all(map(calendar_date, (start, end, item.get("starts_on")))):
                yield None, False
                return
            first, last = max(start, item["starts_on"]), min(end, item.get("ends_on", end))
            rank = SLOTS.index(slot)
            skip_first = first == item["starts_on"] and rank < SLOTS.index(item.get("first_timing", SLOTS[0]))
            skip_last = last == item.get("ends_on") and rank > SLOTS.index(item.get("last_timing", SLOTS[-1]))
            span = range(date.fromisoformat(first).toordinal() + skip_first, date.fromisoformat(last).toordinal() + 1 - skip_last)
            if daily and slot == row["timing"]:
                dates.update(span)
            elif span:
                pending.append(span)
    for day in dates:
        yield date.fromordinal(day).isoformat(), not any(day in span for span in pending)
    for span in pending:
        if not all(day in dates for day in span):
            yield date.fromordinal(span.start).isoformat() if len(span) == 1 else None, False


def _companions(old, changed, affected, day, slot, reasons):
    groups = old["prep_groups"]
    excluded = {n for n, line in enumerate(old["lines"], 1) if line.get("pack_exclusion")}
    applicable = [g for g in groups if not g["timings"] or slot in g["timings"]]
    excluded.update(n for g in applicable if g["kind"] == "separate" for n in g["positions"])
    packs = [set(g["positions"]) for g in applicable if g["kind"] == "one_pack"]
    for rule in old.get("instructions", ()):
        if (rule["kind"] != "packing" or rule["status"] in ("none", "not_applicable")
                or rule.get("timings") and slot not in rule["timings"]
                or not rule.get("starts_on", day) <= day <= rule.get("ends_on", day)):
            continue
        selected = positions(rule["targets"], old["lines"], groups)
        if rule["status"] != "confirmed" and any(pack & changed and pack & selected for pack in packs):
            reasons.add("pack_unknown")
        if rule["status"] != "confirmed" or rule["value"]["method"] in ("separate", "excluded"):
            excluded.update(selected)
    active = changed - excluded
    members = set().union(*(pack for pack in packs if pack & active)) - excluded
    if changed - members:
        reasons.add("pack_unknown")
    return {n: all(daily for _, _, daily in spans) for n in members - affected
            if (spans := list(_spans(old, n, slot, day, day)))}


def _binding(old, row, number):
    """Group and change numbers are ordinals. Only the stored position identifies an observation target."""
    targets = [t for t in row["targets"] if t.get("prescription_id") == old["prescription_id"]]
    if not targets:
        return False if any(t.get("prescription_id") for t in row["targets"]) else None
    keys = old.get("instruction_positions", [line.get("position") for line in old["lines"]])
    if (not isinstance(keys, list) or len(keys) != len(old["lines"]) or number is None or number > len(keys)
            or not all(map(positive, keys)) or keys != sorted(set(keys))):
        return None
    unknown = False
    for target in targets:
        if target.get("prescription_version") != old["version"] or target.get("position") not in keys:
            unknown = True
        elif target["position"] == keys[number - 1]:
            if ("instruction_version" in target and "instruction_version" in old
                    and target["instruction_version"] != old["instruction_version"]):
                return None
            return True
    return None if unknown else False


def _review(old, row, ref, by_moment, handling, historical):
    day, slot = ref.moment
    changed, pending, reasons = set(), set(), set()
    for number, item, daily in by_moment[ref.moment]:
        bound = _binding(old, row, number)
        if bound is False:
            continue
        if not bound:
            reasons.add("target_unknown")
        elif not daily or not day:
            reasons.add("schedule_unknown")
        uncertain = item["confirmation"] != "confirmed" or item["relation"] == "unknown"
        if uncertain:
            reasons.add("change_unknown")
        (changed if bound and daily and day and not uncertain else pending).add(number)
    if not changed and not pending:
        return None
    changed -= pending
    place = row["place"].strip().casefold()
    checks = {"date_unknown": not row["starts_on"] or not row["ends_on"], "timing_unknown": slot not in SLOTS,
              "place_unknown": unobserved(place) or place in ("不詳", "場所不明", "確認できず", "?", "？"),
              "not_witnessed": row["source"] != "direct" or not row["witnessed"], "basis": row["stale"],
              row["result"]: row["result"] != "set"}
    reasons.update(reason for reason, applies in checks.items() if applies)
    historical = historical or not row["current"]
    observed = not historical and not reasons
    affected = {n for n, _, _ in by_moment[ref.moment]}
    undated = {n for n, item, _ in by_moment.get((None, slot), ()) if n is None or not item.get("starts_on")}
    candidates = _companions(old, changed, affected, day, slot, reasons) if changed else {}
    if day and undated & (changed | pending | candidates.keys()):
        reasons.add("change_unknown")
    if changed and None in affected | undated:
        reasons.add("target_unknown")
        candidates.clear()
    if not all(candidates.values()):
        reasons.add("schedule_unknown")
    companions = {n for n, daily in candidates.items() if daily and n not in undated}
    facts = {k: handling[k] for k in ("collection", "removed", "repacked", "reset", "taken") if k in handling}
    collection = facts.get("collection")
    if collection != "collected":
        reasons.add(collection if collection in ("partial", "uncollected") else "collection_unknown")
    if facts.get("repacked") and facts.get("reset") is not True:
        reasons.add("not_reset" if facts.get("reset") is False else "reset_unknown")

    def drugs(numbers):
        return [{"position": n, "drug_name": old["lines"][n - 1]["drug_name"]}
                for n in sorted(filter(positive, numbers)) if n <= len(old["lines"])]

    group = "history" if historical else "unknown" if reasons else "review"
    return dict(reference=ref, group=group, reasons=sorted(reasons), changed=drugs(changed), pending=drugs(pending),
                planned_companions=drugs(companions), observed_set=observed, handling=facts,
                **{k: row[k] for k in ("starts_on", "ends_on", "source", "result", "witnessed", "stale", "current")})


def review_scope(old, changes, observations, *, handling=None):
    """指定された各版を独立に照合する。訂正・取消・後着の記録で過去の参照を書き換えない。"""
    patient = old["patient_id"]
    rows = [row for row in observations if row["patient_id"] == patient]
    editions = {_edition(rx): rx for rx in changes if rx["patient_id"] == patient and rx.get("void_kind") != "wrong_patient"}
    if old.get("void_kind") == "wrong_patient":
        return []
    result = {}
    for (key, version), change in editions.items():
        historical = (change.get("voided_at") is not None or old.get("voided_at") is not None
                      or any(other == key and newer > version for other, newer in editions))
        items = list(_changes(old, change))
        for row in rows:
            by_moment = defaultdict(list)
            for number, item in items:
                for day, daily in _days(old, number, item, row):
                    by_moment[day, row["timing"]].append((number, item, daily))
            for moment in by_moment:
                ref = Reference(_edition(change), _edition(old), (row["observation_id"], row["version"]),
                                moment, (row["place_kind"], row["place"]))
                if ref not in result:
                    result[ref] = _review(old, row, ref, by_moment, (handling or {}).get(ref, {}), historical)

    def order(ref):
        day, slot = ref.moment
        return ref.change, ref.place, day or "", (*SLOTS, "unknown").index(slot), ref.observation

    return [result[ref] for ref in sorted(result, key=order) if result[ref]]
