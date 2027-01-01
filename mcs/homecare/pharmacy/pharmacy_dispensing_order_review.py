"""調剤指図詳細を開いた薬剤師へ、実 DB の根拠を #1818 の evidence 契約へ変換する読取専用接続。"""
from __future__ import annotations

import sqlite3

import homecare_links
import homecare_registry
from homecare_records import calendar_date, qualifications, record_id
from mcs_util import loads_dict, positive
import pharmacy_carryover_registration as carryover
import pharmacy_change_impact as impact
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_diff_view as diff_view
import pharmacy_order_delivery as order_delivery
import pharmacy_order_packet_evidence as order_packets
import pharmacy_order_recheck as order_recheck
import pharmacy_period_confirmation_guard as period_guard
import pharmacy_residual_adjustments as adjustments
import pharmacy_rp as rp
import pharmacy_zero_dispense_review as zero_review
import pharmacy_packet_evidence as packets
import pharmacy_packet_impact as packet_impact
from pharmacy_medication_changes import SLOTS
from pharmacy_staff import PHARMACIST

# 判定できた軸だけ、照合の完了後に未取得から外す。
_INITIAL_UNAVAILABLE = ("original_diff", "evidence_recheck", "zero_dispense_confirmations")
_LINE_FIELDS = ("drug_name", "code_system", "drug_code", "dose", "usage", "days", "times", "started_on", "ended_on",
                "line_kind", "timings", "per_day", "daily_quantity", "quantity_unit", "interval_days", "route",
                "administration", "one_pack", "mixing", "rp_no", "mix_no", "pack_exclusion", "pack_exclusion_note")


def viewer(db, ctx):
    """サーバーが渡したセッションと台帳の職員状態から #1818 の viewer を作る。権限の判定は純粋モジュールに残す。"""
    session = getattr(ctx, "actor_context", None) or {}
    staff_id = session.get("staff_id")
    active, codes = False, []
    if session.get("auth_method") == "session" and session.get("resident") is True and positive(staff_id):
        row = db.execute("SELECT active FROM staff WHERE staff_id=?", (staff_id,)).fetchone()
        active = bool(row and row["active"])
        if active:
            codes = qualifications(db, staff_id)
    return {"auth_method": session.get("auth_method"), "staff_id": staff_id if positive(staff_id) else None,
            "active": active, "qualifications": codes, "revoked_qualifications": [],
            "allowed_patient_ids": homecare_links.in_scope_patient_ids(db, ctx.allowed) if active else [], "allowed_origins": None}


def _pharmacist_candidate(v):
    return (v.get("auth_method") == "session" and v.get("active") is True
            and positive(v.get("staff_id")) and PHARMACIST in set(v.get("qualifications") or ()))


def _registered(db, patient, prescription):
    """処方作成監査が一意なときだけ登録版と period_origins を読む。欠けた旧台帳を推測で埋めない。"""
    rows = db.execute(
        "SELECT after_json FROM audit_events WHERE entity_id=? AND kind='pharmacy.prescription.create' "
        "AND CASE WHEN json_valid(after_json) THEN json_extract(after_json,'$.patient_id')=? "
        "AND json_extract(after_json,'$.prescription_id')=? END", (prescription, patient, prescription)).fetchall()
    if not rows:
        return None, None
    if len(rows) != 1:
        raise ValueError("ambiguous_registration")
    saved = loads_dict(rows[0]["after_json"])
    if not isinstance(saved, dict):
        return None, None
    periods = saved.get("period_origins")
    return saved, periods if isinstance(periods, list) else None


def _audited_versions(db, patient, prescription, version):
    """現在版までの処方監査が欠番なく一意に読めるときだけ版ごとの写しを返す。"""
    if not positive(version):
        return None
    try:
        editions = impact.audit_batch(db, patient, {prescription: version}, with_event_id=True).get(prescription, {})
    except (KeyError, TypeError, ValueError):
        return None
    if len(editions) != version or set(editions) != set(range(1, version + 1)):
        return None
    return [editions[number] for number in range(1, version + 1)]


