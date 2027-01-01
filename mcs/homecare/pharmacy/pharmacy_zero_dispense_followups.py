"""残薬のため交付しなかった継続予定薬を、元の処方版と行から今回の処方群に照合する。"""
from collections import defaultdict

from homecare_records import calendar_date
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_rx_products import product_key
from pharmacy_sources import group_key

_SOURCE = ("source_prescription_id", "source_prescription_version", "source_position")
_RESOLVED = ("stop", "switch", "replace", "transfer")
_CLOSED = {"cancelled", "withdrawn", "ended", "not_continuing", "reappeared"}
_EVIDENCE = ("adjustment_id", "version", "prescription_id", "prescription_version", "inquiry_id", "inquiry_version", "outcome",
             "evidence_revision")


def _visible(rows, patient):
    return (row for row in rows if row.get("authorized") is True
            and positive(row.get("patient_id")) and row["patient_id"] == patient)


def _latest(rows, field):
    """経路だけが違う重複を許し、旧版も含めて矛盾を検査してから最新版を選ぶ。"""
    editions = defaultdict(dict)
    for row in rows:
        ident, version = row.get(field), row.get("version")
        if not positive(ident) or not positive(version):
            raise ValueError("bad_request")
        other = editions[ident].get(version)
        if other and canonical(dict(row, via=None)) != canonical(dict(other, via=None)):
            raise ValueError("version_conflict")
        editions[ident][version] = row
    return {ident: versions[max(versions)] for ident, versions in editions.items()}


def _key(row):
    key = tuple(row.get(k) for k in _SOURCE)
    return key if all(map(positive, key)) else None


def _series(rx):
    source = rx.get("source_key")
    if positive(source) and "institution" in rx and "department" in rx:
        return group_key(source, rx["institution"], rx["department"]), search_fold(rx["department"] or "")


def original_read(rx):
    """手帳だけの回や読み取れない指示を、処方原本の確認済みとして扱わない。"""
    return (rx.get("read_source_kind") != "techo" and not rx.get("unreadable_targets")
            and not any(line.get("unreadable_direction") for line in rx.get("lines", ())))


def _unread(rx):
    return (rx.get("original_read") is not True or not rx.get("lines") or rx.get("unreadable_targets")
            or not calendar_date(rx.get("issued_on")))


def _edition(record, rx):
    return (positive(record.get("prescription_id")) and positive(record.get("prescription_version"))
            and rx["version"] == record["prescription_version"] and rx["voided_at"] is None)


def _basis(record, source, previous, current, inquiry):
    if record.get("cancelled_at") is not None:
        return "cancelled"
    if inquiry and inquiry.get("status") in ("withdrawn", "rejected"):
        return "withdrawn"
    if (not source or "cancelled_at" not in record or record.get("category") != "residual"
            or record.get("outcome") not in ("not_dispensed", "removed")):
        return "origin_unknown"
    if record.get("scope") != "linked":
        return "scope_unknown"
    if source["voided_at"] is not None or source["version"] != record["source_prescription_version"]:
        return "source_changed"
    if _unread(source) or _unread(current):
        return "unreadable"
    if record["source_position"] > len(source["lines"]):
        return "source_changed"
    if record.get("role") != "not_continue" and (
            source.get("prescription_kind") == "temporary" or record.get("role") in ("temporary", "bridge")):
        end = source["lines"][record["source_position"] - 1].get("ended_on")
        return "ended" if calendar_date(end) and end < current["issued_on"] else "continuation_unknown"
    if not _edition(record, previous):
        return "previous_changed"
    if _unread(previous):
        return "unreadable"
    if not source["issued_on"] < previous["issued_on"] < current["issued_on"]:
        return "period_unknown"
    series = _series(source)
    if not series or _series(previous) != series or _series(current) != series:
        return "source_changed"
    if not inquiry and record.get("inquiry_version") is not None:
        return "answer_changed"
    if inquiry and (inquiry.get("category") != "residual" or inquiry.get("status") not in ("reflected", "partial")
                    or inquiry.get("content_changed") or inquiry.get("target_voided_at") is not None
                    or inquiry.get("reflected_voided_at") is not None
                    or not positive(record.get("inquiry_id")) or not positive(record.get("inquiry_version"))
                    or inquiry["version"] != record["inquiry_version"]
                    or inquiry.get("reflected_prescription_id") != previous["prescription_id"]
                    or inquiry.get("reflected_version") != previous["version"]):
        return "answer_changed"
    if record.get("review_issue") and record["review_issue"] != "reappeared":
        return record["review_issue"]
    if record.get("role") == "not_continue":
        return "not_continuing"
    if record.get("role") != "continue":
        return "continuation_unknown"
    return record.get("review_issue")


