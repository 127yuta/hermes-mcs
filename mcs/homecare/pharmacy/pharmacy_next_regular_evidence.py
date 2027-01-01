"""前回非交付の照合で、今回の処方だけを検査済みの編集案に差し替える。"""
from collections import Counter

from homecare_records import calendar_date
from mcs_util import canonical, payload_hash, positive, search_fold
from pharmacy_rx_products import product_key
import pharmacy_zero_dispense_followups as followups


_COLLECTIONS = ("prescriptions", "adjustments", "inquiries", "decisions", "confirmations")
_SOURCE = ("source_prescription_id", "source_prescription_version", "source_position")


def _visible(inputs, patient):
    """未取得・矛盾と、照合できた結果の0件を区別する。"""
    rows = {}
    for name in _COLLECTIONS:
        values = inputs[name]
        if not isinstance(values, (list, tuple)) or any(
                not isinstance(v, dict) or not positive(v.get("patient_id")) or type(v.get("authorized")) is not bool
                for v in values):
            raise ValueError("bad_request")
        rows[name] = list(followups._visible(values, patient))
    courses = followups._latest(rows["prescriptions"], "prescription_id")
    answers = followups._latest(rows["inquiries"], "inquiry_id")
    records = followups._latest(rows["adjustments"], "adjustment_id")
    for record in records.values():
        if record.get("cancelled_at") is not None:
            continue
        if (record.get("prescription_id") not in courses
                or positive(source := record.get("source_prescription_id")) and source not in courses
                or (answer := record.get("inquiry_id")) is not None and answer not in answers):
            raise ValueError("not_found")
    return rows, courses


def _decisions(current, changes):
    """明示された元版・元行だけを照合する。時点の一部の変更で薬全体を終了させない。"""
    for change in changes:
        ref = change.get("previous") or {}
        if not positive(ref.get("prescription_id")):
            continue
        yield dict(patient_id=current["patient_id"], authorized=True, prescription_id=current["prescription_id"],
                   prescription_version=current["version"], position=change.get("position"),
                   source_prescription_id=ref["prescription_id"], source_prescription_version=ref["version"],
                   source_position=ref["position"], confirmation=change["confirmation"], role=change.get("role"),
                   relation=change["relation"], scope="unknown" if change.get("timings") else "linked")


def _current(draft, rows, courses):
    key = draft.get("prescription_id")
    version = draft.get("current_version", draft.get("version")) if key is not None else 1
    if ((key is not None and not positive(key)) or not positive(version)
            or draft.get("authorized", True) is not True or not calendar_date(draft.get("issued_on"))):
        raise ValueError("bad_request")
    before = courses.get(key)
    if before and (before["version"] != version or before["voided_at"] is not None
                   or before.get("void_kind") == "wrong_patient"):
        raise ValueError("version_conflict")
    # 仮番号はこの照合内だけで使う。処方の採番や保存済みの版にはしない。
    ident = key or max(courses, default=0) + 1
    current = dict(draft, prescription_id=ident, version=version, voided_at=None, authorized=True,
                   source_key=draft.get("source_key", draft.get("source_id")),
                   original_read=draft.get("original_read") is True)
    rows["prescriptions"] = [rx for rx in rows["prescriptions"] if rx["prescription_id"] != key] + [current]
    changes = draft.get("medication_changes", draft.get("retained_medication_changes"))
    if changes is not None or "current_version" in draft or key is None:
        rows["decisions"] = [d for d in rows["decisions"] if d.get("prescription_id") != ident]
        rows["decisions"].extend(_decisions(current, changes or ()))
    return current


def _product(line):
    return product_key(line.get("code_system"), line.get("drug_code"))


def matches_event(event, ref, product, name):
    """別の処方の終了指示を、同じ行番号や同名の薬へ転用しない。"""
    if event.get("scope") == "patient":
        return True
    if any(k in event for k in _SOURCE):
        return all(positive(event.get(k)) and event[k] == ref.get(k) for k in _SOURCE)
    if event.get("position") is not None or event.get("prescription_id") is not None:
        return False
    if event.get("drug_code"):
        try:
            return bool(product and _product(event) == product and
                        (not event.get("drug_name") or search_fold(event["drug_name"]) == search_fold(name)))
        except ValueError:
            return False
    return bool(name and search_fold(event.get("drug_name")) == search_fold(name))


def _references(current, references, sources, *, saved):
    """別紙に再登場した薬は欠落から外すだけ。今回の行への包装参照は両端が一意な場合に限る。"""
    own = [r for r in references if (r["prescription_id"], r["version"]) ==
           (current["prescription_id"], current["version"])]
    counts = Counter(r["position"] for r in own)
    for ref in own:
        pos = ref["position"]
        source = sources.get(tuple(ref[k] for k in _SOURCE))
        if not source or not positive(pos) or pos > len(current["lines"]) or counts[pos] != 1:
            continue
        target = current["lines"][pos - 1]
        if (not (product := _product(source)) or product != _product(target)
                or search_fold(source["drug_name"]) != search_fold(target["drug_name"])
                or source.get("strength") != target.get("strength")
                or (source.get("dosage") or {}).get("potency") != (target.get("dosage") or {}).get("potency")):
            continue
        fields = (*_SOURCE, "position", "group_numbers", *(("prescription_id", "version") if saved else ()))
        yield {k: ref[k] for k in fields}