def _content_digest(record):
    try:
        return dispensing.content_digest(record)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _confirmation_chain(db, rx, editions, digest):
    """保存した行番号を維持した期間確定だけをたどる。同じ内容へ戻した訂正は通さない。"""
    if len(editions) == 1:
        return True
    positions = _line_positions(db, rx["prescription_id"], len(rx["lines"]))
    if positions != list(range(1, len(rx["lines"]) + 1)):
        return False
    events = list(adjustments._revision_events(db, rx, 1))
    if len(events) != len(editions) - 1:
        return False
    for prior, event, after in zip(editions[:-1], events, editions[1:], strict=True):
        before = loads_dict(event["before_json"])
        if (event["kind"] != "pharmacy.prescription.confirm-periods" or event["event_id"] != after["_event_id"]
                or event["event_id"] <= prior["_event_id"] or not isinstance(before, dict)
                or any(before.get(k) != prior.get(k) for k in ("patient_id", "prescription_id", "version"))
                or _content_digest(before) != digest or before.get("instruction_positions") != positions
                or after.get("instruction_positions") != positions or not after.get("period_confirmed_at")
                or not positive(event["actor_staff_id"]) or after.get("period_confirmed_by") != event["actor_staff_id"]):
            return False
    return all(rx.get(k) == editions[-1].get(k) for k in ("period_confirmed_at", "period_confirmed_by"))


def _verified_period(row, line, number):
    """開始日、剤、入力方法が一致した行だけを登録時の由来として採用する。"""
    if not isinstance(row, dict) or not positive(row.get("rp_no")) or row["rp_no"] != number:
        return None
    period = period_guard._period(number, line, row)
    if (period.origin != row.get("origin") or period.origin == "unknown_draft" or not period_guard._valid(period)
            or row.get("started_on") != period.started_on or row.get("ended_on") != period.ended_on):
        return None
    basis = period.basis
    if not isinstance(basis, dict) or not basis.get("revision") or basis.get("current_days") != line.get("days"):
        return None
    if period.previous_end and (not calendar_date(period.previous_end) or period.previous_end != basis.get("previous_ended_on")):
        return None
    if period.origin in ("auto", "batch_reference") and not all(positive(basis.get(k)) for k in (
            "previous_prescription_id", "previous_version", "previous_position")):
        return None
    return row


def _adopted_periods(registered, periods):
    """自動入力の行は、採用元の版・行と採用した日付も作成監査内で一致させる。"""
    source = registered.get("carryover")
    source = source if isinstance(source, dict) else {}
    rows = source.get("targets")
    adopted = {}
    for item in rows if isinstance(rows, list) else ():
        if isinstance(item, dict) and positive(item.get("target")):
            adopted.setdefault(item["target"], []).append(item)
    for number, period in enumerate(periods, 1):
        if not period or period["origin"] != "auto":
            continue
        basis = period["basis"]
        items = adopted.get(number, ())
        item = items[0] if len(items) == 1 else {}
        origin = source.get("prescription_id"), source.get("version"), item.get("source")
        expected = basis["previous_prescription_id"], basis["previous_version"], basis["previous_position"]
        if (not all(map(positive, origin)) or origin != expected
                or not isinstance(item.get("values"), dict) or not isinstance(item.get("proofs"), dict)
                or not item["proofs"] or item["values"].get("started_on") != period["started_on"]
                or (item.get("on"), item.get("through")) != (period["started_on"], period["ended_on"])):
            periods[number - 1] = None
    return periods


def _creation_origins(db, rx, registered, periods):
    """包装と日付で同じ監査を読む。日付では版を進めた操作と変更前の写しも照合する。"""
    if (not registered or registered.get("version") != 1 or rx.get("voided_at") is not None
            or rx.get("unreadable_targets") or rx.get("superseded_by")):
        return None, None
    editions = _audited_versions(db, rx["patient_id"], rx["prescription_id"], rx.get("version"))
    digest = _content_digest(rx)
    if not editions or not digest or any(_content_digest(record) != digest or record.get("voided_at") for record in editions):
        return None, None
    evidence = editions[0].get("read_carryover")
    packaging = _packaging_origins(rx, evidence) if isinstance(evidence, dict) else None
    lines = rx["lines"]
    if (periods is None or len(periods) != len(lines) or not _confirmation_chain(db, rx, editions, digest)):
        return packaging, None
    verified = [_verified_period(*args) for args in zip(periods, lines, rp.rp_numbers(lines), strict=True)]
    return packaging, _adopted_periods(registered, verified)


def _line_matches(rows):
    if rows is None:
        return {}
    if not isinstance(rows, list):
        return None
    matches = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"position", "previous_position"}:
            return None
        if not positive(row["position"]) or not positive(row["previous_position"]) or row["position"] in matches:
            return None
        matches[row["position"]] = row["previous_position"]
    return matches if len(set(matches.values())) == len(matches) else None


