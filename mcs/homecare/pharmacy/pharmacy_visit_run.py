"""訪問の進みと同行の記録。後の作業は受取・指図・記録・報告から毎回読み直す。"""
import homecare_contacts
import homecare_external_visits as external
import homecare_links as links
import homecare_records as records
import homecare_visits as visits
import pharmacy_dispensing as dispensing
import pharmacy_episodes as episodes
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as report
from homecare_records import InvalidFields
from homecare_store import Conflict, in_values, transaction
from mcs_util import positive
from pharmacy_staff import require_pharmacist

_JOINT = ("pharmacy.physician_joint", "pharmacy.emergency_joint")
_TIMES = ("house_call_time", "joined_time", "left_time")
_EMPTY = dict(external_id=None, organization_id=None, organization="", doctor="", house_call_time="",
              joined_time="", left_time="", absence="", absence_note="")
_FIELDS = {"progress": ("to",), "save": ("accompany", "receipt"), "block": ("reason",), "finish": ("values", "contact_skip")}


def _calls(db, patient, day):
    calls = []
    for row in external.of_patient(db, patient, include_facility=False):
        if row["kind"] != "house_call" or day not in external.occurrences(row, horizon_days=0, today=day):
            continue
        calls.append({key: row[key] for key in ("external_id", "organization_id", "start_time", "end_time", "note")})
    ids = {call["organization_id"] for call in calls if call["organization_id"] is not None}
    names = {}
    if ids:
        marks, args = in_values(ids)
        names = dict(db.execute(f"SELECT organization_id,name FROM organizations WHERE organization_id IN ({marks})", args))
    for call in calls:
        call["organization"] = names.get(call["organization_id"], "")
    return sorted(calls, key=lambda c: (c["start_time"], c["external_id"]))


def _missing(accompany, receipt):
    missing = []
    if accompany["state"] == "unknown":
        missing.append("accompany")
    elif accompany["state"] == "yes":
        if not (accompany["doctor"] or accompany["organization"]):
            missing.append("accompany_who")
    elif not accompany["absence"] or accompany["absence"] == "other" and not accompany["absence_note"]:
        missing.append("absence")
    if receipt == "unknown":
        missing.append("receipt")
    return missing


def _work(kind, rows, *, required=False, reason=None):
    states = [row[1] for row in rows]
    state = "blocked" if "blocked" in states else "open" if "open" in states else "done" if states else (
        "open" if required else "none")
    # #2042 件数だけでは患者全体の完了や指図との未関連を断定できない。状態とは別に、
    # 受取未確認・なし明記・指図未対応・対象なしなどの根拠を理由として添える。
    return {"kind": kind, "state": state, "ids": [row[0] for row in rows], "reason": reason or state}


