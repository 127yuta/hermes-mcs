"""前回由来の期間の欄を、同じ取引で読み直した根拠と照合する。提案と根拠はサーバーが作り、由来と再確認は監査に残す。"""
from homecare_records import InvalidFields, get
from homecare_store import Conflict
import homecare_absences
import homecare_links
from mcs_util import loads_dict, payload_hash, positive
from pharmacy_carryover_evidence import line_keys, period_evidence
import pharmacy_carryover_validation as validation
from pharmacy_change_impact import archived_prescriptions
from pharmacy_instruction_fields import FieldValueError
from pharmacy_medication_changes import dose_changes
import pharmacy_medication_review as review
from pharmacy_paper_lifecycle import PAPER_SCHEDULE_UNTRANSCRIBED
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as read_session
import pharmacy_read_sources as reads
import pharmacy_regular_continuation as continuation
from pharmacy_regular_history import adoption_edition, continuation_keys
import pharmacy_regular_start_plan as start_plan
import pharmacy_sources as sources
import pharmacy_unconfirmed_regular_starts as unconfirmed

# この接続で扱う欄。包装・メモの引継ぎと患者既定・残薬補正は、供給元ができるまで受け付けない。
FIELDS = ("started_on", "ended_on")


def _require(condition):
    if not condition:
        raise InvalidFields(["carryover"])


def _source(db, key):
    rx = prescriptions.prescription(db, key, for_review=True, positions=True, include_instruction_state=True,
                                    include_empty_instructions=True)
    return {**rx, "effective_source_id": sources.key_of(db, rx)}


def _prescriptions(db, source, current_id):
    """前回と今回以外の有効な処方。別の処方元と診療科は validation 側で外す。"""
    for row in db.execute(
            "SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND voided_at IS NULL "
            "AND prescription_id NOT IN (?,?) ORDER BY prescription_id",
            (source["patient_id"], source["prescription_id"], current_id or 0)):
        yield prescriptions.prescription(db, row["prescription_id"], for_review=True)


def _drug(line):
    """訂正で行が移っても同じ薬を探すキー。今回の行は、登録でも訂正でも薬剤コードが必須。"""
    return [line.get("code_system"), line.get("drug_code")]


def _events(db, source, current_id, issued_on):
    """期間の欄を左右する8種類の記録を、ローカルの台帳から読む。"""
    patient, key = source["patient_id"], source["prescription_id"]
    events = {kind: [] for kind in validation.EVENTS}
    for row in db.execute("SELECT * FROM pharmacy_inquiries WHERE patient_id=? AND "
                          "(prescription_id=? OR reflected_prescription_id=?)", (patient, key, key)):
        events["inquiries"].append({**dict(row), "id": row["inquiry_id"]})
    for rx in _prescriptions(db, source, current_id):
        # 期間の確定やメモの訂正は版を進めるため、版番号でなく期間に効く内容を比べる。
        row = {"id": rx["prescription_id"], "version": 1, "department": rx["department"],
               "kind": rx["prescription_kind"], "issued_on": rx["issued_on"],
               "source_key": sources.group_key(sources.key_of(db, rx), rx["institution"], rx["department"]),
               "starts_on": min([rx["issued_on"], *(line["started_on"] for line in rx["lines"] if line["started_on"])]),
               # starts_on は発行日より後の開始日を区別しないため、行の開始日も比べる。
               "line_starts": [line["started_on"] for line in rx["lines"]]}
        if rx["prescription_kind"] == "temporary":
            events["temporary"].append(row)
        elif source["issued_on"] <= rx["issued_on"] <= issued_on:
            # 今回より後に発行された定期は、前回から今回への引継ぎの根拠にしない。
            events["papers"].append(row)
        if changes := dose_changes(rx.get("medication_changes")):
            events["stops"].append({**row, "starts_on": None, "changes": changes})
    for row in homecare_absences.for_patient(db, patient):
        if row["kind"] == "hospital":
            events["admissions"].append({"id": row["absence_id"], "version": row["version"],
                                         "starts_on": row["started_on"], "ends_on": row["ended_on"]})
    for row in db.execute(
            "SELECT e.* FROM pharmacy_discharge_entries e WHERE e.patient_id=? AND NOT EXISTS("
            "SELECT 1 FROM pharmacy_discharge_entries n WHERE n.previous_id=e.entry_id)", (patient,)):
        events["discharges"].append({**dict(row), "id": row["original_id"] or row["entry_id"]})
    for row in db.execute("SELECT receipt_id,version,received_at,cancelled_at FROM pharmacy_rx_receipts "
                          "WHERE patient_id=? AND prescription_id=?", (patient, key)):
        events["receipts"].append({**dict(row), "id": row["receipt_id"]})
    # メモだけの訂正では失効させないよう、版番号ではなく確定と期間の内容を比べる。
    events["periods"].append({"id": key, "version": 1, "confirmed_by": source["period_confirmed_by"],
                              "confirmed_at": source["period_confirmed_at"],
                              "lines": [[line[name] for name in ("position", *FIELDS, "days")]
                                        for line in source["lines"]]})
    return events


