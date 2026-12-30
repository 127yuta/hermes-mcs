"""処方の「今回だけ」の印を保存し、訂正と前回Doへつなぐ。可否の判定は pharmacy_onetime_packaging に任せる。

印を作る入力はすべて同じ取引の台帳から読む。読めない事実は「なし」で補わず、指定を断る。"""
import json

from homecare_records import InvalidFields
from mcs_util import canonical, payload_hash, positive
import pharmacy_carryover_registration as carryover_registration
import pharmacy_instructions as instructions
import pharmacy_onetime_packaging as packaging
import pharmacy_sources as sources

_ORDERS = ("packing", "processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix")


def _refused(reason):
    return InvalidFields([f"onetime.{reason}"])


def _read(db, prescription_id):
    import pharmacy_prescriptions as prescriptions

    return prescriptions.prescription(db, prescription_id, for_review=True, positions=True,
                                      include_instruction_state=True, include_empty_instructions=True)


def _targets(marker):
    return {position for group in marker["targets"] for position in group["positions"]}


def _on(rx, order, rows):
    try:
        return bool(rows & instructions.positions(order["targets"], rx["lines"], rx["prep_groups"]))
    except (KeyError, TypeError, ValueError, IndexError):
        return True  # 対象を解けない指示は、対象行に掛かるものとして守る。


def _stopped(db, rx, rows, changes):
    """同じ患者の有効な処方と今回の下書きに、対象行の中止・休薬があるか。確認待ちも含む。"""
    stored = db.execute("SELECT medication_changes FROM pharmacy_prescriptions WHERE patient_id=? AND voided_at IS NULL "
                        "AND medication_changes IS NOT NULL", (rx["patient_id"],))
    items = [*changes, *(item for row in stored for item in json.loads(row[0]))]
    return any(item.get("relation") in ("stop", "hold")
               and item.get("previous", {}).get("prescription_id") == rx["prescription_id"]
               and item["previous"]["position"] in rows for item in items)


def _inputs(db, rx, rows, *, version, row_ids, changes=()):
    """判定モジュールの入力。``rows`` は印の対象行（この版の表示順）。"""
    unread = rx.get("instruction_state") in ("unreadable", "unavailable") or rx.get("unreadable_targets")
    orders = [] if unread else rx.get("instructions", [])
    lines = [{key: value for key, value in line.items() if key != "position"} for line in rx["lines"]]
    targeted = [line for n, line in enumerate(lines, 1) if n in rows]
    supplements = {s["kind"] for line in targeted for s in (line.get("direction") or {}).get("supplements", ())}
    applied = [order for order in orders if _on(rx, order, rows)]
    reasons = {order.get("value", {}).get(key) for order in applied for key in ("reason", "exclusion_reason")}
    # 原本を機械で読んでいない処方（手入力・前回Do）は、構造化された指定がなければ原本に指定なしと読む。
    # 紙とお薬手帳の読取りは、その扱いが決まっていないので守る側に倒す。
    original = (carryover_registration.from_paper(rx) or rx.get("entry_method") not in ("manual", "copy")
                or any(line.get("unreadable_direction") for line in targeted) or bool(supplements & {"2", "4"}))
    revision = db.execute("SELECT COALESCE(MAX(revision),0) FROM pharmacy_patient_prep_defaults "
                          "WHERE patient_id=? AND effective_on<=?", (rx["patient_id"], rx["issued_on"])).fetchone()[0]
    return {
        "patient_id": rx["patient_id"], "source_key": sources.key_of(db, rx), "issued_on": rx["issued_on"],
        "prescription_id": rx.get("prescription_id"), "version": version, "voided_at": rx.get("voided_at"),
        "lines": lines, "prep_groups": rx["prep_groups"], "mixes": rx["mixes"],
        "instructions": None if unread else orders, "content_changed": False, "defaults_revision": revision,
        "original_specified": original,
        "pharmacist_confirmation": any(order.get("value", {}).get("confirmation", {}).get("confirmed_by")
                                       for order in applied),
        "crush_restricted": ("4" in supplements or "crushed_separate" in reasons
                             or any(order["kind"] == "processing" for order in applied)
                             or any(g["kind"] == "crush" and rows & set(g["positions"]) for g in rx["prep_groups"])),
        "stopped": _stopped(db, rx, rows, changes),
        "period_applicable": any(order["kind"] in _ORDERS and (order.get("starts_on") or order.get("ends_on"))
                                 for order in applied),
        "onetime": rx.get("onetime"), "copied_from": rx.get("copied_from"), "copy_origin": rx.get("copy_origin"),
        "copy_row_ids": row_ids,
    }


def _row_ids(source, rx):
    """写し元の行番号。薬剤コードが両方の版で一つずつ、過不足なく対応するときだけ導く。"""
    old, new = ([(line["code_system"], line["drug_code"]) for line in record["lines"]] for record in (source, rx))
    if len(set(old)) != len(old) or len(new) != len(old) or set(new) != set(old):
        return None
    return [old.index(key) + 1 for key in new]


def _saved_inputs(db, rx):
    """保存した印を読む入力。版と行対応は印を作った時の値を使い、内容の変化は印のダイジェストが見つける。

    期間確定や取消の戻しは版だけを進めるので、印を失効させない。"""
    saved = rx["onetime"]
    normal = saved["normal"]
    return _inputs(db, rx, _targets(saved), version=saved["version"], row_ids=normal["positions"] if normal else None)


