"""開いたときだけ、登録確認と同じ下書き・比較元から次回定期の参考表示を作る。"""
import sqlite3

import homecare_links
from mcs_util import canonical, payload_hash, positive
import pharmacy_carryover_evidence as eligibility
import pharmacy_entry_preview as entry_preview
import pharmacy_medication_changes as medication
import pharmacy_medication_review as review
import pharmacy_next_regular_disclosure as disclosure
from pharmacy_change_reasons import medication_evidence
import pharmacy_zero_dispense_followups as followups
import pharmacy_onetime_packaging as packaging
import pharmacy_onetime_store as store
import pharmacy_regular_history as history_review
import pharmacy_sources as sources


def reviewed_draft(db, draft, values):
    """訂正で残した変更の根拠も再読し、失効した指示だけを確認に戻す。保存案には書き戻さない。"""
    draft = dict(draft, original_read=followups.original_read(draft))
    retained = draft.get("retained_medication_changes")
    if not retained:
        return draft
    if "medication_changes" in values:
        return dict(draft, medication_changes=draft.get("medication_changes", []))
    ids = {c["reason_id"] for c in retained if "reason_id" in c}
    try:
        reasons = medication_evidence(db, draft["patient_id"], ids)
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        reasons = {}
    changes = [dict(c, confirmation="pending") if "reason_id" in c and
               reasons.get(c["reason_id"], {}).get("version") != c["reason_version"] else c for c in retained]
    return dict(draft, medication_changes=changes)


def zero_dispense(db, draft, ctx):
    """権限と入力を確認した処方の比較欄と次回見通しで、同じ照合結果を共有する。"""
    import pharmacy_zero_dispense_review

    patient = draft["patient_id"]
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    try:
        current = dict(draft)
        if draft["prescription_id"] is not None:
            before = db.execute("""
                SELECT p.issued_on, s.prescription_id, s.version
                FROM pharmacy_prescriptions p
                LEFT JOIN pharmacy_prescriptions s ON s.patient_id=p.patient_id AND s.issued_on=p.issued_on
                    AND p.issued_on<>? AND s.void_kind IS NOT 'wrong_patient'
                WHERE p.patient_id=? AND p.prescription_id=? AND p.version=? AND p.voided_at IS NULL
                ORDER BY s.prescription_id""", (draft["issued_on"], patient, draft["prescription_id"],
                                                draft["current_version"])).fetchall()
            if not before:
                return entry_preview.zero_dispense_failed()
            current.update(previous_issued_on=before[0][0],
                           previous_issue_versions=[[row[1], row[2]] for row in before if row[1]])
        query = dict(current, version=draft["current_version"]) if draft["prescription_id"] else current
        inputs = pharmacy_zero_dispense_review.inputs(db, patient, query, allowed=ctx.allowed)
        return entry_preview.evaluate_zero_dispense(current, inputs)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, sqlite3.Error):
        return entry_preview.zero_dispense_failed()


def _unavailable(status):
    return dict(status=status, reason=disclosure._STATUS[status], expanded=False, owner=None,
                current=[], details=None, zero_dispense_status=None)


def _record(db, patient, key):
    record = store._read(db, key)
    if record["patient_id"] != patient or record.get("void_kind") == "wrong_patient":
        raise PermissionError
    return record


def _marker(db, body, rx, before, source):
    """保存処理と同じ選択・再提示・解除を読み、印の作成だけをメモリ上で行う。"""
    saved = before.get("onetime") if before else None
    if before:
        request = store.correction_request(body.get("onetime"))
    else:
        request = store._creation_request(body.get("onetime"))
        binding = packaging.source_binding(source) if source and source.get("onetime") is not None else None
        if request.get("source_binding") != binding:
            raise ValueError("stale_client")
    if store._SELECTION.intersection(request):
        if before:
            rx["version"] += 1
        else:
            # 印の照合にだけ使う仮番号。採番・保存や表示には使わない。
            rx["prescription_id"] = db.execute(
                "SELECT COALESCE(MAX(prescription_id),0)+1 FROM pharmacy_prescriptions WHERE patient_id=?",
                (rx["patient_id"],)).fetchone()[0]
        return store._mark(db, rx, request, before)
    if before and request.get("clear"):
        current = store._saved_inputs(db, before) if saved is not None else {"onetime": None}
        return packaging.correction(current, echoed=request["echo"], clear=True, supported=True)
    if canonical(request.get("echo")) != canonical(saved):
        raise ValueError("stale_client")
    return saved