def _proofs(source, residual, events, previous, target, documents):
    """保存して期間確定の時に比べる照合値。今回の処方の内容には依存しない。"""
    facts = validation.source_facts(source, residual, events, [previous], target)
    facts["lines"] = [source["prescription_kind"], source["issued_on"], source["institution"], source["department"],
                      [source["lines"][previous - 1]]]
    proofs = {name: payload_hash(value) for name, value in facts.items()}
    if previous in documents:
        proofs["dispensing"] = documents[previous][0]
    return proofs


def from_paper(rx):
    """紙の原指示を持つ処方と、紙の処方QRから読み取った処方。後者は原指示の欄がない場合もある。"""
    return bool(rx.get("paper_origin")) or rx.get("read_source_kind") == "rx"


def continuation_of(db, draft, ctx):
    """期間を空にした今回の下書きか保存済みの版に、サーバーの継続判定を適用する。入力済みの日付は提案の根拠にしない。

    同じ剤の行が違う日付を持つ下書きは、この前の共通の検査が拒否する。"""
    blank = {**draft, "lines": [{**line, **dict.fromkeys(FIELDS)} for line in draft["lines"]]}
    return continuation.read(db, blank, ctx)


def _proposals(db, draft, ctx):
    return {row["position"]: row for row in continuation_of(db, draft, ctx)["lines"]}


def _adoptable(row, key, dates):
    """その行に、前回の処方 ``key`` からこの日付を自動で採用できるか。登録と期間確定が同じ条件を使う。"""
    return bool(row and row["decision"] == continuation.AUTO_INITIAL
                and row["basis"]["previous_prescription_id"] == key
                and all(row[f"auto_{name}"] == day for name, day in dates.items()))


def review_registration(db, body, draft, read, ctx, *, base):
    """新規登録の引継ぎを確かめ、確認ダイジェストと作成監査に残す照合値を返す。何も書かない。

    ``base`` は通常の確認、または手帳との同時登録の確認で確定したダイジェスト。``draft`` は同じ取引の下書き。"""
    request = body.get("carryover")
    _require(isinstance(request, dict) and isinstance(request.get("targets"), list))
    for item in request["targets"]:
        _require(isinstance(item, dict) and not {"default", "adjustment"} & item.keys()
                 and all(isinstance(item.get(side), dict) and item[side].get("scope") == "line"
                         and positive(item[side].get("number")) for side in ("target", "source"))
                 and isinstance(item.get("fields"), list) and all(name in FIELDS for name in item["fields"]))
    patient, key = draft["patient_id"], request.get("prescription_id")
    _require(positive(key) and db.execute(
        "SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=? AND voided_at IS NULL",
        (key, patient)).fetchone())
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    source = _source(db, key)
    # 前回の紙の未解決一覧は保存していない。今回の紙には検証済みの読取がある場合だけ照合できる。
    current = {**draft, "effective_source_id": draft["source_id"], "voided_at": None,
               "entry_method": "read" if read is not None else "copy" if draft.get("copied_from") else "manual"}
    if read is not None:
        fields = reads.prescription_fields(read, draft["issued_on"])
        current.update({name: fields[name] for name in ("read_source_kind", "read_source_version")})
    _require(not from_paper(source))
    if from_paper(current):
        _require(read is not None and read.get("source_kind") == "rx" and "read_carryover" in body)
    if read is not None:
        requested = [item["target"]["number"] for item in request["targets"]]
        read_session.verify_carryover(read, [{"positions": requested}])
        _require(all(read["terms"]["row_ids"][n - 1] is not None for n in requested))
    proposals, windows = _proposals(db, draft, ctx), []
    events = _events(db, source, None, draft["issued_on"])
    residual, _, documents = period_evidence(db, source, ctx)
    for item in request["targets"]:
        row = proposals.get(item["target"]["number"])
        _require(_adoptable(row, key, {"started_on": item.get("on"), "ended_on": item.get("through")})
                 and row["basis"]["previous_position"] == item["source"]["number"])
        windows.append({**{name: source[name] for name in ("patient_id", "prescription_id", "version")},
                        **{name: item[name] for name in ("target", "source", "on", "through")}, "events": events,
                        "values": {name: row[f"auto_{name}"] for name in FIELDS}})
    snapshot = {"source": source, "current": current, "references": review.preview_references(db, draft, {}),
                "residual": residual, "digest": base, "has_unresolved_paper": False, "windows": windows,
                "dispensing_sources": []}
    if "expected_patient_version" in body:
        snapshot["patient_version"] = get(db, "patient", patient)["version"]
    checked = validation.review(body, snapshot)
    drugs = [_drug(line) for line in draft["lines"]]
    targets = [{**{name: item[name] for name in ("on", "through", "values")},
                "target": item["target"]["number"], "source": item["source"]["number"],
                "drug": drugs[item["target"]["number"] - 1],
                "rows": drugs.count(drugs[item["target"]["number"] - 1]),
                "proofs": _proofs(source, residual, events, item["source"]["number"], item, documents)}
               for item in checked.get("carryover", {}).get("targets", ())]
    if not targets:
        return checked["digest"], None
    recorded = {"prescription_id": key, "version": source["version"], "source_key": request["source_key"],
                "targets": targets}
    return payload_hash([checked["digest"], recorded]), recorded


