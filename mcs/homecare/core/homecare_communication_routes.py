"""外部の読み手への伝達と確認の記録（api/hc/communications・recipient-communications・communication.*）の handler と登録（#1185）。"""
import homecare_communications as communications
import homecare_registry
from homecare_records import calendar_month, record_id as _id
from homecare_store import transaction


def read_patient(db, params, ctx):
    """1人の患者について渡した記録と確認、伝達の登録で選べるもの。"""
    return communications.for_patient(db, ctx.registry, _id(params.get("patient")), allowed=ctx.allowed)


def read_recipient(db, params, ctx):
    """1つの相手へ渡した記録と確認。閲覧の範囲の患者だけ。month を付けると、その月の予定表だけを返す。"""
    month = params.get("month") or None
    if month is not None and not calendar_month(month):
        raise ValueError("bad_request")
    return communications.for_recipient(db, ctx.registry, params.get("recipient_type") or "",
                                        _id(params.get("recipient_id")), month=month, allowed=ctx.allowed)


def write_record(db, body, op, ctx):
    """伝えたことを1件残す。"""
    with transaction(db):
        return {"record": communications.record_tx(db, ctx.registry, body.get("values"), expected=body.get("expected"),
                                                   actor=body.get("actor"), allowed=ctx.allowed)}


def write_reverse(db, body, op, ctx):
    """誤った伝達の記録を打ち消す。"""
    with transaction(db):
        return {"record": communications.reverse_tx(db, _id(body.get("id")), actor=body.get("actor"), allowed=ctx.allowed)}


def write_confirm(db, body, op, ctx):
    """渡した記録1件に、相手が確かめたことを残す。職員の聞き取りだけを受け付ける。"""
    with transaction(db):
        return {"record": communications.confirm_tx(
            db, ctx.registry, body.get("target"), _id(body.get("id")), body.get("values"), expected=body.get("expected"),
            actor=body.get("actor"), allowed=ctx.allowed)}


def write_confirm_reverse(db, body, op, ctx):
    """誤った確認の記録を打ち消す。"""
    with transaction(db):
        return {"record": communications.reverse_confirmation_tx(db, ctx.registry, _id(body.get("id")),
                                                                 actor=body.get("actor"), allowed=ctx.allowed)}


READS = {"communications": homecare_registry.read(read_patient, subject="patient"),
         "recipient-communications": homecare_registry.read(read_recipient, subject="office")}
WRITES = {
    "communication.record": homecare_registry.write(write_record, level="nonclinical_write"),
    "communication.reverse": homecare_registry.write(write_reverse, level="nonclinical_write",
        row_refs=(("id", "communications", "communication_id", False),)),
    "communication.confirm": homecare_registry.write(write_confirm, level="nonclinical_write"),
    "communication.confirm-reverse": homecare_registry.write(write_confirm_reverse, level="nonclinical_write"),
}
ROW_REFS = homecare_registry.row_references(WRITES)
# 確認は3つの表のどれかを指すので、homecare_communications が対象の行から範囲を確かめる。
DIRECT = frozenset({"communication.record", "communication.confirm", "communication.confirm-reverse"})
ERRORS = frozenset()
