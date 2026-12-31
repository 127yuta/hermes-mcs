"""処方訂正の影響を、同じ患者の明示された参照と各業務の判定から逆引きする。"""
from __future__ import annotations

import json
import math
import sqlite3

from homecare_document_context import ContextError
from homecare_records import calendar_date, page, page_offset, record_id
from homecare_store import Conflict
from mcs_util import loads_dict, payload_hash, strict_json
import pharmacy_change_documents as documents
import pharmacy_copy as copying
import pharmacy_directions as directions
import pharmacy_dispensing as dispensing
import pharmacy_goals as goals
import pharmacy_home_observations as home
import pharmacy_inquiries as inquiries
import pharmacy_outcomes as outcomes
import pharmacy_prescriptions as prescriptions
import pharmacy_problem_sources as problem_sources
import pharmacy_residuals as residuals
import pharmacy_reuse as reuse
from pharmacy_staff import require_pharmacist

_RETAINED_COURSE = ("void", "restore", "confirm-periods")
_EVENTS = ("create", "update", *_RETAINED_COURSE)
_BUCKET = {"review": 0, "unknown": 1, "history": 2}


def stale_orders(db, allowed):
    """G1 receives patient IDs already restricted to this launch, never project IDs."""
    return dispensing.stale_orders(db, allowed)


def prescription_for(db, params, ctx, *, positions=False):
    """Called in the scoped patient read transaction. A foreign ID is indistinguishable from a missing one."""
    if (ctx.actor_context or {}).get("auth_method") != "session":
        raise ValueError("auth_required")
    require_pharmacist(db, ctx.actor_context.get("staff_id"), ctx.registry)
    patient, key = record_id(params.get("patient")), record_id(params.get("prescription"))
    if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id=?",
                      (patient, key)).fetchone():
        raise ValueError("not_found")
    return prescriptions.courses_by_id(db, {key}, positions=positions)[key]


def _event(db, rx):
    # A saved version can be missing on older ledgers. Never fill a gap with a nearby prescription.
    kinds = ["pharmacy.prescription." + name for name in _EVENTS]
    rows = db.execute(
        "SELECT kind,at,before_json,after_json FROM audit_events WHERE entity_id=? AND kind IN "
        "(SELECT value FROM json_each(?)) AND CASE WHEN json_valid(after_json) THEN "
        "json_extract(after_json,'$.patient_id')=? AND json_extract(after_json,'$.version')=? END LIMIT 2",
        (rx["prescription_id"], json.dumps(kinds), rx["patient_id"], rx["version"])).fetchall()
    if len(rows) != 1:
        return {"kind": "unknown", "at": rx["updated_at"]}
    row = rows[0]
    before = loads_dict(row["before_json"]) or {}
    prior = before.get("version") if before.get("patient_id") == rx["patient_id"] and (
        before.get("prescription_id") == rx["prescription_id"]) else None
    kind = row["kind"].split(".")[-1]
    if kind == "update" and prior:
        try:
            if dispensing.content_digest(before) == dispensing.content_digest(rx):
                kind = "metadata"
        except KeyError:
            kind = "unknown"
    return {"kind": kind, "at": row["at"], "previous_version": prior}


def _header(rx):
    return {key: rx[key] for key in ("patient_id", "prescription_id", "version", "issued_on", "institution",
                                     "department", "voided_at")}


def _row(kind, key, version, at, saved, reasons, group, **values):
    return {"kind": kind, "id": key, "version": version, "at": at, "saved_version": saved,
            "reasons": reasons, "group": group, **values}


def _compare(rx, saved, changed, *, cancelled=False):
    if cancelled:
        return ["cancelled"], "history"
    if rx["voided_at"] is not None:
        return ["voided"], "review"
    if not saved:
        return ["unrecorded"], "unknown"
    if changed:
        return ["changed"], "review"
    return ["same"], "history"


