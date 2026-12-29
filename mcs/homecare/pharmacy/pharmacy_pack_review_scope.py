"""旧版の予定と現物記録から、一包化後の変更で見直す範囲だけを返す。"""
from collections import defaultdict
from datetime import date
from typing import NamedTuple

from homecare_records import calendar_date
from mcs_util import positive
import pharmacy_directions
import pharmacy_expected as expected
from pharmacy_instructions import positions
from pharmacy_medication_changes import SLOTS
from pharmacy_state_comparisons import unobserved


class Reference(NamedTuple):
    change: tuple[int, int]
    origin: tuple[int, int]
    observation: tuple[int, int]
    moment: tuple[str | None, str]
    place: tuple[str, str]


def _edition(rx):
    return rx["prescription_id"], rx["version"]


def _changes(old, change):
    for item in change.get("medication_changes", ()):
        prior = item.get("previous")
        if not prior or not positive(prior.get("position")):
            continue
        if item["relation"] not in ("stop", "hold", "replace", "switch", "total", "unknown"):
            continue
        # A position by itself refers to the same input, never to an earlier edition.
        source = _edition(change) if prior.keys() == {"position"} else (prior.get("prescription_id"), prior.get("version"))
        if source == _edition(old):
            yield prior["position"], item


def _moments(item, row, span):
    slot = row["timing"]
    if span is False or slot != "unknown" and slot not in (item.get("timings") or SLOTS):
        return
    start, end = row["starts_on"], row["ends_on"]
    if not all(map(calendar_date, (start, end, item.get("starts_on")))):
        yield None, slot
        return
    first = max(start, item["starts_on"])
    last = min(end, item.get("ends_on", end))
    if span:
        first, last = max(first, span[0]), min(last, span[1])
    lower, upper = date.fromisoformat(first).toordinal(), date.fromisoformat(last).toordinal()
    if slot in SLOTS:
        rank = SLOTS.index(slot)
        if first == item["starts_on"] and rank < SLOTS.index(item.get("first_timing", SLOTS[0])):
            lower += 1
        if last == item.get("ends_on") and rank > SLOTS.index(item.get("last_timing", SLOTS[-1])):
            upper -= 1
    if lower > upper:
        return
    if span is None:
        yield date.fromordinal(lower).isoformat() if lower == upper else None, slot
        return
    for ordinal in range(lower, upper + 1):
        yield date.fromordinal(ordinal).isoformat(), slot


def _span(old, number, slot):
    """False excludes a different timing. None keeps an unresolved course without inventing daily doses."""
    if not positive(number) or number > len(old["lines"]):
        return None
    line = old["lines"][number - 1]
    slots = expected.line_timings(line) if line.get("timings") else ()
    if slots and slot in SLOTS and slot not in slots:
        return False
    if (slot not in SLOTS or not slots or old.get("unreadable_targets")
            or line["line_kind"] != "regular" or any(pharmacy_directions.spacing(line))):
        return None
    rules = [dict(rule, timings=[]) for rule in expected.line_schedules(old.get("instructions"), number, line.get("rp_no"))
             if not rule.get("timings") or slot in rule["timings"]]
    period = expected.line_period(dict(line, schedule_instructions=rules), old["issued_on"])
    if period["mark"] != "period" or period.get("start_substituted") or period.get("non_daily"):
        return None
    return period["start"], period["end"].isoformat()


def _companions(old, changed, affected, day, slot, reasons):
    groups = old["prep_groups"]
    excluded = {n for n, line in enumerate(old["lines"], 1) if line.get("pack_exclusion")}
    packs = []
    for group in groups:
        if group["timings"] and slot not in group["timings"]:
            continue
        if group["kind"] == "separate":
            excluded.update(group["positions"])
        elif group["kind"] == "one_pack":
            packs.append(set(group["positions"]))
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
    members = set()
    for pack in packs:
        if (pack - excluded) & changed:
            members.update(pack - excluded)
    if changed - members:
        reasons.add("pack_unknown")
    for number in sorted(members - affected):
        span = _span(old, number, slot)
        if span and span[0] <= day <= span[1]:
            yield number
        elif span is None:
            reasons.add("schedule_unknown")


def _binding(old, row, number):
    """Group and change numbers are ordinals. Only the stored position identifies an observation target."""
    targets = [t for t in row["targets"] if t.get("prescription_id") == old["prescription_id"]]
    if not targets:
        return False if any(t.get("prescription_id") for t in row["targets"]) else None
    keys = old.get("instruction_positions", [line.get("position") for line in old["lines"]])
    if (not isinstance(keys, list) or len(keys) != len(old["lines"]) or number > len(keys)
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


def _review(old, row, ref, candidates, handling, historical):
    day, slot = ref.moment
    changed, pending, reasons = set(), set(), set()
    for number, item, span in candidates:
        bound = _binding(old, row, number)
        if bound is False:
            continue
        if not bound:
            reasons.add("target_unknown")
        elif not span or not day:
            reasons.add("schedule_unknown")
        if item["confirmation"] != "confirmed" or item["relation"] == "unknown":
            reasons.add("change_unknown")
            pending.add(number)
        elif bound and span and day:
            changed.add(number)
        else:
            pending.add(number)
    if not changed and not pending:
        return None
    changed -= pending
    if not row["starts_on"] or not row["ends_on"]:
        reasons.add("date_unknown")
    if slot not in SLOTS:
        reasons.add("timing_unknown")
    place = row["place"].strip().casefold()
    if unobserved(place) or place in ("不詳", "場所不明", "確認できず", "?", "？"):
        reasons.add("place_unknown")
    if row["result"] != "set":
        reasons.add(row["result"])
    if row["source"] != "direct" or not row["witnessed"]:
        reasons.add("not_witnessed")
    if row["stale"]:
        reasons.add("basis")
    historical = historical or not row["current"]
    observed = not historical and not reasons
    companions = list(_companions(old, changed, {n for n, _, _ in candidates}, day, slot, reasons)) if changed else []
    facts = {k: handling[k] for k in ("collection", "removed", "repacked", "reset", "taken") if k in handling}
    if facts.get("collection") in ("partial", "uncollected"):
        reasons.add(facts["collection"])
    elif facts.get("collection") != "collected":
        reasons.add("collection_unknown")
    if facts.get("repacked") and facts.get("reset") is not True:
        reasons.add("not_reset" if facts.get("reset") is False else "reset_unknown")

    def drugs(numbers):
        return [{"position": n, "drug_name": old["lines"][n - 1]["drug_name"]} for n in sorted(numbers)
                if positive(n) and n <= len(old["lines"])]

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
                span = _span(old, number, row["timing"])
                for moment in _moments(item, row, span):
                    by_moment[moment].append((number, item, span))
            for moment, candidates in by_moment.items():
                ref = Reference(_edition(change), _edition(old), (row["observation_id"], row["version"]),
                                moment, (row["place_kind"], row["place"]))
                if ref not in result:
                    result[ref] = _review(old, row, ref, candidates, (handling or {}).get(ref, {}), historical)

    def order(ref):
        day, slot = ref.moment
        return ref.change, ref.place, day or "", (*SLOTS, "unknown").index(slot), ref.observation

    return [result[ref] for ref in sorted(result, key=order) if result[ref]]
