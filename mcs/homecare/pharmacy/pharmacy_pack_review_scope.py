"""旧版の予定と現物記録から、一包化後の変更で見直す範囲だけを返す。"""
from datetime import date
from functools import lru_cache
from itertools import pairwise
from operator import itemgetter
from typing import NamedTuple

from homecare_records import calendar_date
from mcs_util import positive
import pharmacy_directions
import pharmacy_expected as expected
from pharmacy_instructions import course_line_keys, positions
from pharmacy_medication_changes import SLOTS, product
from pharmacy_packet_calendar import checked_course, dose_calendar
from pharmacy_state_comparisons import unobserved

_edition = itemgetter("prescription_id", "version")
_SLOT_ORDER = (*SLOTS, "prn", "unknown")
_CHANGE_RELS = ("stop", "hold", "replace", "switch", "total", "unknown", "resume")
Reference = NamedTuple("Reference", [("change", tuple[int, int]), ("origin", tuple[int, int]),
                                     ("observation", tuple[int, int]), ("moment", tuple[str | None, str]),
                                     ("place", tuple[str, str])])


def _same_product(a, b):
    pa, pb = product(a), product(b)
    return pa == pb if pa and pb else bool(a.get("drug_name") and a.get("drug_name") == b.get("drug_name"))


def _refers_to(old, change, source):
    """旧指示の参照が old の行を指すか。別の処方からの参照は、同じ指示と確かめた版にも当てる。"""
    return source == _edition(old) or (change["prescription_id"] != old["prescription_id"]
                                       and source[0] == old["prescription_id"]
                                       and source[1] in old.get("_same_instruction_versions", ()))


def _changes(old, change):
    retained, active, resumes = None, [], []
    for item in change.get("medication_changes", ()):
        rel, prior = item["relation"], item.get("previous") or {}
        if rel not in _CHANGE_RELS:
            continue
        number = prior.get("position")
        if not positive(number):
            if rel == "unknown" and change["prescription_id"] == old["prescription_id"] and change["version"] >= old["version"]:
                active.append((None, item))
            continue
        local = prior.keys() == {"position"}
        source = _edition(change) if local else (prior.get("prescription_id"), prior.get("version"))
        entry = (number, item) if _refers_to(old, change, source) else None
        if entry is None and local and source[0] == old["prescription_id"] and source[1] > old["version"]:
            if retained is None:
                original = {key: n for n, key in enumerate(course_line_keys(old["lines"]), 1)}
                retained = {n: original.get(key) for n, key in enumerate(course_line_keys(change.get("lines", ())), 1)}
            resolved = retained.get(number)
            if number in retained and resolved is None and not item.get("timings"):
                new_line = change["lines"][number - 1]
                cands = [line for line in old["lines"] if _same_product(line, new_line)]
                if (new_slots := expected.line_timings(new_line)) and cands and all(expected.line_timings(c) for c in cands):
                    slots = set(new_slots).union(*(expected.line_timings(c) for c in cands))
                    item = dict(item, timings=[s for s in SLOTS if s in slots])
            entry = (resolved, item)
        elif (entry is None and not local and source[0] == old["prescription_id"] and positive(source[1])
              and source[1] != old["version"]
              and (change["prescription_id"] != old["prescription_id"] or change["version"] >= old["version"])):
            entry = (None, item)
        if entry is not None:
            (resumes if rel == "resume" else active).append(entry)
    return active, resumes


def _readable_schedule(old, number, slot, slots):
    """変更薬にも同包薬にも、調剤時の版で同じ時点と日程の確認を求める。"""
    line = old["lines"][number - 1]
    return (slot in slots and not old.get("unreadable_targets") and line["line_kind"] == "regular"
            and number not in old["_unverified_schedules"] and not any(pharmacy_directions.spacing(line)))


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
                     and _readable_schedule(old, number, slot, slots))
            yield lower, upper, daily