def _packaging(db, rx, source):
    """現行の内容を印の版で再照合する。期間確定だけで進んだ版は復元を妨げない。"""
    packaging.source_binding(rx)
    normal = None
    marker = rx["onetime"]
    targets = store._targets(marker)
    if ref := marker["normal"]:
        positions = ref["positions"]
        # 包外を解除するときは、通常版で同じ時点に包んでいた相手も保護する。
        cells = {(positions[e["position"] - 1], t) for e in marker.get("exclusions", ()) for t in e["timings"]}
        peers = {p for group in source["prep_groups"] if group["kind"] == "one_pack"
                 and any((q, t) in cells for q in group["positions"] for t in group["timings"])
                 for p in group["positions"]}
        targets.update(n for n, old in enumerate(positions, 1) if old in peers)
        rows = {positions[p - 1] for p in targets}
        normal = store._inputs(db, source, rows, version=ref["version"], row_ids=None,
                               changes=rx.get("medication_changes", ()), restoring=True)
        normal["entry_method"] = source["entry_method"]
    current = store._saved_inputs(db, rx, peers=targets, restoring=True)
    # 印の対象に限った保護条件を、処方全体の中止や粉砕指示にしない。
    if current["stopped"] or current["crush_restricted"]:
        current["content_changed"] = True
        current.update(stopped=False, crush_restricted=False)
    return {**rx, **current}, normal


def _clearly_outside_later_change(old, new, position, blocked):
    """印のない行が、用法・用量まで同じ非対象行へ一意に対応するときだけ True。"""
    course = new["courses"][position - 1]
    product = new["products"][position - 1]
    name = new["names"][position - 1]
    return bool(course and product and name
                and old["course_counts"][course] == new["course_counts"][course] == 1
                and old["course_positions"][course] not in blocked
                and old["product_counts"][product] == new["product_counts"][product] == 1
                and old["name_counts"][name] == new["name_counts"][name] == 1)


def _check_later_changes(db, rx, before, source):
    """訂正前と写し元のどちらも対象。薬を一意に対応できない場合は候補を保留する。"""
    held = set()
    current = None
    for record in (before, source):
        if not record:
            continue
        blocked, strict, invalid = store._previous_impact(db, record, (), True)
        if invalid:
            held = set(range(1, len(rx["lines"]) + 1))
            break
        if not blocked:
            continue
        try:
            current = current or store._course_index(rx)
            old = store._course_index(record)
            affected = store._impact_rows(old, current, blocked)
            if rx.get("onetime") is not None:
                held.update(affected)
                continue
            protected = store._impact_rows(old, current, strict)
            held.update(p for p in affected if p in protected
                        or not _clearly_outside_later_change(old, current, p, blocked))
        except (KeyError, TypeError, AttributeError, IndexError, ValueError):
            held = set(range(1, len(rx["lines"]) + 1))
            break
    if held:
        rx["lines"] = [{**line, "later_change_recheck": p in held}
                       for p, line in enumerate(rx["lines"], 1)]


def _stock(line, editing):
    """服用日数への換算を再計算せず、既存の照合が裏付けた日数だけを示す。"""
    allocation = line.get("allocation") or {}
    choice = line.get("course_decision") or {}
    scope = "current" if editing else "previous"
    if allocation.get("reason"):
        return None
    if line.get("use_id") and positive(line.get("active_days")):
        return dict(scope=scope, status="used", days=line["active_days"])
    if (choice.get("status") != "selected" or choice.get("action") != "residual_first"
            or allocation.get("status") not in ("used", "reserved")):
        return None
    days = choice["course"]["days"] - choice["supply"]["days"]
    if not positive(days):
        return None
    if allocation["status"] == "reserved" and allocation["used_quantity"]:
        return dict(scope=scope, status="partial")
    return dict(scope=scope, status=allocation["status"], days=days)


