"""処方の「今回だけ」の印を保存し、訂正と前回Doへつなぐ。可否の判定は pharmacy_onetime_packaging に任せる。

印を作る入力はすべて同じ取引の台帳から読む。読めない事実は「なし」で補わず、指定を断る。"""
import json
from collections import Counter

from homecare_records import InvalidFields
from mcs_util import canonical, payload_hash, positive, search_fold
import pharmacy_carryover_registration as carryover_registration
import pharmacy_instructions as instructions
import pharmacy_onetime_packaging as packaging
import pharmacy_sources as sources

# 復旧用の版でだけ有効にする。クライアントから指定させず、読取りと旧版の保護は維持する。
RECOVERY = False

# 保存した印が読めない形のときに出る例外。
_UNREADABLE = (KeyError, TypeError, AttributeError, IndexError)
_ORDERS = ("packing", "processing", "mixing", "powder_liquid_mix", "topical_mix", "injection_mix")


def _refused(reason):
    return InvalidFields([f"onetime.{reason}"])


def _read(db, prescription_id):
    import pharmacy_prescriptions as prescriptions

    return prescriptions.prescription(db, prescription_id, for_review=True, positions=True,
                                      include_instruction_state=True, include_empty_instructions=True)


def _targets(marker):
    rows = {position for group in marker["targets"] for position in group["positions"]}
    return rows | {item["position"] for item in marker.get("exclusions", ())}


def _on(rx, order, rows):
    try:
        return bool(rows & instructions.positions(order["targets"], rx["lines"], rx["prep_groups"]))
    except (KeyError, TypeError, ValueError, IndexError):
        return True  # 対象を解けない指示は、対象行に掛かるものとして守る。


def _course_index(rx):
    """版の行キーと製品・薬名の重複判定。行ごとの再構築を避けて版ごとに保持する。"""
    from pharmacy_medication_changes import product
    import pharmacy_regular_history as history

    lines = rx["lines"]
    keys = history.correction_keys(rx)
    if len(keys) != len(lines):
        raise ValueError("unreadable_lines")
    courses = [entry[0] for entry in keys]
    products = [product(line) for line in lines]
    names = [search_fold(line.get("drug_name")) for line in lines]
    product_rows = {}
    for position, item in enumerate(products, 1):
        product_rows.setdefault(item, set()).add(position)
    return {"keys": keys, "key_counts": Counter(keys),
            "key_positions": {key: position for position, key in enumerate(keys, 1)},
            "courses": courses, "course_counts": Counter(courses),
            "course_positions": {course: position for position, course in enumerate(courses, 1)},
            "products": products, "product_counts": Counter(products), "product_rows": product_rows,
            "unkeyed_rows": {position for position, key in enumerate(keys, 1) if not key[0]},
            "names": names, "name_counts": Counter(names)}


def _impact_rows(old, current, positions):
    """参照された版の行をまとめて照合し、中止などが及び得る行を返す。"""
    if not positions:
        return set()
    affected = set(current["unkeyed_rows"])
    products = set()
    for position in positions:
        prior = old["keys"][position - 1]
        if not prior[0] or current["key_counts"][prior] != 1:
            return set(range(1, len(current["keys"]) + 1))
        affected.add(current["key_positions"][prior])
        products.add(old["products"][position - 1])
    for product in products:
        affected.update(current["product_rows"].get(product, ()))
    return affected