def timing_span(start, end, item, rank):
    """両方の期間に含まれ、初回と最終の時点を満たす日を通日で返す。"""
    first, last = max(start, item.get("starts_on") or start), min(end, item.get("ends_on") or end)
    skip_first = (rank is not None and first == item.get("starts_on")
                  and rank < SLOTS.index(item.get("first_timing") or SLOTS[0]))
    skip_last = (rank is not None and last == item.get("ends_on")
                 and rank > SLOTS.index(item.get("last_timing") or SLOTS[-1]))
    return range(date.fromisoformat(first).toordinal() + skip_first, date.fromisoformat(last).toordinal() + 1 - skip_last)


def _emit_span(start, end, item, daily, rank=None):
    if not all(map(calendar_date, (start, end, item.get("starts_on")))):
        yield (), False, False
        return
    if span := timing_span(start, end, item, rank):
        yield span, daily, False
    if item["relation"] in ("hold", "replace") and item.get("ends_on") and end >= item["ends_on"]:
        after = max(start, item["ends_on"])
        skip = after == item["ends_on"] and (rank is None or rank <= SLOTS.index(item.get("last_timing", SLOTS[-1])))
        if tail := range(date.fromisoformat(after).toordinal() + skip, date.fromisoformat(end).toordinal() + 1):
            yield tail, daily, True


def _ranges(old, number, item, row):
    if row["timing"] == "prn":
        line = old["lines"][number - 1] if positive(number) and number <= len(old["lines"]) else None
        start = max(row["starts_on"], line["started_on"]) if line and line.get("started_on") and row["starts_on"] else row["starts_on"]
        end = min(row["ends_on"], line["ended_on"]) if line and line.get("ended_on") and row["ends_on"] else row["ends_on"]
        if not start or not end or start <= end:
            yield from _emit_span(start, end, item, False)
        return
    for slot in item.get("timings") or SLOTS:
        if row["timing"] not in (slot, "unknown"):
            continue
        rank = SLOTS.index(slot)
        for start, end, daily in _spans(old, number, slot, row["starts_on"], row["ends_on"]):
            yield from _emit_span(start, end, item, daily and slot == row["timing"], rank)
            if not all(map(calendar_date, (start, end, item.get("starts_on")))):
                return


def _group_context(old, slot):
    groups = old["prep_groups"]
    excluded = {n for n, line in enumerate(old["lines"], 1) if line.get("pack_exclusion")}
    applicable = [g for g in groups if not g["timings"] or slot in g["timings"]]
    excluded.update(n for g in applicable if g["kind"] == "separate" for n in g["positions"])
    packs = [set(g["positions"]) for g in applicable if g["kind"] == "one_pack"]
    return packs, excluded


def _pack_context(old, day, slot):
    groups = old["prep_groups"]
    packs, excluded = _group_context(old, slot)
    uncertain = []
    for rule in old.get("instructions", ()):
        if (rule["kind"] != "packing" or rule["status"] in ("none", "not_applicable")
                or rule.get("timings") and slot not in rule["timings"]
                or not rule.get("starts_on", day) <= day <= rule.get("ends_on", day)):
            continue
        selected = positions(rule["targets"], old["lines"], groups)
        if rule["status"] != "confirmed":
            uncertain.append(selected)
        elif rule["value"]["method"] in ("separate", "excluded"):
            excluded.update(selected)
    return packs, excluded, uncertain