def _late_start_options(rows):
    """同じ前回末を確認でき、処方日だけが遅れた剤に、本人が選ぶ日付を示す。"""
    if len({row["reference_started_on"] for row in rows}) != 1:
        return False
    # 共有する剤では、一行の保留理由も全行に伝わる。どの行にも別の保留理由がないことを確かめる。
    allowed = {"issued_on_after_next_day", "period_conflict", "shared_period"}
    return all(row["start_choices"] and row["before_issued_diff"] > 0 and row["paper_source_check_required"]
               and row["basis"]["previous_position"] and not row["provisional"]
               and not set(row["reasons"]).difference(allowed) for row in rows)


def _period_origin_overlay(line, item):
    """画面が申告した期間の由来を、未確定経路の保護区分へ写す。"""
    if not isinstance(item, dict):
        return {}
    origin = item.get("origin")
    if origin == "cleared":
        # 消去の印と日付が混在する入力は未確定経路へ渡さず、上書きしない手入力として守る。
        if not line.get("started_on") and not line.get("ended_on"):
            return {"origin": unconfirmed.ORIGIN_CLEARED, "explicitly_cleared": True}
        return {"origin": unconfirmed.ORIGIN_MANUAL, "manual_edited": True}
    if origin in ("manual", "batch_reference"):
        return {"origin": unconfirmed.ORIGIN_MANUAL, "manual_edited": True}
    if origin == "manual_retype_auto":
        return {"origin": "manual_retype_auto", "manual_edited": True}
    if origin in ("paper_source", "paper_origin", "original"):
        return {"origin": unconfirmed.ORIGIN_ORIGINAL, "manual_override": False}
    if origin == "auto":
        return {"origin": unconfirmed.ORIGIN_AUTO, "manual_override": False}
    return {}


def _scoped_unconfirmed_entries(entries, rows, key, version, origins):
    """既存の元行照合を写し元の同じ版へ限定し、未確定経路の入力にする。"""
    matched, scoped = False, []
    for entry in entries:
        previous = entry.get("previous_prescription")
        same = (isinstance(previous, dict) and previous.get("prescription_id") == key
                and previous.get("version") == version)
        if previous is not None and not same:
            # 別の処方・版に結んだ行を写し元の根拠に混ぜず、未確認の行として剤別に外す。
            entry = {**entry, "previous_prescription": None, "previous_line": None, "match_status": "unconfirmed"}
        matched = matched or same
        line = dict(entry["current_line"])
        position = line.get("position")
        if type(position) is int and 1 <= position <= len(origins):
            line.update(_period_origin_overlay(line, origins[position - 1]))
        reasons = continuation._assessment_reasons(entry.get("assessment"))
        row = rows.get(position)
        if row and PAPER_SCHEDULE_UNTRANSCRIBED in row.get("reasons", ()) and PAPER_SCHEDULE_UNTRANSCRIBED not in reasons:
            reasons.append(PAPER_SCHEDULE_UNTRANSCRIBED)
        # 記録上の終了日があり、未確定で自動の期間案がない場合だけ、手動指定の前提を除く。
        # 日付と日数の整合は plan_candidates で再検査し、別の保留はそのまま残す。
        prior = entry.get("previous_line") or {}
        end_only = prior.get("ended_on") and not prior.get("started_on")
        if same and row and ((row["basis"].get("previous_ended_on") and "period_unconfirmed" in row["reasons"])
                             or (end_only and "previous_period_missing" in row["reasons"])):
            # shared_period は同じ剤の他の行から波及した保留。手動案も全行で日付と保留を判定し直す。
            pending = {"period_unconfirmed", "previous_period_unknown", "period_unknown", "proposed_end_unknown", "shared_period"}
            if end_only:
                pending.add("previous_start_unknown")
            reasons = [reason for reason in reasons if reason not in pending]
        scoped.append({**entry, "current_line": line, "assessment": {"reasons": reasons}})
    return matched, scoped


