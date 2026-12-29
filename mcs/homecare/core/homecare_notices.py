"""台帳のお知らせ: 保存する記録ではなく、台帳の今の状態から読むたびに計算する。確認済みの事実だけを残す。"""
from __future__ import annotations

import time

from homecare_modules import UNNAMED_VISIT, read_hook
import homecare_received_documents as received
from homecare_records import InvalidFields, calendar_date, require_actor, text_field
from homecare_store import Conflict, audit, transaction
from homecare_visits import CARE_VISITS, site_today
import homecare_workflows
from mcs_util import positive

# The core's rules. Weights: high=要対応 (act), normal=要確認 (confirm what happened).
RULES = {"core.no_next_visit": {"label": "次の訪問が決まっていない", "priority": "high"},
         "core.overdue_visit": {"label": "予定日を過ぎた訪問が残っている", "priority": "normal"},
         "core.visit_contact": {"label": "訪問前の連絡の確定が記録されていない", "priority": "normal"}}
# Rules of the declared workflows (#1190), by what homecare_workflows.alerts found. They exist, on the screen too, only
# while an enabled module declares a workflow.
WORKFLOW_RULES = {"core.workflow_overdue": {"label": "工程の期限を過ぎている", "priority": "high"},
                  "core.workflow_soon": {"label": "工程の期限が近い", "priority": "normal"},
                  "core.workflow_missing": {"label": "月ごとの工程の記録が見つからない", "priority": "normal"}}
# Rules of the received documents' periods (#1181), in the same way only while a module declares a kind of them.
RECEIVED_RULES = {"core.received_expired": {"label": "受け取った文書の有効期間が過ぎている", "priority": "high"},
                  "core.received_soon": {"label": "受け取った文書の有効期間の終わりが近い", "priority": "normal"}}


def _core_rules(registry):
    return {**RULES, **(WORKFLOW_RULES if getattr(registry, "workflows", None) else {}),
            **(RECEIVED_RULES if getattr(registry, "received_kinds", None) else {})}


def _overdue(db, registry, today):
    """Planned visits whose day has passed, one notice per visit."""
    named = getattr(registry, "visit_kind_label", None) or (lambda kind: UNNAMED_VISIT)
    rows = db.execute(
        "SELECT visit_id, patient_id, kind, visit_date FROM visits WHERE status='planned' AND visit_date<?",
        (today,)).fetchall()
    return [{"rule": "core.overdue_visit", "module": "core", "patient_id": row["patient_id"],
             "key": f"visit:{row['visit_id']}", "visit_id": row["visit_id"],
             "due": row["visit_date"], "detail": f"{named(row['kind'])}の予定が残っています"}
            for row in rows]


def _visit_contacts(db, today):
    """One notice per visit whose contact deadline has passed. Its key names the appointment, not the state: a call
    without an answer changes the state but not what is still to be settled, and a moved visit is another matter.

    A visit agreed with another member of staff keeps its day and time, so its key also names that agreement and who
    visits now: an acknowledgement from before the change does not hide it."""
    import homecare_contacts  # 連絡の記録がお知らせを読むので、ここで読み込む
    rows = homecare_contacts.overdue_visits(db, today)
    agreed = homecare_contacts.reassigned(db, rows)
    return [{"rule": "core.visit_contact", "module": "core", "patient_id": row["patient_id"],
             "key": f"visit:{row['visit_id']}/{row['visit_date']}/{row['start_time'] or ''}"
                    + (f"/contact:{agreed[row['visit_id']]}/staff:{row['staff_id'] or ''}" if row["visit_id"] in agreed else ""),
             "visit_id": row["visit_id"],
             "due": row["visit_date"], "detail": homecare_contacts.PENDING_TEXTS[row["contact"]["state"]]}
            for row in rows]


def _visit_modules(registry):
    """The occupation modules with visit kinds. With two or more, core.no_next_visit is one notice per module."""
    # core.other is the overflow kind, not a care relationship: it suppresses the notice but never creates affinity.
    reg_modules = getattr(registry, "modules", ()) if registry is not None else ()
    return [module for module in reg_modules if module.visit_kinds and module.name != "core"]


def _no_next(db, registry, today, actives):
    """Active patients without a next planned visit, counted per module's visit-kind prefix."""
    modules = _visit_modules(registry)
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


def _workflows(db, registry, today):
    """One notice per workflow deadline or missing month; its key names the state and the deadline it is about, so an
    acknowledgement ends when the workflow moves on. The deadline is in ``detail``: ``due`` is shown as a visit's day."""
    return [{"rule": f"core.workflow_{row['standing']}", "module": "core", "patient_id": row["patient_id"],
             "key": (f"workflow:{row['workflow_id']}/{row['version']}" if row["workflow_id"]
                     else f"workflow:{row['patient_id']}/{row['kind']}/{row['period']}"),
             "visit_id": None, "due": "", "detail": row["text"]}
            for row in homecare_workflows.alerts(db, registry, today)]