def _packaging_origins(rx, evidence):
    """登録取引で採用が照合された行だけへ、前回調剤案由来の包装形態を対応づける。"""
    lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
    adopted = evidence.get("adopted")
    if not isinstance(adopted, dict) or not positive(evidence.get("prescription_id")) or not positive(evidence.get("version")):
        return None
    matches = _line_matches(evidence.get("line_matches"))
    if matches is None:
        return None
    forms = {}
    groups = adopted.get("prep_groups") or []
    exclusions = adopted.get("pack_exclusions") or []
    if not isinstance(groups, list) or not isinstance(exclusions, list):
        return None
    for group in groups:
        positions = group.get("positions") if isinstance(group, dict) else None
        timings = group.get("timings") if isinstance(group, dict) else None
        if (not isinstance(positions, list) or not positions
                or any(not positive(position) or position > len(lines) for position in positions)
                or len(set(positions)) != len(positions)
                or group.get("kind") not in ("one_pack", "separate") or not isinstance(timings, list) or not timings
                or any(not isinstance(timing, str) or not timing for timing in timings)
                or group.get("origin") != "previous_carryover_proposal"
                or not positive(group.get("previous_group_no"))):
            return None
        form = {"kind": group["kind"], "positions": sorted(positions), "timings": list(timings),
                "previous_group_no": group["previous_group_no"]}
        for position in positions:
            forms.setdefault(position, []).append(dict(form))
    for exclusion in exclusions:
        position = exclusion.get("position") if isinstance(exclusion, dict) else None
        if (not positive(position) or position > len(lines)
                or exclusion.get("origin") != "previous_carryover_proposal"
                or not positive(exclusion.get("previous_position")) or exclusion["previous_position"] != matches.get(position)):
            return None
        line = lines[position - 1]
        if (exclusion.get("pack_exclusion") != line.get("pack_exclusion")
                or exclusion.get("pack_exclusion_note", "") != line.get("pack_exclusion_note", "")):
            return None
        form = {"kind": "pack_exclusion", "pack_exclusion": exclusion.get("pack_exclusion"),
                "pack_exclusion_note": exclusion.get("pack_exclusion_note", ""),
                "origin": exclusion["origin"], "previous_position": exclusion["previous_position"]}
        forms.setdefault(position, []).append(form)
    origins = {}
    for position, rows in forms.items():
        if not positive(matches.get(position)):
            return None
        previous = {"prescription_id": evidence["prescription_id"], "version": evidence["version"],
                    "position": matches[position]}
        origins[position] = {"origin": "previous_carryover_proposal", "evidence": "read_carryover",
                             "entry_route": evidence.get("entry_route"), "previous": previous,
                             "forms": rows, "prescription_version": rx.get("version")}
    return origins


def _line_positions(db, prescription, count):
    """表示順の行が持つ保存上の位置を1回で読む。欠番を表示順へ潰さない。"""
    positions = [row[0] for row in db.execute(
        "SELECT position FROM pharmacy_prescription_lines WHERE prescription_id=? ORDER BY position", (prescription,))]
    if len(positions) != count or any(not positive(position) for position in positions) or positions != sorted(set(positions)):
        return None
    return positions


def _change_previous_shape(previous):
    keys = previous.keys()
    return keys in ({"position"}, {"prescription_id", "version", "position"}) \
        and all(positive(value) for value in previous.values())


def _change_previous_key(previous):
    if previous.keys() == {"position"}:
        return ("local", previous["position"])
    return ("versioned", previous["prescription_id"], previous["version"], previous["position"])