def _orders(db, rx):
    latest = dict(db.execute(
        "SELECT e.order_id,e.action FROM pharmacy_dispensing_events e JOIN pharmacy_dispensing_orders o USING(order_id) "
        "WHERE o.patient_id=? AND o.prescription_id=? ORDER BY e.order_id,e.order_version",
        (rx["patient_id"], rx["prescription_id"])))
    for row in dispensing.for_prescription(db, rx):
        reasons, group = _compare(rx, row["content_digest"], row["changed"], cancelled=row["status"] == "cancelled")
        if latest.get(row["order_id"]) == "remand":
            reasons.append("remand")
            group = "review"
        yield _row("order", row["order_id"], row["version"], row["updated_at"], row["content_version"],
                   reasons, group, status=row["status"], step=row["step"], ready=row["ready"], stale=row["stale"])


def _uses(rx, rows, changed):
    for row in rows:
        saved = row["prescription_digest"]
        ref = rx["prescription_id"], row["prescription_version"], saved
        reasons, group = _compare(rx, saved, ref in changed, cancelled=row["cancelled_at"] is not None)
        if row["removed"] is None:
            reasons, group = ["missing"], "unknown"
        yield _row("residual", row["use_id"], row["version"], row["updated_at"], row["prescription_version"],
                   reasons, group, item_key=row["item_key"], position=row["line_no"])


def _inquiries(rx, rows, changed):
    key = rx["prescription_id"]
    for row in rows:
        roles = ["original"] if row["prescription_id"] == key else []
        scope = ""
        sent = row["sent_prescription_version"] if roles and row["sent_at"] else None
        if row["reflected_prescription_id"] == key:
            roles.append("reflected")
            scope, saved = row["reflected_scope"], row["reflected_version"]
            ref = key, saved, row["prescription_digest"]
            reasons, group = _compare(rx, row["prescription_digest"], ref in changed)
            if row["prescription_id"] == key and sent != saved:
                if not sent and "unrecorded" not in reasons:
                    reasons.insert(0, "unrecorded")
                    group = "unknown" if group == "history" else group
                elif sent and sent != rx["version"]:
                    reasons.insert(0, "sent_edition")
                    group = "review" if group == "history" else group
        else:
            saved = sent
            reasons, group = _compare(rx, saved, saved != rx["version"], cancelled=row["status"] == "withdrawn")
            if reasons == ["changed"]:
                # A newer edition need not change dispensing content.
                reasons = ["sent_edition"]
        yield _row("inquiry", row["inquiry_id"], row["version"], row["updated_at"], saved, reasons, group,
                   roles=roles, status=row["status"], reflected_scope=scope, sent_prescription_version=sent)


def _saved_references(db, rx):
    key = rx["prescription_id"]
    uses = db.execute(
        "SELECT u.*,i.removed FROM pharmacy_residual_uses u LEFT JOIN pharmacy_residual_items i "
        "ON i.item_key=u.item_key AND i.patient_id=u.patient_id WHERE u.patient_id=? AND u.prescription_id=?",
        (rx["patient_id"], key)).fetchall()
    questions = db.execute(
        "SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND (prescription_id=? OR reflected_prescription_id=?)",
        (rx["patient_id"], key, key)).fetchall()
    references = [(key, row["prescription_version"], row["prescription_digest"]) for row in uses]
    references.extend((key, row["reflected_version"], row["prescription_digest"])
                      for row in questions if row["reflected_prescription_id"] == key)
    _, changed = dispensing.compare_work(db, {key: rx}, references)
    yield from _uses(rx, uses, changed)
    yield from _inquiries(rx, questions, changed)