def _previous_impact(db, rx, changes, restoring):
    """この版の保留行、確定した中止などに限定した例外を使えない行、参照不正の有無を返す。"""
    stored = db.execute("SELECT prescription_id,medication_changes FROM pharmacy_prescriptions "
                        "WHERE patient_id=? AND voided_at IS NULL AND medication_changes IS NOT NULL", (rx["patient_id"],))
    key = rx.get("prescription_id")
    impacted, strict, referenced = set(), set(), {}
    try:
        items = [(row[0], item) for row in stored for item in json.loads(row[1])]
        items += [(key, item) for item in rx.get("medication_changes", ())]
        items += [(None, item) for item in changes if "prescription_id" in (item.get("previous") or {})]
        for owner, item in items:
            previous = item.get("previous")
            if previous is None or not packaging.blocks_previous(item, restoring=restoring):
                continue
            if (not isinstance(previous, dict)
                    or previous.keys() not in ({"position"}, {"prescription_id", "version", "position"})
                    or not all(positive(value) for value in previous.values())):
                raise ValueError("bad_previous")
            if previous.get("prescription_id", owner) != key:
                continue
            position = previous["position"]
            version = previous.get("version", rx.get("version"))
            if version == rx.get("version"):
                if position > len(rx["lines"]):
                    raise ValueError("bad_previous_position")
                targets, protected = impacted, strict
            else:
                targets, protected = referenced.setdefault(version, (set(), set()))
            targets.add(position)
            if (item.get("relation") not in ("stop", "hold", "switch")
                    or item.get("confirmation") != "confirmed" or packaging._uncertain(item)):
                protected.add(position)
        if referenced:
            import pharmacy_medication_changes as medication

            courses = medication.load_courses(db, rx["patient_id"], {key})
            editions = medication.source_editions(db, courses, {(key, version) for version in referenced})
            current = _course_index(rx)
            for version, (targets, protected) in referenced.items():
                old = _course_index(editions[key, version])
                if max(targets) > len(old["keys"]):
                    raise ValueError("bad_previous_position")
                impacted.update(_impact_rows(old, current, targets))
                strict.update(_impact_rows(old, current, protected))
    except (*_UNREADABLE, ValueError):
        all_rows = set(range(1, len(rx["lines"]) + 1))
        return all_rows, all_rows, True
    return impacted, strict, False


def _previous_blocked(db, rx, rows, changes, restoring):
    """対象行が中止・休薬・切替元になったか。復元時は置換元や未確認の参照先も守る。

    ``previous`` に処方がない指定は、その中止を持つ処方自身の行を指す。``changes`` は保存前の今回の下書きで、
    他の処方を指す指定だけを見る。版が違う指定は指定された版の行と照合し、参照が不正または読めないときは
    対象行に掛かるものとして守る。"""
    try:
        targets = set(rows)
        if any(not positive(row) or row > len(rx["lines"]) for row in targets):
            return True
    except (*_UNREADABLE, ValueError):
        return True
    impacted, _strict, invalid = _previous_impact(db, rx, changes, restoring)
    return invalid or bool(targets & impacted)


