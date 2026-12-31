"""患者・家族へ渡した文書（api/hc/delivered-documents・delivered-document.record・delivered-document.reverse）の handler と登録（#1344）。"""
import homecare_delivered_documents as delivered
import homecare_links
import homecare_registry
from homecare_records import record_id as _id
from homecare_store import transaction


def read_delivered(db, params, ctx):
    """1人の患者の交付文書一覧と、現在の版に対する状態。"""
    doc_kind = params.get("doc_kind") or None
    return delivered.for_patient(db, ctx.registry, _id(params.get("patient")), doc_kind=doc_kind)


def read_redelivery(db, params, ctx):
    """設定版より古い版で交付された患者（渡し直し候補）の一覧。閲覧範囲内の患者だけを返す。"""
    doc_kind = params.get("doc_kind") or ""
    if not doc_kind:
        raise ValueError("bad_request")
    patients = homecare_links.in_scope_patient_ids(db, ctx.allowed)
    items = delivered.redelivery_candidates(db, ctx.registry, doc_kind, patient_ids=patients)
    return {"doc_kind": doc_kind,
            "current_version": delivered.current_template_version(db, ctx.registry, doc_kind),
            "items": items}


def write_record(db, body, op, ctx):
    """文書を患者・家族へ渡した事実を1件記録する。"""
    with transaction(db):
        return {"record": delivered.record_tx(db, ctx.registry, body.get("values"), actor=body.get("actor"))}


def write_reverse(db, body, op, ctx):
    """誤った交付記録を打ち消す。"""
    with transaction(db):
        return {"record": delivered.reverse_tx(db, ctx.registry, _id(body.get("id")), actor=body.get("actor"))}


READS = {
    "delivered-documents": homecare_registry.read(read_delivered, subject="patient"),
    "delivered-documents.redelivery": homecare_registry.read(read_redelivery, subject="office"),
}
WRITES = {
    "delivered-document.record": homecare_registry.write(write_record, level="nonclinical_write"),
    "delivered-document.reverse": homecare_registry.write(write_reverse, level="nonclinical_write",
        row_refs=(("id", "delivered_documents", "delivery_id", False),)),
}
ROW_REFS = homecare_registry.row_references(WRITES)
DIRECT = frozenset({"delivered-document.record"})
ERRORS = frozenset()
