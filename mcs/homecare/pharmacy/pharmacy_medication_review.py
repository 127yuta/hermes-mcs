"""処方の旧行と今回の行を適用順に照合する。原指示や服用量は生成・変更しない。"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import chain, pairwise
import json
from math import lcm

from homecare_records import InvalidFields, calendar_date, record_id
from homecare_store import Conflict
from mcs_util import payload_hash, positive
from pharmacy_change_impact import archived_prescriptions
from pharmacy_change_reasons import medication_evidence
import pharmacy_copy as copying
import pharmacy_directions as directions
from pharmacy_expected import (checked_line_timings, line_timings, resolve_line_timings, same_schedule_dose,
                               schedule_due, schedule_interval, timing_bounds, timing_schedules)
from pharmacy_instruction_fields import WEEKDAYS
from pharmacy_instructions import course_line_keys, positions as instruction_positions
from pharmacy_onetime_packaging import blocks_previous
from pharmacy_medication_changes import (CARE_TRANSFER, SLOTS, dose_changes, load_courses, product,
                                         reference_conflict, source_editions, timings_match)
from pharmacy_paper_lifecycle import traced_lines
import pharmacy_regular_history as history
import pharmacy_sources as sources
import pharmacy_prescriptions as prescriptions

_LINE_FIELDS = ("drug_name", "code_system", "drug_code", "rp_no", "line_kind", "direction", "usage", "usage_read", "timings",
                "per_day", "interval_days", "dose", "dosage", "portion_codes", "daily_quantity", "quantity_unit",
                "total_quantity", "total_unit", "days", "times", "started_on", "ended_on", "unreadable_direction")
_DETAIL_FIELDS = (*_LINE_FIELDS, "route", "administration")
# Repeated courses in the selected edition also need the layout used by course_line_keys.
_EDITION_FIELDS = (*_DETAIL_FIELDS, "mix_no", "origin_position")
_UNCERTAIN = ("pending", "conflict", "unavailable")
_REPLACEMENTS = ("switch", "replace", "total")
_STOPS = ("stop", "hold")
_RESUME_REQUIRED = ("hold", "awaiting_resume", "continuation_unknown")
_SHORT_ROLES = ("temporary", "bridge", "unknown")
_RowKey = tuple[int, int, int]


def _line(rx, position, fields=_LINE_FIELDS):
    if not rx or not position or position > len(rx["lines"]):
        return None
    line = rx["lines"][position - 1]
    return {"prescription_id": rx["prescription_id"], "version": rx["version"], "position": position,
            "issued_on": rx["issued_on"], "line": {key: line[key] for key in fields if key in line}}


def _key(ref):
    return ref and (ref["prescription_id"], ref["version"], ref["position"])


def _active(db, patient, wanted):
    ids = {row[0] for row in db.execute(
        "SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? "
        "AND medication_changes IS NOT NULL AND voided_at IS NULL", (patient,))}
    return load_courses(db, patient, ids | wanted)


def _previous_timings(line, lines):
    """旧指示は用量も読める明細で照合する。時点欄の欠落は指定なしとは区別する。"""
    direction = line.get("direction")
    if "timings" not in line or not copying.comparable(line) or direction and not direction.get("code"):
        return None
    return checked_line_timings(line, lines)


def _events(db, patient, courses, fields=_LINE_FIELDS, *, include_transfers=False):
    """時点別の判断と、その旧行を取り出した処方版を同じ読取りから返す。"""
    rows = [(rx, n, item) for rx in courses.values()
            for n, item in enumerate(rx.get("medication_changes", ()), 1)
            if include_transfers or item.get("relation") != CARE_TRANSFER]
    refs = {(ref["prescription_id"], ref["version"]) for _, _, item in rows
            if "prescription_id" in (ref := item.get("previous", {}))}
    live = {**courses, **load_courses(db, patient, {key for key, _ in refs} - courses.keys())}
    editions = source_editions(db, live, refs)
    equivalent = history.transfer_only_editions(db, patient, live, editions)
    reasons = medication_evidence(db, patient, {i["reason_id"] for _, _, i in rows if "reason_id" in i})
    events = []
    for rx, number, item in rows:
        previous, key = item.get("previous"), rx["prescription_id"]
        before, issues = None, []
        if rx.get("voided_at") is not None:
            issues.append("voided")
        if previous:
            source = rx
            if "prescription_id" in previous:
                old, version = previous["prescription_id"], previous["version"]
                source = editions.get((old, version))
                if old != key and (old, version) in equivalent:
                    # 旧行への指示は記録した版のまま、時点別の判定だけを同一内容の現行行に結び付ける。
                    source = live[old]
                    # 転院を撤回すると、指示を持つ処方だけを集めた courses に現行版がない場合がある。
                    editions[old, source["version"]] = source
                elif not source or live[old]["voided_at"] is not None or old != key and live[old]["version"] != version:
                    issues.append("previous_changed")
            before = _line(source, previous["position"], fields)
            if not before:
                issues.append("missing_row")
        after = _line(rx, item.get("position"), fields)
        resolved = {}
        if before:
            resolved["before"] = _previous_timings(before["line"], source["lines"])
        if after:
            resolved["after"] = resolve_line_timings(after["line"])
        if before and (resolved["before"] is None or not timings_match(item, resolved.values())):
            issues.append("unreadable_direction")
        if "reason_id" in item and reasons.get(item["reason_id"], {}).get("version") != item["reason_version"]:
            issues.append("reason_unavailable")
        slots = {side: sorted(resolved.get(side) or (), key=SLOTS.index) for side in ("before", "after")}
        events.append({"prescription_id": key, "version": rx["version"], "number": number, "item": item,
                       "before": before, "after": after, "issues": issues, "slots": slots})
    return sorted(events, key=_start), editions


def check_period_references(db, record):
    """期間確定の取引内で、保存した版が参照する旧指示と根拠を履歴と同じ条件で再照合する。"""
    events, _ = _events(db, record["patient_id"], {record["prescription_id"]: record})
    for event in events:
        issues = event["issues"]
        if any(issue in issues for issue in ("previous_changed", "missing_row", "unreadable_direction")):
            raise reference_conflict(f"medication_changes.{event['number']}.previous")
        if "reason_unavailable" in issues:
            raise reference_conflict(f"medication_changes.{event['number']}.reason_id")


def _affected(event):
    return event["item"]["timings"] or event["slots"]["before"] + event["slots"]["after"]


def _start(event):
    item = event["item"]
    # 再開の履歴は旧行に属するが、初回の服用時点は再開する行から取る。
    slots = (item["timings"] or event["slots"]["after"]) if item["relation"] == "resume" else _affected(event)
    first = item.get("first_timing") or min(slots, key=SLOTS.index, default=None)
    return item.get("starts_on", ""), SLOTS.index(first) if first else -1


def _period(event, on, slot):
    item = event["item"]
    moment = on, SLOTS.index(slot)
    if _start(event) > moment:
        return "future"
    end = item.get("ends_on")
    if end and moment > (end, SLOTS.index(item["last_timing"]) if "last_timing" in item else len(SLOTS)):
        return "ended"
    return "active"


def _state(event, on, slot):
    item = event["item"]
    if item["relation"] == CARE_TRANSFER:
        return "unaffected"  # 履歴には示すが、服用時点への指示ではない。
    affected = _affected(event)
    if affected and slot not in affected:
        return "unaffected"
    if event["issues"]:
        return "unavailable"
    period = _period(event, on, slot)
    if period == "future":
        return "future"
    if item["confirmation"] != "confirmed":
        return item["confirmation"]
    if period == "ended" and item["relation"] in ("hold", "replace"):
        return "awaiting_resume"
    return period


def _at_slot(event, side, slot):
    return event[side] and (not event["slots"][side] or slot in event["slots"][side])


def _successor(event):
    """旧行から再開・継続した行は、期限後もそれ以前の量を復活させない。"""
    return event["before"] is not None and event["item"]["relation"] in ("resume", "none")


def _resolve_history(events, states, indices):
    """同じ旧行・服用時点で効力を持つ判断を追う。併用分と切替先は旧行だけの中止では消さない。"""
    current = {}
    for index in indices:
        if states[index] in _UNCERTAIN:
            continue
        event = events[index]
        relation = event["item"]["relation"]
        if relation == "resume":
            superseded = set(current)
        elif relation in _STOPS:
            superseded = {i for i, prior in current.items() if prior not in _REPLACEMENTS}
        else:
            blocked = [i for i, prior in current.items() if prior in _STOPS or prior in _REPLACEMENTS]
            if blocked:
                states[index] = "conflict"
                for i in blocked:
                    states[i] = "conflict"
                continue
            if relation == "add":
                continue
            superseded = set()
            if _successor(event) or relation in _REPLACEMENTS:
                superseded = {i for i in current if _successor(events[i])}
        for i in superseded:
            if states[i] not in _UNCERTAIN:
                states[i] = "superseded"
            del current[i]
        current[index] = relation


def _states(events, on, slot):
    """同一の元行・時点で競合する判断を記録順で選ばない。再開には新しい明示指示が必要。"""
    states = [_state(event, on, slot) for event in events]
    targets = defaultdict(list)
    simultaneous = defaultdict(list)
    for index, event in enumerate(events):
        if states[index] in ("unaffected", "future") or states[index] == "ended" and not _successor(event):
            continue
        # 服用時点を移しても、履歴の起点は指定された旧行のまま。実際に服用する側とは区別する。
        target = _key(event["before"] or event["after"])
        if target:
            targets[target].append(index)
            simultaneous[target, _start(event)].append(index)
        if _at_slot(event, "after", slot) and _key(event["after"]) != target:
            simultaneous[_key(event["after"]), _start(event)].append(index)
    for group in simultaneous.values():
        if len(group) > 1:
            for index in group:
                states[index] = "conflict"
    for indices in targets.values():
        _resolve_history(events, states, indices)
    return states


def _within_line_period(line, day):
    return ((not line.get("started_on") or line["started_on"] <= day)
            and (not line.get("ended_on") or line["ended_on"] >= day))


def _confirmed_period(line, on):
    """継続の根拠にできるのは、両端が記録され照会日を含む期間だけ。"""
    return bool(line.get("started_on") and line.get("ended_on") and _within_line_period(line, on))


@dataclass(slots=True)
class _LineState:
    """1時点の行の判定と、その根拠になった判断の添字。表示用の状態から逆算しない。"""
    # この行を定義した指示と、そのうち現在の根拠(後の確定した指示に置き換わっていないもの)。
    defined: set[int] = field(default_factory=set)
    basis: set[int] = field(default_factory=set)
    active: set[int] = field(default_factory=set)
    blocked: dict[int, str] = field(default_factory=dict)
    pending: dict[int, str] = field(default_factory=dict)
    past_end: set[int] = field(default_factory=set)
    # 派生した行へ伝える判断(指示の添字、理由、欄)。添字から元の行・版・適用時点・根拠をたどれる。
    carried: set[tuple[int, str, str]] = field(default_factory=set)
    # 総量変更の戻り先を確認できていない行。この行へ戻る総量変更にも引き継ぐ。
    unconfirmed: bool = False
    # この行を旧行にした明示再開のうち、最後の適用時点。後の指示に置き換わった再開も数える。
    restarted: tuple[str, int] = ("", -1)


def _decided_at(event):
    """前後関係の比較に使う時点。開始日が未記入の判断は、どの指示や再開よりも古いと決めつけない。"""
    start = _start(event)
    return start if start[0] else ("9999-99-99", -1)


def _own_decisions(events, row):
    """行に直接記録された判断のうち、派生した行へ及ぶもの。

    中止と再開待ちは除外、切替・期間限定置換と判断待ちは保留にする。後の明示再開は先の判断待ちを解く。
    明示再開と総量変更は、それ以前の指示から継続した行も置き換える。
    """
    for i, reason in row.blocked.items():
        if reason == "stop" or reason in _RESUME_REQUIRED:
            yield i, reason, "blocked"
        elif reason in ("switch", "replace"):
            yield i, reason, "pending"
        elif reason in ("resume", "total", "superseded") and events[i]["item"]["relation"] in ("resume", "total"):
            yield i, "superseded", "blocked"
    for i, reason in row.pending.items():
        if reason != "period" and _decided_at(events[i]) >= row.restarted:
            yield i, reason, "pending"


def _passed_decisions(events, states, decisions, via, row):
    """参照元の判断のうち、指示 via を通って派生先の行 row へ及ぶもの。

    row を定義する指示自身は戻さない。派生先の明示再開と、継続なら継続の指示より前の判断は持ち込まず、
    同じ時点の判断は記録順で選ばず競合にする。未確定の指示を通る判断は、除外と決めつけず確認待ちにする。
    """
    since = _start(events[via]) if _successor(events[via]) else ("", -1)
    # 同じ時点で競合しただけの確定記録は含めない。
    uncertain = events[via]["item"]["confirmation"] != "confirmed" or states[via] == "unavailable"
    for i, reason, part in decisions:
        moment = _decided_at(events[i])
        if i in row.defined or moment < since or moment < row.restarted:
            continue
        if moment in (since, row.restarted):
            yield i, "conflict", "pending"
        else:
            yield (i, states[via], "pending") if uncertain else (i, reason, part)


def _returning(row, index):
    """総量変更 index が行の現在の根拠で、有効な指示が無いため戻り先の判断がこの行へ及ぶ。"""
    return index in row.basis and not row.active


def _carry_decisions(events, states, lines, edges):
    """継続と総量変更の戻り (指示, 参照元, 派生先) をたどり、判断を元の行から派生した行へ伝える。

    1行が複数の参照元を持てる。行の判断が増えた場合だけ先へ伝え直すので、段数や順序によらず届き、
    循環しても判断が増えなくなった時点で終わる。
    """
    feeds = defaultdict(list)
    for via, before, after in edges:
        feeds[before].append((via, after))
    for key in {key for _, before, after in edges for key in (before, after)}:
        lines[key].carried.update(_own_decisions(events, lines[key]))
    queue = list(feeds)
    while queue:
        key = queue.pop()
        for via, after in feeds.get(key, ()):
            row = lines[after]
            found = set(_passed_decisions(events, states, lines[key].carried, via, row))
            # 継続した行は判断を自分の欄にも持つ。総量変更の行への反映は戻り先の確認で行う。
            if _successor(events[via]):
                for i, reason, part in found:
                    if getattr(row, part).get(i) != "conflict":
                        getattr(row, part)[i] = reason
            if not found <= row.carried:
                row.carried |= found
                queue.append(after)


def _destination(events, continued, total):
    """総量変更の開始までに続いた指示を継続元からたどり、戻り先と移動の有無を返す。

    指示の開始順や記録順では打ち切らず、循環は一度で止める。
    """
    actual, start, seen = total["before"], _start(total), set()
    while _key(actual) not in seen:
        seen.add(_key(actual))
        following = next((ref for i, ref in continued.get(_key(actual), ()) if _start(events[i]) <= start), None)
        if not following:
            break
        actual = following
    return actual, actual is not total["before"]


def _returns(events, lines, links, totals):
    """終了した総量変更ごとの戻り先と、継続の指示を経て戻るかを返す。"""
    continued = defaultdict(list)
    for i, event in enumerate(events):
        if _successor(event) and (row := lines.get(_key(event["after"]))) and i in row.active:
            continued[_key(event["before"])].append((i, event["after"]))
    linked = defaultdict(list)
    for link, _, after in links:
        linked[after].append(link)
    found = []
    for index in totals:
        actual, moved = _destination(events, continued, events[index])
        key, start = _key(actual), _start(events[index])
        derived = moved or any(link in lines[key].active and _start(events[link]) <= start
                               for link in linked.get(key, ()))
        found.append((index, actual, derived))
    return found


def _check_returns(events, states, lines, returns, excluded, on):
    """中止や切替を反映した後、期限付きの総量変更から実際に戻る行を確認する。"""
    holds, unknown, onward = {}, [], defaultdict(list)
    for index, actual, derived in returns:
        total = events[index]
        before, key, after = total["before"], _key(actual), _key(total["after"])
        row = lines[key]
        passed = _passed_decisions(events, states, row.carried, index, lines[after])
        holds[index] = {reason for _, reason, _ in passed if reason != "superseded"}
        if not _returning(lines[after], index):
            after = None
        else:
            onward[key].append(after)
        same_version = _key(before)[:2] == (total["prescription_id"], total["version"])
        confirmed = ((same_version or _confirmed_period(before["line"], on))
                     and (not derived or _confirmed_period(actual["line"], on)))
        if not holds[index] and key not in excluded and not confirmed:
            row.pending[index] = "continuation_unknown"
            if after:
                unknown.append(after)
    while unknown:
        key = unknown.pop()
        if not lines[key].unconfirmed:
            lines[key].unconfirmed = True
            unknown.extend(onward.get(key, ()))
    for index, actual, _ in returns:
        changed = lines[_key(events[index]["after"])]
        if not _returning(changed, index):
            continue
        found = holds[index]
        # 戻り先の除外理由は変えず、変更後の行を照合元にする次回の試算にも反映する。
        if "stop" in found:
            changed.blocked[index] = "stop"
        elif (lines[_key(actual)].unconfirmed or any(value in _RESUME_REQUIRED for value in found)
                or lines[_key(actual)].pending.get(index) == "continuation_unknown"):
            changed.blocked[index] = "continuation_unknown"
        elif found:
            # 判断待ちや切替では、総量変更の表示は期間終了のまま、次回の定期候補と試算だけを保留する。
            changed.pending[index] = next(value for value in (*_UNCERTAIN, "switch", "replace") if value in found)


def _define_row(row, indices, events, states, on, slot):
    """同じ今回行を開始する指示を適用順に追い、再開の期限後も以前の継続に戻さない。"""
    row.defined.update(indices)
    applicable = []
    for i in indices:
        if states[i] == "unaffected":
            continue
        # 併用追加はその期間だけ両行を結ぶ。独立して有効な指示は消さない。
        if _successor(events[i]) and states[i] in ("active", "ended", "superseded"):
            applicable.clear()
        applicable.append(i)
    if not applicable:
        row.blocked.update((i, "timing") for i in indices)
        return
    # 期限切れの継続は、後に継続でない確定した指示があれば根拠にしない。
    independent = max((_start(events[i]) for i in applicable
                       if not _successor(events[i]) and states[i] not in _UNCERTAIN and states[i] != "future"),
                      default=("", -1))
    row.basis.update(i for i in applicable
                     if not (_successor(events[i]) and _period(events[i], on, slot) == "ended"
                             and _start(events[i]) < independent))
    row.active.update(i for i in applicable if states[i] == "active")
    if not row.active and not any(states[i] in _UNCERTAIN for i in applicable):
        row.blocked.update((i, states[i]) for i in applicable)
    for i in row.active:
        line = events[i]["after"]["line"]
        if not _within_line_period(line, on):
            row.pending[i] = "period"
            if (line.get("ended_on") and line["ended_on"] < on
                    and events[i]["item"]["relation"] in ("none", "switch", "resume", "total")):
                row.past_end.add(i)


def _line_states(events, states, on, slot):
    """旧行を外す判断と、今回の行を有効にする判断を、同じ処方・版・行に集める。"""
    lines = defaultdict(_LineState)
    definitions = defaultdict(list)
    ended_totals = []
    for index, (event, state) in enumerate(zip(events, states, strict=True)):
        before, after = _key(event["before"]), _key(event["after"])
        relation = event["item"]["relation"]
        if _at_slot(event, "after", slot):
            definitions[after].append(index)
            if state in _UNCERTAIN:
                lines[after].pending[index] = state
        if before and state in _UNCERTAIN:
            lines[before].pending[index] = state
        # 未確定の総量変更も期間が終われば戻りを伝える(判断は確認待ちになる)。
        if (relation == "total" and before and (state == "ended" or state in _UNCERTAIN
                                               and _period(event, on, slot) == "ended")):
            ended_totals.append(index)
        if not before:
            continue
        # 旧行の服用時点で絞らない。別の時点へ移した指示も旧行の履歴で、その時点の派生した行へ判断を伝える。
        # 指示が及ばない時点は state が unaffected になる。
        row = lines[before]
        if relation == "resume" and state in ("active", "ended", "superseded"):
            row.restarted = max(row.restarted, _start(event))
        if state == "awaiting_resume":
            row.blocked[index] = state
        elif (state == "active" and relation != "add") or (state == "ended" and _successor(event)):
            row.blocked[index] = "superseded" if relation == "none" else relation

    for key, indices in definitions.items():
        _define_row(lines[key], indices, events, states, on, slot)

    links = [(i, _key(events[i]["before"]), key) for key in definitions for i in sorted(lines[key].basis)
             if _successor(events[i]) and states[i] not in ("future", "unaffected")]
    returns = _returns(events, lines, links, ended_totals)
    # 期間の確認を省けるのは行自体の判断で外れた戻り先だけ。引き継いだ判断では省かない。
    excluded = {_key(actual) for _, actual, _ in returns if lines[_key(actual)].blocked}
    _carry_decisions(events, states, lines, links + [
        (index, _key(actual), _key(events[index]["after"])) for index, actual, _ in returns
        if _returning(lines[_key(events[index]["after"])], index)])
    # 未確定の総量変更の行はそれ自体が確認待ちなので、戻り先の期間は確認しない。
    _check_returns(events, states, lines, [r for r in returns if states[r[0]] == "ended"], excluded, on)

    for i, (event, state) in enumerate(zip(events, states, strict=True)):
        if state != "active" or not event["before"] or not _at_slot(event, "after", slot):
            continue
        prior, row = lines[_key(event["before"])], lines[_key(event["after"])]
        if i not in row.active:
            continue
        if event["item"]["relation"] == "add" and _at_slot(event, "before", slot) and not prior.blocked:
            if prior.pending or not event["slots"]["before"] or not _within_line_period(event["before"]["line"], on):
                row.pending[i] = "period"
    return lines


def _applies(index, event, state, on, slot, lines):
    relation = event["item"]["relation"]
    if state in _UNCERTAIN or state == "awaiting_resume":
        return "review"
    if state in ("future", "unaffected") or state == "ended" and relation in ("add", "total"):
        # 再開の指示は、その開始前に旧指示が有効である根拠にはならない。
        sides = ("before",) if relation != "resume" else ()
    elif state != "active" or relation in _STOPS:
        sides = ()
    else:
        sides = ("before", "after") if relation == "add" else ("after",)
    selected = [side for side in sides if _at_slot(event, side, slot) and not lines[_key(event[side])].blocked
                and (side == "before" or index in lines[_key(event[side])].active)]
    if not selected:
        return "none"
    for side in selected:
        line = event[side]["line"]
        if not event["slots"][side] or lines[_key(event[side])].pending or not _within_line_period(line, on):
            return "review"
    return "both" if len(selected) == 2 else selected[0]


def _resolve(events, on, slots):
    """照会と定期候補は同じ版・元行・服用時点の適用結果を使う。中止は該当側だけを外す。"""
    results = [dict(event, timings={}) for event in events]
    decisions = {}
    for slot in slots:
        states = _states(events, on, slot)
        lines = _line_states(events, states, on, slot)
        decisions[slot] = lines
        for index, (event, state) in enumerate(zip(results, states, strict=True)):
            applies = _applies(index, event, state, on, slot, lines)
            if state == "active" and applies == "none" and _at_slot(event, "after", slot):
                state = "superseded"
            event["timings"][slot] = {"state": state, "applies": applies}
    return results, decisions


def _detail(db, patient, params, on):
    key, version = record_id(params.get("id")), record_id(params.get("version"))
    if set(params) - {"patient", "part", "id", "version", "on", "timing"}:
        raise ValueError("bad_request")
    slots = [params["timing"]] if "timing" in params else SLOTS
    if any(slot not in SLOTS for slot in slots):
        raise ValueError("bad_request")
    courses = _active(db, patient, {key})
    current = courses.get(key)
    if not current:
        raise ValueError("not_found")
    historical = version != current["version"]
    if historical:
        selected = archived_prescriptions(db, current, version).get(version)
        if not selected:
            raise Conflict("version_conflict")
        courses = {key: selected}
    else:
        selected = current
    recorded, _ = _events(db, patient, courses, _DETAIL_FIELDS, include_transfers=True)
    events, _ = _resolve(recorded, on, slots)
    visible = [event for event in events if event["prescription_id"] == key
               or (event["item"].get("previous") or {}).get("prescription_id") == key]
    withdrawn = []
    for row in db.execute("""
        SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.update' AND entity_id=?
          AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.patient_id')=?
            AND json_extract(after_json,'$.prescription_id')=? AND json_extract(after_json,'$.version')<=?
            AND json_type(after_json,'$.medication_withdrawals')='array' END ORDER BY event_id""",
                          (key, patient, key, version)):
        saved = json.loads(row[0])
        withdrawn.extend(dict(item, version=saved["version"] - 1) for item in saved["medication_withdrawals"])
    selected = {**selected, "lines": traced_lines(selected["lines"], selected.get("paper_origin"))}
    return {"patient_id": patient, "prescription_id": key, "version": version, "current_version": current["version"],
            "historical": historical, "voided": selected.get("voided_at") is not None, "on": on,
            "lines": [_line(selected, i, _EDITION_FIELDS) for i in range(1, len(selected["lines"]) + 1)],
            "events": visible, "withdrawals": withdrawn}


def _window(on, through):
    if not calendar_date(on) or not calendar_date(through) or through < on:
        raise InvalidFields(["regular_copy.on"])
    return on, through


@dataclass(slots=True)
class _Overlaps:
    """照合日の有効な時点と、重複の確認が不要な行の組み合わせ。"""
    paired: dict[tuple[_RowKey, str], set[_RowKey]]
    inactive: set[tuple[_RowKey, str]]
    effective: list[set[str]]
    sources: dict[int, tuple[str, str]]
    separate: dict[_RowKey, set[str]]
    non_dosing: set[tuple[_RowKey, str]]

    def unpaired(self, key, other, slot, *, effective_order=False):
        # 前回の定期同士は複製時の併用を確認する。同じ版でも臨時の指示は今回の服用日だけで照合する。
        renewal = key[:2] == other[:2] and not effective_order
        if not renewal and (key, slot) in self.non_dosing:
            return False
        # 単独の臨時行は有効な指示で一度だけ照合し、元の行からは数えない。
        return (key != other and (key, slot) not in self.inactive and (effective_order or (other, slot) not in self.inactive)
                and other not in self.paired.get((key, slot), ()))


def _changed_references(courses, events, editions):
    """旧版を指す指示と重なる行を探す。現行版で同じ番号の行には読み替えない。"""
    keys = {}

    def identity(rx, position):
        edition = rx["prescription_id"], rx["version"]
        if edition not in keys:
            keys[edition] = history.correction_keys(rx)
        return keys[edition][position - 1]

    for index, event in enumerate(events):
        previous = event["item"].get("previous", {})
        rx = courses.get(previous.get("prescription_id"))
        stale = "previous_changed" in event["issues"]
        before = event["before"]
        if not rx or (not stale and (before or previous)["version"] == rx["version"]):
            continue
        drug = product(before["line"]) if before else None
        # 自処方は日数・期間を除いて異なると分かる行を外す。参照切れや不明な行は重なる範囲を保留する。
        old, origin = identity(editions[_key(before)[:2]], before["position"]) if before and not stale else (None, None)
        for position, line in enumerate(rx["lines"], 1):
            key = rx["prescription_id"], rx["version"], position
            if key == _key(event["after"]) or drug and product(line) != drug:
                continue
            if old or origin:
                new, target = identity(rx, position)
                # 同じ指示が複数あっても、両版で別の原本行と分かる行には休止等を引き継がない。
                if (origin and target and origin != target) or (old and new and new != old):
                    continue
            for slot in line_timings(line) or SLOTS:
                if not before or _at_slot(event, "before", slot):
                    yield index, key, slot


def _hold_changed_references(references, events, decisions, day):
    """旧行をその時点で外すか保留した指示だけを、今回の処方と定期候補の両方に反映する。"""
    for index, key, slot in references:
        event = events[index]
        # 参照先の版が変わっても、予約した指示の発効前は現行版の行を保留しない。
        if _period(event, day, slot) == "future":
            continue
        if event["before"]:
            row = decisions[slot].get(_key(event["before"]))
            if not row or (index not in row.blocked and index not in row.pending):
                continue
        elif event["timings"][slot]["state"] == "unaffected":
            continue
        decisions[slot][key].pending[index] = "previous_changed"


def _lineage_holds(events, decisions, day, slot, index, row, at):
    """引き継いだ元の行への指示が、その日の服用時点 slot で今回の行を保留するか。at は元の行の時点。"""
    # 時点を指定した指示は今回の時点のまま、指定しない指示は移す前の元の行の時点で照合する。
    check = slot if events[index]["item"]["timings"] else at
    # 参照先の版が変わっても、予約した指示の発効前は引き継いだ行を保留しない。
    return any(_period(events[index], day, timing) != "future" and history.holds(decisions, timing, index, row)
               for timing in (decisions if check in (None, "unknown") else (check,)))


def copied_outlook(db, record, draft, *, editing, carryover=None):
    """登録前の案にも、写し元の先にある指示と、現行版で明示された転院だけを引き継ぐ。

    record は訂正前の版か写し元。手入力の新規では、継続の確認と検証済みの日付の採用元だけを辿る。
    戻り値は下書きの行番号で、発効日と要確認の行を返す。
    """
    # 下書きを一つの版として、保存済みの版と同じ系譜の照合に通す。
    edition = (dict(draft, prescription_id=record["prescription_id"], version=record["version"] + 1)
               if editing else dict(draft, prescription_id=0, version=1))
    referenced_ids = {ref["prescription_id"] for refs in history.continuations(edition).values()
                      for ref, _ in refs if ref and ref["prescription_id"]}
    key = record and record["prescription_id"]
    if carryover and not key:
        referenced_ids.add(carryover["prescription_id"])
    if not key and not referenced_ids:
        return {}, set()
    patient = draft["patient_id"]
    courses = _active(db, patient, referenced_ids | ({key} if key else set()))
    if key and (key not in courses or courses[key]["version"] != record["version"] or courses[key].get("voided_at")):
        return {}, set()
    if not history.readable_changes(courses):
        # 既存の注意と明細を残す。読めない記録から転院や中止を推定しない。
        return {}, set(range(1, len(draft["lines"]) + 1))
    transfers = history.transfers_by_course(courses)
    if editing:
        # 当該処方の指定は下書きが正。訂正で撤回した発効日を旧版から戻さない。
        transfers.pop(key, None)
    # 元の行は前回Doのほか、手入力の継続・総量変更や日付の引継ぎにもある。
    # 転院の有無で、別の薬について届いた中止の照合が変わらないようにする。
    recorded, referenced = _events(db, patient, courses)
    editions = {**referenced, **{(k, rx["version"]): rx for k, rx in courses.items()}}
    preset = None
    if not editing:
        if key:
            preset = ("linked", courses[key], history.draft_links(courses[key], edition), False)
        elif carryover:
            source = courses[carryover["prescription_id"]]
            preset = ("linked", source, history.adopted_rows(edition, carryover["targets"]), True)
        else:
            preset = ("end", None, None, False)
    trace = history.check_copied_rows(db, edition, recorded, editions, transfers=transfers, preset=preset,
                                      own={key} if key else (), correcting=editing)
    held = set(trace.held)
    if trace.stops:
        on = draft["issued_on"]
        _, events, decisions = next(_period_decisions(courses, recorded, referenced, [on]))
        for position, index, old, slot, at in trace.stops:
            item, before = recorded[index]["item"], recorded[index]["before"]
            # 見通しは次回の話なので、中止などは直接の写し元と同じく発効日が先でも要確認にする。
            named = _key(before) == old and blocks_previous(item, restoring=True) and (
                slot is None or not item.get("timings") or slot in item["timings"])
            if named or _lineage_holds(events, decisions, on, slot, index, old, at):
                held.add(position)
    return {n: transfer.starts_on for n, transfer in trace.transfers.items()}, held


def _copy_warning(ref, event, slot, overlaps, index, reason):
    """複製固有の制約だけを加える。旧行・今回の行の有効性は時点ごとの判定に従う。"""
    item, key = event["item"], _key(ref)
    state = event["timings"][slot]["state"]
    after = _key(event["after"])
    same = after == key
    linked = _key(event["before"]) == key
    role, relation = item.get("role"), item["relation"]
    effective = overlaps.effective[index]
    if reason == "previous_changed":
        return reason
    if not same and effective:
        drug = product(ref["line"])
        source, kind = overlaps.sources[after[0]]
        same_drug = source == overlaps.sources[key[0]][0] and drug and drug == product(event["after"]["line"])
        # 別の処方元でも、明示された旧行には初日の夕だけ有効なつなぎも重なる。
        if role == "bridge" and (same_drug or linked):
            return "bridge_overlap"
        # 古い定期への指示は新しい定期との関係を確定しない。通常の定期の履歴は重複に数えない。
        extra = kind != "regular" or role in ("temporary", "unknown") or relation in ("add", "unknown")
        if extra and same_drug and slot in effective and overlaps.unpaired(key, after, slot, effective_order=True):
            return "relation_missing"
    # 他行との重複がなくなっても、元行の臨時・つなぎの指定は解除されない。
    if same and role in ("temporary", "bridge") and state != "unaffected" and (reason or state == "active"):
        return role if item["confirmation"] == "confirmed" and state not in _UNCERTAIN else "pending"
    return reason


_EXCLUDED = {"temporary", "bridge", "ended_prn", "stop", "switch", "resume", "ended", "superseded", "already_used"}


def _repeated(rx):
    """複数行にある製品だけを同じ版の中で比較する。"""
    counts = Counter(product(line) for line in rx["lines"])
    return [_line(rx, n) for n, line in enumerate(rx["lines"], 1)
            if product(line) and counts[product(line)] > 1]


@dataclass(frozen=True, slots=True)
class _DoseInterval:
    """指示の適用期間と、その中で確認できた服用日を分ける。"""
    start: str | None
    end: str | None
    weekdays: tuple[str, ...] = ()
    interval: int | None = None
    dates: tuple[str, ...] = ()

    def contains(self, day):
        return (not self.start or self.start <= day) and (not self.end or day <= self.end)

    def due(self, day):
        return schedule_due(day, self.start, self.weekdays, self.interval, self.dates)


def _dose_intervals(line, issued_on, slots, rules, earliest):
    """重複の照合では指示ごとの区間を保ち、服用指定日の間を埋めない。"""
    for rule in rules:
        value = rule["value"]
        if not slots and rule.get("timings"):
            yield _DoseInterval(earliest, None)
        else:
            start, end, weekdays = schedule_interval(line, issued_on, rule, slots=slots)
            # 発行日で隔日の起点は補わない。曜日は開始日が不明でも暦と照合できる。
            interval = 2 if value["pattern"] == "every_other_day" and start else None
            yield _DoseInterval(start or earliest, end, weekdays, interval, tuple(value.get("dates", ())))


def _changes_dose(rx, line, rule):
    """日付指定だけならその日を使い、量や回数が変わる場合は通常の服用期間も照合する。"""
    targets = instruction_positions(rule["targets"], rx["lines"], ())
    return not same_schedule_dose(line, rule, targets, lines=rx["lines"], instructions=rx["instructions"])


def _overlap_periods(courses, bounded):
    """定期の複製と実際の服用期間を分ける。bounded は今回・別紙の処方IDと照合した通常期間。"""
    periods, short, current = {}, {}, {}
    for rx in courses:
        changes = dose_changes(rx.get("medication_changes"))
        defined = {item.get("position") for item in changes}
        continuing = {(item["position"], slot) for item in changes if item.get("role") == "continue"
                      for slot in item["timings"] or SLOTS}
        regular = rx["prescription_kind"] == "regular"
        renewal = regular and rx["prescription_id"] not in bounded
        windows = bounded.get(rx["prescription_id"], {})
        extra = {item["position"] for item in changes if item.get("role") in _SHORT_ROLES}
        for pos, line in enumerate(rx["lines"], 1):
            if renewal and pos not in extra:
                continue
            key = rx["prescription_id"], rx["version"], pos
            slots = line_timings(line)
            # 発行前に発効する指示もある。発行日は無指示の行の下限にだけ使い、日数を足さない。
            earliest = None if pos in defined else rx["issued_on"]
            interval, supplement = directions.spacing(line)
            window = windows.get(pos)
            if window and not interval and not supplement:
                start, end = window.start, window.end
            else:
                start, end, _ = timing_bounds(line, rx["issued_on"], slots, ())
            # 行の服用間隔は期間確定時の起点だけに適用する。発行日や前回の終了日で補わない。
            if not (rx.get("period_confirmed_at") and start and slots and not rx.get("unreadable_targets")):
                interval = None
            base = _DoseInterval(start or line.get("started_on") or earliest, end or line.get("ended_on"), interval=interval)
            if window:
                current[key] = window.source, base.start
            dated = bool(start and base.end)
            for timing, pending, rules in timing_schedules(rx, pos, slots):
                spans = tuple(_dose_intervals(line, rx["issued_on"], slots, rules, earliest))
                spans += tuple(_DoseInterval(start or earliest, end) for start, end in pending)
                changed = regular and not renewal and any(_changes_dose(rx, line, rule) for rule in rules)
                frequency = any(rule["value"]["pattern"] != "daily" for rule in rules)
                for slot in (timing,) if timing else slots or SLOTS:
                    if not renewal:
                        # 継続中の一時変更は指示の外だけ通常の期間に戻す。非服用日を埋めない。
                        continued = regular and (window is not None or frequency and (dated or (pos, slot) in continuing))
                        periods[key, slot] = spans, base if not rules or changed or continued else None
                    if regular and pos in extra:
                        short[key, slot] = spans, None if rules else base
    return periods, short, current


def _recurring_days(days, recurring, detail):
    """重複は2行の周期が一巡すれば判定できる。包装を返す範囲は最終日まで分ける。"""
    for first, following in pairwise(sorted(days)):
        active = [span for span in recurring if span.contains(first)]
        if not active:
            continue
        start = date.fromisoformat(first)
        length = (date.fromisoformat(following) - start).days
        if not detail or not detail[0] <= first <= detail[1]:
            cycles = {span.interval or len(WEEKDAYS) for span in active}
            length = min(length, max(lcm(a, b) for a in cycles for b in cycles))
        previous = first
        for offset in range(1, length):
            day = (start + timedelta(days=offset)).isoformat()
            if any(span.due(day) != span.due(previous) for span in active):
                yield day
            previous = day


def _review_days(events, courses, on, through, periods, detail):
    """発行日と指示・薬品行の適用範囲が変わる日で区切る。長い範囲でも全日を列挙しない。"""
    days = {on, through}
    if on == through:
        return [on]

    def boundary(day, *, following=False):
        if day and on <= day < through:
            days.add((date.fromisoformat(day) + timedelta(days=1)).isoformat() if following else day)

    def period(line):
        boundary(line.get("started_on"))
        boundary(line.get("ended_on"), following=True)

    recurring = set()
    for spans, base in periods:
        for span in (*spans, base) if base else spans:
            boundary(span.start)
            boundary(span.end, following=True)
            for day in span.dates:
                boundary(day)
                boundary(day, following=True)
            if span.interval or span.weekdays:
                recurring.add(span)
    for event in events:
        item = event["item"]
        start, first = _start(event)
        boundary(start)
        boundary(item.get("ends_on"), following=True)
        if any(SLOTS.index(slot) < first for slot in _affected(event)):
            boundary(start, following=True)
        if "last_timing" in item:
            boundary(item["ends_on"])
        for ref in (event["before"], event["after"]):
            if ref:
                period(ref["line"])
    for rx in courses:
        boundary(rx["issued_on"])
        for line in rx["lines"]:
            period(line)
    if recurring:
        if detail:
            boundary(detail[0])
            boundary(detail[1], following=True)
        days.update(_recurring_days(days, recurring, detail))
    return sorted(days)


def _period_decisions(courses, recorded, referenced, days):
    """同じ旧版・行・時点の指示を、定期候補と残薬の照合で同じ順序で適用する。"""
    changed = list(_changed_references(courses, recorded, referenced))
    for day in days:
        events, decisions = _resolve(recorded, day, SLOTS)
        _hold_changed_references(changed, events, decisions, day)
        yield day, events, decisions


def _course_decisions(db, patient, ids, bounds, *, draft=None):
    """期間ごとの判断を一括して読み、読めない根拠と変更がない場合を区別する。"""
    try:
        courses = _active(db, patient, set())
        if not courses and not (draft and draft.get("medication_changes")):
            return ()
        courses.update(load_courses(db, patient, ids - courses.keys()))
        if not history.readable_changes(courses):
            return None
        if draft is not None:
            _include_draft(courses, {}, draft)
        recorded, referenced = _events(db, patient, courses)
    except (json.JSONDecodeError, RecursionError):
        return None
    days = sorted(bounds.union(_review_days(recorded, courses.values(), min(bounds), max(bounds), (), None)))
    windows = _period_decisions(courses, recorded, referenced, days)
    return ((day, following, slot, pid, position, row, events)
            for (day, events, decisions), following in zip(windows, days[1:] + [None], strict=True)
            for slot, rows in decisions.items()
            for (pid, version, position), row in rows.items()
            if pid in courses and version == courses[pid]["version"] and (row.blocked or row.pending))


def blocked_courses(db, patient, periods):
    """残薬では、処方IDと表示順ごとに、期間の一部でも中止・休止や判断待ちがある行を返す。"""
    if not periods:
        return set()
    bounds = {day for period in periods.values() for day in period}
    windows = _course_decisions(db, patient, {pid for pid, _ in periods}, bounds)
    if windows is None:
        return set(periods)
    return {(pid, pos) for day, _, _, pid, pos, _, _ in windows
            if (pid, pos) in periods and periods[pid, pos][0] <= day <= periods[pid, pos][1]}


def _blocks_previous(event, reason, target, old, day, slot):
    if reason == "stop" or reason in _RESUME_REQUIRED:
        return True
    # 同じ旧行でも、今回の切替先・変更後の量は旧行の停止対象に含まれない。
    prior, current = event["before"], event["after"]
    if not prior or (prior["prescription_id"], prior["position"]) != old:
        return False
    if current and (current["prescription_id"], current["position"]) == target:
        return False
    return (_successor(event) or event["item"]["relation"] in _REPLACEMENTS) and _period(event, day, slot) == "active"


def blocked_schedules(db, current, lines, plans, schedule_sources):
    """試算では実際に服用する時点だけを調べる。切替先や明示された再開を元の薬の中止と混同しない。"""
    editing = current.get("prescription_id") or 0
    targets = defaultdict(list)
    bounds = set()
    for line, plan in zip(lines, plans, strict=True):
        if not plan["schedule"]:
            continue
        pos = line["position"]
        slots = defaultdict(list)
        for dose in plan["schedule"]:
            for slot in dose["timings"]:
                slots[slot].append(dose["date"])
        bounds.update((plan["schedule"][0]["date"], plan["schedule"][-1]["date"]))
        targets[editing, pos].append((pos, slots))
        for previous_id, _, previous_position in schedule_sources.get(pos, ()):
            targets[previous_id, previous_position].append((pos, slots))
    ids = {pid for pid, _ in targets if pid}
    if not bounds or not ids and not current.get("medication_changes"):
        return set()
    windows = _course_decisions(db, current["patient_id"], ids, bounds, draft=current)
    if windows is None:
        return {pos for pid, pos in targets if pid == editing}
    blocked = set()
    for day, following, slot, pid, position, row, events in windows:
        # 前回の終了や、再開で置き換えられた旧行は今回の服用を妨げない。
        pending = any(reason != "period" or i not in row.past_end for i, reason in row.pending.items())
        for pos, slots in targets.get((pid, position), ()):
            if pid != editing and not pending and not any(
                    _blocks_previous(events[i], reason, (editing, pos), (pid, position), day, slot)
                    for i, reason in row.blocked.items()):
                continue
            days = slots.get(slot, ())
            i = bisect_left(days, day)
            if i < len(days) and (following is None or days[i] < following):
                blocked.add(pos)
    return blocked


def _outside(periods, day):
    def active(spans, base):
        within = [span for span in spans if span.contains(day)]
        if within:
            return any(span.due(day) for span in within)
        return base and base.contains(day) and base.due(day)

    return {pair for pair, (spans, base) in periods.items() if not active(spans, base)}


def _overlap_rows(events, decisions, day, source_keys, periods, short, current):
    """併用と単独の臨時薬は時点ごとに、つなぎはどの時点かに適用がある日ごとに照合する。"""
    paired = defaultdict(set)
    effective = [set() for _ in events]
    orders = defaultdict(set)
    defined, regular = set(), set()
    inactive = {(key, slot) for slot, lines in decisions.items() for key, row in lines.items() if row.blocked}
    outside = _outside(periods, day)
    inactive.update(outside)
    # 今回の通常期間の下限より前は、前回の服用中や空白期間の照合を残す。
    non_dosing = set()
    for key, slot in outside:
        if key in current:
            source, start = current[key]
            if not start or start <= day:
                non_dosing.add((source, slot))
    outside_short = _outside(short, day)
    for i, event in enumerate(events):
        before, after = _key(event["before"]), _key(event["after"])
        if not after:
            continue
        role = event["item"].get("role")
        # 旧行の指定は併用関係を結ぶ。臨時薬を次回も複製する定期薬には変えない。
        separate = role in _SHORT_ROLES
        for slot, timing in event["timings"].items():
            if timing["applies"] == "both":
                paired[before, slot].add(after)
                paired[after, slot].add(before)
            if not _at_slot(event, "after", slot):
                continue
            defined.add((after, slot))
            row = decisions[slot][after]
            if (after, slot) in inactive or role in _SHORT_ROLES and (after, slot) in outside_short:
                continue
            if i in row.active or timing["state"] in _UNCERTAIN and _period(event, day, slot) == "active":
                # 次回も複製する定期同士は前回の終了後も重なる。元の指示の有効日は延ばさない。
                if not separate:
                    regular.add((after, slot))
                if (after, slot) in periods or role in _SHORT_ROLES or _within_line_period(event["after"]["line"], day):
                    effective[i].add(slot)
                    if separate:
                        # 同日別紙の照合でも、単独の臨時・つなぎを原行の期間まで広げない。
                        orders[after].update(SLOTS if role == "bridge" else (slot,))
    # 単独の臨時薬とつなぎは有効な指示で照合する。期間外の未確定行も原行から数え直さない。
    return _Overlaps(paired, inactive | (defined - regular), effective, source_keys, orders, non_dosing)


def _review_intervals(courses, events, editions, source_keys, on, through, bounded, *, detail=None):
    """前回定期の候補と引継ぎの両方で、同じ境界と時点別の中止・併用を使う。"""
    periods, short, current = _overlap_periods(courses.values(), bounded)
    days = _review_days(events, courses.values(), on, through, chain(periods.values(), short.values()), detail)
    windows = _period_decisions(courses, events, editions, days)
    for (day, resolved, decisions), following in zip(windows, days[1:] + [None], strict=True):
        overlaps = _overlap_rows(resolved, decisions, day, source_keys, periods, short, current)
        yield day, following, resolved, decisions, overlaps


def _candidate(ref, events, decisions, overlaps, day, *, shared):
    line = ref["line"]
    slots = sorted(line_timings(line), key=SLOTS.index)
    dosage_issue = history.dosage_issue(line, slots, shared=shared) if slots and line.get("direction") else None
    checks, references = {}, set()
    for slot in slots or ["unknown"]:
        issues = set()
        if not product(line):
            issues.add("product")
        if line.get("unreadable_direction") or not line.get("direction"):
            issues.add("direction")
        elif dosage_issue:
            issues.add(dosage_issue)
        if line["line_kind"] == "prn":
            issues.add("ended_prn" if line.get("ended_on") and line["ended_on"] < day else "prn")
        elif not slots:
            issues.add("timing")
        for timing in [slot] if slots else decisions:
            row = decisions[timing].get(_key(ref))
            reasons = {**row.blocked, **row.pending} if row else {}
            for i, event in enumerate(events):
                if issue := _copy_warning(ref, event, timing, overlaps, i, reasons.get(i)):
                    issues.add(issue)
                    references.add((event["prescription_id"], event["version"], event["number"]))
        checks[slot] = issues
    return {**ref, "checks": checks, "references": references}


def _summarize(ref, prescription_issues):
    checks = []
    for slot, reasons in ref["checks"].items():
        issues = reasons | prescription_issues
        status = "review" if issues - _EXCLUDED else "excluded" if issues else "eligible"
        checks.append({"timing": slot, "status": status, "reasons": sorted(issues)})
    statuses = {check["status"] for check in checks}
    status = checks[0]["status"] if len(statuses) == 1 else "review"
    return {**ref, "status": status, "checks": checks, "references": [
        {"prescription_id": key, "version": version, "number": number} for key, version, number in sorted(ref["references"])]}


def _product_pairs(rows, others):
    """同一製品の行を組み合わせる。同日別紙の確認候補を製品の一致には使わない。"""
    by_product = defaultdict(list)
    for other in others:
        by_product[product(other["line"])].append(other)
    for row in rows:
        if not (drug := product(row["line"])):
            continue
        for other in by_product[drug]:
            if _key(other) == _key(row):
                continue
            if (other["prescription_id"] == row["prescription_id"]
                    and other["line"]["line_kind"] != row["line"]["line_kind"]):
                continue
            yield row, other


def _overlapping_lines(pairs, overlaps):
    """重複はその時点の有効性と併用関係で決める。別の時点の複製可否には依存しない。"""
    for row, other in pairs:
        key, line = _key(row), row["line"]
        peer = _key(other)
        orders = overlaps.separate.get(peer, set()) if other.get("reason") == "same_day" else set()
        slots = set(line_timings(other["line"]) or SLOTS) | orders
        for slot in row.get("checks") or line_timings(line) or SLOTS:
            if any(overlaps.unpaired(key, peer, timing, effective_order=timing in orders) for timing in slots
                   if slot == "unknown" or timing == slot):
                yield row, slot, other


def _renewed_positions(origin, latest):
    """処方をまたいで同じ内容と分かる行だけを対応させる。旧行の番号は複製元のまま。"""
    if latest.get("unreadable_targets"):
        return {}
    old, new = (course_line_keys(copying.registered_lines(rx)) for rx in (origin, latest))
    positions = {key: i for i, key in enumerate(new, 1)}
    # 調製や追加指示の変更は、両方の版でその対象になった行だけを保留する。
    prior, current = set(), set()
    if any(rx.get(part) for rx in (origin, latest) for part in ("prep_groups", "mixes", "instructions")):
        comparison = copying.course_details(origin, latest, generics=None)
        for mark in comparison["marks"]["groups"] + comparison["marks"]["mixes"]:
            prior.update(mark["previous_positions"])
            current.update(mark["positions"])
        for order in comparison.get("instruction_comparison", {}).get("items", ()):
            if order["status"] != "same":
                prior.update(order["previous_positions"])
                current.update(order["current_positions"])
    # 行単独の調製指示は、調製群にも追加指示にも属さない。同じ薬の対応を決めた後で照合する。
    fields = ("one_pack", "mixing", "pack_exclusion", "pack_exclusion_note", "comment")
    matched = {}
    for i, key in enumerate(old, 1):
        j = positions.get(key)
        if j is None or i in prior or j in current:
            continue
        before, after = origin["lines"][i - 1], latest["lines"][j - 1]
        if all(before.get(field) == after.get(field) for field in fields):
            matched[i] = j
    return matched


def _review_rows(refs, skipped, events, decisions, overlaps, day):
    shared = history.shared_rps(ref["line"] for ref in refs)
    rows = [_candidate(ref, events, decisions, overlaps, day, shared=ref["line"].get("rp_no") in shared)
            for ref in refs]
    for row, slot, _ in _overlapping_lines(_product_pairs(rows, rows + skipped), overlaps):
        row["checks"][slot].add("relation_missing")
    return rows


def _check_renewal(rows, newer, matches):
    """初日の候補は、その日の最新の定期でも同じ時点を複製できる場合だけ残す。"""
    for row in rows:
        position = matches.get(row["position"])
        other = newer[position - 1] if position else None
        eligible = {slot for slot, reasons in other["checks"].items() if not reasons} if other else set()
        for slot, issues in row["checks"].items():
            if not issues and slot not in eligible:
                issues.add("previous_changed")
        if other:
            row["references"].update(other["references"])


def _include_draft(courses, source_keys, draft):
    """未登録の指示を同じ時点別照合に通す。訂正では旧版に追記せず、撤回を含めて置き換える。"""
    key = draft["prescription_id"] or 0  # 新規入力だけに使う内部の行キー。保存済みのIDは正数。
    # 見出しだけの訂正は指示を維持する。明示した空の配列は全件撤回。
    changes = draft.get("medication_changes", courses.get(key, {}).get("medication_changes", []))
    courses[key] = dict(draft, prescription_id=key, version=draft.get("current_version", 0) + 1,
                        medication_changes=changes, voided_at=None, void_kind=None)
    source = history.series_key(draft["source_id"], draft["institution"], draft["department"])
    source_keys[key] = source, draft["prescription_kind"]
    return courses[key]


def _check_current(current, events, decisions, reasons):
    """今回の行の中止・保留と、継続以外の明示指示を薬の一致より優先する。"""
    edition = current["prescription_id"], current["version"]
    for rows in decisions.values():
        for key, row in rows.items():
            if key[:2] == edition:
                roles = {events[i]["item"]["role"] for i in row.active}
                reasons[key[2]].update(row.blocked.values(), row.pending.values(), roles - {"continue"})


def _unreadable(patient, issued_on, on, through):
    return {"patient_id": patient, "on": on, "through": through, "issued_on": issued_on, "items": [],
            "omitted": "latest", "unresolved": [{"reason": "unreadable"}]}


def _regular(db, patient, on, through, used="", *, issued_on=None, current=None):
    """元の Do は全行のまま。明示定期を選んだ場合だけ、候補と外した行を同じ版から返す。"""
    if issued_on != "":
        _window(on, through)
    headers = prescriptions.history_headers(db, patient)
    current_id = current.get("prescription_id") if current else None
    result = {"patient_id": patient, "on": on, "through": through, "items": []}
    if issued_on is None:
        choices = sources.previous_choices(db, patient, used=used, regular_on=on)
    else:
        editions = history.current_editions(db, current)
        if editions is None:
            return _unreadable(patient, issued_on, on, through)
        if current:
            result["current_editions"] = editions
        choices = history.choices(db, patient, headers, issued_on, on, through, used, current, editions)
        result.update(issued_on=issued_on, unresolved=choices["unresolved"])
        if choices.get("withheld_regulars"):
            result["withheld_regulars"] = choices["withheld_regulars"]
    result["omitted"] = choices.get("previous_omitted")

    # 前回Doと保存時の source_key は従来どおり。処方日指定の定期照合だけ、記録した診療科も区別する。
    series_key = sources.group_key if issued_on is None else history.series_key

    def group(row):
        return series_key(row["effective_source_id"], row["institution"], row["department"])

    anchors = {}
    for row in choices["previous"]:
        public_key = sources.group_key(row["effective_source_id"], row["institution"], row["department"])
        anchors[group(row)] = dict(row, source_key=public_key)
    if issued_on == "":
        result["items"] = [dict(row, positions=[]) for row in anchors.values()]
        return result
    if not anchors and not result.get("withheld_regulars"):
        return result
    ids = {row["prescription_id"] for row in anchors.values()}
    later = defaultdict(list)
    regulars = defaultdict(list)
    source_keys = {}
    for row in headers:
        source = series_key(row["source_key"], row["institution"], row["department"])
        key, issued, kind = row["prescription_id"], row["issued_on"], row["prescription_kind"]
        source_keys[key] = source, kind
        if key == current_id or source not in anchors or not anchors[source]["issued_on"] <= issued <= through:
            continue
        if kind != "regular":
            later[source].append(key)
            ids.add(key)
        elif issued >= on and key != anchors[source]["prescription_id"]:
            regulars[source].append(row)
            ids.add(key)
    courses = _active(db, patient, ids)
    if issued_on is not None and not history.readable_changes(courses):
        return _unreadable(patient, issued_on, on, through)
    if current:
        if "version" not in current:
            current = _include_draft(courses, source_keys, current)
        else:
            # 自身に変更指示がない版も、別の処方から参照されていることがある。
            courses[current_id] = current
        result["current_reasons"] = defaultdict(set)
    recorded, referenced = _events(db, patient, courses)
    # 自処方の旧版や別処方の行番号は、指定された版を読み出して初めて検査できる。
    if issued_on is not None and any("missing_row" in event["issues"] for event in recorded):
        return _unreadable(patient, issued_on, on, through)
    if current:
        result["current_previous"] = defaultdict(set)
        for event in recorded:
            if event["prescription_id"] == current["prescription_id"] and event["before"] and event["after"]:
                result["current_previous"][event["after"]["position"]].add(_key(event["before"]))
    evidence = payload_hash(recorded)
    items = result["items"]
    renewals = {}
    for source, header in anchors.items():
        # 初日の複製元は選択済み。同日の別紙も今回分の確認には含めるが、途中の更新としては扱わない。
        subsequent = (row for row in regulars[source] if row["issued_on"] > on)
        renewals[source] = history.renewals(subsequent, header.get("issues"))
        key = header["prescription_id"]
        rx = courses[key]
        skipped = [{**_line(courses[other], i), "reason": "temporary_prescription"
                    if courses[other]["prescription_kind"] == "temporary" else "kind_unknown"}
                   for other in later[source] for i in range(1, len(courses[other]["lines"]) + 1)]
        rows = [dict(_line(rx, i), checks=defaultdict(set), references=set()) for i in range(1, len(rx["lines"]) + 1)]
        items.append({**header, "rows": rows, "skipped": skipped, "skipped_count": len(skipped)})
    renewed = {}
    present = _repeated(current) if current else []
    bounded, current_ends, source_ends = {}, {}, {}
    if current:
        # 今回の行同士だけでなく、指示や別紙の臨時薬との照合にも今回の服用日を使う。
        compare = present or recorded or any(renewals.values()) or any(item["skipped"] for item in items)
        current_windows = history.current_windows(db, items, courses, current) if compare else {}
        bounded[current["prescription_id"]] = current_windows
        # 一意に対応した行では、別の薬のために延ばした照合期間の変更を終了済みの薬に戻さない。
        for pos, window in current_windows.items():
            if window.end and on <= window.end < through:
                current_ends[pos] = source_ends[window.source] = window.end
    # 複製の系譜は日ごとに読み直さず、ここで一度だけ辿る。
    editions = {**referenced, **{(rx["prescription_id"], rx["version"]): rx for rx in courses.values()}}
    transfers = history.transfers_by_course(courses)
    copied = [history.check_copied_rows(db, courses[item["prescription_id"]], recorded, editions, transfers=transfers)
              for item in items]
    windows = _review_intervals(courses, recorded, referenced, source_keys, on, through, bounded)
    for day, _, events, decisions, overlaps in windows:
        if current:
            reasons = defaultdict(set)
            _check_current(current, events, decisions, reasons)
            for row, _, _ in _overlapping_lines(_product_pairs(present, present), overlaps):
                reasons[row["position"]].add("relation_missing")
            for pos, issues in reasons.items():
                if day <= current_ends.get(pos, through):
                    result["current_reasons"][pos].update(issues)
        for item, lineage in zip(items, copied, strict=True):
            source = group(item)
            rows = _review_rows(item["rows"], item["skipped"], events, decisions, overlaps, day)
            if day in renewals[source]:
                latest = courses[renewals[source][day][0]]
                matches = _renewed_positions(courses[item["prescription_id"]], latest)
                refs = [_line(latest, i) for i in range(1, len(latest["lines"]) + 1)]
                skipped = [ref for ref in item["skipped"] if ref["issued_on"] >= day]
                renewed[source] = matches, refs, skipped
            if source in renewed:
                matches, refs, skipped = renewed[source]
                newer = _review_rows(refs, skipped, events, decisions, overlaps, day)
                _check_renewal(rows, newer, matches)
            for ref, row in zip(item["rows"], rows, strict=True):
                if day > source_ends.get(_key(ref), through):
                    continue
                for slot, issues in row["checks"].items():
                    ref["checks"][slot].update(issues)
                ref["references"].update(row["references"])
            # 複製元の行が今回の時点で外れていても中止とは断定せず、継続の確認を求める。
            for position, index, old, anchor_slot, at in lineage.stops:
                ref = item["rows"][position - 1]
                if day > source_ends.get(_key(ref), through):
                    continue
                for slot, issues in ref["checks"].items():
                    if anchor_slot in (None, slot) and _lineage_holds(events, decisions, day, slot, index, old, at):
                        issues.add("continuation_unknown")
                        event = events[index]
                        ref["references"].add((event["prescription_id"], event["version"], event["number"]))
    for item, lineage in zip(items, copied, strict=True):
        source = group(item)
        history.check_fills(item, regulars[source], courses)
        for position in lineage.held:
            for checks in item["rows"][position - 1]["checks"].values():
                checks.add("continuation_unknown")
        if issued_on is not None:
            history.check_rows(item, courses[item["prescription_id"]], recorded, through, source_ends)
        for position, transfer in lineage.transfers.items():
            if (issued_on or on) < transfer.starts_on:
                continue
            ref = item["rows"][position - 1]
            for checks in ref["checks"].values():
                if not checks.intersection(_EXCLUDED):
                    checks.add(CARE_TRANSFER)
                    ref["references"].add(transfer.reference)
                    ref.update(transfer_on=transfer.starts_on, transfer_evidence="pharmacist")
        prescription_issues = {ref["reason"] for ref in item.get("issues", ())}
        rows = item["rows"] = [_summarize(ref, prescription_issues) for ref in item["rows"]]
        item["positions"] = [row["position"] for row in rows if row["status"] == "eligible"]
        item["excluded_count"] = sum(row["status"] == "excluded" for row in rows)
        item["review_count"] = sum(row["status"] == "review" for row in rows)
        basis = [on, through, item, evidence, renewals[source]]
        if issued_on is not None:
            basis.extend((issued_on, used, current_id))
        item["revision"] = payload_hash(basis)
    return result


def _issued_regular(db, patient, issued_on, on, through, *, used="", current=None):
    """今回の処方日を指定した照合では、壊れた保存内容を読み飛ばして別の版を選ばない。"""
    try:
        return _regular(db, patient, on, through, used, issued_on=issued_on, current=current)
    except (json.JSONDecodeError, RecursionError):
        return _unreadable(patient, issued_on, on, through)


def check_regular_copy(db, patient, origin, values, cleaned, expected_key, expected_version):
    """保存時にも候補を読み直す。除外行・判断待ち・別時点を自動複製の元にできない。"""
    request = values["regular_copy"]
    required = {"on", "through", "revision", "positions"}
    if (not isinstance(request, dict) or request.keys() not in (required, required | {"issued_on"},
                                                              required | {"issued_on", "used"})
            or not positive(expected_version) or not expected_key):
        raise InvalidFields(["regular_copy"])
    if "issued_on" in request:
        if not calendar_date(request["issued_on"]) or request["issued_on"] != values["issued_on"]:
            raise InvalidFields(["regular_copy.issued_on"])
        result = _issued_regular(db, patient, request["issued_on"], request["on"], request["through"],
                                 used=request.get("used", ""))
    else:
        result = _regular(db, patient, request["on"], request["through"])
    match = next((item for item in result["items"] if item["prescription_id"] == origin["prescription_id"]), None)
    if (not match or match["source_key"] != expected_key or match["revision"] != request["revision"]
            or match["version"] != expected_version or origin["version"] != expected_version):
        raise Conflict("version_conflict")
    positions, lines = request["positions"], values["lines"]
    if (not isinstance(positions, list) or len(positions) != len(lines) or not match["positions"]
            or any(pos is not None and not positive(pos) for pos in positions)
            or sorted(pos for pos in positions if pos) != match["positions"]
            or "copy_row_ids" in values and values["copy_row_ids"] != positions):
        raise InvalidFields(["regular_copy.positions"])
    if origin.get("note") and (values.get("note") or "").strip() == origin["note"]:
        raise InvalidFields(["note"])
    if "issued_on" in request:
        history.check_copy(db, match, origin, values, cleaned)
    else:
        # 開始日だけを送る旧形式では用量を修正できる。修正後の剤ごとに時点数と照合する。
        shared = history.shared_rps(cleaned)
        for pos, line in zip(positions, cleaned, strict=True):
            if pos and not directions.timing_count_matches(line, line_timings(line), shared=line["rp_no"] in shared):
                raise InvalidFields(["regular_copy.positions"])
    for pos, line in zip(positions, lines, strict=True):
        if pos is None:
            continue
        old = origin["lines"][pos - 1]
        start = line.get("started_on") or values["issued_on"]
        if (not request["on"] <= start <= request["through"] or values["issued_on"] < origin["issued_on"]
                or not _within_line_period(line, start)
                or product(old) != product(line) or set(old.get("timings") or ()) != set(line.get("timings") or ())
                or set(line_timings(old)) != set(line_timings(line))
                or old.get("comment") and (line.get("comment") or "").strip() == old["comment"]):
            raise InvalidFields(["regular_copy.positions"])


def regular_references(db, patient, current, *, on=None, through=None, used="", for_schedule=False):
    """同じ患者の検証済みプレビューまたは有効版に対応する元行を読み取る。日付は適用しない。"""
    if current["patient_id"] != patient:
        raise ValueError("not_found")
    issued = current["issued_on"]
    first = issued if on is None else on
    result = _issued_regular(db, patient, issued, first, first if through is None else through,
                             used=used, current=current)
    return {"patient_id": patient, "current": current.get("prescription_id"),
            "current_version": current.get("version", current.get("current_version")),
            **history.references(db, result, current, for_schedule=for_schedule)}


def preview_references(db, draft, request, *, for_schedule=False):
    """患者・処方日・複製元は検査済みの入力に従う。照会条件で複製時の除外を取り消さない。"""
    if (not isinstance(request, dict) or request.keys() - {"on", "through", "used"}
            or any(not calendar_date(request[key]) for key in ("on", "through") if key in request)
            or not isinstance(request.get("used", ""), str)):
        raise InvalidFields(["regular_references"])
    if "regular_copy" in draft:
        copy = draft["regular_copy"]
        checked = {"on": copy["on"], "through": copy["through"], "used": copy.get("used", "")}
        if any(checked[key] != value for key, value in request.items()):
            raise InvalidFields(["regular_references"])
        request = checked
    if "through" in request and request["through"] < request.get("on", draft["issued_on"]):
        raise InvalidFields(["regular_references"])
    return regular_references(db, draft["patient_id"], draft, for_schedule=for_schedule, **request)


def _regular_window(params):
    """HTTP の5項目に収めるため、今回の処方日か登録済みの版がある場合だけ両端をまとめて受け取る。"""
    window = params["regular_window"]
    if (not isinstance(window, str) or {"on", "through"} & params.keys()
            or not (params.get("issued_on") or "current" in params)):
        raise ValueError("bad_request")
    on, _, through = window.partition(",")
    if not calendar_date(on) or not calendar_date(through) or through < on:
        raise ValueError("bad_request")
    return {key: value for key, value in params.items() if key != "regular_window"} | {"on": on, "through": through}


def read(db, patient, params):
    """Called from the scoped prescriptions read, in its existing snapshot."""
    if params["part"] == "previous-regular":
        if "regular_window" in params:
            params = _regular_window(params)
        if "current" in params or "current_version" in params:
            if set(params) - {"part", "patient", "current", "current_version", "on", "through"}:
                raise ValueError("bad_request")
            key, version = record_id(params.get("current")), record_id(params.get("current_version"))
            current = load_courses(db, patient, {key}).get(key)
            if not current:
                raise ValueError("not_found")
            if current["version"] != version or current["voided_at"] is not None:
                raise Conflict("version_conflict")
            return regular_references(db, patient, current, on=params.get("on"), through=params.get("through"))
        if "issued_on" in params or "on" not in params:
            issued = params.get("issued_on", "")
            on = params.get("on", issued)
            if (set(params) - {"part", "patient", "issued_on", "on", "through", "used"}
                    or issued != "" and not calendar_date(issued) or "on" in params and not calendar_date(on)
                    or "through" in params and not calendar_date(params["through"])):
                raise ValueError("bad_request")
            return _issued_regular(db, patient, issued, on, params.get("through", on), used=params.get("used", ""))
    on = params.get("on")
    if not calendar_date(on):
        raise ValueError("bad_request")
    if params["part"] == "medication-changes":
        return _detail(db, patient, params, on)
    used = params.get("used", "")
    if not isinstance(used, str) or set(params) - {"part", "patient", "on", "through", "used"}:
        raise ValueError("bad_request")
    ids = {record_id(token) for token in used.split(",")} if used else set()
    return _regular(db, patient, on, params.get("through", on), ids)