def _inputs(db, rx, rows, *, version, row_ids, changes=(), restoring=False):
    """判定モジュールの入力。``rows`` は印の対象行（この版の表示順）。"""
    orders = rx.get("instructions", [])
    lines = [{key: value for key, value in line.items() if key != "position"} for line in rx["lines"]]
    targeted = [line for n, line in enumerate(lines, 1) if n in rows]
    supplements = {s["kind"] for line in targeted for s in (line.get("direction") or {}).get("supplements", ())}
    applied = [order for order in orders if _on(rx, order, rows)] if isinstance(orders, list) else []
    reasons = {order.get("value", {}).get(key) for order in applied for key in ("reason", "exclusion_reason")}
    # 原本を機械で読んでいない処方（手入力・前回Do）は、構造化された指定がなければ原本に指定なしと読む。
    # 紙とお薬手帳の読取りは、その扱いが決まっていないので守る側に倒す。
    original = (carryover_registration.from_paper(rx) or rx.get("entry_method") not in ("manual", "copy")
                or any(line.get("unreadable_direction") for line in targeted) or bool(supplements & {"2", "4"}))
    revision = db.execute("SELECT COALESCE(MAX(revision),0) FROM pharmacy_patient_prep_defaults "
                          "WHERE patient_id=? AND effective_on<=?", (rx["patient_id"], rx["issued_on"])).fetchone()[0]
    result = {
        "patient_id": rx["patient_id"], "source_key": sources.key_of(db, rx), "issued_on": rx["issued_on"],
        "prescription_id": rx.get("prescription_id"), "version": version, "voided_at": rx.get("voided_at"),
        "lines": lines, "prep_groups": rx["prep_groups"], "mixes": rx["mixes"],
        "instructions": orders, "content_changed": False, "defaults_revision": revision,
        "original_specified": original,
        "pharmacist_confirmation": any(order.get("value", {}).get("confirmation", {}).get("confirmed_by")
                                       for order in applied),
        "crush_restricted": ("4" in supplements or "crushed_separate" in reasons
                             or any(order["kind"] == "processing" for order in applied)
                             or any(g["kind"] == "crush" and rows & set(g["positions"]) for g in rx["prep_groups"])),
        "stopped": _previous_blocked(db, rx, rows, changes, restoring),
        "prescription_kind": rx.get("prescription_kind"), "medication_changes": rx.get("medication_changes", ()),
        "period_applicable": any(order["kind"] in _ORDERS and (order.get("starts_on") or order.get("ends_on"))
                                 for order in applied),
        "onetime": rx.get("onetime"), "copied_from": rx.get("copied_from"), "copy_origin": rx.get("copy_origin"),
        "copy_row_ids": row_ids,
    }
    for key in ("instruction_state", "unreadable_targets"):
        if key in rx:
            result[key] = rx[key]
    return result


def _row_ids(source, rx):
    """写し元の行番号。薬剤コードが両方の版で一つずつ、過不足なく対応するときだけ導く。"""
    old, new = ([(line["code_system"], line["drug_code"]) for line in record["lines"]] for record in (source, rx))
    if len(set(old)) != len(old) or len(new) != len(old) or set(new) != set(old):
        return None
    return [old.index(key) + 1 for key in new]


def _saved_inputs(db, rx, *, changes=(), peers=(), restoring=False):
    """保存した印を読む入力。版と行対応は印を作った時の値を使い、内容の変化は印のダイジェストが見つける。

    期間確定や取消の戻しは版だけを進めるので、印を失効させない。"""
    saved = rx["onetime"]
    normal = saved["normal"]
    return _inputs(db, rx, _targets(saved).union(peers), version=saved["version"], row_ids=normal["positions"] if normal else None,
                   changes=changes, restoring=restoring)


def _same_normal(db, source, version):
    """写した版の監査と照合する。期間確定などで版だけ進んでも、別の版を写し元にしない。

    転院の記録は薬や包装を変えないので、後からの追記や撤回では別の版と扱わない。"""
    from pharmacy_change_impact import archived_prescriptions
    from pharmacy_medication_changes import dose_changes

    old = archived_prescriptions(db, source, version).get(version)
    if not old or old.get("onetime") is not None or old.get("voided_at") is not None:
        return False
    fields = ("source_id", "institution", "department", "issued_on", "prescription_kind", "prep_groups", "mixes")
    lines = [{k: v for k, v in line.items() if k != "position"} for line in source["lines"]]
    return (all(old.get(k) == source.get(k) for k in fields) and old["lines"] == lines
            and old.get("instructions", []) == source.get("instructions", [])
            and dose_changes(old.get("medication_changes")) == dose_changes(source.get("medication_changes")))


def _check_remake(db, before, rx, marker):
    """既存の対象を落としたり、同じ番号に来た別の薬へ印を移したりしない。"""
    from pharmacy_change_impact import audited_prescriptions

    saved = before["onetime"]
    version = saved.get("version") if isinstance(saved, dict) else None
    if not positive(version):
        version = before["version"]
    original = audited_prescriptions(db, before, before["version"], version=version).get(version)
    previous = original and original.get("onetime")
    if not isinstance(previous, dict) or any(canonical(previous.get(k)) != canonical(marker.get(k))
                                             for k in ("targets", "exclusions")):
        raise ValueError("stale_client")
    for pos in _targets(marker):
        if pos > len(original["lines"]):
            raise ValueError("stale_client")
        old, current = original["lines"][pos - 1], rx["lines"][pos - 1]
        if any(old.get(k) != current.get(k) for k in ("code_system", "drug_code", "drug_name")):
            raise ValueError("stale_client")


