"""薬局ごとに点検表を1行ずつ承認・停止し、訪問日に適用する行を選ぶ（#1417）。"""
import hashlib
import time
from dataclasses import asdict, dataclass

from homecare_records import InvalidFields, calendar_date, require_actor, unknown_fields
from homecare_store import Conflict, audit, transaction
import pharmacy_checklist_rows as proposals
from mcs_util import canonical
from pharmacy_staff import require_pharmacist


def digest(row):
    return hashlib.sha256(canonical(asdict(row))).hexdigest()


def _latest(db):
    return {(r["row_code"], r["edition"]): dict(r) for r in db.execute(
        "SELECT * FROM pharmacy_checklist_decisions WHERE decision_id IN "
        "(SELECT MAX(decision_id) FROM pharmacy_checklist_decisions GROUP BY row_code, edition)")}


def _state(row, decision):
    if not decision or decision["row_digest"] != digest(row):
        return "draft"
    # 以前の版で「転載」だけを使って承認した決定は原本確認の代わりにならない。
    if decision["state"] == "approved" and decision["source_origin"] != "一次資料":
        return "draft"
    return decision["state"]


def _ready(row):
    supported = (row.method == "manual" or
                 row.method == "rule" and row.rule in ("confirmed_recipient", "emergency_request"))
    return bool(supported and row.visit_kinds and row.relations and row.choices
                and row.source.origin != "転載" and calendar_date(row.effective_from))


def listing(db):
    latest = _latest(db)
    items = []
    for row in proposals.ROWS:
        decision = latest.get((row.code, row.edition))
        state = _state(row, decision)
        items.append({**asdict(row), "row_digest": digest(row), "state": state,
                      "effective_from_notice": "" if calendar_date(row.effective_from) else "適用開始日は未確認",
                      "decision_id": decision["decision_id"] if decision else 0,
                      "decision": decision, "can_approve": _ready(row) and state != "approved"})
    return {"items": items, "version": max((d["decision_id"] for d in latest.values()), default=0)}


@dataclass(frozen=True)
class Selection:
    rows: tuple[proposals.Row, ...]
    notices: tuple[str, ...] = ()


def applicable(db, *, day, insurance, care_level, visit_kind, stage="output"):
    """停止は過去の訪問にも効く。適用期間の両端を含む。"""
    if not calendar_date(day):
        raise InvalidFields(["day"])
    candidates = [row for row in proposals.ROWS if row.stage == stage and visit_kind in row.visit_kinds]
    if not candidates:
        return Selection(())
    notices = []
    if care_level in ("要支援1", "要支援2"):
        notices.append("要支援の方は通知を確認するまで点検の対象外です。")
    if insurance == "care" and visit_kind == "pharmacy.emergency_visit":
        notices.append("介護保険の緊急訪問は通知を確認するまで点検の対象外です。")
    if not insurance and visit_kind != "pharmacy.transition_initial":
        notices.append("保険の別が未登録のため、確かめる事項を選べません。")
    if insurance == "care" and not care_level and visit_kind == "pharmacy.home_visit":
        notices.append("要介護度が未登録のため、確かめる事項を選べません。")
    if notices:
        return Selection((), tuple(notices))
    latest = _latest(db)
    result = []
    for row in candidates:
        decision = latest.get((row.code, row.edition))
        if (_ready(row) and (not row.insurances or insurance in row.insurances)
                and (not row.care_levels or care_level in row.care_levels)
                and decision and _state(row, decision) == "approved"
                and decision["effective_from"] <= day <= (decision["effective_until"] or "9999-12-31")):
            result.append(row)
    return Selection(tuple(result))


_SOURCE = ("source_title", "source_section", "source_quotation", "source_origin", "source_checked_on")
_PERIOD = ("effective_from", "effective_until")


def _approval(row, values, latest):
    start = values.get("effective_from")
    end = values.get("effective_until", "")
    if not _ready(row) or start != row.effective_from:
        raise InvalidFields(["effective_from"])
    if end != "" and (not calendar_date(end) or end < start):
        raise InvalidFields(["effective_until"])
    source = {}
    for key, original in asdict(row.source).items():
        field = "source_" + key
        value = values.get(field, original)
        if (not isinstance(value, str) or not value.strip() or value.strip() == "未確認"
                or len(value) > (4000 if key == "quotation" else 300)
                or (original not in ("未確認", "") and original != value)):
            raise InvalidFields([field])
        source[field] = value
    if source["source_origin"] != "一次資料":
        raise InvalidFields(["source_origin"])
    if not calendar_date(source["source_checked_on"]):
        raise InvalidFields(["source_checked_on"])
    for candidate in proposals.ROWS:
        if candidate.code != row.code or not _ready(candidate):
            continue
        other = latest.get((candidate.code, candidate.edition))
        if not other or _state(candidate, other) != "approved":
            continue
        if candidate.edition == row.edition:
            raise InvalidFields(["state"])
        if start <= (other["effective_until"] or "9999-12-31") and other["effective_from"] <= (end or "9999-12-31"):
            raise InvalidFields(["effective_from"])
    return dict(source, effective_from=start, effective_until=end)


def decide(db, values, *, actor, staff_id, registry):
    """承認も停止もサインインした管理者本人の資格と、表示した行の版を照合する。"""
    with transaction(db):
        if type(staff_id) is not int or staff_id != actor:
            raise ValueError("auth_required")
        require_pharmacist(db, actor, registry)
        require_actor(db, actor, admin=True)
        if not isinstance(values, dict):
            raise InvalidFields(["values"])
        state = values.get("state")
        if state not in ("approved", "stopped"):
            raise InvalidFields(["state"])
        fields = ("code", "edition", "row_digest", "expected_decision_id", "state", "note")
        if unknown_fields(values, fields + (_PERIOD + _SOURCE if state == "approved" else ())):
            raise InvalidFields(["values"])
        note = values.get("note", "")
        if not isinstance(note, str) or len(note) > 500:
            raise InvalidFields(["note"])
        edition = values.get("edition")
        row = next((r for r in proposals.ROWS if r.code == values.get("code") and r.edition == edition), None)
        if row is None or type(edition) is not int:
            raise InvalidFields(["code", "edition"])
        latest = _latest(db)
        before = latest.get((row.code, edition))
        expected = values.get("expected_decision_id")
        if (type(expected) is not int or expected != (before["decision_id"] if before else 0)
                or digest(row) != values.get("row_digest")):
            raise Conflict("version_conflict")
        if state == "approved":
            details = _approval(row, values, latest)
        else:
            if not before or _state(row, before) != "approved":
                raise InvalidFields(["state"])
            details = {field: before[field] for field in _PERIOD + _SOURCE}
        record = dict(details, row_code=row.code, edition=edition, row_digest=digest(row), state=state,
                      note=note, actor_staff_id=actor, created_at=time.time())
        cursor = db.execute(
            "INSERT INTO pharmacy_checklist_decisions(row_code,edition,row_digest,state,effective_from,effective_until,"
            "source_title,source_section,source_quotation,source_origin,source_checked_on,note,actor_staff_id,created_at)"
            " VALUES(:row_code,:edition,:row_digest,:state,:effective_from,:effective_until,:source_title,:source_section,"
            ":source_quotation,:source_origin,:source_checked_on,:note,:actor_staff_id,:created_at)", record)
        record["decision_id"] = cursor.lastrowid
        audit(db, actor, "pharmacy.checklist." + state, cursor.lastrowid, before, record)
        return record
