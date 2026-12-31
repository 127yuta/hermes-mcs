"""薬剤師の確認画面へ返す、残薬の依頼日数の案と期間の選択肢。読み取りだけで、何も保存しない。

認証、担当範囲、処方の版の照合は呼び出す側が済ませる。照会の回答と残薬の記録の自由文は読み解かず、返さない。
"""
from homecare_records import InvalidFields
from homecare_store import Conflict
from mcs_util import payload_hash, positive
import pharmacy_residual_adjustments as adjustments
import pharmacy_residual_proposal as proposals
import pharmacy_residual_regimen as regimen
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
        SELECT inquiry_id, version, answered_at FROM pharmacy_inquiries
        WHERE inquiry_id=? AND version=? AND patient_id=? AND prescription_id=? AND sent_prescription_version=?
        AND status='sent' AND sent_at IS NOT NULL AND answered_at IS NOT NULL AND length(trim(answer))>0""",
        (request["inquiry_id"], request["expected_version"], rx["patient_id"], rx["prescription_id"],
         rx["version"])).fetchone()
    if row is None:
        raise Conflict("version_conflict")
    return dict(row)


def _select(db, rx, position, item_key):
    """指定の残薬か、再利用できる現行の記録がただ1件のときの、その記録。"""
    items = residuals.related_items(db, rx["patient_id"], rx["prescription_id"])
    if item_key is not None:
        found = [row for row in items if row["item_key"] == item_key]
        if not found:
            raise InvalidFields(["residual_course_preview"])
        return found[0], None
    found = [row for row in items
             if position in residuals.matching_lines(row, rx) and row["reuse"] and not row["removed"]
             and not row["taken_at"] and not row["recounted_on"] and row["visit_status"] != "cancelled"]
    if len(found) == 1:
        return found[0], None
    return None, "multiple_items" if found else "no_item"


def _unresolved_reduction(db, rx):
    """反映した残薬照会のうち、どの行の日数が変わったかを確かめられないものがあるか。

    行まで特定できた反映は日程の日数に現れる。特定できない反映や後の訂正があれば、減らし済みかもしれない。
    """
    patient, pid = rx["patient_id"], rx["prescription_id"]
    reflected = [row["inquiry_id"] for row in db.execute(
        "SELECT inquiry_id FROM pharmacy_inquiries WHERE patient_id=? AND category='residual' "
        "AND status IN ('reflected','partial') AND (prescription_id=? OR reflected_prescription_id=?)",
        (patient, pid, pid))]
    if not reflected:
        return False
    applied = adjustments.read(db, patient, pid)["effective_prescription"]["applied_inquiry_ids"]
    return not set(reflected) <= set(applied)


def _evidence(item):
    """案の根拠にした残薬の版。同じ量の数え直しや使用も別の版になる。"""
    if item is None:
        return None
    fields = ("item_key", "version", "code_system", "drug_code", "drug_name", "unit", "quantity", "taken_quantity",
              "taken_at", "reuse", "removed", "recounted_on")
    return [[item[key] for key in fields],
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
    ``reason`` は残薬の数量を日数へ換算できるかを示す。``periods`` は選べるものだけを持ち、``days`` があれば
    その日数、なければ提案日数に対する参考の日付を返す。入力の誤りは ``InvalidFields``、回答の版違いは
    ``Conflict("version_conflict")``。
    """
    position, item_key, answered = _request(rx, request)
    inquiry = _answered(db, rx, request) if answered else None
    days = request.get("days")
    line = rx["lines"][position - 1]
    courses = adjustments.conversion_courses(db, rx)
    regimen.check_holds(db, rx["patient_id"], courses)
    item, missing = _select(db, rx, position, item_key)
    if item is None:
        found = dict(dict.fromkeys(_NUMBERS), status="review", reason=missing,
                     unit=line.get("quantity_unit") or None, daily_quantity=line.get("daily_quantity"),
                     original_days=line.get("days"))
    else:
        found = proposals.proposal(db, rx, item, position, courses=courses)
    adjusted = _unresolved_reduction(db, rx)
    if adjusted:
        found = dict(found, status="review", reason="days_adjusted", on_hand_days=None, remainder_quantity=None,
                     requested_days=None)

    target = days if inquiry else found["requested_days"]
    periods = proposals.periods(line.get("started_on"), line.get("ended_on"), line.get("days"), target)
    if periods and (adjusted or not _can_shorten(db, rx, line, courses[position - 1], target)):
        periods = {}
    # 残薬を先に使う案は、手持ちの日数がちょうど減らす日数に合うときだけ出す。
    if found["status"] != "proposed" or target != found["requested_days"]:
        periods.pop("residual_first", None)

    result = {"patient_id": rx["patient_id"], "prescription_id": rx["prescription_id"], "version": rx["version"],
              "position": position, "drug_name": line["drug_name"],
              "item_key": item and item["item_key"], "item_version": item and item["version"],
              "inquiry_id": inquiry and inquiry["inquiry_id"], "inquiry_version": inquiry and inquiry["version"],
              "days": days, "status": found["status"], "reason": found["reason"],
              **{key: found[key] for key in _NUMBERS}, "periods": periods}
    result["revision"] = payload_hash(["residual_course", actor, result, line, _evidence(item), inquiry])
    return result
