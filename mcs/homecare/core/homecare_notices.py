"""台帳のお知らせ: 保存する記録ではなく、台帳の今の状態から読むたびに計算する。確認済みの事実だけを残す。"""
from __future__ import annotations

import sqlite3
import time

from homecare_records import InvalidFields, calendar_date, require_actor, text_field
from homecare_store import audit, transaction
from homecare_visits import CARE_VISITS, site_today
from mcs_util import positive

# The core's rules. Weights: high=要対応 (act), normal=要確認 (confirm what happened).
RULES = {"core.no_next_visit": {"label": "次の訪問が決まっていない", "priority": "high"},
         "core.overdue_visit": {"label": "予定日を過ぎた訪問が残っている", "priority": "normal"}}


def _overdue(db, registry, today):
    """Planned visits whose day has passed, one notice per visit."""
    visit_kinds = getattr(registry, "visit_kinds", {}) if registry is not None else {}
    rows = db.execute(
        "SELECT visit_id, patient_id, kind, visit_date FROM visits WHERE status='planned' AND visit_date<?",
        (today,)).fetchall()
    return [{"rule": "core.overdue_visit", "module": "core", "patient_id": row["patient_id"],
             "key": f"visit:{row['visit_id']}", "visit_id": row["visit_id"],
             "due": row["visit_date"], "detail": f"{visit_kinds.get(row['kind'], '訪問')}の予定が残っています"}
            for row in rows]


def _no_next(db, registry, today, actives):
    """Active patients without a next planned visit, counted per module's visit-kind prefix."""
    # core.other is the overflow kind, not a care relationship: it suppresses the notice but never creates affinity.
    reg_modules = getattr(registry, "modules", ()) if registry is not None else ()
    modules = [module for module in reg_modules if module.visit_kinds and module.name != "core"]
    single = len(modules) <= 1
    # Only the kinds each patient has and has planned from today on are read, never every visit row.
    planned = db.execute(f"SELECT DISTINCT patient_id, kind FROM {CARE_VISITS} WHERE status='planned' AND visit_date>=?",
                         (today,)).fetchall()
    seen = [] if single else db.execute(f"SELECT DISTINCT patient_id, kind FROM {CARE_VISITS}").fetchall()
    out = []
    for module in (modules or [None]):
        prefix = tuple() if module is None else tuple(module.visit_kinds)
        if single:
            candidates = set(actives)
        else:
            candidates = {row["patient_id"] for row in seen if row["kind"] in prefix}
        has_planned = {row["patient_id"] for row in planned if single or row["kind"] in prefix}
        for patient_id in sorted(candidates - has_planned):
            if patient_id not in actives:
                continue
            out.append({"rule": "core.no_next_visit", "module": "core", "patient_id": patient_id,
                        "key": f"patient:{patient_id}" if single or module is None else f"patient:{patient_id}/{module.name}",
                        "visit_id": None, "due": "",
                        "detail": "次の訪問が決まっていません" if single or module is None
                        else f"{module.label}の次の訪問が決まっていません"})
        if single:
            break
    return out


def _module_rules(registry):
    """Rule metadata declared by core and enabled modules."""
    rules = {code: {"label": rule["label"], "priority": rule["priority"]} for code, rule in RULES.items()}
    if registry is None:
        return rules
    for module in getattr(registry, "modules", ()):
        declared = getattr(module, "notices", None)
        if not isinstance(declared, dict):
            continue
        for code, meta in declared.items():
            if not isinstance(code, str) or not code.startswith(f"{module.name}."):
                continue
            if isinstance(meta, dict):
                label = meta.get("label") if isinstance(meta.get("label"), str) else code
                priority = meta.get("priority") if meta.get("priority") in ("high", "normal") else "normal"
            else:
                label = meta if isinstance(meta, str) else code
                priority = "normal"
            rules[code] = {"label": label, "priority": priority}
    return rules


