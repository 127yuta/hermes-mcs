"""開いたときだけ、登録確認と同じ下書き・比較元から次回定期の参考表示を作る。"""
import sqlite3

import homecare_links
from mcs_util import canonical
import pharmacy_medication_changes as medication
import pharmacy_next_regular_disclosure as disclosure
import pharmacy_onetime_packaging as packaging
import pharmacy_onetime_store as store
import pharmacy_regular_history as history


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
        request = store._request(body.get("onetime"), (*store._MARKS, {"echo"}, {"echo", "clear"}))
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


def _clearly_outside_later_change(record, rx, position, blocked):
    """印のない行が、用法・用量まで同じ非対象行へ一意に対応するときだけ True。"""
    if rx.get("onetime") is not None:
        return False
    try:
        old_courses = [entry[0] for entry in history.correction_keys(record)]
        new_courses = [entry[0] for entry in history.correction_keys(rx)]
        course = new_courses[position - 1] if position <= len(new_courses) else None
        if course is None or new_courses.count(course) != 1 or old_courses.count(course) != 1:
            return False
        if old_courses.index(course) + 1 in blocked:
            return False
        target = medication.product(rx["lines"][position - 1])
        if target is None:
            return False
        old_products = [medication.product(line) for line in record["lines"]]
        new_products = [medication.product(line) for line in rx["lines"]]
        return old_products.count(target) == new_products.count(target) == 1
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        return False


def _check_later_changes(db, rx, before, source):
    """訂正前と写し元のどちらも対象。薬を一意に対応できない場合は候補を保留する。"""
    held = set()
    for record in (before, source):
        if not record:
            continue
        rows = set(range(1, len(record["lines"]) + 1))
        if not store._previous_blocked(db, record, rows, (), True):
            continue
        blocked = {p for p in rows if store._previous_blocked(db, record, {p}, (), True)}
        held.update(p for p in range(1, len(rx["lines"]) + 1)
                    if not _clearly_outside_later_change(record, rx, p, blocked)
                    and any(store._stop_reaches(record, old, rx, {p}) for old in blocked))
    if held:
        rx["lines"] = [{**line, "later_change_recheck": p in held}
                       for p, line in enumerate(rx["lines"], 1)]


def _project(db, body, draft, shown):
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
    refs = {ref["prescription_id"] for item in rx.get("medication_changes", ())
            if "prescription_id" in (ref := item.get("previous", {}))}
    history = list(medication.load_courses(db, patient, refs).values())
    slot = disclosure.Disclosure()
    args = dict(patient_id=patient, authorized=True, valid=True, inquiry_revision=None, tab_revision=None,
                comparison=comparison, previous=previous, normal=normal, history=history,
                latest_defaults_revision=revision, period_origins=shown.get("period_review", {}).get("periods"))
    # 初回で根拠を固定し、同じ要求内だけで再利用して詳細を展開する。
    initial = slot.read("edit", rx, request=slot.begin(), **args)
    if initial["status"] not in ("ready", "unknown") or not initial["current"]:
        return initial
    return slot.read("edit", rx, request=slot.begin(), expanded=True, **args)


def preview(db, body, draft, shown, ctx):
    """検証済みの登録確認から呼ぶ。参考表示の失敗で今回の確認を失敗させない。"""
    try:
        if ctx.allowed is not None:
            homecare_links.require_patient_scope(db, draft["patient_id"], ctx.allowed)
        if store.RECOVERY:
            return _unavailable("disabled")
        return _project(db, body, draft, shown)
    except PermissionError:
        return _unavailable("denied")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError, sqlite3.Error):
        return _unavailable("failed")