def _unconfirmed_candidate_plan(current, entries, plan, source, key, version, origins, blocked_positions, reference_ended_on):
    """写し元が未確定のときだけ、同じ照合結果から手動候補の初期案を求める。"""
    if from_paper(current) or from_paper(source):
        return None
    rows = {row["position"]: row for row in plan["lines"]}
    matched, scoped = _scoped_unconfirmed_entries(entries, rows, key, version, origins)
    if not matched:
        return None
    previous = {name: source.get(name) for name in ("prescription_id", "version", "prescription_kind",
                                                    "period_confirmed_by", "period_confirmed_at", "voided_at")}
    previous["current_version"] = source.get("version")
    # 頓服などは今回行と照合できなくても、写し元そのものに開始日がない記録が残る。
    mixed = {reason for line in source["lines"] if not line.get("started_on")
             and (reason := continuation._non_regular_oral_reason(line))}
    previous.update(has_prn="prn_not_eligible" in mixed, has_non_regular_mix=bool(mixed))
    # 自動案や確定期間の選択肢を持つ剤は、参考日の集計からも外す。
    for entry in scoped:
        if entry["current_line"]["position"] in blocked_positions:
            entry["assessment"]["reasons"].append("existing_period_preserved")
    planned = unconfirmed.plan_candidates({**current, "previous_prescription": previous}, scoped,
                                          reference_ended_on=reference_ended_on)
    if (not planned["applicable"] or planned["unconfirmed_reason"] is None
            or planned["reference_prescription_id"] != key or planned["reference_previous_version"] != version):
        return None
    return planned


def _unconfirmed_response(plan, blocked_positions):
    """確定済みの案と重ならない剤だけを、画面が選択前に表示できる形へ絞る。"""
    def blocked(group):
        return not blocked_positions.isdisjoint(group["positions"])

    eligible = [{name: group[name] for name in ("rp_no", "positions", "days", "previous_ended_on",
                                                "previous_prescription_id", "previous_version", "selected")}
                for group in plan["eligible_rps"] if not blocked(group)]
    excluded = [dict(group) for group in plan["excluded_rps"] if not blocked(group)]
    if not eligible and not excluded:
        return None
    return {"reference_prescription_id": plan["reference_prescription_id"],
            "reference_previous_version": plan["reference_previous_version"],
            "reference_previous_ended_on": plan["reference_previous_ended_on"],
            **({"reference_end_groups": plan["reference_end_groups"]} if "reference_end_groups" in plan else {}),
            "unconfirmed_reason": plan["unconfirmed_reason"],
            "eligible_rps": eligible, "excluded_rps": excluded,
            "initial_filled_count": plan["initial_filled_count"],
            "preselected_rp_nos": plan["preselected_rp_nos"],
            "confirm_periods": plan["confirm_periods"],
            "initial_confirm_periods": plan["initial_confirm_periods"],
            "period_confirmed_history": plan["period_confirmed_history"],
            "next_continuation_basis": plan["next_continuation_basis"]}