def reference_index(draft, result):
    """表示位置の索引は、今回版か、仮番号を取り除いた未登録案だけに限定する。"""
    if not result or result["status"] != "ok":
        return {}
    key = result.get("current_id")
    version = draft.get("current_version", draft.get("version"))
    if key is not None and key != draft.get("prescription_id"):
        return {}
    refs = [r for r in result["references"] if r.get("prescription_id") == key and
            r.get("version") == (version if key else None)]
    counts = Counter(r["position"] for r in refs)
    return {r["position"]: r for r in refs if counts[r["position"]] == 1}


def _evaluate(draft, inputs, void_ids):
    patient = draft["patient_id"]
    rows, courses = _visible(inputs, patient)
    if void_ids:
        # 取消が履歴の読取りより後に届いた場合も、当該紙とその指示を照合対象から外す。
        rows["prescriptions"] = [dict(rx, voided_at=True) if rx["prescription_id"] in void_ids else rx
                                 for rx in rows["prescriptions"]]
        rows["decisions"] = [d for d in rows["decisions"] if d.get("prescription_id") not in void_ids]
        courses = followups._latest(rows["prescriptions"], "prescription_id")
    current = _current(draft, rows, courses)
    # 保存時の確認を編集案へ移植しない。発行日の移動や順序変更でも古い案の照合値を失効させる。
    rows["confirmations"] = []
    result = followups.evaluate(patient, current["prescription_id"], for_display=True, **rows)
    if result["status"] != "ok":
        raise ValueError("bad_request")
    sources = {(key, rx["version"], pos): line for key, rx in courses.items()
               if rx["voided_at"] is None and rx.get("void_kind") != "wrong_patient"
               for pos, line in enumerate(rx["lines"], 1)}
    result["references"] = list(_references(current, result["references"], sources,
                                             saved=positive(draft.get("prescription_id"))))
    for bucket in ("candidates", "unresolved", "excluded"):
        for item in result[bucket]:
            source = sources.get(tuple(item.get(k) for k in _SOURCE))
            if source:
                info = item.setdefault("source_info", {})
                info.update({k: source.get(k) for k in ("drug_name", "code_system", "drug_code", "timings")})
    key = draft.get("prescription_id")
    if key is None:
        del result["current_id"]
        result["issue_versions"] = [r for r in result["issue_versions"] if r[0] != current["prescription_id"]]
    before = courses.get(key)
    old_day = draft.get("previous_issued_on") or (before and before["issued_on"])
    scope = [current.get(k) for k in ("patient_id", "version", "issued_on", "source_key", "institution",
                                      "department", "prescription_kind", "original_read", "read_source_kind",
                                      "lines", "copy_row_ids", "regular_copy", "paper_origin", "medication_changes")]
    records = {name: sorted((dict(row, via=None) for row in rows[name]), key=canonical)
               for name in ("adjustments", "inquiries", "decisions")}
    binding = payload_hash([key, old_day if old_day != current["issued_on"] else None, scope,
                            records, result["issue_versions"]])
    for item in result["candidates"]:
        item["revision"] = payload_hash([binding, item["revision"]])
    result["revision"] = payload_hash([binding, result])
    result["draft_revision"] = _draft_revision(draft, result)
    return result


def failed():
    return dict(status="failed", candidates=[], unresolved=[], references=[], excluded=[])


def _draft_revision(draft, result):
    # 比較欄の再利用は同じ患者・同じ原本・同じ順序の編集案に限る。結果の部分的な差替えも検出する。
    fields = ("patient_id", "authorized", "prescription_id", "current_version", "version", "source_key",
              "source_id", "institution", "department", "issued_on", "prescription_kind", "original_read",
              "read_source_kind", "unreadable_targets", "lines", "prep_groups", "mixes", "medication_changes",
              "retained_medication_changes", "paper_origin", "copy_row_ids", "regular_copy", "copied_from")
    return payload_hash([[draft.get(k) for k in fields], {k: v for k, v in result.items() if k != "draft_revision"}])


def checked(draft, result, void_ids=()):
    """入力なしでの再利用では後着の取消を再計算できないため、古い候補を返さない。"""
    if result is None:
        return None
    try:
        if (not void_ids and result.get("status") == "ok"
                and result.get("draft_revision") == _draft_revision(draft, result)):
            return result
    except (TypeError, ValueError, AttributeError):
        pass
    return failed()


def evaluate(draft, inputs, *, void_ids=()):
    """不完全な取得で他薬の包装・期間を消さない。"""
    try:
        return _evaluate(draft, inputs, void_ids)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return failed()