def _companion_periods(old, number, slot):
    """指示ごとの期間を先に求める。指示の空白を薬品行の期間で埋めない。"""
    if not positive(number) or number > len(old["lines"]):
        yield None, None, None
        return
    line = old["lines"][number - 1]
    slots = expected.line_timings(line)
    if slots and slot not in slots:
        return
    readable = _readable_schedule(old, number, slot, slots)
    # 時点が未入力でも、夕だけの指示を朝の包へ広げない。包の時点は指示を絞るためだけに使う。
    for timing, pending, rules in expected.timing_schedules(old, number, slots or [slot]):
        if timing and timing != slot:
            continue
        for first, last in pending:
            yield first or line.get("started_on"), last or line.get("ended_on"), None
        # 未確認の例外だけなら、該当する日以外には薬品行の日程が残る。
        for rule in rules or (None,):
            selected = (rule,) if rule else ()
            bounds = expected.timing_bounds(line, old["issued_on"], slots, selected)
            period = expected.TimingPeriod(timing, *bounds, (), selected)
            active = dose_calendar(period, line, slots) if readable else None
            if active is not None:
                yield period.start, period.end, active
                continue
            # 服用日は未確認でも、指示の暦日数や段階の終端は照合できる。
            # 薬品行の日数から仮に求めた終了日で、指示の期間を打ち切らない。
            if rule:
                first, last, _ = expected.schedule_interval(
                    line, old["issued_on"], rule, fallback_start=line.get("started_on"))
            else:
                first, last = period.start, period.end
            yield first or line.get("started_on"), last or line.get("ended_on"), None


def _companions(old, changed, affected, day, slot, reasons, calendar_for):
    packs, excluded, uncertain = _pack_context(old, day, slot)
    if any(pack & changed and pack & selected for selected in uncertain for pack in packs):
        reasons.add("pack_unknown")
    excluded.update(n for selected in uncertain for n in selected)
    active = changed - excluded
    members = set().union(*(pack for pack in packs if pack & active)) - excluded
    if changed - members:
        reasons.add("pack_unknown")
    candidates = {}
    for n in members - affected:
        matches = [active for start, end, active in calendar_for(n, slot)
                   if not day or ((not start or start <= day) and (not end or day <= end))]
        if not matches:
            continue
        if not day or len(matches) != 1 or matches[0] is None:
            candidates[n] = False
        elif matches[0](day):
            candidates[n] = True
    return candidates


def _position_numbers(old, refs):
    """処方版・指示版まで一致した行だけを、旧版の表示順へ戻す。"""
    keys = stored_positions(old)
    if not keys:
        return set()
    version = old.get("instruction_version")
    found = set()
    for ref in refs:
        if (ref.get("prescription_id") != old["prescription_id"] or ref.get("prescription_version") != old["version"]
                or not positive(ref.get("position")) or ref["position"] not in keys
                or ("instruction_version" in old and ref.get("instruction_version", version) != version)):
            continue
        found.add(keys.index(ref["position"]) + 1)
    return found


def _unverified_ranges(old, row, number, anchor, span, slot):
    """包の内訳・包装指示が変わる日だけで区切る。日付不明の観察でも全日を展開しない。"""
    if not span:
        return
    packet = row.get("packet")
    if (not isinstance(packet, dict) or anchor not in _position_numbers(old, packet.get("members") or ())
            or not all(calendar_date(packet.get(k)) for k in ("starts_on", "ends_on"))):
        packet = None
    bounds = {span.start, span.stop}
    for record in [packet, *(r for r in old.get("instructions", ()) if r["kind"] == "packing")]:
        if not record:
            continue
        for field, offset in (("starts_on", 0), ("ends_on", 1)):
            if calendar_date(value := record.get(field)):
                boundary = date.fromisoformat(value).toordinal() + offset
                if boundary in span:
                    bounds.add(boundary)
    for start, end in pairwise(sorted(bounds)):
        day = date.fromordinal(start).isoformat()
        if packet and packet["starts_on"] <= day <= packet["ends_on"]:
            continue
        _, excluded, _ = _pack_context(old, day, slot)
        if number not in excluded and anchor not in excluded:
            yield range(start, end)


def _shared_spans(old, number, slot, observed, start, end):
    packs, excluded = _group_context(old, slot)
    anchors = set().union(*(pack & observed for pack in packs if number in pack)) - excluded
    if not anchors or number in excluded:
        return
    for first, last, daily in _spans(old, number, slot, start, end):
        for anchor in anchors:
            for lower, upper, peer_daily in _spans(old, anchor, slot, first, last):
                yield anchor, lower, upper, daily and peer_daily