def _followup(db, ctx, patient, visit, episode_id, receipts, receipt_state="unknown"):
    orders = dispensing.by_visits(db, {"visit_ids": [visit]}, ctx)["visits"][str(visit)]
    deliveries = db.execute("SELECT work_item_id,status FROM pharmacy_work_items WHERE patient_id=? AND episode_id=? "
                            "AND kind='delivery' AND status!='cancelled' ORDER BY work_item_id", (patient, episode_id)).fetchall()
    history = db.execute("SELECT record_id,status FROM pharmacy_visit_records WHERE patient_id=? AND visit_id=?",
                         (patient, visit)).fetchall()
    reports = db.execute(f"SELECT COALESCE(p.document_id,p.report_id),p.status FROM {report.report_rows(db)} p "
                         "JOIN pharmacy_visit_records r USING(record_id,patient_id) WHERE r.patient_id=? AND r.visit_id=? "
                         "ORDER BY 1", (patient, visit)).fetchall()
    # 入力は当該訪問の有効な受取だけを見る。受取未確認・なし明記・受取済みで入力作業中を分ける。
    if receipts:
        entry_reason = "entry_partial" if any(rx is None for _, rx in receipts) else "entered"
    else:
        entry_reason = {"yes": "receipt_without_entry", "no": "no_receipt_declared"}.get(receipt_state, "receipt_unconfirmed")
    own_orders = [o for o in orders if o["patient_id"] == patient]
    # 調剤は対応する有効指図だけを見る。原本を受け取っているのに指図がないのは「対象なし」ではなく未対応。
    # 入力済みの処方の一部にだけ指図があるときは、指図のない処方が残る（一部）。
    linked_ids = {o["prescription_id"] for o in own_orders}
    # 「調剤しない（指図を取り消す）」は調剤を行わない判断なので、取消された指図のある処方を未対応に残さない。
    cancelled_rx = {row[0] for row in db.execute(
        "SELECT DISTINCT prescription_id FROM pharmacy_dispensing_orders WHERE patient_id=? AND status='cancelled'",
        (patient,))}
    unlinked = [rx for _, rx in receipts
                if rx is not None and rx not in linked_ids and rx not in cancelled_rx]
    if unlinked:
        order_reason = "order_partial" if own_orders else "order_not_linked"
    elif any(rx is None for _, rx in receipts):
        # 原本は受け取っているが入力がなく、指図との対応を結べない。
        order_reason = "order_not_linked"
    elif own_orders or receipts:
        # 入力済みの処方はすべて指図済みか「調剤しない」の判断済み。
        order_reason = None
    else:
        # 受取未確認では調剤の対象の有無も決められない。なし明記のときだけ対象なしと言える。
        order_reason = "no_dispensing_target" if receipt_state == "no" else "receipt_unconfirmed"
    delivery_states = [state for _, state in deliveries]
    delivery_reason = None
    if deliveries and any(state in ("done",) for state in delivery_states) and any(state == "in_progress" for state in delivery_states):
        delivery_reason = "delivery_partial"
    elif not deliveries:
        delivery_reason = "no_delivery_work"
    dispensing_work = _work("dispensing", [(o["order_id"], "blocked" if o["stale"] else "done" if o["ready"] else "open")
                                           for o in own_orders], reason=order_reason)
    # 指図のない入力済み処方が残るのに既存の指図だけ済みでも、調剤は終わっていない。
    if unlinked and dispensing_work["state"] == "done":
        dispensing_work["state"] = "open"
    return [
        _work("entry", [(key, "done" if rx else "open") for key, rx in receipts], reason=entry_reason),
        dispensing_work,
        _work("delivery", [(key, "open" if state == "in_progress" else state) for key, state in deliveries],
              reason=delivery_reason),
        *(_work(kind, [(key, "done" if state == "confirmed" else "open") for key, state in rows], required=True)
          for kind, rows in (("drug_history", history), ("report", reports)))]


def _run(db, visit, ctx, *, patient_version, change=None):
    vid, patient = visit["visit_id"], visit["patient_id"]
    result = {"visit": {k: visit[k] for k in ("visit_id", "patient_id", "staff_id", "created_at", "version", "status", "kind")},
              "supported": visit["kind"] in episodes.EPISODE_KINDS}
    result["visit"]["patient_version"] = patient_version
    if not result["supported"]:
        return result
    episode = episodes.episode_of_visit(db, vid, patient_id=patient)
    eid = episode["episode_id"] if episode else None
    details = db.execute("SELECT * FROM pharmacy_visit_run_details WHERE episode_id=?", (eid,)).fetchone()
    accompany = {key: details[key] for key in _EMPTY} if details else _EMPTY.copy()
    accompany["state"] = "yes" if visit["kind"] in _JOINT else episode["accompanying"] if episode else "unknown"
    receipts = episodes.entry_receipts(db, vid, patient)
    state = "yes" if receipts else "no" if details and details["no_receipt"] else "unknown"
    keys = ("episode_id", "version", "phase", "departed_at", "onsite_at", "visit_finished_at", "blocked_reason")
    result.update(episode={key: episode[key] for key in keys} if episode else None, accompany=accompany,
                  planned_calls=_calls(db, patient, visit["visit_date"]) if change is None or "accompany" in change else None,
                  receipt=dict(state=state, count=len(receipts), waiting=sum(rx is None for _, rx in receipts)),
                  missing=_missing(accompany, state))
    if change is None:
        result["followup"] = _followup(db, ctx, patient, vid, eid, receipts, receipt_state=state)
        review = records_reports.instruction_summary_for_visit(db, patient, visit["visit_date"], section="visit_sheet")
        if review:
            result["instruction_summary"] = review
    return result