def _adjustments(db, draft, record, ctx):
    """実際の受付と共通の残薬・照会の照合を、版と用法・用量が一致する行だけに適用する。"""
    if not record or record.get("voided_at") is not None or draft.get("prescription_kind") != "regular":
        return {}
    editing = draft["prescription_id"] == record["prescription_id"]
    if (not editing and (record["issued_on"] >= draft["issued_on"] or record["prescription_kind"] != "regular")
            or record.get("instruction_state") not in ("empty", "cleared", "present")):
        return {}
    source = sources.key_of(db, record)
    series = history_review.series_key(source, record["institution"], record["department"])
    if not source or series != history_review.series_key(draft["source_id"], draft["institution"], draft["department"]):
        return {}
    old = eligibility.line_keys(record, same_prescription=editing)
    links = {k: i for i, k in enumerate(old, 1) if k}
    new = eligibility.line_keys(draft, same_prescription=editing)
    pairs = {links[k]: pos for pos, k in enumerate(new, 1) if k in links}
    if not editing and record["prescription_id"] == draft.get("copied_from"):
        declared = history_review.draft_links(record, draft)
        pairs = {prior: pos for prior, pos in pairs.items() if declared[pos - 1] == prior}
    if not pairs:
        return {}
    # 訂正時の照会も保存版の表示順で読み、編集後の行番号に一度だけ対応させる。
    current = dict(draft, prescription_id=None) if editing else draft
    try:
        basis = eligibility.Evidence(record, current, pairs, None)
        basis._residuals(db, ctx, adopted=True)
        basis._inquiries(db, ctx)
    except (*eligibility.READ_ERRORS, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError):
        return {n: {"period_reasons": ["history_unchecked"]} for n in pairs.values()}
    result = {}
    review = basis.reconciliation
    checks = {}
    if review:
        by_key = {line["line_key"]: line for line in review["lines"]}
        checks = {target["ordinal"]: by_key[target["line_key"]]
                  for target in review["basis"]["original_prescription"]["lines"]}
    for old, pos in pairs.items():
        facts = basis.items.get(pos, [])
        reasons = {r for fact in facts if fact["period"] for r in fact["reasons"]}
        check = checks.get(old, {})
        allocation = check.get("allocation") or {}
        if allocation.get("reason"):
            reasons.add(allocation["reason"])
        if "delivery_missing" in check.get("delivery_reasons", ()):
            reasons.add("delivery_missing")
        if check.get("delivery_conflict"):
            reasons.add("delivery_conflict")
        if check.get("non_delivery_records"):
            reasons.add("explicit_non_delivery")
        stock = _stock(check, editing)
        adjusted = stock or allocation or any(f["kind"] == "adjustment" or f["reference"].get("uses") for f in facts)
        if reasons or adjusted:
            revision = payload_hash([record["prescription_id"], record["version"], facts, allocation,
                                     check.get("use_id"), check.get("non_delivery_records"), stock])
            result[pos] = dict(kind="leftover" if adjusted else "review", period_reasons=sorted(reasons),
                               revision=revision, stock=stock)
    return result