def _peer_periods(old, number, item, row):
    """同包予定の別の行しか見ていなければ、重なる範囲だけを対象未確認に残す。"""
    if row["result"] != "set" or not positive(number) or number > len(old["lines"]):
        return
    observed = _position_numbers(old, row["targets"])
    if not observed:
        return
    dated = row["starts_on"] and row["ends_on"] and item.get("starts_on")
    start, end = row["starts_on"] or date.min.isoformat(), row["ends_on"] or date.max.isoformat()
    change = item if item.get("starts_on") else dict(item, starts_on=date.min.isoformat())
    for slot in item.get("timings") or SLOTS:
        if row["timing"] not in (slot, "unknown"):
            continue
        for anchor, first, last, daily in _shared_spans(old, number, slot, observed, start, end):
            known = daily and row["timing"] == slot
            for span, certain, tail in _emit_span(first, last, change, known, SLOTS.index(slot)):
                for days in _unverified_ranges(old, row, number, anchor, span, slot):
                    yield days if dated else (), (number, item, None, bool(dated and certain), tail)


def _periods(old, items, row):
    for number, item in items:
        bound = _binding(old, row, number)
        for span, daily, tail in _ranges(old, number, item, row):
            yield span, (number, item, bound, daily, tail)
        if bound is False:
            yield from _peer_periods(old, number, item, row)


def stored_positions(old):
    """欠番のまま照合する。位置が一部しか判らないときは裏付けた行だけを残す。"""
    keys = old.get("_packet_positions", old.get("instruction_positions", [line.get("position") for line in old["lines"]]))
    if not isinstance(keys, list) or len(keys) != len(old["lines"]):
        return []
    known = [key for key in keys if key is not None or "_packet_positions" not in old]
    if not all(map(positive, known)) or known != sorted(set(known)):
        return []
    return keys


def _binding(old, row, number):
    """Group and change numbers are ordinals. Only the stored position identifies an observation target."""
    unmapped = any(not t.get("prescription_id") for t in row["targets"])
    targets = [t for t in row["targets"] if t.get("prescription_id") == old["prescription_id"]]
    if not targets:
        return False if row["targets"] and not unmapped else None
    keys = stored_positions(old)
    if not positive(number) or number > len(keys):
        return None
    valid = [t for t in targets if t.get("prescription_version") == old["version"] and positive(t.get("position"))
             and t["position"] in keys]
    for target in valid:
        if target["position"] == keys[number - 1]:
            version = old.get("instruction_version")
            return True if "instruction_version" not in old or target.get("instruction_version", version) == version else None
    return False if len(valid) == len(targets) and not unmapped else None


def _by_day(old, items, resumes, row):
    """観察内の全薬で対象日を共有し、どの日にも割り当てられない分だけ日付不明に残す。"""
    periods = list(_periods(old, items, row))
    dates = {d for span, (_, _, bound, daily, _) in periods if bound is not False and (daily or len(span) == 1)
             for d in span}
    result = {date.fromordinal(day).isoformat(): [entry for span, entry in periods if day in span] for day in dates}
    if rest := [entry for span, entry in periods if not span or not all(day in dates for day in span)]:
        result[None] = rest
    # 別の包だけの変更も同包候補を絞るために残すが、それだけでは再開を見直す根拠にならない。
    if dates or any(bound is not False for _, _, bound, _, _ in result.get(None, ())):
        for span, (number, item, bound, daily, _) in _periods(old, resumes, row):
            if bound is False:
                continue
            for key in [date.fromordinal(d).isoformat() for d in span] if span else [None]:
                if key is None or key in result:
                    result.setdefault(key, []).append((number, item, bound, daily, True))
    return result