def start_preview(db, body, draft, ctx, *, read=None, offer=None):
    """前回Doの写し元か、読取り・手入力で照合した前回処方から、採用できる剤の期間を返す。

    表示用の行には日付と理由、処方日が遅れた参考の日数差を添える。登録には従来どおり carryover の再照合が必要。
    """
    shown = {"lines": [], "carryover": None}
    origin = draft.get("copy_origin") or {}
    if draft.get("prescription_kind") != "regular" or not draft.get("digest"):
        return shown
    # 同じ自局の電子お薬手帳QRから作る調剤資料は、処方と同時に review_combined で照合済み。
    # 別資料の関連付けは、今回の原指示との照合だけでは日付の対象を保証できない。
    link = body.get("dispensing_link")
    if link is not None and not (offer is not None and read and read.get("source_kind") == "techo"
                                 and link.get("read_id") == read["id"]):
        return shown
    if offer is not None:
        prior = draft["selection"]["previous"]
        if not prior or not offer.get("candidate_digest"):
            return shown
        key, version = prior["prescription_id"], prior["version"]
        source_key = sources.group_key(sources.key_of(db, prior), prior["institution"], prior["department"])
        eligible = {row["position"]: row["previous_position"] for row in offer["continuation"] if row["eligible"]}
        if read is not None:
            eligible = {n: p for n, p in eligible.items() if read["terms"]["row_ids"][n - 1] is not None}
    elif origin.get("kind") == "previous_do" and not body.get("read"):
        key, version = draft["copied_from"], origin["source_version"]
        source_key, eligible = body["expected_previous_key"], None
    else:
        return shown
    current = draft
    if "period_origins" in body:
        origins = body["period_origins"]
        if (not isinstance(origins, list) or len(origins) != len(draft["lines"])
                or not all(isinstance(item, dict) for item in origins)):
            return shown
        # 空欄に見えても、今回の手入力や明示的な消去を初期状態へ戻さない。
        current = {**draft, "lines": [
            {**line, "manual_override": item.get("origin") != "unknown_draft"}
            for line, item in zip(draft["lines"], origins, strict=True)]}
    entries = []

    def regular_start_planner(current_rx, rows):
        """既存の継続判定へ渡す元行照合を、同じ読取りのまま未確定経路でも使う。"""
        entries.extend(rows)
        return start_plan.plan_regular_starts(current_rx, rows)

    plan = continuation.read(db, current, ctx, planner=regular_start_planner)
    source_cache, paper = None, None

    def copied_source():
        nonlocal source_cache
        if source_cache is None:
            source_cache = _source(db, key)
        return source_cache

    def paper_source():
        nonlocal paper
        if paper is None:
            paper = from_paper(current) or from_paper(copied_source())
        return paper

    request = {"patient_id": draft["patient_id"], "prescription_id": key, "version": version,
               "source_key": source_key, "targets": []}
    selected, matched = {}, set()
    for row in plan["lines"]:
        basis = row["basis"]
        same = (basis["previous_prescription_id"] == key and basis["previous_version"] == version
                and (eligible is None or eligible.get(row["position"]) == basis["previous_position"]))
        if same:
            matched.add(row["position"])
        shown["lines"].append({**{name: row[name] for name in ("position", "rp_no", "decision", "reasons")},
                               "reference_started_on": row["reference_started_on"] if same else None,
                               "previous_ended_on": basis.get("previous_ended_on") if same else None})
    for group in plan["rp_groups"]:
        rows = [plan["lines"][n - 1] for n in group["positions"]]
        if not all(row["position"] in matched and not row["extension"]["findings"] for row in rows):
            continue
        if group["decision"] == continuation.REFERENCE_ONLY and _late_start_options(rows):
            # 自動案の登録検査を通らない選択肢も、紙の未解決指示が残る可能性を除外できない。
            if read is not None or paper_source():
                continue
            # 照合した手入力（offer があり read がない）は、参考表示の日数差だけで日付の選択肢を出さない。
            names = (("start_choices", "before_issued_diff", "paper_source_check_required") if offer is None
                     else ("before_issued_diff",))
            for row in rows:
                shown["lines"][row["position"] - 1].update({name: row[name] for name in names})
            continue
        if group["decision"] != continuation.AUTO_INITIAL or not all(
                row["start_origin"] == row["end_origin"] == start_plan.ORIGIN_AUTO for row in rows):
            continue
        for row in rows:
            n = row["position"]
            dates = {"started_on": row["started_on"], "ended_on": row["ended_on"]}
            selected[n] = dates
            request["targets"].append({
                "target": {"scope": "line", "number": n},
                "source": {"scope": "line", "number": row["basis"]["previous_position"]},
                "on": dates["started_on"], "through": dates["ended_on"], "fields": list(FIELDS), "manual": [],
            })
    if selected:
        # 登録時に使えない案は提示しない。入力欄と元の確認値には触れない。
        lines = [{**line, **selected.get(n, {})} for n, line in enumerate(draft["lines"], 1)]
        try:
            _, recorded = review_registration(db, {**body, "carryover": request}, {**draft, "lines": lines},
                                              read, ctx, base=draft["digest"])
        except InvalidFields:
            recorded = None
        if recorded and len(recorded["targets"]) == len(selected):
            shown["carryover"] = request
        else:
            selected.clear()
    for row in shown["lines"]:
        if row["decision"] == continuation.AUTO_INITIAL and row["position"] not in selected:
            row.update(decision=continuation.REFERENCE_ONLY, reasons=[*row["reasons"], "source_validation_failed"])
    if offer is not None:
        return shown
    confirmed_positions = {row["position"] for row in shown["lines"] if "start_choices" in row} | set(selected)
    candidate_plan = _unconfirmed_candidate_plan(current, entries, plan, copied_source(), key, version,
                                                 body.get("period_origins") or (), confirmed_positions,
                                                 body.get("reference_ended_on"))
    if candidate_plan:
        candidates = _unconfirmed_response(candidate_plan, confirmed_positions)
        if candidates:
            shown["unconfirmed"] = candidates
    return shown