def _received(db, registry, today):
    """One notice per received document in force whose period has ended or is near its end. Its key names the
    reversal that put the document back in force, so an acknowledgement from before the newer version does not hide it."""
    return [{"rule": f"core.received_{row['standing']}", "module": "core", "patient_id": row["patient_id"],
             "key": f"received:{row['receipt_id']}" + (f"/{row['restored_by']}" if row["restored_by"] else ""),
             "visit_id": None, "due": "", "detail": row["text"]}
            for row in received.alerts(db, registry, today)]


def _declared_rule(code, meta):
    """A module's rule is declared as its label alone or as a label with a weight; the code stands in for no label."""
    meta = meta if isinstance(meta, dict) else {"label": meta}
    label, priority = meta.get("label"), meta.get("priority")
    return {"label": label if isinstance(label, str) and label else code,
            "priority": priority if priority in ("high", "normal") else "normal"}


def _module_rules(registry):
    """Rule metadata declared by core and enabled modules."""
    rules = {code: {"label": rule["label"], "priority": rule["priority"]} for code, rule in _core_rules(registry).items()}
    for module in registry.modules if registry is not None else ():
        rules.update((code, _declared_rule(code, meta)) for code, meta in module.notices.items())
    return rules


def _module_reads(db, registry, today, name):
    """Each enabled module that has the hook ``name``, with its rows, or None when the read failed."""
    for module in registry.modules if registry is not None else ():
        hook = getattr(module.api, name, None)
        if hook is None:
            continue
        items = read_hook(hook, db, today)
        yield module, items if isinstance(items, (list, tuple)) else None


def _replaced(item):
    """The (rule, key) of each core notice this module row stands in for; empty for a row that replaces none."""
    covered, patient = item.get("supersedes"), f"patient:{item['patient_id']}"
    return {(covered, patient), (covered, f"{patient}/{item['module']}")} if covered in RULES else set()


def appointment(ident):
    """The id of core.visit_contact by its visit, day and time alone; any other id as it is."""
    return "/".join(ident.split("/")[:3]) if ident.startswith("core:core.visit_contact:") else ident


def answered_ids(row):
    """The ids of the notices one of ``compute``'s rows speaks for: its own, the one its visit had before the staff
    changed, and those it replaces."""
    return {row["notice_id"], appointment(row["notice_id"])} | {f"core:{rule}:{key}" for rule, key in _replaced(row)}


def standing_ids(db, registry, today, ids, *, unavailable):
    """The ids among ``ids`` whose condition holds on ``today``: those shown and those a shown row replaces.

    The key of core.no_next_visit names a module only while several have visit kinds. An id kept from before that
    number changed is judged by what it said, so the change of modules alone never makes its notice look gone.
    An id of core.visit_contact is judged by its appointment: another member of staff leaves it to be settled."""
    shown = set()
    for row in compute(db, registry, today, unavailable=unavailable):
        shown.update(answered_ids(row))
        # A producer can name the original contact key as <version>/<due>/revision-of:<key>.
        # Keep that matter open only. Do not transfer its acknowledgement, attach the new details
        # to the old call, or treat two different revisions as equivalent.
        revision, marker, original = row.get("key", "").partition("/revision-of:")
        if not marker or not original.startswith(f"patient:{row['patient_id']}/"):
            continue
        version, _, due = revision.partition("/")
        if (version.isascii() and version.isdecimal() and not version.startswith("0")
                and calendar_date(due) and due == row.get("due")):
            shown.add(f"{row['module']}:{row['rule']}:{original}")
    prefix, modules = "core:core.no_next_visit:patient:", {module.name for module in _visit_modules(registry)}

    def other_form(ident):
        if not ident.startswith(prefix):
            return False
        patient, _, module = ident.removeprefix(prefix).partition("/")
        if module:  # 無効になった職種の分は読めないので、消えたとみなさない
            return module not in modules or len(modules) == 1 and prefix + patient in shown
        # 訪問の履歴がない患者には職種ごとのお知らせが出ないので、予定がないことを台帳で確かめる。
        return len(modules) > 1 and (any(row.startswith(f"{prefix}{patient}/") for row in shown) or db.execute(
            "SELECT 1 FROM patients p WHERE patient_id=? AND status='active' AND NOT EXISTS (SELECT 1 FROM "
            f"{CARE_VISITS} v WHERE v.patient_id=p.patient_id AND v.status='planned' AND v.visit_date>=?)",
            (int(patient), today)).fetchone() is not None)

    return {ident for ident in ids if ident in shown or appointment(ident) in shown or other_form(ident)}