def _packet_proofs(projection, rx, positions):
    """投影済みの変更と旧行の組だけを返す。内部照合用で、公開応答へは載せない。"""
    if not isinstance(projection, dict) or projection.get("patient_id") != rx.get("patient_id") \
            or not isinstance(projection.get("slots"), list):
        return frozenset()
    items = rx.get("medication_changes")
    if not isinstance(items, list):
        return frozenset()
    proofs = {("same_instruction", *row) for row in projection.get("same_instruction_editions", ())}
    for slot in projection["slots"]:
        if (not isinstance(slot, dict) or not calendar_date(slot.get("day")) or slot.get("timing") not in SLOTS
                or not isinstance(slot.get("changes"), list)):
            continue
        for entry in slot["changes"]:
            if not isinstance(entry, dict):
                continue
            change, old = entry.get("change"), packets._try_line_key(entry.get("target"))
            if (not isinstance(change, dict) or old is None
                    or not positive(change.get("prescription_id")) or type(rx.get("prescription_id")) is not int
                    or change.get("prescription_id") != rx.get("prescription_id")
                    or not positive(change.get("version")) or type(rx.get("version")) is not int
                    or change.get("version") != rx.get("version")
                    or not positive(change.get("number")) or not isinstance(change.get("relation"), str)):
                continue
            if change["number"] > len(items):
                continue
            item = items[change["number"] - 1]
            previous = item.get("previous") if isinstance(item, dict) else None
            if not isinstance(previous, dict) or not _change_previous_shape(previous):
                continue
            if key := order_packets._target_key(rx, positions, change):
                proofs.add((key, change["number"], change["relation"], _change_previous_key(previous), old,
                            slot["day"], slot["timing"]))
    return frozenset(proofs)


def _packet_review(db, rx):
    """#1803 の旧包投影を1回だけ読み、現在行の範囲と引継ぎ用証拠を同じ結果から作る。"""
    if rx.get("voided_at") is not None or rx.get("unreadable_targets"):
        return {}, True, frozenset()
    try:
        projection = packet_impact.collect(db, rx, for_order=True)
        lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
        positions = _line_positions(db, rx.get("prescription_id"), len(lines))
        if positions is None:
            return {}, True, frozenset()
        scopes, incomplete = order_packets.line_scopes(projection, rx, positions)
        try:
            proofs = _packet_proofs(projection, rx, positions)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
            proofs = frozenset()
        return scopes, incomplete, proofs
    except (sqlite3.OperationalError, AttributeError, IndexError, KeyError, TypeError, ValueError, RuntimeError):
        return {}, True, frozenset()


def _packet_scopes(db, rx):
    """旧包投影の現在行への対応だけを返す従来の内部 interface。投影自体は共有する。"""
    scopes, incomplete, _ = _packet_review(db, rx)
    return scopes, incomplete


def _use_rows(db, patient, prescription):
    return [dict(row) for row in db.execute(
        "SELECT u.*,i.removed FROM pharmacy_residual_uses u LEFT JOIN pharmacy_residual_items i "
        "ON i.item_key=u.item_key AND i.patient_id=u.patient_id WHERE u.patient_id=? AND u.prescription_id=?",
        (patient, prescription))]


def _inquiry_rows(db, patient, prescription):
    # 対象薬の自由記載や回答本文は読まない。反映先が別の処方でも同じ患者の版だけ照合する。
    rows = [dict(row) for row in db.execute("""
        SELECT i.patient_id,i.inquiry_id,i.prescription_id,i.status,i.sent_at,i.sent_prescription_version,
               i.answered_at,i.reflected_prescription_id,i.reflected_version,i.updated_at,
               CASE WHEN i.reflected_scope='partial' THEN 'partial' END AS reflected_scope,
               i.prescription_digest,r.version AS current_version,r.voided_at AS reflected_voided_at
        FROM pharmacy_inquiries i LEFT JOIN pharmacy_prescriptions r
          ON r.patient_id=i.patient_id AND r.prescription_id=i.reflected_prescription_id
        WHERE i.patient_id=? AND (i.prescription_id=? OR i.reflected_prescription_id=?)
        ORDER BY i.inquiry_id""", (patient, prescription, prescription))]
    pending = []
    for item in rows:
        item["target_key"] = None
        if item["status"] in ("reflected", "partial"):
            if (item["reflected_voided_at"] is None and positive(item["current_version"])
                    and positive(item["reflected_version"]) and item["reflected_version"] <= item["current_version"]
                    and item["prescription_digest"]):
                pending.append(item)
                continue
            item["reflection_unverified"] = True
        item.pop("prescription_digest")
    if pending:
        dispensing.attach_content_changes(db, pending, "reflected_prescription_id", "reflected_version")
    return rows


def _followup(order, item):
    """元の版と位置を残す。調整の自由記載、確認者、個人用の下書きは渡さない。"""
    row = {k: item[k] for k in ("source_prescription_id", "source_prescription_version", "source_position",
                                "revision", "state")}
    source = item["source_info"]
    row.update(patient_id=order["patient_id"], prescription_id=order["prescription_id"],
               prescription_version=order["current_version"],
               source_info={k: source[k] for k in ("drug_name", "strength", "issued_on")},
               evidence=[{k: ref[k] for k in ("adjustment_id", "version", "prescription_id", "prescription_version",
                                             "issued_on", "outcome", "inquiry_id", "inquiry_version") if k in ref}
                         for ref in item["evidence"]])
    if inquiry := item["inquiry"]:
        row["inquiry"] = {k: inquiry[k] for k in ("inquiry_id", "version", "status", "answered_at") if k in inquiry}
    return row


