"""両方の原資料を残したまま、同じ観察範囲の相違と別の場面・時点を分ける。"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re

from homecare_fields import InvalidFields
from mcs_values import payload_hash

REASONS = {"conflict": "同じ場面で異なる報告", "other_scope": "観察範囲が違います",
           "other_time": "別の時点の記録", "quoted": "過去の報告の引用", "unknown": "比較条件が不足しています",
           "agree": "同じ範囲で一致"}
_CONDITIONS = ("target", "place", "scene", "role", "condition", "scale", "unit", "denominator")
_UNOBSERVED = {"", "不明", "未確認", "未観察", "観察なし", "記録なし", "unknown", "unclear"}
_OPPOSITES = ({"あり", "なし"}, {"有", "無"}, {"set", "empty"}, {"設置", "空"}, {"服用", "未服用"})


def unobserved(value):
    return value in _UNOBSERVED


def scope(row):
    return row.get("confirmation") or row.get("witness") or {}


def moment(row):
    """Never supply an observation time from when the message arrived."""
    return scope(row).get("observed_at") or row.get("observed_day") or ""


def number(value):
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
        try:
            return Decimal(value)
        except InvalidOperation:
            pass
    return None


def comparable(row):
    checked = scope(row)
    if "witness" in row and (not checked["starts_on"] or checked["scene"] not in ("morning", "noon", "evening", "bedtime", "waking")
                             or checked["method"] == "direct" and not checked["witnessed"]):
        return False
    return bool(moment(row) and row["subject"] in ("patient", "family") and row["source_kind"] != "quoted"
                and row["state"] not in ("plan", "unconfirmed") and not row["needs_review"]
                and all(not unobserved(checked.get(key, "")) for key in
                        ("target", "place", "scene", "informant", "method", "value")))


def conditions(row):
    fields = scope(row)
    return (row["item"], row["subject"], *(fields.get(key, "") for key in _CONDITIONS))


def measured(row):
    value = scope(row)
    return (number(value.get("value")) is not None and all(value.get(k, "") not in _UNOBSERVED
            for k in ("scale", "unit", "denominator", "condition")))


_MEALS = {"breakfast": "morning", "lunch": "noon", "dinner": "evening"}
_CONTAINERS = {"カレンダー": "calendar", "袋": "bag", "箱": "box"}
_SETUP = {"設置済み": "設置", "セット済み": "設置", "設置": "設置", "set": "設置", "空": "空", "empty": "空"}


def _medication(row):
    """Only an explicitly checked slot may bridge a reported value and a physical observation."""
    fields = scope(row)
    target = fields.get("target_text", "") if "witness" in row else fields.get("target", "")
    scene, container = fields.get("scene"), fields.get("condition")
    return {**fields, "target": target, "scene": _MEALS.get(scene, scene),
            "condition": _CONTAINERS.get(container, container), "value": _SETUP.get(fields.get("value"))}


def _mixed_relation(first, second):
    a, b = _medication(first), _medication(second)
    for key in ("scene", "place", "condition", "role"):
        if a.get(key, "") not in _UNOBSERVED and b.get(key, "") not in _UNOBSERVED and a[key] != b[key]:
            return "other_scope"
    start, end = a.get("observed_at", ""), b.get("observed_at", "")
    if start and end and (start[:10] != end[:10] or len(start) == len(end) == 16 and start != end):
        return "other_time"
    if (not comparable(first) or not comparable(second) or len(start) != 16 or start != end
            or not a["value"] or not b["value"] or a["condition"] not in _CONTAINERS.values()
            or any(not v.get(k) for v in (a, b) for k in ("target", "starts_on", "ends_on", "condition"))):
        return "unknown"
    if (a["starts_on"], a["ends_on"]) != (b["starts_on"], b["ends_on"]):
        return "other_scope"
    if any(a.get(key, "") != b.get(key, "") for key in _CONDITIONS):
        return "unknown"
    return "agree" if a["value"] == b["value"] else "conflict"


def classify(first, second):
    """Symmetric comparison. A different source or profession is never a tie breaker."""
    if first["source_kind"] == "quoted" or second["source_kind"] == "quoted":
        return "quoted"
    if first["subject"] == "unknown" or second["subject"] == "unknown":
        return "unknown"
    if (first["subject"], first["item"]) != (second["subject"], second["item"]):
        return "other_scope"
    if ("witness" in first) != ("witness" in second):
        return _mixed_relation(first, second) if first["item"] == "medication" else "unknown"
    a, b = scope(first), scope(second)
    for key in _CONDITIONS:
        left, right = a.get(key, ""), b.get(key, "")
        if left not in _UNOBSERVED and right not in _UNOBSERVED and left != right:
            return "other_scope"
    start, end = moment(first), moment(second)
    if start and end and (start[:10] != end[:10] or len(start) == len(end) == 16 and start != end):
        return "other_time"
    if not (comparable(first) and comparable(second)) or start != end:
        return "unknown"
    interval = ("starts_on", "ends_on")
    if any(a.get(key) != b.get(key) for key in interval):
        return "other_scope" if a.get("starts_on") and b.get("starts_on") else "unknown"
    if conditions(first) != conditions(second) or (len(start) == 10 and not a.get("starts_on")):
        return "unknown"
    left, right = a["value"], b["value"]
    if measured(first) and measured(second):
        return "agree" if number(left) == number(right) else "conflict"
    if {left, right} in _OPPOSITES:
        return "conflict"
    if left == right and number(left) is None:
        return "agree"
    return "unknown"


def _pairs(items, adjacent):
    # Keep each same-time disagreement in its own group even after a later report. Only adjacent
    # observations and one reference per value group are needed; do not expand every pair in a history.
    groups = defaultdict(list)
    slots, medication = {}, {}
    for row in items:
        groups[row["item"]].append(row)
    for group in groups.values():
        ordered = sorted(group, key=lambda r: (moment(r), r["key"]))
        for first, second in zip(ordered, ordered[1:]):
            if adjacent is None or adjacent(first["item"], (moment(first), first["key"]), (moment(second), second["key"])):
                yield first, second
        previous = None
        for row in ordered:
            if comparable(row):
                if previous is not None:
                    yield previous, row
                previous = row
                slot = (conditions(row), moment(row), scope(row).get("starts_on"),
                        scope(row).get("ends_on"))
                first = slots.setdefault(slot, row)
                if first is not row:
                    yield first, row
                if row["item"] == "medication":
                    checked = _medication(row)
                    if checked["target"] and checked["value"]:
                        key = (row["subject"], moment(row), checked.get("starts_on"), checked.get("ends_on"),
                               *(checked.get(k, "") for k in _CONDITIONS))
                        peers = medication.setdefault(key, {})
                        physical = "witness" in row
                        for (witness, _), peer in peers.items():
                            if witness != physical:
                                yield peer, row
                        peers.setdefault((physical, checked["value"]), row)


def source_identity(source):
    return source["kind"], source["row_key"], source["source_id"], source.get("link", 0)


def post_replacements(items, *, include_facts=False):
    """A revised post or OCR page can contain several observations. Never choose one by publication order."""
    grouped = defaultdict(list)
    for row in items:
        source = row["source"]
        if source["kind"] in ("post", "attachment_ocr"):
            key = (source_identity(source), row["item"])
            grouped[key].append(row)
            # OCR requires an unambiguous page even if the same text reappears.
            if include_facts and source["kind"] == "post":
                grouped[key + (source["fact_id"],)].append(row)
    return {key: rows[0] for key, rows in grouped.items() if len(rows) == 1}


def replacement(source, item, posts, *, was_single):
    """A changed fact id requires a single observation on both sides of the correction."""
    key = (source_identity(source), item)
    exact = posts.get(key + (source["fact_id"],))
    if exact:
        return exact
    row = posts.get(key)
    if row and (source["fact_id"] == row["source"]["fact_id"] or was_single):
        return row
    return None


def prior_decisions(events):
    """Only allow a changed fact ID when no later decision saw a non-unique source."""
    # _events returns newest first. A comparison can establish ambiguity even when
    # the post was not confirmed again, and vice versa. Never change the saved scope.
    blocked = set()
    for event in events:
        if event["kind"] == "confirm":
            keys = [event["subject_key"]]
            single = keys if event.get("single_fact") else ()
        elif event["kind"] == "resolve":
            keys = event["scope"]["rows"]
            single = event.get("single_rows", ())
        else:
            continue
        eligible = set()
        for key, source in zip(keys, event["sources"], strict=True):
            ref = (source_identity(source), event["item"])
            if key not in single:
                blocked.add(ref)
            elif ref not in blocked:
                eligible.add(key)
        yield event, eligible


def _fact(source, item, successors):
    if source["kind"] == "observation" and source["source_id"] in successors:
        source = successors[source["source_id"]]["source"]
    return source_identity(source), item, source["fact_id"]


def prior_pairs(items, events, successors):
    """Share the same current pair for reopening and missing-counterpart checks."""
    if not any(e["kind"] == "resolve" for e in events):
        return
    by_key = {row["key"]: row for row in items}
    posts = post_replacements(items, include_facts=True)
    seen = set()
    for event, single in prior_decisions(events):
        item = event["item"]
        if event["kind"] != "resolve":
            continue
        pair = frozenset(_fact(s, item, successors) for s in event["sources"])
        if pair in seen:
            continue
        seen.add(pair)
        found = []
        for key, source in zip(event["scope"]["rows"], event["sources"], strict=True):
            row = by_key.get(key)
            if source["kind"] == "observation":
                row = row or successors.get(source["source_id"])
            else:
                row = row or replacement(source, item, posts, was_single=key in single)
            found.append(row)
        yield event, found


def _with_previous(items, events, successors, adjacent):
    replaced = successors if successors is not None else {
        row["replaces"]: row for row in items if row.get("replaces")}
    for _, found in prior_pairs(items, events, replaced):
        if all(found) and found[0] is not found[1]:
            yield found[0], found[1], True
    for first, second in _pairs(items, adjacent):
        yield first, second, False


def comparisons(items, events=(), *, visible=None, successors=None, adjacent=None):
    decisions = {e["subject_key"]: e for e in events if e["kind"] == "resolve"}
    result = {}
    for a, b, reopened in _with_previous(items, events, successors, adjacent):
        if visible is not None and (a["key"] not in visible or b["key"] not in visible):
            continue
        first, second = sorted((a, b), key=lambda row: (moment(row), row["key"]))
        refs = [first["key"], second["key"]]
        versions = [r.get("version", 1) for r in (first, second)]
        key = payload_hash(["state-pair", sorted(zip(refs, versions))])
        if key in result:
            continue
        relation = classify(first, second)
        result[key] = dict(key=key, version=1, item=first["item"], label=first["label"], day=moment(second)[:10],
                           reason=REASONS[relation], relation=relation, rows=refs,
                           sources=[first["source"], second["source"]])
        pair = result[key]
        pair["versions"] = versions
        event = decisions.get(key)
        if event and event["sources"] == pair["sources"]:
            pair["version"] = event["version"] + 1
            pair["resolution"] = {k: event[k] for k in ("decision", "actor", "actor_name", "created_at", "reason")}
            pair["pending"] = event["decision"] == "unresolved"
        else:
            pair["pending"] = relation == "conflict" or reopened
            if reopened:
                pair["reason"] = "根拠の変更を再確認・" + pair["reason"]
    return sorted(result.values(), key=lambda pair: (pair["pending"], pair["day"], pair["key"]), reverse=True)


def resolve(pair, decision, values):
    if values or decision not in ("different_time", "different_scope", "corrected", "unresolved"):
        raise InvalidFields(["decision"])
    return pair["item"], pair["sources"], {k: pair[k] for k in ("rows", "versions", "relation")}