def _links(db, rx):
    patient, key = rx["patient_id"], rx["prescription_id"]
    for row in db.execute(
            "SELECT prescription_id,version,updated_at,voided_at FROM pharmacy_prescriptions "
            "WHERE patient_id=? AND (prescription_id=? OR superseded_by=?) AND void_kind IS NOT 'wrong_patient'",
            (patient, rx["superseded_by"], key)):
        relation = "successor" if row["prescription_id"] == rx["superseded_by"] else "predecessor"
        yield _row("prescription", row["prescription_id"], row["version"], row["updated_at"], None,
                   [relation], "history", voided=row["voided_at"] is not None)
    for cause in db.execute(
            "SELECT c.*,coalesce(v.version,i.version) AS live_version,coalesce(v.status,i.status) AS live_status "
            "FROM pharmacy_change_causes c LEFT JOIN visits v ON v.patient_id=c.patient_id AND v.visit_id=c.visit_id "
            "LEFT JOIN pharmacy_inquiries i ON i.patient_id=c.patient_id AND i.inquiry_id=c.inquiry_id "
            "WHERE c.patient_id=? AND c.prescription_id=? AND c.cancelled_at IS NULL", (patient, key)):
        saved, target, live = cause["prescription_version"], cause["target_version"], cause["live_version"]
        reasons, group = _compare(rx, saved, saved != rx["version"])
        if cause["live_status"] in ("withdrawn", "cancelled"):
            reasons.append("target_cancelled")
            group = "review"
        elif not live or not target:
            reasons.append("missing" if not live else "unrecorded")
            if group == "history":
                group = "unknown"
        elif live != target:
            reasons.append("basis")
            group = "review"
        yield _row("cause", cause["cause_id"], cause["version"], cause["created_at"], saved,
                   list(dict.fromkeys(reasons)), group, target_version=target, live_version=live,
                   inquiry_id=cause["inquiry_id"], visit_id=cause["visit_id"])


def _observations(db, rx, gaps):
    import pharmacy_pack_review_input as pack_input

    try:
        entries = home.history(db, rx["patient_id"], include_old=True, include_instruction=True, include_packet=True)
    except (sqlite3.OperationalError, KeyError, TypeError, ValueError):
        entries = []
        gaps.update(("home", "pack_review"))
    reviews = {}
    if entries:
        try:
            reviews, incomplete = pack_input.collect(db, rx, entries)
            if incomplete:
                gaps.add("pack_review")
        except (sqlite3.OperationalError, KeyError, TypeError, ValueError, RuntimeError):
            gaps.add("pack_review")
    yield from _home_rows(rx, entries, reviews)


def _home_rows(rx, entries, reviews):
    key = rx["prescription_id"]
    for entry in entries:
        pack_review = reviews.get((entry["observation_id"], entry["version"]), [])
        targets = [t for t in entry["targets"] if t["prescription_id"] == key]
        if not pack_review and (not targets or not entry["current"]):
            continue
        versions = {t["prescription_version"] for t in targets}
        saved = next(iter(versions)) if len(versions) == 1 else None
        reasons, group = _compare(rx, saved, any(t["stale"] for t in targets))
        if entry["stale"] and group == "history":
            reasons, group = ["basis"], "review"
        if pack_review:
            groups = [item["group"] for item in pack_review]
            if targets and entry["current"]:
                groups.append(group)
            group = min(groups, key=_BUCKET.get)
        values = {k: entry[k] for k in ("place", "place_kind", "source", "starts_on", "ends_on", "timing", "result",
                                        "witnessed", "stale", "current", "visit_id")}
        if pack_review:
            values["pack_review"] = pack_review
        row = _row("home", entry["observation_id"], entry["version"], entry["created_at"], saved, reasons, group,
                   **values)
        entry.pop("packet", None)
        for target in entry["targets"]:
            target.pop("instruction_version", None)
        yield row, entry