def _mark(db, rx, request, before=None):
    """登録・訂正した版に印を作る。試算も同じ訂正前の版と照合する。"""
    previous = before.get("onetime") if before else None
    source = _read(db, rx["copied_from"]) if rx.get("copied_from") else None
    origin = rx.get("copy_origin") or {}
    groups = {group["group_no"]: group["positions"] for group in rx["prep_groups"]}
    selection = {key: request[key] for key in _SELECTION if key in request}
    rows = {p for number in selection.get("group_nos", ()) for p in groups.get(number, ())}
    rows.update(selection.get("exclusion_positions", ()))
    if any(p > len(rx["lines"]) for p in rows):
        raise _refused("invalid_packaging")
    ids = normal = None
    if source and origin.get("kind") == "previous_do" and (ids := _row_ids(source, rx)):
        normal = _inputs(db, source, {ids[p - 1] for p in rows}, version=origin["source_version"], row_ids=None)
    current = _inputs(db, rx, rows, version=rx["version"], row_ids=ids)
    if source and carryover_registration.from_paper(source):
        current["original_specified"] = True
    current["onetime"] = None
    try:
        marker = packaging.mark(current, **selection, normal=normal, recovery=RECOVERY)
        # 写し元が後から直されていたら、写した時の通常版と同じ内容だと確かめられる場合だけ参照を残す。
        if marker["normal"] and source["version"] != origin["source_version"]:
            try:
                kept = previous["normal"]["digest"]
            except _UNREADABLE:  # 訂正前の印や通常版の参照がない、または読めない。
                kept = None
            if kept != marker["normal"]["digest"] and not (
                    previous is None and _same_normal(db, source, origin["source_version"])):
                marker = packaging.mark(current, **selection)
        # 参照を残さない印は、行対応も持たない形で読み直せるようにする。
        if not marker["normal"]:
            current["copy_row_ids"] = None
            marker = packaging.mark(current, **selection)
    except ValueError as error:
        raise _refused(error) from None
    if previous is not None:
        _check_remake(db, before, rx, marker)
    return marker


_SELECTION = {"group_nos", "exclusion_positions"}
_MARKS = ({"group_nos"}, {"exclusion_positions"}, _SELECTION)


def _validate_onetime_request(request, shapes):
    if request is not None and (not isinstance(request, dict) or set(request) not in shapes
                                or "clear" in request and request["clear"] is not True):
        raise InvalidFields(["onetime"])
    for key in _SELECTION.intersection(request or {}):
        values = request[key]
        if not isinstance(values, list) or not all(positive(n) for n in values):
            raise _refused("invalid_packaging")
    return request or {}


def _creation_request(request):
    return _validate_onetime_request(request, (*_MARKS, {"source_binding"}, *(keys | {"source_binding"} for keys in _MARKS)))


def correction_request(request):
    """訂正時の選択・再提示・解除を、試算と保存で同じ条件で確かめる。"""
    return _validate_onetime_request(request, (*_MARKS, {"echo"}, {"echo", "clear"}))


def review(db, body, draft, read, ctx, *, base):
    """登録の根拠の受け口。新規登録は指定を確認ダイジェストに含める。訂正の照合は保存の時に行う。"""
    if draft.get("prescription_id") is not None:
        return base, None, {}
    _creation_request(body["onetime"])
    return payload_hash([base, "onetime", body["onetime"]]), body["onetime"], {}