def _attach_followups(db, order, evidence, ctx):
    patient, pid, version = order["patient_id"], order["prescription_id"], order["current_version"]
    try:
        result = zero_review.read(db, patient, pid, version=version, allowed=ctx.allowed)
        if result["status"] != "ok":
            evidence["followup_state"] = result["status"]
            return
        if (result["current_id"] != pid or [pid, version] not in result["issue_versions"]
                or result["display_context"]["patient_id"] != patient):
            evidence["followup_state"] = "expired"
            return
        pending = [_followup(order, row) for row in result["candidates"]]
        done = [_followup(order, row) for row in result["confirmed"]]
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError):
        evidence["followup_state"] = "failed"
        return
    evidence.update(followups=pending, confirmed_followups=done,
                    followup_state="partial_unavailable" if result["unresolved"] else "ok")
    if not result["unresolved"]:
        evidence["unavailable_sources"].remove("zero_dispense_confirmations")


def _safe_line(line):
    return {key: line[key] for key in _LINE_FIELDS if key in line}


def _date_origin(period):
    if not isinstance(period, dict):
        return "unknown_draft"
    return {"origin": period.get("origin") or "unknown_draft", "previous_end": period.get("previous_end"),
            "basis_recorded": bool(period.get("basis"))}


def _period_changes(db, rx, ctx, registered, targets, periods, missing):
    """登録時の由来と、閲覧時の交付・残薬などの変化を別々に示す。"""
    automatic = {}
    for n, target in enumerate(targets, 1):
        period = periods[n - 1] if periods else None
        if not period:
            recorded = registered.get("period_origins") if registered else None
            row = recorded[n - 1] if isinstance(recorded, list) and len(recorded) == len(targets) else None
            unknown = isinstance(row, dict) and row.get("origin") == "unknown_draft"
            target["evidence_recheck"]["dates"] = "not_recorded" if unknown and periods else missing
        elif period["origin"] == "auto":
            automatic[n] = target
    if not automatic:
        return True
    scope = homecare_registry.context(allowed=ctx.allowed, staff_id=ctx.actor_context["staff_id"],
                                      care_events=getattr(ctx, "care_events", None))
    try:
        changed, delivery = carryover.registered_period_changes(db, rx, scope, registered, automatic.keys())
    except (sqlite3.Error, KeyError, ValueError, TypeError, IndexError, AttributeError):
        for target in automatic.values():
            if target["evidence_recheck"]["dates"] != "changed":
                target["evidence_recheck"]["dates"] = "unavailable"
        return False
    for n in changed:
        target = automatic.get(n)
        if not target or target["evidence_recheck"]["dates"] == "unavailable":
            continue
        target["evidence_recheck"]["dates"] = "changed"
        points = target["recheck_points"]
        if "dates_source_changed" not in points:
            points.append("dates_source_changed")
        if n in delivery:
            points.append("previous_delivery_changed")
    return True