def _product(line):
    return product_key(line.get("code_system"), line.get("drug_code"))


def _source_info(source, position):
    """版と行を確認済みの元処方から表示項目だけを取り出す。"""
    line = source["lines"][position - 1]
    return dict(drug_name=line.get("drug_name"), strength=line.get("strength"),
                issued_on=source["issued_on"], usage=line.get("usage"),
                institution=source["institution"], department=source["department"])


def _compare(source, position, papers, decisions, courses, origins):
    """記載の有無と、包装を参照できる行の対応は別に確かめる。"""
    line = source["lines"][position - 1]
    key, name = _product(line), search_fold(line.get("drug_name"))
    if not key or not name:
        return "unresolved", "product_unknown"
    links, resolved = set(), set()
    for decision in decisions:
        target = courses[decision["prescription_id"]]
        if (not _edition(decision, target) or _unread(target) or _series(target) != _series(source)
                or not source["issued_on"] <= target["issued_on"] <= papers[0]["issued_on"]
                or decision.get("confirmation") != "confirmed" or decision.get("scope") != "linked"):
            return "unresolved", "decision_unknown"
        relation = decision.get("relation")
        if relation in _RESOLVED:
            resolved.add(relation)
        elif positive(decision.get("position")) and (
                relation == "resume" or (relation == "none" and decision.get("role") == "continue")):
            links.add((target["prescription_id"], decision.get("position")))
        else:
            return "unresolved", "decision_unknown"
    if resolved:
        return ("excluded", resolved.pop()) if len(resolved) == 1 and not links else ("unresolved", "decision_unknown")
    matches, uncertain = [], False
    for paper in papers:
        if _unread(paper):
            return "unresolved", "unreadable"
        for index, other in enumerate(paper["lines"], 1):
            same = key == _product(other)
            same_name = name == search_fold(other.get("drug_name"))
            if same and same_name and _series(paper) == _series(source):
                matches.append((paper["prescription_id"], index))
            elif same or same_name:
                uncertain = True
    if not matches:
        return ("unresolved", "product_unknown") if uncertain or links else ("candidates", None)
    if len(matches) == 1 and links == set(matches) and len(origins[matches[0]]) == 1 and not uncertain:
        groups = [g["group_no"] for g in source.get("prep_groups", ())
                  if g.get("kind") in ("one_pack", "separate") and position in g["positions"]]
        if groups or line.get("one_pack") or line.get("pack_exclusion"):
            ident, index = matches[0]
            return "references", {"prescription_id": ident, "version": courses[ident]["version"],
                                  "position": index, "group_numbers": groups}
    return "excluded", "listed"


def _decisions(rows, courses):
    """元行から判断を、今回の行から参照元の重複を調べる。"""
    by_line, origins = defaultdict(list), defaultdict(set)
    for row in rows:
        key, ident = _key(row), row.get("prescription_id")
        if row.get("cancelled_at") is not None or not key or key[0] not in courses or ident not in courses:
            continue
        by_line[key].append(row)
        if positive(row.get("position")):
            origins[ident, row["position"]].add(key)
    return by_line, origins