def _check_source_binding(db, prescription_id, echoed):
    """写し元の印を知らない画面は、今回限りの別包を通常の変更として写してしまう。複製の経路は問わない。

    印の欄があって読めない写し元は、どの要求でも断る。"""
    source = db.execute("SELECT s.* FROM pharmacy_prescriptions p JOIN pharmacy_prescriptions s "
                        "ON s.prescription_id=p.copied_from WHERE p.prescription_id=?", (prescription_id,)).fetchone()
    raw = dict(source).get("onetime") if source else None
    binding = packaging.source_binding(_read(db, source["prescription_id"])) if raw is not None else None
    if echoed != binding:
        raise ValueError("stale_client")


def write_tx(db, prescription_id, request, *, before=None, copy_origin=None):
    """処方を書いた取引で印の欄を決める。``before`` は訂正前の版。新規登録は作成監査の前なので写し元を受け取る。"""
    if not db.in_transaction:
        raise RuntimeError("prescription write outside transaction")
    saved = before.get("onetime") if before else None
    if before:
        request = correction_request(request)
        if saved is None and not request:
            return
    else:
        request = _creation_request(request)
        _check_source_binding(db, prescription_id, request.get("source_binding"))
    if _SELECTION.intersection(request):
        rx = _read(db, prescription_id)
        if not before:
            rx["copy_origin"] = copy_origin
        marker = _mark(db, rx, request, before)
    elif before:
        if saved is not None and "clear" not in request:
            # 失効した印も内容の訂正は止めない。列は書き換えないので、次回の包装は未設定のままになる。
            if not request or canonical(request["echo"]) != canonical(saved):
                raise ValueError("stale_client")
            return
        try:
            current = {"onetime": None} if saved is None else _saved_inputs(db, before)
            marker = packaging.correction(current, echoed=request.get("echo"), clear=request.get("clear", False),
                                          supported=bool(request))
        except ValueError as error:
            if str(error) == "stale_client":
                raise
            raise _refused(error) from None
        except _UNREADABLE:
            raise _refused("expired") from None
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
        readable = packaging._instructions_readable(previous) and packaging._instructions_readable(draft)
        return {"onetime_carry": {"action": "carry" if readable else "unset"}}
    try:
        packaging.source_binding(previous)
    except ValueError:
        return {"onetime_carry": {"action": "unset"}}
    try:
        return {"onetime_carry": _restoration(db, previous, draft)}
    except _UNREADABLE:
        return {"onetime_carry": {"action": "unset"}}


def _restoration(db, previous, draft):
    saved, origin = previous["onetime"], draft["copy_origin"]
    changes = draft.get("medication_changes", ())
    normal, ids = None, _row_ids(previous, draft)
    targets = _targets(saved)
    if reference := saved["normal"]:
        source = _read(db, reference["prescription_id"])
        positions = reference["positions"]
        # 包外を戻すと、印を付けなかった同包薬も組み直す。元の組の全員を各版で守る。
        cells = {(positions[e["position"] - 1], t) for e in saved.get("exclusions", ()) for t in e["timings"]}
        members = {p for group in source["prep_groups"] if group["kind"] == "one_pack"
                   and any((q, t) in cells for q in group["positions"] for t in group["timings"])
                   for p in group["positions"]}
        targets.update(n for n, old in enumerate(positions, 1) if old in members)
        normal = _inputs(db, source, {positions[p - 1] for p in targets},
                         version=reference["version"], row_ids=None, changes=changes, restoring=True)
    before = _saved_inputs(db, previous, changes=changes, peers=targets, restoring=True)
    rows = {n for n, old in enumerate(ids or (), 1) if old in targets}
    current = _inputs(db, {**draft, "voided_at": None, "entry_method": "copy", "onetime": None}, rows,
                      version=None, row_ids=ids, restoring=True)
    # 写し元の現行版は下書き作成時に確認済み。群は明示的な変更の照合に使う。
    current["copy_origin"] = {**origin, "source_version": saved["version"]}
    return packaging.carry_over(before, current, normal=normal, supported=True, draft=True, recovery=RECOVERY)