def _check_automatic_origins(origins, carried):
    """自動採用の記録があれば、照合値の欠落を手入力だけの旧処方と区別する。"""
    if not isinstance(origins, list):
        return
    automatic = {n: row.get("started_on") for n, row in enumerate(origins, 1)
                 if isinstance(row, dict) and row.get("origin") == "auto"}
    if not automatic:
        return
    targets = carried.get("targets") if isinstance(carried, dict) else None
    if not isinstance(targets, list):
        raise Conflict("version_conflict")
    proven = {row["target"]: row["values"]["started_on"] for row in targets
              if isinstance(row, dict) and positive(row.get("target"))
              and isinstance(row.get("values"), dict) and row["values"].get("started_on")
              and isinstance(row.get("proofs"), dict) and row["proofs"]}
    if any(n not in proven or proven[n] != day for n, day in automatic.items()):
        raise Conflict("version_conflict")


def _saved(db, record):
    """作成監査の照合値。作成記録が一つに定まらないか、値がなければ照合できない処方として None。"""
    rows = db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.create' "
                      "AND entity_id=?", (record["prescription_id"],)).fetchall()
    saved = loads_dict(rows[0][0]) if len(rows) == 1 else None
    if not saved or any(saved.get(name) != record[name] for name in ("patient_id", "prescription_id")):
        return None
    carried = saved.get("carryover")
    _check_automatic_origins(saved.get("period_origins"), carried)
    if carried:
        # 薬剤師が今回の全期間を改めて確認した場合だけ、作成時の自動案との照合を終える。
        for row in db.execute("SELECT after_json FROM audit_events WHERE kind='pharmacy.prescription.confirm-periods' "
                              "AND entity_id=?", (record["prescription_id"],)):
            confirmed = loads_dict(row[0])
            if (confirmed and confirmed.get("carryover_review")
                    and confirmed.get("patient_id") == record["patient_id"]
                    and confirmed.get("prescription_id") == record["prescription_id"]
                    and confirmed["version"] <= record["version"]):
                return None
    return _with_course_identity(saved, carried)


def _with_course_identity(saved, carried):
    """監査に残っている作成時の行を参照する。明細のない旧形式では行を推定しない。"""
    if (not isinstance(carried, dict) or not isinstance(carried.get("targets"), list)
            or not all(isinstance(item, dict) for item in carried["targets"]) or "lines" not in saved):
        return carried
    lines = saved["lines"]
    keys = continuation_keys(lines) if isinstance(lines, list) and all(isinstance(row, dict) for row in lines) else []
    targets = []
    for item in carried["targets"]:
        number = item.get("target")
        # 重複行に付いた順番には頼らず、作成時と訂正後の両方で行が一つに定まることを求める。
        course = None
        if (type(number) is int and 1 <= number <= len(keys) and len(keys[number - 1]) == 1
                and _drug(lines[number - 1]) == item.get("drug")):
            course = keys[number - 1][0]
        targets.append({**item, "course": course})
    return {**carried, "targets": targets, "courses": [key[0] for key in keys]}


def _remaining_dates(item, lines):
    return {n: dates for n, line in lines.items()
            if (dates := {key: day for key, day in item["values"].items() if day == line.get(key)})}