def _module_notices(db, registry, today):
    """Collect notices from occupation modules' hooks; a failed hook is named in the returned
    ``unavailable`` instead of vanishing — zero notices and an unreadable module must never look alike.

    The third value holds the core notices the kept rows already answer, as (rule, key): a row that names
    ``supersedes`` replaces that patient's own notice of the core rule, never another module's part of it."""
    out, unavailable, answered = [], [], set()
    for module, items in _module_reads(db, registry, today, "notices"):
        problem = {"module": module.name, "label": module.label}
        if items is None:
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
            if module.notices and rule not in module.notices:
                continue
            patient_id = item.get("patient_id")
            if type(patient_id) is not int or patient_id <= 0:
                continue
            key = item.get("key")
            if not isinstance(key, str) or not key:
                continue
            declared = _declared_rule(rule, module.notices.get(rule))
            priority = item.get("priority", declared["priority"])
            if priority not in ("high", "normal"):
                priority = "normal"
            label = item.get("label") if isinstance(item.get("label"), str) and item["label"] else declared["label"]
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
            if (covered := item.get("supersedes")) in RULES:
                out[-1]["supersedes"] = covered  # the screen offers what it offers on the replaced notice
                answered |= _replaced(out[-1])
        if len(out) - previous != len(items):
            # Keep usable entries, but never claim a complete count after discarding malformed rows.
            unavailable.append(problem)
    return out, unavailable, answered


def _module_tallies(db, registry, today, failed):
    """What modules count beside their notices: a label and its patients. An unreadable one joins ``failed``."""
    out = []
    for module, items in _module_reads(db, registry, today, "notice_tallies"):
        if items is None:
            problem = {"module": module.name, "label": module.label}
            if problem not in failed:
                failed.append(problem)
            continue
        out.extend(items)
    return out


def compute(db, registry=None, today=None, *, unavailable=None):
    """Every live notice of the ledger, computed in a fixed number of queries regardless of patient count.

    ``unavailable`` — a list, when given — collects the module hooks whose read failed, so every
    surface can tell a partial answer apart from a whole one."""
    today = today or site_today()
    actives = {row["patient_id"]: row for row in db.execute(
        "SELECT patient_id, name FROM patients WHERE status='active'").fetchall()}
    rows = (_overdue(db, registry, today) + _no_next(db, registry, today, actives) + _workflows(db, registry, today)
            + _received(db, registry, today) + _visit_contacts(db, today))
    core_rules = _core_rules(registry)
    for row in rows:
        rule = core_rules[row["rule"]]
        row["priority"] = rule["priority"]
        row["label"] = rule["label"]
        row["notice_id"] = f"{row['module']}:{row['rule']}:{row['key']}"
    module_rows, failed, answered = _module_notices(db, registry, today)
    rows = [row for row in rows if (row["rule"], row["key"]) not in answered] + module_rows
    if unavailable is not None:
        unavailable.extend(failed)
    return rows


def live_acks(db, today, *, notice_key=None):
    """Acks that suppress a notice right now: not undone, and either key-bound or not yet expired."""
    out = {}
    query = "SELECT notice_key, ack_id, until, note, acked_by, acked_at FROM notice_acks WHERE unacked_at IS NULL"
    if notice_key is None:
        rows = db.execute(query + " ORDER BY ack_id")
    else:
        # The write checks just one indexed key. As in the list, choose the newest row before testing expiry.
        rows = db.execute(query + " AND notice_key=? ORDER BY ack_id DESC LIMIT 1", (notice_key,))
    for row in rows:  # the newest acknowledgement of a key is its current state
        out[row["notice_key"]] = dict(row)
    return {key: row for key, row in out.items() if not row["until"] or row["until"] >= today}


def listing(db, registry, today, *, include_acked=False, patients=None):
    """Notices for the screen: live ones minus suppressed, with counts by weight.

    ``patients`` limits the rows to those patients (None includes all, empty none) (#1206).
    A module whose read failed is named in ``unavailable`` — never folded into zero. ``tallies``, when any module
    has one, lists the patients it counts beside its notices; they are in no other count."""
    failed = []
    rows = compute(db, registry, today, unavailable=failed)
    if patients is not None:
        rows = [row for row in rows if row["patient_id"] in patients]
    tallies = [{"label": tally["label"], "patients": [dict(row) for row in tally["patients"]
                                                      if patients is None or row["patient_id"] in patients]}
               for tally in _module_tallies(db, registry, today, failed)]
    tallied = [row for tally in tallies for row in tally["patients"]]
    acks = live_acks(db, today)
    names = {row["patient_id"]: row["name"] for row in db.execute(
        "SELECT patient_id, name FROM patients WHERE patient_id IN (%s)"
        % ",".join(str(int(pid)) for pid in sorted({row["patient_id"] for row in rows + tallied}) or [0])).fetchall()}
    for row in rows + tallied:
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
    if tallied:
        result["tallies"] = [tally for tally in tallies if tally["patients"]]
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
    # Check only after the scope guard. Acknowledgements are shared by all staff.
    if key in live_acks(db, today, notice_key=key):
        raise Conflict("version_conflict")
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
