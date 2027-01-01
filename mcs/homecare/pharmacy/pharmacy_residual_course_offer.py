"""薬剤師の確認画面へ返す、残薬の依頼日数の案と期間の選択肢。読み取りだけで、何も保存しない。

認証、担当範囲、処方の版の照合は呼び出す側が済ませる。照会の回答と残薬の記録の自由文は読み解かず、返さない。
"""
from decimal import Decimal

from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_inquiries as inquiries
from pharmacy_read_draft import drug_name_key
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_proposal as proposals
import pharmacy_residual_regimen as regimen
import pharmacy_residual_reservations as reservations
import pharmacy_residuals as residuals

_ANSWER_KEYS = ("inquiry_id", "expected_version", "days")
_NUMBERS = ("unit", "daily_quantity", "remaining_quantity", "on_hand_days", "remainder_quantity", "original_days",
            "requested_days")


def _request(rx, request):
    keys = set(request) if isinstance(request, dict) else set()
    answer = keys & set(_ANSWER_KEYS)
    if ("position" not in keys or keys - {"position", "item_key", *_ANSWER_KEYS}
            or answer and answer != set(_ANSWER_KEYS)
            or not all(positive(request[key]) for key in keys) or request["position"] > len(rx["lines"])):
        raise InvalidFields(["residual_course_preview"])
    return request["position"], request.get("item_key"), answer


def _answered(db, rx, request):
    """この版へ送り、回答の本文がある照会だけ。回答が直されていれば版が合わない。"""
    row = db.execute("""
        SELECT inquiry_id, version, answered_at, category, target_drug, residual_item_key FROM pharmacy_inquiries
        WHERE inquiry_id=? AND version=? AND patient_id=? AND prescription_id=? AND sent_prescription_version=?
        AND status='sent' AND sent_at IS NOT NULL AND answered_at IS NOT NULL AND length(trim(answer))>0""",
        (request["inquiry_id"], request["expected_version"], rx["patient_id"], rx["prescription_id"],
         rx["version"])).fetchone()
    if row is None:
        raise Conflict("version_conflict")
    return dict(row)


def _named_rows(rx, inquiry):
    """照会の対象に薬名で書かれた行。自由記述なら空、屋号や区切りで一つに決められなければ None。"""
    by_name = {drug_name_key(line["drug_name"]): line for line in rx["lines"]}
    named = adjustments._scope_names(inquiry["target_drug"], by_name.values())
    if named is None:
        return None
    keys = {drug_name_key(line["drug_name"]) for line in named}
    return {n for n, line in enumerate(rx["lines"], 1) if drug_name_key(line["drug_name"]) in keys}


def _check_target(rx, position, item_key, inquiry, items):
    """指定の行と残薬を扱える照会か。照会に残薬があれば、根拠はその記録だけで、行の薬と一致する。

    薬名で書いた対象はその行の薬を含む。一つに決められない薬名は受け付けない。自由記述の対象は読み解かず、
    行は薬剤師が指定する。
    """
    named = _named_rows(rx, inquiry)
    key = inquiry["residual_item_key"]
    if (inquiry["category"] != "residual" or named is None or named and position not in named
            or key is not None and (item_key not in (None, key) or key not in items
                                    or position not in residuals.matching_lines(items[key], rx))):
        raise InvalidFields(["residual_course_preview"])


def _surely_elsewhere(rx, position, inquiry, items):
    """送信版を読めない照会が、確実にこの行以外の薬のものか。対象の薬名と照会の残薬だけで判断する。"""
    named = _named_rows(rx, inquiry)
    if named is None or not named and inquiry["target_drug"].strip():
        return False
    if item := items.get(inquiry["residual_item_key"]):
        named = named | set(residuals.matching_lines(item, rx))
    return bool(named) and position not in named