def _retained_for_drug(targets, rows, courses):
    """同じ薬の採用分を照合する。内容が変わった行に日付が残る場合は自動で確定しない。"""
    if not rows:
        raise Conflict("version_conflict")
    by_course = {}
    for n, (line, course) in rows.items():
        by_course.setdefault(course, {})[n] = line
    changed = {n: row for n, (row, course) in rows.items() if course not in courses}
    missing, retyped = [], []
    for item in targets:
        if "course" not in item:
            # 作成時の明細がない旧形式では、従来どおり薬と行数で照合する。
            dates = _remaining_dates(item, {n: row for n, (row, _) in rows.items()})
            if dates and len(rows) != item["rows"]:
                raise Conflict("version_conflict")
            if dates:
                yield item, dates, False
            continue
        if item["course"] is None:
            raise Conflict("version_conflict")
        exact = by_course.get(item["course"], {})
        if dates := _remaining_dates(item, exact):
            if len(exact) != 1:
                raise Conflict("version_conflict")
            yield item, dates, False
        else:
            (retyped if exact else missing).append(item)

    # 朝夕ともに増量した場合などは、どちらがどの行に移ったかを推測しない。
    # 元と同じ内容が残らない採用分について、採用日の残る行をまとめて再確認する。
    if len(changed) < len(missing):
        raise Conflict("version_conflict")
    claimed = set()
    for item in missing:
        if dates := _remaining_dates(item, changed):
            claimed.update(dates)
            yield item, dates, True
    if len(claimed) > len(missing):
        raise Conflict("version_conflict")
    # 元と同じ内容で日付だけ違う行が追加されても、別の行に残った採用日を見落とさない。
    unclaimed = {n: row for n, row in changed.items() if n not in claimed}
    for item in retyped:
        if dates := _remaining_dates(item, unclaimed):
            if len(dates) != 1 or claimed.intersection(dates):
                raise Conflict("version_conflict")
            claimed.update(dates)
            yield item, dates, True
    # 日付だけを直した行と、用量や時点を変えた行の両方を調べてから重複を判定する。
    if any(len(by_course[rows[n][1]]) != 1 for n in claimed):
        raise Conflict("version_conflict")


def _source_positions(db, record, carried, source, adopted):
    """登録時の採用元の行を現行版に対応させる。訂正で振り直された行番号は照合に使わない。"""
    if "version" in carried:
        version = carried["version"]
    else:
        edition = adoption_edition(db, record, source["prescription_id"])
        version = edition and edition[1]
    if not positive(version) or version > source["version"]:
        raise Conflict("version_conflict")
    original = source if version == source["version"] else archived_prescriptions(db, source, version).get(version)
    if not original or original.get("voided_at") is not None:
        raise Conflict("version_conflict")
    result = {}
    for item, _, _ in adopted:
        old = item["source"]
        if (not positive(old) or old > len(original["lines"])
                or _drug(original["lines"][old - 1]) != item["drug"]):
            raise Conflict("version_conflict")
        result[old] = old
    if version == source["version"]:
        return result
    before = line_keys(original, same_prescription=True)
    # line_keys は同じ薬・用法・用量が重複すると、該当するすべての行を None にする。
    positions = {key: n for n, key in enumerate(line_keys(source, same_prescription=True), 1) if key}
    for old in result:
        result[old] = positions.get(before[old - 1])
        if result[old] is None:
            raise Conflict("version_conflict")
    return result