def evaluate(patient_id, current_id, *, prescriptions, adjustments, decisions, confirmations, inquiries=(),
             for_display=False):
    """同じ時点の記録を照合する。取得失敗は None。表示用の項目は確認済み判定には使わない。"""
    failed = dict(status="failed", candidates=[], references=[], excluded=[], unresolved=[])
    if (not positive(patient_id) or not positive(current_id)
            or any(rows is None for rows in (prescriptions, adjustments, decisions, confirmations, inquiries))):
        return failed
    prescriptions = list(_visible(prescriptions, patient_id))
    try:
        courses = _latest(prescriptions, "prescription_id")
        records = _latest(_visible(adjustments, patient_id), "adjustment_id")
        answers = _latest(_visible(inquiries, patient_id), "inquiry_id")
    except (TypeError, ValueError):
        return failed
    courses = {ident: rx for ident, rx in courses.items() if rx.get("void_kind") != "wrong_patient"}
    current = courses.get(current_id)
    if (not current or any("voided_at" not in rx or "issued_on" not in rx for rx in courses.values())
            or current["voided_at"] is not None):
        return failed
    # 旧版で同日だった別紙も、取消・発行日訂正後の最新版で確認を再評価する。
    day = current["issued_on"]
    same_day = {rx["prescription_id"] for rx in prescriptions if rx.get("issued_on") == day}
    day_versions = [[i, courses[i]["version"]] for i in sorted(courses.keys() & same_day)]
    active_versions = [[i, v] for i, v in day_versions if courses[i]["voided_at"] is None and courses[i]["issued_on"] == day]
    papers = [courses[ident] for ident, _ in active_versions]
    result = dict(status="ok", current_id=current_id, issue_versions=active_versions,
                  candidates=[], references=[], excluded=[], unresolved=[])
    if for_display:
        result["display_context"] = dict(patient_id=patient_id, issued_on=day, source_key=current.get("source_key"))
    by_line, origins = _decisions(_visible(decisions, patient_id), courses)
    checked = {(_key(row), row["revision"]) for row in _visible(confirmations, patient_id)
               if row.get("revision") and row.get("cancelled_at") is None}
    evidence, reasons, closed_on = defaultdict(list), defaultdict(set), {}
    held = defaultdict(list)
    for record in sorted(records.values(), key=lambda row: row["adjustment_id"]):
        source_id = record.get("source_prescription_id")
        previous = courses.get(record.get("prescription_id"))
        inquiry = answers.get(record.get("inquiry_id"))
        if (not previous or (positive(source_id) and source_id not in courses)
                or (record.get("inquiry_id") is not None and not inquiry)
                or inquiry and (inquiry.get("target_wrong_patient") or inquiry.get("reflected_wrong_patient"))):
            continue
        key = _key(record)
        reason = _basis(record, courses[source_id] if key else None, previous, current, inquiry)
        if not key:
            result["excluded" if reason in _CLOSED else "unresolved"].append({"reason": reason})
        elif reason:
            reasons[key].add(reason)
            if for_display and reason not in _CLOSED:
                held[key].append({k: record[k] for k in _EVIDENCE if k in record})
            if reason == "not_continuing":
                closed_on[key] = max(previous["issued_on"], closed_on.get(key, ""))
        else:
            evidence[key].append({k: record[k] for k in _EVIDENCE if k in record})

    for key in sorted(evidence.keys() | reasons.keys()):
        ref = dict(zip(_SOURCE, key))
        pending = reasons[key] - _CLOSED
        if key in closed_on and key in evidence:
            # 順序は登録番号でなく調整回の発行日。別紙間に前後関係がないときは判断を保留する。
            dates = [courses[e["prescription_id"]]["issued_on"] for e in evidence[key]]
            if closed_on[key] in dates:
                pending.add("continuation_unknown")
            evidence[key] = [e for e, date in zip(evidence[key], dates) if date > closed_on[key]]
            if not evidence[key]:
                del evidence[key]
        if pending or key not in evidence:
            if pending and for_display:
                if pending <= {"delivery_conflict", "delivery_changed"}:
                    ref["source_info"] = _source_info(courses[key[0]], key[2])
                ref["evidence"] = held[key] + evidence.get(key, [])
                ref["revision"] = payload_hash((patient_id, key, ref["evidence"], current_id, day_versions, sorted(pending)))
            result["unresolved" if pending else "excluded"].append(dict(ref, reason=min(pending or reasons[key])))
            continue
        try:
            bucket, detail = _compare(courses[key[0]], key[2], papers, by_line[key], courses, origins)
        except ValueError:  # 製品の除外一覧を読めない場合も途中の結果を返さない。
            return failed
        if bucket == "unresolved" and for_display:
            ref["source_info"] = _source_info(courses[key[0]], key[2])
            ref["evidence"] = evidence[key]
            ref["revision"] = payload_hash((patient_id, key, evidence[key], current_id, day_versions, detail))
        if bucket == "candidates":
            revision = payload_hash((patient_id, key, evidence[key], current_id, day_versions))
            confirmed = (key, revision) in checked
            if confirmed and not for_display:
                bucket, detail = "excluded", "confirmed"
            else:
                if confirmed:
                    bucket = "confirmed"
                    result.setdefault(bucket, [])
                detail = dict(revision=revision, evidence=evidence[key])
                if for_display:
                    # _basis と _compare を通った元の版の表示順。今回の行や別版の同名薬から補わない。
                    detail["source_info"] = _source_info(courses[key[0]], key[2])
                    detail["evidence"] = [dict(e, issued_on=courses[e["prescription_id"]]["issued_on"],
                                               reason=records[e["adjustment_id"]].get("reason")) for e in evidence[key]]
                    inquiry = records[evidence[key][0]["adjustment_id"]].get("review_inquiry")
                    detail["inquiry"] = inquiry
                    # 今回の照会先だけの訂正では、古い回答での確認を止めて関連付けの撤回を残す。
                    detail["state"] = ("confirmed" if confirmed else "pending" if not inquiry else
                                       "answered" if inquiry.get("answered_at") and not inquiry.get("issue") else "inquiring")
        result[bucket].append(dict(ref, reason=detail) if isinstance(detail, str) else {**ref, **detail})
    return result