def _assemble_evidence_with_proofs(db, order, rx, *, ctx):
    """1件の指図詳細について、保存済みの根拠を #1818 の evidence へ変換する。

    呼出し側は既に指図の行を患者範囲で読んでいる前提でも、ここで患者範囲を再確認する。書込み・版固定・
    作業状態の更新は行わない。同じ版と内容で裏付けられない包装由来・旧包・日付由来は未取得に残す。
    """
    patient, prescription = order["patient_id"], order["prescription_id"]
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    if rx.get("patient_id") != patient or rx.get("prescription_id") != prescription:
        raise ValueError("not_found")
    registered = None
    try:
        registered, periods = _registered(db, patient, prescription)
        missing = "conflict" if registered and registered.get("period_origins") is not None else "not_recorded"
        packaging, periods = _creation_origins(db, rx, registered, periods)
    except sqlite3.Error:
        packaging, periods, missing = None, None, "unavailable"
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        packaging, periods, missing = None, None, "conflict"
    packet_scopes, packet_incomplete, packet_proofs = _packet_review(db, rx)
    targets = []
    lines = rx.get("lines") if isinstance(rx.get("lines"), list) else []
    for number, line in enumerate(lines, 1):
        period = periods[number - 1] if periods else None
        target_key = f"line:{number}"
        targets.append({"target_key": target_key, "patient_id": patient, "prescription_id": prescription,
                        "prescription_version": rx.get("version"), "line_no": number,
                        "effective_instruction": _safe_line(line), "packaging_origin": (packaging or {}).get(number),
                        "date_origin": _date_origin(period), "non_dispensed": False,
                        "old_pack_scope": packet_scopes.get(target_key), "recheck_points": [], "allowed_references": [],
                        "basis_recorded": isinstance(period, dict)})
    # 中止・休薬は今回の明細に載らない。旧指図を照合できなくても確認先の変更番号は残す。
    for number, change in enumerate(rx.get("medication_changes") or (), 1):
        if change.get("relation") not in ("stop", "hold") or change.get("confirmation") != "confirmed":
            continue
        target_key = f"change:{number}"
        targets.append({"target_key": target_key, "patient_id": patient, "prescription_id": prescription,
                        "prescription_version": rx.get("version"), "line_no": None,
                        "effective_instruction": None, "packaging_origin": None,
                        "date_origin": _date_origin(None), "non_dispensed": False,
                        "old_pack_scope": packet_scopes.get(target_key), "recheck_points": [], "allowed_references": [],
                        "basis_recorded": False})
    unavailable = list(_INITIAL_UNAVAILABLE)
    if registered is None:
        unavailable.append("registered_prescription")
    if periods is None or not all(periods):
        unavailable.append("period_origins")
    if packaging is None:
        unavailable.append("packaging_origin")
    if packet_incomplete:
        unavailable.append("old_pack_review")
    evidence = {"residual_uses": _use_rows(db, patient, prescription),
                "inquiries": _inquiry_rows(db, patient, prescription),
                "targets": targets, "unavailable_sources": unavailable}
    valid = order_recheck.attach(db, order, rx, evidence)
    if valid:
        order_delivery.attach(db, order, evidence, ctx=ctx)
        _attach_followups(db, order, evidence, ctx)
        try:
            current = targets[:len(lines)]
            complete = order_recheck.recheck_origins(db, rx, current, periods, actor=ctx.actor_context["staff_id"])
            if _period_changes(db, rx, ctx, registered, current, periods, missing) and complete:
                evidence["unavailable_sources"].remove("evidence_recheck")
        except (sqlite3.Error, KeyError, ValueError, TypeError, IndexError, AttributeError):
            for target in targets[:len(lines)]:
                target["evidence_recheck"] = dict(packaging="unavailable", dates="unavailable")
    return evidence, registered, packet_proofs


def assemble_evidence(db, order, rx, *, ctx):
    """公開の内部 interface は従来どおり evidence と登録版だけを返す。"""
    evidence, registered, _ = _assemble_evidence_with_proofs(db, order, rx, ctx=ctx)
    return evidence, registered


def review_detail(db, params, ctx):
    """既存の調剤指図詳細を読み、権限内の常駐薬剤師にだけ record.pharmacist_diff を足す。

    一般の record 自体は既存どおり返し、薬剤師でない・範囲外・不整合な要求にはキーも理由も足さない。
    """
    base = dispensing.detail(db, params, ctx)
    if params.get("part") != "pharmacist-diff":
        return base
    order, rx = base["record"], base["prescription"]
    v = viewer(db, ctx)
    if not _pharmacist_candidate(v) or ("actor" in params and record_id(params["actor"]) != v["staff_id"]):
        return base
    kwargs = {"requested_order_id": order["order_id"]}
    for source, name in (("patient", "requested_patient_id"), ("prescription", "requested_prescription_id"),
                         ("prescription_version", "requested_prescription_version")):
        if params.get(source) not in (None, ""):
            kwargs[name] = record_id(params.get(source))
    if any(kwargs.get(name, value) != value for name, value in (
            ("requested_patient_id", order["patient_id"]), ("requested_prescription_id", order["prescription_id"]),
            ("requested_prescription_version", rx["version"]))):
        return base
    evidence, registered = assemble_evidence(db, order, rx, ctx=ctx)
    diff = diff_view.build_pharmacist_diff_view(order, rx, viewer=v, evidence=evidence,
                                               registered_prescription=registered, **kwargs)
    if diff is not None:
        base["record"] = {**order, "pharmacist_diff": diff}
    return base
