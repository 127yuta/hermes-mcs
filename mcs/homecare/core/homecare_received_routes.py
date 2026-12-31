"""受け取った文書（api/hc/received-documents・received-document.record・received-document.reverse）の handler と登録（#1181）。"""
import homecare_received_documents as received
import homecare_registry
from homecare_records import record_id as _id
from homecare_store import transaction


def read_received(db, params, ctx):
    """1人の患者の受領の一覧と、登録で選べる種類・事業所・ファイル。"""
    return received.for_patient(db, ctx.registry, _id(params.get("patient")))


def write_record(db, body, op, ctx):
    """写しを1件受け取ったことを残す。"""
    with transaction(db):
        return {"record": received.record_tx(db, ctx.registry, body.get("values"), actor=body.get("actor"))}


def write_reverse(db, body, op, ctx):
    """誤った受領の記録を打ち消す。"""
    with transaction(db):
        return {"record": received.reverse_tx(db, ctx.registry, _id(body.get("id")), actor=body.get("actor"))}


READS = {"received-documents": homecare_registry.read(read_received, subject="patient")}
WRITES = {
    "received-document.record": homecare_registry.write(write_record, level="nonclinical_write"),
    "received-document.reverse": homecare_registry.write(write_reverse, level="nonclinical_write",
        row_refs=(("id", "received_documents", "receipt_id", False),)),
}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset({"received-document.record"})
ERRORS = frozenset()