def _review(old, row, ref, by_day, handling, historical, calendar_for):
    day, slot = ref.moment
    changed, pending, reasons = set(), set(), set()
    confirmed = {n for n, it, b, d, t in by_day[day] if b and d and day and not t and it["confirmation"] == "confirmed" and it["relation"] not in ("unknown", "resume")}
    for number, item, bound, daily, tail in by_day[day]:
        if bound is False or (tail and item["relation"] != "resume" and number in confirmed):
            continue
        if not bound or not daily or not day:
            reasons.add("schedule_unknown" if bound else "target_unknown")
        uncertain = tail or item["confirmation"] != "confirmed" or item["relation"] == "unknown"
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
    affected = {n for n, *_ in by_day[day]}
    undated = {n for n, item, *_ in by_day.get(None, ()) if not item.get("starts_on")}
    candidates = _companions(old, changed, affected, day, slot, reasons, calendar_for) if changed else {}
    if day and undated & (changed | pending | candidates.keys()):
        reasons.add("change_unknown")
    if changed and None in affected | undated:
        reasons.add("target_unknown")
        candidates.clear()
    if not all(candidates.values()):
        reasons.add("schedule_unknown")
    companions = {n for n, daily in candidates.items() if daily and n not in undated}
    facts = {k: handling[k] for k in ("collection", "removed", "repacked", "reset", "taken") if k in handling}
    if (collection := facts.get("collection")) != "collected":
        reasons.add(collection if collection in ("partial", "uncollected") else "collection_unknown")
    if facts.get("repacked") and facts.get("reset") is not True:
        reasons.add("not_reset" if facts.get("reset") is False else "reset_unknown")
    def drugs(numbers):
        return [{"position": n, "drug_name": old["lines"][n - 1]["drug_name"]}
                for n in sorted(filter(positive, numbers)) if n <= len(old["lines"])]

    return dict(reference=ref, group="history" if historical else "unknown" if reasons else "review",
                reasons=sorted(reasons), changed=drugs(changed), pending=drugs(pending),
                planned_companions=drugs(companions), observed_set=observed, handling=facts,
                **{k: row[k] for k in ("starts_on", "ends_on", "source", "result", "witnessed", "stale", "current")})


def numbered_change(change):
    """同じ旧行への別の変更を、今回の処方内の順番で区別する。"""
    return dict(change, medication_changes=[dict(item, change_no=i)
                for i, item in enumerate(change.get("medication_changes", ()), 1)])


def review_scope(old, changes, observations, *, handling=None, with_change_numbers=False):
    """指定された各版を独立に照合する。訂正・取消・後着の記録で過去の参照を書き換えない。"""
    if old.get("void_kind") == "wrong_patient":
        return []
    old = checked_course(old)
    patient = old["patient_id"]
    rows = [row for row in observations if row["patient_id"] == patient]
    editions = {_edition(rx): rx for rx in changes if rx["patient_id"] == patient and rx.get("void_kind") != "wrong_patient"}

    @lru_cache(maxsize=128)
    def calendar_for(number, slot):
        return tuple(_companion_periods(old, number, slot))

    result = {}
    for (key, version), change in editions.items():
        historical = (change.get("voided_at") is not None or old.get("voided_at") is not None
                      or any(other == key and newer > version for other, newer in editions))
        if with_change_numbers:
            change = numbered_change(change)
        items, resumes = _changes(old, change)
        for row in rows:
            by_day = _by_day(old, items, resumes, row)
            for day in by_day:
                ref = Reference(_edition(change), _edition(old), (row["observation_id"], row["version"]),
                                (day, row["timing"]), (row["place_kind"], row["place"]))
                if ref not in result:
                    result[ref] = _review(old, row, ref, by_day, (handling or {}).get(ref, {}), historical, calendar_for)
                    if result[ref] and with_change_numbers:
                        changed = {d["position"] for d in result[ref]["changed"]}
                        result[ref]["change_numbers"] = sorted({it["change_no"] for pos, it, bound, daily, tail
                            in by_day[day] if pos in changed and bound and daily and not tail})
    return [result[ref] for ref in sorted(result, key=lambda r: (
        r.change, r.place, r.moment[0] or "", _SLOT_ORDER.index(r.moment[1]) if r.moment[1] in _SLOT_ORDER else len(_SLOT_ORDER), r.observation)) if result[ref]]