def _mark(db, rx, group_nos, previous=None):
    """登録・訂正した版に印を作る。``previous`` は訂正前の印。"""
    source = _read(db, rx["copied_from"]) if rx.get("copied_from") else None
    origin = rx.get("copy_origin") or {}
    groups = {group["group_no"]: group["positions"] for group in rx["prep_groups"]}
    rows = {p for number in group_nos if positive(number) for p in groups.get(number, ())} \
        if isinstance(group_nos, list) else set()
    ids = normal = None
    if source and origin.get("kind") == "previous_do" and (ids := _row_ids(source, rx)):
        normal = _inputs(db, source, {ids[p - 1] for p in rows}, version=origin["source_version"], row_ids=None)
    current = _inputs(db, rx, rows, version=rx["version"], row_ids=ids)
    if source and carryover_registration.from_paper(source):
        current["original_specified"] = True
    current["onetime"] = None
    try:
        marker = packaging.mark(current, group_nos, normal=normal)
        # 写し元が後から直されていたら、写した時の通常版と同じ内容だと確かめられる場合だけ参照を残す。
        if marker["normal"] and source["version"] != origin["source_version"]:
            kept = previous and previous["normal"]
            if not kept or kept["digest"] != marker["normal"]["digest"]:
                marker = packaging.mark(current, group_nos)
        # 参照を残さない印は、行対応も持たない形で読み直せるようにする。
        if not marker["normal"]:
            current["copy_row_ids"] = None
            marker = packaging.mark(current, group_nos)
    except ValueError as error:
        raise _refused(error) from None
    return marker


def _request(request, shapes):
    if request is not None and (not isinstance(request, dict) or set(request) not in shapes
                                or "clear" in request and request["clear"] is not True):
        raise InvalidFields(["onetime"])
    return request or {}


def _creation_request(request):
    return _request(request, ({"group_nos"}, {"source_binding"}, {"group_nos", "source_binding"}))


def review(db, body, draft, read, ctx, *, base):
    """登録の根拠の受け口。新規登録は指定を確認ダイジェストに含める。訂正の照合は保存の時に行う。"""
    if draft.get("prescription_id") is not None:
        return base, None, {}
    _creation_request(body["onetime"])
    return payload_hash([base, "onetime", body["onetime"]]), body["onetime"], {}


def write_tx(db, prescription_id, request, *, before=None, copy_origin=None):
    """処方を書いた取引で印の欄を決める。``before`` は訂正前の版。新規登録は作成監査の前なので写し元を受け取る。"""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    saved = before.get("onetime") if before else None
    if before:
        request = _request(request, ({"group_nos"}, {"echo"}, {"echo", "clear"}))
        if saved is None and not request:
            return
    else:
        request = _creation_request(request)
        binding = None
        if (copy_origin or {}).get("kind") == "previous_do":
            key = db.execute("SELECT copied_from FROM pharmacy_prescriptions WHERE prescription_id=?",
                             (prescription_id,)).fetchone()[0]
            binding = (_read(db, key).get("onetime") or {}).get("binding")
        # 写し元の印を知らない画面は、今回限りの別包を通常の変更として写してしまう。
        if request.get("source_binding") != binding:
            raise ValueError("stale_client")
    if "group_nos" in request:
        rx = _read(db, prescription_id)
        if not before:
            rx["copy_origin"] = copy_origin
        marker = _mark(db, rx, request["group_nos"], saved)
    elif before:
        try:
            current = _saved_inputs(db, before) if saved else {"onetime": None}
            marker = packaging.correction(current, echoed=request.get("echo"), clear=request.get("clear", False),
                                          supported=bool(request))
        except ValueError as error:
            if str(error) == "stale_client":
                raise
            raise _refused(error) from None
        if marker is not None:
            return
    else:
        return
    db.execute("UPDATE pharmacy_prescriptions SET onetime=? WHERE prescription_id=?",
               (None if marker is None else canonical(marker).decode(), prescription_id))


def carry_proposal(db, draft):
    """前回Doの下書きに対する次回の包装の案。何も書かない。"""
    origin = draft.get("copy_origin") or {}
    if draft.get("prescription_id") is not None or origin.get("kind") != "previous_do":
        return {}
    previous = _read(db, draft["copied_from"])
    saved = previous.get("onetime")
    if saved is None:
        return {"onetime_carry": {"action": "carry"}}
    before = _saved_inputs(db, previous)
    normal, ids = None, _row_ids(previous, draft)
    if reference := saved["normal"]:
        source = _read(db, reference["prescription_id"])
        normal = _inputs(db, source, {reference["positions"][p - 1] for p in _targets(saved)},
                         version=reference["version"], row_ids=None)
    rows = {n for n, old in enumerate(ids or (), 1) if old in _targets(saved)}
    current = _inputs(db, {**draft, "voided_at": None, "entry_method": "copy", "onetime": None}, rows,
                      version=None, row_ids=ids, changes=draft.get("medication_changes", ()))
    # 判定は包装を入れる前の明細を受け取る。版の違いは、下書き時に写し元の現行版を確かめてから合わせる。
    current.update(prep_groups=[], lines=[{**line, "one_pack": None} for line in current["lines"]],
                   copy_origin={**origin, "source_version": saved["version"]})
    return {"onetime_carry": packaging.carry_over(before, current, normal=normal, supported=True)}
