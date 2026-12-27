"""両方の原資料を残したまま、同じ観察範囲の相違と別の場面・時点を分ける。"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import re

import homecare_records as records
from mcs_util import payload_hash

REASONS = {"conflict": "同じ場面で異なる報告", "other_scope": "観察範囲が違います",
           "other_time": "別の時点の記録", "quoted": "過去の報告の引用", "unknown": "比較条件が不足しています",
           "agree": "同じ範囲で一致"}
_CONDITIONS = ("target", "place", "scene", "role", "condition", "scale", "unit", "denominator")
_UNOBSERVED = {"", "不明", "未確認", "未観察", "観察なし", "記録なし", "unknown", "unclear"}
_OPPOSITES = ({"あり", "なし"}, {"有", "無"}, {"set", "empty"}, {"設置", "空"}, {"服用", "未服用"})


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
                and all(checked.get(key, "") not in _UNOBSERVED for key in
                        ("target", "place", "scene", "informant", "method", "value")))


def conditions(row):
    fields = scope(row)
    return (row["item"], row["subject"], *(fields.get(key, "") for key in _CONDITIONS))


def measured(row):
    value = scope(row)
    return (number(value.get("value")) is not None and all(value.get(k, "") not in _UNOBSERVED
            for k in ("scale", "unit", "denominator", "condition")))


def classify(first, second):
    """Symmetric comparison. A different source or profession is never a tie breaker."""
    if first["source_kind"] == "quoted" or second["source_kind"] == "quoted":
        return "quoted"
    if first["subject"] == "unknown" or second["subject"] == "unknown":
        return "unknown"
    if (first["subject"], first["item"]) != (second["subject"], second["item"]):
        return "other_scope"
    if ("witness" in first) != ("witness" in second):
        return "unknown"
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


def _pairs(items):
    # Keep each same-time disagreement in its own group even after a later report. Only adjacent
    # observations and one reference per value group are needed; do not expand every pair in a history.
    groups = defaultdict(list)
    slots = {}
    for row in items:
        groups[row["item"]].append(row)
    for group in groups.values():
        ordered = sorted(group, key=lambda r: (moment(r), r["key"]))
        yield from zip(ordered, ordered[1:])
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


def _identity(source):
    return source["kind"], source["row_key"], source["source_id"], source.get("link", 0)


def _with_previous(items, decisions):
    yield from _pairs(items)
    by_key = {row["key"]: row for row in items}
    replaced = {row["replaces"]: row for row in items if row.get("replaces")}
    for event in decisions.values():
        found = [by_key.get(key) or (replaced.get(src["source_id"]) if src["kind"] == "observation" else None)
                 for key, src in zip(event["scope"]["rows"], event["sources"], strict=True)]
        if all(found):
            yield tuple(found)


def comparisons(items, events=()):
    decisions = {e["subject_key"]: e for e in events if e["kind"] == "resolve"}
    prior = {tuple(sorted(_identity(s) for s in e["sources"])) for e in decisions.values()}
    result = {}
    for a, b in _with_previous(items, decisions):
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
        originals = [_identity(dict(r["source"], source_id=r.get("replaces") or r["source"]["source_id"]))
                     for r in (first, second)]
        reopened = tuple(sorted(originals)) in prior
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
        raise records.InvalidFields(["decision"])
    return pair["item"], pair["sources"], {k: pair[k] for k in ("rows", "versions", "relation")}