def _module_notices(db, registry, today):
    """Collect notices from occupation modules' hooks; a failed hook is named in the returned
    ``unavailable`` instead of vanishing — zero notices and an unreadable module must never look alike."""
    if registry is None:
        return [], []
    out, unavailable = [], []
    for module in getattr(registry, "modules", ()):
        if getattr(module, "name", None) == "core":
            continue
        hook = getattr(getattr(module, "api", None), "notices", None)
        if not callable(hook) and callable(getattr(module, "notices", None)):
            hook = module.notices
        if not callable(hook):
            continue
        declared = getattr(module, "notices", None)
        declared_dict = declared if isinstance(declared, dict) else {}
        try:
            items = hook(db, today)
        except (sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
            items = None
        problem = {"module": module.name, "label": getattr(module, "label", None) or module.name}
        if not isinstance(items, (list, tuple)):
            unavailable.append(problem)
            continue
        previous = len(out)
        prefix = f"{module.name}."
        for item in items:
            if not isinstance(item, dict):
                continue
            rule = item.get("rule")
            if not isinstance(rule, str) or not rule.startswith(prefix):
                continue
            if declared_dict and rule not in declared_dict:
                continue
            patient_id = item.get("patient_id")
            if type(patient_id) is not int or patient_id <= 0:
                continue
            key = item.get("key")
            if not isinstance(key, str) or not key:
                continue
            meta = declared_dict.get(rule)
            default_label = meta.get("label") if isinstance(meta, dict) else meta
            default_priority = meta.get("priority") if isinstance(meta, dict) else "normal"
            priority = item.get("priority", default_priority)
            if priority not in ("high", "normal"):
                priority = "normal"
            label = item.get("label") if isinstance(item.get("label"), str) and item["label"] else (
                default_label if isinstance(default_label, str) and default_label else rule)
            visit_id = item.get("visit_id")
            out.append({
                "rule": rule,
                "module": module.name,
                "patient_id": patient_id,
                "key": key,
                "visit_id": visit_id if type(visit_id) is int else None,
                "due": item.get("due") if isinstance(item.get("due"), str) else "",
                "detail": item.get("detail") if isinstance(item.get("detail"), str) else "",
                "priority": priority,
                "label": label,
                "notice_id": f"{module.name}:{rule}:{key}",
            })
        if len(out) - previous != len(items):
            # Keep usable entries, but never claim a complete count after discarding malformed rows.
            unavailable.append(problem)
    return out, unavailable


def compute(db, registry=None, today=None, *, unavailable=None):
    """Every live notice of the ledger, computed in a fixed number of queries regardless of patient count.

    ``unavailable`` — a list, when given — collects the module hooks whose read failed, so every
    surface can tell a partial answer apart from a whole one."""
    today = today or site_today()
    actives = {row["patient_id"]: row for row in db.execute(
        "SELECT patient_id, name FROM patients WHERE status='active'").fetchall()}
    rows = _overdue(db, registry, today) + _no_next(db, registry, today, actives)
    for row in rows:
        rule = RULES[row["rule"]]
        row["priority"] = rule["priority"]
        row["label"] = rule["label"]
        row["notice_id"] = f"{row['module']}:{row['rule']}:{row['key']}"
    module_rows, failed = _module_notices(db, registry, today)
    rows.extend(module_rows)
    if unavailable is not None:
        unavailable.extend(failed)
    return rows


def live_acks(db, today):
    """Acks that suppress a notice right now: not undone, and either key-bound or not yet expired."""
    out = {}
    rows = db.execute(
        "SELECT notice_key, ack_id, until, note, acked_by, acked_at FROM notice_acks WHERE unacked_at IS NULL "
        "ORDER BY ack_id").fetchall()
    for row in rows:  # the newest acknowledgement of a key is its current state
        out[row["notice_key"]] = dict(row)
    return {key: row for key, row in out.items() if not row["until"] or row["until"] >= today}


def listing(db, registry, today, *, include_acked=False, patients=None):
    """Notices for the screen: live ones minus suppressed, with counts by weight.

    ``patients`` limits the rows to those patients (None includes all, empty none) (#1206).
    A module whose read failed is named in ``unavailable`` — never folded into zero."""
    failed = []
    rows = compute(db, registry, today, unavailable=failed)
    if patients is not None:
        rows = [row for row in rows if row["patient_id"] in patients]
    acks = live_acks(db, today)
    names = {row["patient_id"]: row["name"] for row in db.execute(
        "SELECT patient_id, name FROM patients WHERE patient_id IN (%s)"
        % ",".join(str(int(pid)) for pid in sorted({row["patient_id"] for row in rows}) or [0])).fetchall()}
    for row in rows:
        row["patient"] = names.get(row["patient_id"], "")
    items, acked = [], []
    for row in rows:
        ack = acks.get(row["notice_id"])
        (acked if ack else items).append({**row, **({"ack": ack} if ack else {})})
    rules = _module_rules(registry)
    for row in rows:
        if row["rule"] not in rules:
            rules[row["rule"]] = {"label": row["label"], "priority": row["priority"]}
    result = {"items": items,
              "counts": {"high": sum(1 for row in items if row["priority"] == "high"),
                         "normal": sum(1 for row in items if row["priority"] == "normal"),
                         "acked": len(acked)},
              "rules": rules}
    if include_acked:
        result["acked_items"] = acked
    if failed:
        result["unavailable"] = failed
    return result


def ack_tx(db, values, *, actor, patients=None):
    """The checked acknowledgement inside a caller's transaction; it names the exact notice it covers.

    ``patients`` limits the notices as in ``listing``: outside it, a live notice and a missing one get the
    same refusal (#1206)."""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = []
    require_actor(db, actor)
    key = values.get("notice_id")
    if not isinstance(key, str) or not key:
        bad.append("notice_id")
    until = values.get("until") or ""
    if until and not calendar_date(until):
        bad.append("until")
    note = text_field(values, bad, "note", 200)
    if not until and not note:
        # An acknowledgement carries when it ends or why, so a notice never just disappears.
        bad.append("until")
    if bad:
        raise InvalidFields(sorted(set(bad)))
    parts = key.split(":", 2)
    if len(parts) != 3:
        raise InvalidFields(["notice_id"])
    module, rule, _target = parts
    # The notice must exist right now; acknowledging a phantom hides nothing but writes a lie.
    today = values.get("today") or site_today()
    registry = values.get("_registry")
    current = {row["notice_id"]: row for row in compute(db, registry, today)
               if patients is None or row["patient_id"] in patients}
    if key not in current:
        raise ValueError("not_found" if patients is None else "project_not_allowed")
    patient_id = current[key]["patient_id"]
    now = time.time()
    ack_id = db.execute(
        "INSERT INTO notice_acks(notice_key,rule,module,patient_id,acked_by,acked_at,until,note) VALUES(?,?,?,?,?,?,?,?)",
        (key, rule, module, patient_id, actor, now, until, note)).lastrowid
    audit(db, actor, "notice.ack", ack_id, None, {"notice_key": key, "until": until, "note": note})
    return {"ack_id": ack_id, "notice_key": key, "until": until}


def ack(db, values, *, actor, patients=None):
    """Acknowledge one notice with its end date or a reason; it comes back when the date passes or the state changes."""
    with transaction(db):
        return ack_tx(db, values, actor=actor, patients=patients)


def unack_tx(db, ack_id, *, actor):
    """The checked undo of an acknowledgement inside a caller's transaction; nothing is deleted."""
    if not db.in_transaction:
        raise RuntimeError("notice write outside transaction")
    require_actor(db, actor)
    if not positive(ack_id):
        raise InvalidFields(["ack_id"])
    row = db.execute("SELECT * FROM notice_acks WHERE ack_id=?", (ack_id,)).fetchone()
    if row is None or row["unacked_at"] is not None:
        raise ValueError("not_found")
    db.execute("UPDATE notice_acks SET unacked_by=?, unacked_at=? WHERE ack_id=?", (actor, time.time(), ack_id))
    audit(db, actor, "notice.unack", ack_id, dict(row), None)
    return {"ack_id": ack_id, "notice_key": row["notice_key"]}


def unack(db, ack_id, *, actor):
    """Undo an acknowledgement; the notice shows again."""
    with transaction(db):
        return unack_tx(db, ack_id, actor=actor)


def counts(db, registry, today, *, staff_id=None, unavailable=None):
    """Per-rule counts of the live notices: code, label, weight and number only — never a patient id or name.

    ``staff_id`` narrows the count to the patients of that staff member's open care-team rows (#686).
    ``unavailable`` — a list, when given — collects the module hooks whose read failed.
    """
    rows = compute(db, registry, today, unavailable=unavailable)
    acks = live_acks(db, today)
    if staff_id is not None:
        mine = {row["patient_id"] for row in db.execute(
            "SELECT patient_id FROM care_team WHERE staff_id=? AND ended_at IS NULL", (staff_id,)).fetchall()}
        rows = [row for row in rows if row["patient_id"] in mine]
    out = {}
    order = {"high": 0, "normal": 1}
    for row in rows:
        if row["notice_id"] in acks:
            continue
        entry = out.setdefault(row["rule"], {"rule": row["rule"], "label": row["label"],
                                             "priority": row["priority"], "count": 0})
        entry["count"] += 1
    return sorted(out.values(), key=lambda entry: (order.get(entry["priority"], 2), entry["rule"]))