def _select(rx, position, item_key, items):
    """指定の残薬か、再利用できる現行の記録がただ1件のときの、その記録。"""
    if item_key is not None:
        if item_key not in items:
            raise InvalidFields(["residual_course_preview"])
        return items[item_key], None
    found = [row for row in items.values()
             if position in residuals.matching_lines(row, rx) and row["reuse"] and not row["removed"]
             and not row["taken_at"] and not row["recounted_on"] and row["visit_status"] != "cancelled"]
    if len(found) == 1:
        return found[0], None
    return None, "multiple_items" if found else "no_item"


def _reduced_by_answer(db, rx, position, items):
    """反映を確かめていない残薬照会の回答で、この行の日数がすでに減ったかもしれないか。

    反映を確かめた照会は日程の日数に現れる。残りは照合画面と同じ判定で、対象の薬の行だけを保留する。
    """
    patient, pid = rx["patient_id"], rx["prescription_id"]
    rows = []
    for row in adjustments._inquiry_rows(db, patient, pid):
        if row["category"] != "residual":
            continue
        if row["status"] in ("reflected", "partial") or row["status"] == "sent" and row["answered_at"]:
            rows.append(row)
        elif (row["status"] in ("withdrawn", "rejected") and row["answered_at"] and row["prescription_id"] == pid
              and not row["sent_prescription_version"] and not _surely_elsewhere(rx, position, row, items)):
            # 旧照会の送信版は補わない。照合済みの予定は変えず、重複し得る提案だけを止める。
            return True
    if not rows:
        return False
    basis = adjustments.read(db, patient, pid)
    applied = basis["effective_prescription"]["applied_inquiry_ids"]
    lines = basis["original_prescription"]["lines"]
    for inquiry in rows:
        if inquiry["inquiry_id"] in applied:
            continue
        if inquiry["status"] == "sent" and inquiry["sent_prescription_version"] != rx["version"]:
            sent = inquiries._sent_prescription(db, inquiry)
            # 送信時の日数を読めなければ、減ったかどうかを比べられない。
            if not sent or sent.get("unreadable_targets"):
                if _surely_elsewhere(rx, position, inquiry, items):
                    continue
                return True
        if item := items.get(inquiry["residual_item_key"]):
            inquiry["targets"] = set(residuals.matching_lines(item, rx))
        if position in adjustments.review_ordinals(db, inquiry, rx, lines):
            return True
    return False


def _evidence(item):
    """案の根拠にした残薬の版。同じ量の数え直しや使用も別の版になる。"""
    if item is None:
        return None
    fields = ("item_key", "version", "code_system", "drug_code", "drug_name", "unit", "quantity", "taken_quantity",
              "taken_at", "reuse", "removed", "recounted_on")
    return [[item[key] for key in fields], item.get("count_revision"),
            sorted([use["use_id"], use["version"], use["cancelled_at"]] for use in item["uses"])]


def _can_shorten(db, rx, line, course, days):
    """手持ちの量が分からなくても、行の服用条件が確かで、まだ減らしていなければ期間を短くできる。"""
    if (not proposals.regular_oral(line) or proposals.already_reduced(course, line)
            or course.day_reason() or course.day_reason(days)):
        return False
    # この処方にこの薬の残薬をすでに使っていれば、処方日数も減らすと二重になる。
    return db.execute(
        "SELECT 1 FROM pharmacy_residual_uses WHERE prescription_id=? AND cancelled_at IS NULL "
        "AND ((drug_system=? AND drug_key=?) OR (drug_system='' AND drug_key=?))",
        (rx["prescription_id"], line.get("code_system") or "", line.get("drug_code") or line["drug_name"],
         line["drug_name"])).fetchone() is None