def _problems(db, rx, links):
    patient, key = rx["patient_id"], rx["prescription_id"]
    refs = [dict(r) for r in db.execute(
        "SELECT l.*,p.title,p.status,p.assessment,p.version AS problem_version "
        "FROM pharmacy_problem_links l JOIN pharmacy_problems p USING(problem_id) "
        "WHERE p.patient_id=? AND l.kind='prescription' AND l.source_id=?", (patient, key))]
    for link in refs:
        link["saved_version"] = int(link["source_version"]) if link["source_version"].isdecimal() else None
        links.setdefault(link["problem_id"], []).append(link)
    live = [link for link in refs if link["removed_at"] is None]
    for link, (source, changed) in zip(live, problem_sources.resolve(db, patient, None, live)):
        saved = link["saved_version"]
        reasons, group = _compare(rx, saved, bool(changed))
        if not source and not changed and not rx["voided_at"]:
            reasons, group = ["missing"], "unknown"
        row = _row("problem", link["link_id"], link["version"], link["created_at"], saved, reasons, group,
                   position=link["row_key"], problem_id=link["problem_id"], problem_version=link["problem_version"],
                   status=link["status"])
        yield row, {k: link[k] for k in ("problem_id", "title", "assessment", "relation", "status", "problem_version")}


def _interventions(db, rx, uses):
    key = rx["prescription_id"]
    for proposal in outcomes.for_prescription(db, rx["patient_id"], key):
        for event in proposal["history"]:
            if event["prescription_id"] != key:
                continue
            saved = event["target_version"] if proposal["prescription_id"] == key else event["reflection_version"]
            # A correction replaces a displayed outcome, but a goal still cites the exact earlier use.
            if event["kind"] == "use":
                uses[event["outcome_id"], event["version"]] = {"saved_version": saved}
            if event["replaced_by"]:
                continue
            reasons, group = _compare(rx, saved, saved != rx["version"])
            if group == "history" and event["stale"]:
                reasons, group = ["basis"], "review"
            row = _row("intervention", event["outcome_id"], event["version"], event["created_at"], saved, reasons,
                       group, position=event["position"], inquiry_id=proposal["inquiry_id"],
                       inquiry_version=proposal["inquiry_version"], stage=event["kind"])
            yield row, event


def _plans(db, rx, ctx, links, uses):
    # A plan follows a goal's explicitly chosen use or the evidence attached to its chosen problem at that time.
    if not uses and not links:
        return
    for goal in goals.history_for_impact(db, rx["patient_id"], ctx):
        anchors = [link for link in links.get(goal["problem_id"], ())
                   if link["created_at"] <= goal["created_at"]
                   and (link["removed_at"] is None or goal["created_at"] < link["removed_at"])]
        if use := uses.get((goal["use_id"], goal["use_version"])):
            anchors.append(use)
        if not anchors or not goal["plan"]:
            continue
        versions = {r["saved_version"] for r in anchors}
        saved = next(iter(versions)) if len(versions) == 1 else None
        reasons, group = _compare(rx, saved, saved != rx["version"])
        if goal["stale"] and group == "history":
            reasons, group = ["basis"], "review"
        row = _row("plan", goal["goal_id"], goal["version"], goal["created_at"], saved, reasons, group,
                   plan_id=goal["plan"]["plan_id"], plan_version=goal["plan_version"])
        yield row, {k: goal[k] for k in ("plan", "goal", "review_on", "stale", "problem_id", "use_id")}


def _clinical(db, rx, ctx, rows, params, gaps):
    selected, uses, links = {}, {}, {}
    for kind, entries in (("home", _observations(db, rx, gaps)), ("problem", _problems(db, rx, links)),
                          ("intervention", _interventions(db, rx, uses)), ("plan", _plans(db, rx, ctx, links, uses))):
        try:
            for row, detail in entries:
                rows.append(row)
                if params.get("detail") == kind and str(params.get("id")) == str(row["id"]):
                    selected[kind] = detail
        except (sqlite3.OperationalError, json.JSONDecodeError):
            gaps.add(kind)
    return selected


def archived_prescriptions(db, rx, version=None):
    """同じ患者と処方で監査記録が一意な旧版だけを返す。行は保存時の並び順。"""
    return audited_prescriptions(db, rx, rx["version"] - 1, version=version)