def _assessment(db, record, ctx, carried):
    """登録時の由来が残る行と、現在の根拠を照合する。対象を特定できなければ再確認も許さない。"""
    if ctx is None:
        raise RuntimeError("carryover confirmation needs the caller's scope")
    current = record["prescription_id"]
    adopted = []
    targets, by_drug, courses = {}, {}, set(carried.get("courses", ()))
    for item in carried["targets"]:
        targets.setdefault(tuple(item["drug"]), []).append(item)
    for n, key in enumerate(continuation_keys(record["lines"]), 1):
        row = record["lines"][n - 1]
        by_drug.setdefault(tuple(_drug(row)), {})[n] = (row, key[0])
    for drug, items in targets.items():
        adopted.extend(_retained_for_drug(items, by_drug.get(drug), courses))
    if not adopted:
        return None
    key = carried["prescription_id"]
    if not db.execute("SELECT 1 FROM pharmacy_prescriptions WHERE prescription_id=? AND patient_id=? "
                      "AND voided_at IS NULL", (key, record["patient_id"])).fetchone():
        raise Conflict("version_conflict")
    source = _source(db, key)
    positions = _source_positions(db, record, carried, source, adopted)
    effective = sources.group_key(source["effective_source_id"], source["institution"], source["department"])
    events = _events(db, source, current, record["issued_on"])
    residual, _, documents = period_evidence(db, source, ctx, adopted=True)
    if "version" in record and "instructions" not in record:
        # 通常の表示・監査用の処方では空の指示欄を省く。未読を空と決めず、同じ版で確認する。
        complete = _source(db, current)
        if (complete["patient_id"] != record["patient_id"] or complete["version"] != record["version"]
                or complete.get("instruction_state") not in ("empty", "cleared") or complete.get("instructions") != []):
            raise Conflict("version_conflict")
        record = {**record, "instructions": []}
    plan = continuation_of(db, record, ctx)
    if "failed" in plan["history"].values():
        raise Conflict("version_conflict")
    proposals = {row["position"]: row for row in plan["lines"]}
    changed, dispensing, proofs = set(), set(), []
    for item, dates, moved in adopted:
        previous = positions[item["source"]]
        fact = _proofs(source, residual, events, previous, item, documents)
        for n, values in sorted(dates.items()):
            row = proposals[n]
            proofs.append([n, values, fact, row["basis"], row["period_revision"]])
            if fact.get("dispensing") != item["proofs"].get("dispensing"):
                dispensing.add(n)
            if (moved or previous != item["source"] or carried.get("source_key", effective) != effective
                    or fact != item["proofs"] or not _adoptable(row, key, values)
                    or row["basis"]["previous_position"] != previous):
                changed.add(n)
    version = record.get("version", record.get("current_version"))
    digest = payload_hash([record["patient_id"], current, version, carried, effective, proofs])
    return {"valid": not changed, "digest": digest, "positions": sorted(changed),
            "dispensing_positions": sorted(dispensing)}


def _checked(db, record, ctx, carried):
    try:
        return _assessment(db, record, ctx, carried)
    except (KeyError, TypeError, AttributeError, IndexError, FieldValueError, InvalidFields):
        raise Conflict("version_conflict") from None


def correction(db, before, draft, ctx):
    """書込み前に同じ根拠で比較し、訂正によって成立しなくなる場合だけ確定を外す。"""
    carried = _saved(db, before)
    if not carried:
        return False, None
    # 服薬変更の省略は保存済みの値を維持する。追加指示の消去とは区別する。
    if "medication_changes" in before and "medication_changes" not in draft:
        draft = {**draft, "medication_changes": before["medication_changes"]}
    fields = (*prescriptions.FIELDS, "issued_on_basis", "instructions", "paper_origin")
    if ("copy_row_ids" not in draft and all(draft.get(k) == before.get(k) for k in fields if k != "note")
            and dose_changes(draft.get("medication_changes")) == dose_changes(before.get("medication_changes"))):
        return False, None
    try:
        previous = _checked(db, before, ctx, carried)
    except Conflict:
        # 既に根拠を読み直せない場合、今回の訂正で崩れたとは判定しない。
        return False, None
    if not previous or not previous["valid"]:
        return False, previous
    try:
        proposed = _checked(db, draft, ctx, carried)
    except Conflict:
        return True, [previous, "unavailable"]
    return bool(proposed and not proposed["valid"]), [previous, proposed]


def registered_period_changes(db, record, ctx, registered, positions):
    """指図の閲覧用。作成監査と一致した行だけを照合し、再確認を承認する照合値は渡さない。"""
    source = registered["carryover"]
    carried = {**source, "targets": [t for t in source["targets"] if isinstance(t, dict)
                                     and positive(t.get("target")) and t["target"] in positions]}
    _check_automatic_origins([row if n in positions else None
                              for n, row in enumerate(registered["period_origins"], 1)], carried)
    result = _checked(db, record, ctx, _with_course_identity(registered, carried))
    if result is None:
        raise Conflict("version_conflict")
    return result["positions"], result["dispensing_positions"]


def period_review(db, record, ctx):
    """薬剤師が今回の期間を独立して確認するための、対象と版に結び付いた照合値。"""
    carried = _saved(db, record)
    result = _checked(db, record, ctx, carried) if carried else None
    if result and not result["valid"]:
        patient_version = get(db, "patient", record["patient_id"])["version"]
        return {"digest": payload_hash([ctx.staff_id, patient_version, result]),
                "positions": result["positions"], "reason": "basis_changed",
                **({"dispensing_positions": result["dispensing_positions"]} if result["dispensing_positions"] else {})}
    return None


def recheck_periods(db, record, ctx, expected=None):
    """通常確定では失効を拒否。明示した再確認は同じ対象・版・職員・根拠の場合だけ受け付ける。"""
    review = period_review(db, record, ctx)
    if expected != (review["digest"] if review else None):
        raise Conflict("version_conflict")
    return review