def offer(db, rx, request, *, actor):
    """``residual_course_preview`` 1件の応答を返す。

    ``rx`` は有効な現行版(照会・指示の状態と表示順を含む)、``actor`` は認証済みの薬剤師。``status`` と
    ``reason`` は残薬の数量を日数へ換算できるかを示す。数量は記録上の残量で、経過した日数からは推測しない。
    計数の時点は ``visit_date`` と ``recorded_at`` で返す。``periods`` は選べるものだけを持ち、``days`` があれば
    その日数、なければ提案日数に対する参考の日付を返す。入力の誤りは ``InvalidFields``、回答の版違いは
    ``Conflict("version_conflict")``。
    """
    position, item_key, answered = _request(rx, request)
    inquiry = _answered(db, rx, request) if answered else None
    items = {row["item_key"]: row for row in residuals.related_items(db, rx["patient_id"], rx["prescription_id"])}
    if inquiry:
        _check_target(rx, position, item_key, inquiry, items)
        item_key = item_key or inquiry["residual_item_key"]
    days = request.get("days")
    line = rx["lines"][position - 1]
    courses = adjustments.conversion_courses(db, rx)
    regimen.check_holds(db, rx["patient_id"], courses)
    item, missing = _select(rx, position, item_key, items)
    availability = None
    if item is None:
        found = dict(dict.fromkeys(_NUMBERS), status="review", reason=missing,
                     unit=line.get("quantity_unit") or None, daily_quantity=line.get("daily_quantity"),
                     original_days=line.get("days"))
    else:
        availability = reservations.availability(db, rx, item)
        found = proposals.proposal(db, rx, item, position, courses=courses, availability=availability)
    adjusted = _reduced_by_answer(db, rx, position, items)
    if adjusted:
        found = dict(found, status="review", reason="days_adjusted", on_hand_days=None, remainder_quantity=None,
                     requested_days=None)

    target = days if inquiry else found["requested_days"]
    # 元の終了日がない行は固定する終了日がないので、日数の換算だけを返す。
    periods = proposals.periods(line.get("started_on"), line.get("ended_on"), line.get("days"),
                                target) if line.get("ended_on") else {}
    periods = {action: spans for action, spans in periods.items()
               if proposals.daily_course(rx, position, spans["supply"])}
    if periods and (adjusted or not _can_shorten(db, rx, line, courses[position - 1], target)):
        periods = {}
    # 回答で指定された日数分だけを予約する。余った手持ちは別の処方でも使える。
    if (inquiry and "residual_first" in periods and found["status"] == "proposed"
            and target > found["requested_days"]):
        assigned = line["days"] - target
        remainder = availability[0] - Decimal(str(found["daily_quantity"])) * assigned
        found.update(on_hand_days=assigned, requested_days=target, remainder_quantity=float(remainder))
    if found["status"] != "proposed" or target != found["requested_days"]:
        periods.pop("residual_first", None)
        if (availability and availability[2] and found["status"] == "proposed" and inquiry
                and target < found["requested_days"]):
            found.update(status="review", reason="residual_reserved" if availability[1] else "residual_insufficient")

    result = {"patient_id": rx["patient_id"], "prescription_id": rx["prescription_id"], "version": rx["version"],
              "position": position, "drug_name": line["drug_name"],
              **{key: item and item[key] for key in ("item_key", "visit_date", "recorded_at")},
              "item_version": item and item["version"],
              "inquiry_id": inquiry and inquiry["inquiry_id"], "inquiry_version": inquiry and inquiry["version"],
              "days": days, "status": found["status"], "reason": found["reason"],
              **{key: found[key] for key in _NUMBERS}, "periods": periods}
    if (availability and (availability[1] or item.get("used_quantity")) and found["unit"] == item["unit"]
            and position in residuals.matching_lines(item, rx) and item["drug_code"] and availability[0] is not None):
        result.update(reserved_elsewhere=float(availability[1]),
                      available_quantity=float(availability[0]), used_quantity=item["used_quantity"])
    result["revision"] = payload_hash(["residual_course", actor, result, line, _evidence(item), inquiry,
                                       availability and availability[2]])
    return result