def _audit_record(raw):
    """明細と同じJSON検査を通し、用法・時点だけの破損ならほかの行を残す。"""
    try:
        record = strict_json(raw)
    except ValueError:
        return _damaged_audit_record(raw)
    except (TypeError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _damaged_audit_record(raw):
    # 重複した項目はどちらも採用しない。補足の配列内など、用法の下の異常も拾う。
    invalid = object()

    def fields(pairs):
        result = {}
        for key, value in pairs:
            result[key] = invalid if key in result else value
        return result

    def damaged(value):
        if isinstance(value, dict):
            return any(map(damaged, value.values()))
        if isinstance(value, list):
            return any(map(damaged, value))
        return value is invalid or isinstance(value, float) and not math.isfinite(value)

    try:
        record = json.loads(raw, object_pairs_hook=fields)
        if not isinstance(record, dict) or not isinstance(record.get("lines"), list):
            return {}
        for line in record["lines"]:
            if not isinstance(line, dict):
                return {}
            for key in ("direction", "timings"):
                if damaged(line.get(key)):
                    line[key] = None
                    line["unreadable_direction"] = True
        # 版や患者など、用法・時点以外に曖昧な値があれば旧版を返さない。
        return {} if damaged(record) else record
    except (ValueError, TypeError, RecursionError):
        return {}


def audited_prescriptions(db, rx, through, *, version=None, retained_rows=False, with_event_id=False):
    """指定版までの一意な監査記録を、登録時や訂正時の行対応も含めて読む。"""
    if through < 1 or rx.get("void_kind") == "wrong_patient":
        return {}
    key = rx["prescription_id"]
    return audit_batch(db, rx["patient_id"], {key: through}, version=version, retained_rows=retained_rows,
                       with_event_id=with_event_id).get(key, {})


def audit_batch(db, patient, limits, *, version=None, retained_rows=False, prior_positions=False,
                with_event_id=False):
    """同じ患者の処方ごとに指定版までの監査を一括取得する。"""
    wanted = [[key, through] for key, through in limits.items() if through > 0]
    if not wanted:
        return {}
    kinds = ["pharmacy.prescription." + name for name in _EVENTS]
    rows = db.execute("""
        SELECT a.entity_id,a.after_json,a.kind,json_extract(a.after_json,'$.version'),
               CASE WHEN ? THEN a.before_json END, a.event_id
        FROM json_each(?) w JOIN audit_events a ON a.entity_id=json_extract(w.value,'$[0]')
        WHERE a.kind IN (SELECT value FROM json_each(?))
          AND CASE WHEN json_valid(a.after_json) THEN json_extract(a.after_json,'$.patient_id')=?
            AND json_extract(a.after_json,'$.prescription_id')=a.entity_id
            AND json_extract(a.after_json,'$.version')<=json_extract(w.value,'$[1]')
            AND (? IS NULL OR json_extract(a.after_json,'$.version')=?) END""",
        (prior_positions, json.dumps(wanted), json.dumps(kinds), patient, version, version))
    result, seen = {}, set()
    for key, raw, kind, v, prior, event_id in rows:
        editions = result.setdefault(key, {})
        # 読み取れない記録も同じ版の一意性の判定に含める。
        if type(v) is not int or v < 1:
            continue
        if (key, v) in seen:
            editions.pop(v, None)
            continue
        seen.add((key, v))
        record = _audit_record(raw)
        lines = record.get("lines")
        if (type(record.get("version")) is int and record["version"] == v and record.get("void_kind") != "wrong_patient"
                and isinstance(lines, list) and lines
                and all(isinstance(line, dict) and line.get("drug_name") for line in lines)):
            for line in lines:
                directions.read_line(line, allow_unreadable=True, decoded=True)
            # 明細を差し替えない操作に限り、操作の種類から行の対応が確定する。
            if retained_rows and kind.rsplit(".", 1)[-1] in _RETAINED_COURSE:
                record["copy_row_ids"] = list(range(1, len(lines) + 1))
            if prior:
                before = _audit_record(prior)
                if (before.get("prescription_id") == key and before.get("patient_id") == patient
                        and before.get("version") == v - 1 and "instruction_positions" in before):
                    record["_prior_positions"] = before["instruction_positions"]
            if with_event_id:
                record["_event_id"] = event_id
            editions[v] = record
    return result


def archived_course(record, *, include_void=False):
    """処方変更の確認と残薬照合で、旧版を保存当時の行順で参照する。"""
    if (record.get("voided_at") is not None and not include_void) or not calendar_date(record.get("issued_on")):
        return None
    lines = [dict(line, position=index) for index, line in enumerate(record["lines"], 1)]
    return dict(record, lines=lines, institution=record.get("institution") or "")


def course_at(db, rx, recorded_at):
    """Return the edition in effect when the source was recorded, or None if it cannot be established."""
    def timestamp(value):
        return type(value) in (int, float) and 0 < value < math.inf

    created, changed = rx["created_at"], rx["updated_at"]
    if (not all(map(timestamp, (created, changed, recorded_at))) or created > changed
            or created >= recorded_at or changed == recorded_at or rx["voided_at"] is not None):
        return None
    if changed < recorded_at:
        return rx
    # A missing, duplicated or out-of-order edition might cover the recording. Never jump over it.
    history = archived_prescriptions(db, rx)
    for version in range(rx["version"] - 1, 0, -1):
        record = history.get(version)
        if not record or record.get("created_at") != created:
            return None
        earlier = record.get("updated_at")
        if not timestamp(earlier) or not created <= earlier < changed or earlier == recorded_at:
            return None
        if earlier < recorded_at:
            return archived_course(record)
        changed = earlier
    return None


def _saved_prescription(db, rx, version):
    if version == rx["version"]:
        return rx
    saved = archived_prescriptions(db, rx, version).get(version) if version else None
    if saved:
        saved.pop("instruction_positions", None)
    if saved and version > 1:
        # 訂正直前の行番号は監査用。変更の詳細には訂正時に返した処方を表示する。
        saved.pop("copy_row_ids", None)
    return saved


def matches_order(db, saved, order):
    """A matching digest alone cannot identify the prescription edition used for a particular order."""
    if (not saved or not order["content_digest"] or saved.get("prescription_id") != order["prescription_id"]
            or saved.get("patient_id") != order["patient_id"] or saved.get("version") != order["content_version"]):
        return False
    ref = order["prescription_id"], order["content_version"], order["content_digest"]
    _, changed = dispensing.compare_work(db, {saved["prescription_id"]: saved}, [ref])
    return not changed


def _detail(db, rx, row, ctx, selected):
    """Only a current row may open its own source and the specific prescription version it used."""
    patient, key, kind = rx["patient_id"], row["id"], row["kind"]
    detail = {"saved": _saved_prescription(db, rx, row["saved_version"]), "current": rx}
    if kind in selected:
        detail.update(selected)
    elif kind in ("document", "draft"):
        detail.update(documents.detail(db, row, ctx))
    elif kind == "order":
        order = dispensing.detail(db, {"id": key}, ctx)["record"]
        detail["order"] = order
        # An audit gap or digest mismatch must not silently substitute another edition.
        if not matches_order(db, detail["saved"], order):
            detail["saved"] = None
    elif kind == "residual":
        entries = residuals.listing(db, patient, None, {"id": row["item_key"]})["items"]
        detail["residual"] = entries[0] if entries else None
    elif kind == "cause" and (not row["target_version"] or row["target_version"] != row["live_version"]
                              or "target_cancelled" in row["reasons"]):
        detail["target_unavailable"] = True
    elif kind == "inquiry" or row.get("inquiry_id"):
        params = {"id": row.get("inquiry_id", key)}
        sent = row.get("sent_prescription_version")
        if sent and sent != row["saved_version"]:
            params["part"] = "sent-prescription"
        entries = inquiries.listing(db, patient, params)["items"]
        detail["inquiry"] = entries[0] if entries else None
    elif kind == "prescription":
        detail["linked"] = prescriptions.prescription(db, key, for_review=True)
    elif row.get("visit_id"):
        visit = db.execute("SELECT visit_date,status,kind,purpose_note FROM visits WHERE patient_id=? AND visit_id=?",
                           (patient, row["visit_id"])).fetchone()
        detail["visit"] = dict(visit) if visit else None
    # Compare only the verified working edition, after checking the order digest.
    # Keep both source records intact and use the preview's unambiguous product pairs.
    current = prescriptions.with_verified_clear(db, rx)
    saved = current if detail["saved"] is rx else prescriptions.with_verified_clear(db, detail["saved"])
    detail.update(current=current, saved=saved)
    if (saved and saved["version"] != rx["version"] and saved.get("patient_id") == patient
            and saved.get("prescription_id") == rx["prescription_id"]
            and all(isinstance(course.get("instructions"), list) for course in (saved, current))
            and any(item["kind"] in ("continuous_infusion", "narcotic_pca")
                    for course in (saved, current) for item in course["instructions"])
            and not any(copying.comparison_problem(course) for course in (saved, current))):
        detail["instruction_comparison"] = copying.course_details(
            saved, current, generics=None, include_instruction_numbers=True)["instruction_comparison"]
    return detail


def read(db, params, ctx):
    """Read one snapshot. Recheck the requested prescription and the entire ordering on page changes."""
    if "part" in params:
        if (params["part"] != "packets"
                or params.keys() - {"patient", "part", "prescription", "version", "actor", "revision"}):
            raise ValueError("bad_arguments")
        result = packet_impact(db, params, ctx)
        revision = payload_hash(result)
        if "revision" in params and params["revision"] != revision:
            raise Conflict("version_conflict")
        return dict(result, revision=revision)
    rx = prescription_for(db, params, ctx)
    if rx["void_kind"] == "wrong_patient" or record_id(params.get("version")) != rx["version"]:
        raise Conflict("version_conflict")
    rows = [*_orders(db, rx), *_saved_references(db, rx), *_links(db, rx)]
    gaps = set()
    selected = _clinical(db, rx, ctx, rows, params, gaps)
    try:
        papers = list(documents.impacts(db, rx["patient_id"], rx["prescription_id"], gaps))
        rows.extend(papers)
        if papers:
            reasons = reuse.document_reasons(db, rx["patient_id"], {row["document_id"] for row in papers},
                                             history=True, allowed=ctx.allowed)
            documents.combine(papers, reasons)
    except (sqlite3.OperationalError, json.JSONDecodeError, ContextError):
        gaps.add("document")
    rows.sort(key=lambda row: (_BUCKET[row["group"]], -row["at"], row["kind"], row["id"]))
    revision = payload_hash([rx["patient_id"], rx["prescription_id"], rx["version"], rows, sorted(gaps)])
    if ("revision" in params or "detail" in params or page_offset(params)) and params.get("revision") != revision:
        raise Conflict("version_conflict")
    if "detail" in params:
        ident = record_id(params.get("id"))
        row = next((r for r in rows if r["kind"] == params["detail"] and r["id"] == ident), None)
        if not row:
            raise ValueError("not_found")
        return {**_header(rx), "item": row, "detail": _detail(db, rx, row, ctx, selected)}
    return {**_header(rx), "origin": _event(db, rx), "revision": revision, "unavailable": sorted(gaps),
            **page(lambda limit, offset: rows[offset:offset + limit], params, size=50)}


def packet_impact(db, params, ctx):
    """薬剤師の指定した処方版について、旧包の予定と実包の根拠だけを読む。"""
    import homecare_links
    import pharmacy_packet_impact as packets

    homecare_links.require_patient_scope(db, record_id(params.get("patient")), ctx.allowed)
    rx = prescription_for(db, params, ctx, positions=True)
    if rx["void_kind"] == "wrong_patient" or record_id(params.get("version")) != rx["version"]:
        raise Conflict("version_conflict")
    return {**_header(rx), **packets.collect(db, rx)}