def _project(db, body, draft, shown, carryover, ctx):
    patient, key = draft["patient_id"], draft["prescription_id"]
    comparison = draft["selection"]
    previous = comparison["previous"]
    if previous and previous["patient_id"] != patient:
        raise PermissionError
    before = _record(db, patient, key) if key is not None else None
    rx = {**draft, "version": 1, "onetime": None, "confirmed_period_saved": False}
    if before:
        if before["version"] != draft["current_version"] or before["voided_at"] is not None:
            return _unavailable("expired")
        rx.update(version=before["version"], entry_method=before["entry_method"],
                  confirmed_period_saved=bool(before["period_confirmed_at"] and draft["period_confirmation_kept"]))
        for field in ("instructions", "medication_changes", "paper_origin"):
            if field in before and field not in body.get("values", {}):
                rx.setdefault(field, before[field])
    else:
        rx["entry_method"] = "read" if body.get("read") is not None else "copy" if rx.get("copied_from") else "manual"
    source = _record(db, patient, rx["copied_from"]) if rx.get("copied_from") else None
    if source and not before and (source["voided_at"] is not None or
                                  rx.get("copy_origin") and source["version"] != rx["copy_origin"]["source_version"]):
        return _unavailable("expired")
    rx["onetime"] = _marker(db, body, rx, before, source)
    normal = None
    revision = None
    if rx["onetime"] is not None:
        rx, normal = _packaging(db, rx, source)
        revision = db.execute("SELECT MAX(revision) FROM pharmacy_patient_prep_defaults WHERE patient_id=?",
                              (patient,)).fetchone()[0]
    if rx["onetime"] is None or not rx.get("content_changed"):
        _check_later_changes(db, rx, before, source)
    dates, held = review.copied_outlook(db, before or source, rx, editing=bool(before), carryover=carryover)
    if dates or held:
        rx["lines"] = [{**line, **({"care_transfer_on": dates[n]} if n in dates else {}),
                        **({"later_change_recheck": True} if n in held else {})}
                       for n, line in enumerate(rx["lines"], 1)]
    refs = {ref["prescription_id"] for item in rx.get("medication_changes", ())
            if "prescription_id" in (ref := item.get("previous", {}))}
    history = list(medication.load_courses(db, patient, refs).values())
    if "zero_dispense" in shown:
        zero = entry_preview.checked_zero_dispense(draft, shown["zero_dispense"])
    else:
        zero = zero_dispense(db, draft, ctx)
    if zero and zero["status"] == "ok":
        # 表示用に印の仮番号や後着指示を加える前の案で照合済み。ここで作った表示用の複製だけに結び直す。
        zero = dict(zero, draft_revision=entry_preview._draft_revision(rx, zero))
    base = before or source
    if not base and carryover:
        base = _record(db, patient, carryover["prescription_id"])
    elif not base and previous and previous.get("prescription_kind") == "regular":
        base = _record(db, patient, previous["prescription_id"])
        if base["version"] != previous["version"]:
            return _unavailable("expired")
    adjustments = _adjustments(db, draft, base, ctx)
    slot = disclosure.Disclosure()
    args = dict(patient_id=patient, authorized=True, valid=True, inquiry_revision=None, tab_revision=None,
                comparison=comparison, previous=previous, normal=normal, history=history,
                zero_dispense_review=zero, line_adjustments=adjustments,
                latest_defaults_revision=revision, period_origins=shown.get("period_review", {}).get("periods"))
    # 初回で根拠を固定し、同じ要求内だけで再利用して詳細を展開する。
    initial = slot.read("edit", rx, request=slot.begin(), **args)
    if not initial["current"] or initial["status"] not in ("ready", "unknown", "failed"):
        return initial
    return slot.read("edit", rx, request=slot.begin(), expanded=True, **args)


def preview(db, body, draft, shown, ctx, *, carryover=None):
    """検証済みの登録確認から呼ぶ。参考表示の失敗で今回の確認を失敗させない。"""
    try:
        if ctx.allowed is not None:
            homecare_links.require_patient_scope(db, draft["patient_id"], ctx.allowed)
        if store.RECOVERY:
            return _unavailable("disabled")
        if "original_read" not in draft:
            draft = reviewed_draft(db, draft, body.get("values", {}))
        return _project(db, body, draft, shown, carryover, ctx)
    except PermissionError:
        return _unavailable("denied")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, sqlite3.Error):
        return _unavailable("failed")