def _visit(db, params, ctx):
    vid = records.record_id(params.get("visit"))
    links.require_row_patient_scope(db, "visits", "visit_id", vid, ctx.allowed)
    visit = visits.visit(db, vid)
    patient = db.execute("SELECT version FROM patients WHERE patient_id=?", (visit["patient_id"],)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    return visit, patient


def read(db, params, ctx):
    visit, patient = _visit(db, params, ctx)
    if visit["patient_id"] != records.record_id(params.get("patient")):
        raise ValueError("not_found")
    return _run(db, visit, ctx, patient_version=patient["version"])


def _accompany(db, run, patch):
    old = run["accompany"]
    if not isinstance(patch, dict) or records.unknown_fields(patch, tuple(old)):
        raise InvalidFields(["accompany"])
    state = patch.get("state", old["state"])
    if state not in episodes.ACCOMPANYING or (run["visit"]["kind"] in _JOINT and state != "yes"):
        raise InvalidFields(["accompany"])
    data = (old if state == old["state"] else _EMPTY) | patch
    bad = []
    for key in ("doctor", "organization", "absence_note", *_TIMES):
        data[key] = records.text_field(data, bad, key, 500 if key == "absence_note" else 100)
        if episodes._UNSTORABLE.search(data[key]) or key in _TIMES and data[key] and not records.clock_time(data[key]):
            bad.append(key)
    if data["absence"] not in ("", "no_house_call", "schedule", "other"):
        bad.append("absence")
    if bad:
        raise InvalidFields(bad)
    if state != "yes":
        return _EMPTY | {"state": state, "absence": data["absence"] if state == "no" else "",
                         "absence_note": data["absence_note"] if state == "no" else ""}
    ext, org = data["external_id"], data["organization_id"]
    if ext is not None and not positive(ext):
        raise InvalidFields(["external_id"])
    # 保存済みの同行は、往診の予定が後から変わっても編集できる。
    if ext is not None and ext != old["external_id"]:
        call = next((c for c in run["planned_calls"] if c["external_id"] == ext), None)
        requested = patch.get("organization_id")
        if not call or requested is not None and (not positive(requested) or requested != call["organization_id"]):
            raise InvalidFields(["external_id"])
        org = data["organization_id"] = call["organization_id"]
        if "organization" not in patch:
            data["organization"] = call["organization"]
    if org is not None:
        name = positive(org) and org <= 2**63 - 1 and db.execute("SELECT name FROM organizations WHERE organization_id=?", (org,)).fetchone()
        if not name:
            raise InvalidFields(["organization_id"])
        data["organization"] = data["organization"] or name[0]
    return data | {"absence": "", "absence_note": ""}


def _save(db, episode, run, body, actor):
    eid = episode["episode_id"]
    held = db.execute("SELECT no_receipt FROM pharmacy_visit_run_details WHERE episode_id=?", (eid,)).fetchone()
    receipt = body.get("receipt", "unknown")
    if receipt not in ("no", "unknown") or receipt == "no" and run["receipt"]["count"]:
        raise InvalidFields(["receipt"])
    data = _accompany(db, run, body["accompany"]) if "accompany" in body else run["accompany"]
    no_receipt = receipt == "no" if "receipt" in body else bool(held and held[0])
    episodes.update_episode_tx(db, eid, {"accompanying": data["state"]}, expected_version=episode["version"], actor=actor)
    fields = (*_EMPTY, "no_receipt")
    db.execute(f"INSERT INTO pharmacy_visit_run_details(episode_id,{','.join(fields)}) "
               f"VALUES(?,{','.join('?' * len(fields))}) ON CONFLICT(episode_id) DO UPDATE SET "
               + ",".join(f"{k}=excluded.{k}" for k in fields), (eid, *(data[k] for k in _EMPTY), no_receipt))


def _finish(db, ctx, episode, run, values):
    require_pharmacist(db, ctx.actor, ctx.registry)
    if run["missing"]:
        raise InvalidFields(run["missing"])
    if not isinstance(values, dict) or records.unknown_fields(values, ("staff_id", *visits.ACTUAL_FIELDS)):
        raise InvalidFields(["values"])
    eid = episode["episode_id"]
    episodes.transition_episode_tx(db, ctx.registry, eid, "visit_finished", reason=None, actor=ctx.actor,
                                   expected_version=episode["version"], run=True, values=values)
    if run["receipt"]["state"] == "no":
        for key, version in db.execute("SELECT work_item_id,version FROM pharmacy_work_items WHERE episode_id=? "
                                       "AND kind IN ('entry','delivery') AND status='open'", (eid,)).fetchall():
            episodes.transition_work_item_tx(db, ctx.registry, key, "cancelled", reason="処方箋の受け取りなし",
                                             expected_version=version, actor=ctx.actor)
    elif run["receipt"]["waiting"] and not db.execute(
            "SELECT 1 FROM pharmacy_work_items WHERE episode_id=? AND kind='entry' AND status!='cancelled'", (eid,)).fetchone():
        episodes.open_phase_work(db, eid, "departed", actor=ctx.actor)
    return visits.visit(db, run["visit"]["visit_id"])


def write(db, body, op, ctx):
    action = op.rsplit(".", 1)[-1]
    common = ("actor", "visit", "expected_patient_version", "expected_visit_version", "expected_episode_version")
    if records.unknown_fields(body, (*common, *_FIELDS[action])):
        raise InvalidFields(["values"])
    with transaction(db):
        visit, patient = _visit(db, body, ctx)
        records.require_same_version(patient, body.get("expected_patient_version"))
        # 保存前の往診予定は同行の照合にだけ使う。表示用の予定と後工程は同じ取引内で保存後に読む。
        run = _run(db, visit, ctx, patient_version=patient["version"], change=body)
        if not run["supported"]:
            raise ValueError("invalid_visit_kind")
        episode = run["episode"]
        ev, vv = body.get("expected_episode_version"), body.get("expected_visit_version")
        if (not positive(vv) or vv != visit["version"] or "expected_episode_version" not in body or
                (ev is not None and not positive(ev)) or ev != (episode and episode["version"])):
            raise Conflict("version_conflict")
        if visit["status"] != "planned":
            raise ValueError("visit_not_planned")
        if not episode:
            episode = episodes.create_episode_tx(db, {"visit_id": visit["visit_id"],
                                                       "accompanying": run["accompany"]["state"]}, actor=ctx.actor)
        if episode["phase"] in ("cancelled", "visit_finished"):
            raise ValueError("episode_closed")
        result = {}
        if action == "save":
            _save(db, episode, run, body, ctx.actor)
        elif action == "finish":
            visit = _finish(db, ctx, episode, run, body.get("values"))
            if "contact_skip" in body:
                homecare_contacts.skip_tx(db, visit["visit_id"], body["contact_skip"], actor=ctx.actor)
            result["record"] = visit
        else:
            target = "blocked" if action == "block" else body.get("to")
            if action == "progress" and target not in ("departed", "onsite"):
                raise InvalidFields(["to"])
            eid = episode["episode_id"]
            if episode["phase"] == "blocked" and target == "departed":
                episode = episodes.transition_episode_tx(db, ctx.registry, eid, "planned", reason=None,
                                                         expected_version=episode["version"], actor=ctx.actor)
            episodes.transition_episode_tx(db, ctx.registry, eid, target, reason=body.get("reason"),
                                           expected_version=episode["version"], actor=ctx.actor, run=True)
        return {**result, "run": _run(db, visit, ctx, patient_version=patient["version"])}
