"""文書の表し方の改善候補（api/hc/document-adaptations…）の handler と登録（#1113）。

候補は事業所全体の修正をまとめたものなので、患者の範囲を絞った起動では読み書きしない。読取りは管理者だけ、
書込みは設定の書込みと同じ権限（管理者の常駐ログイン）だけに許す。
"""
import homecare_document_adaptations as adaptations
import homecare_registry
import homecare_settings
from homecare_records import record_id
from homecare_store import transaction


def _rights(db, actor, ctx):
    """この起動と操作者の権限。範囲を絞った起動はここで拒む。"""
    if ctx.allowed is not None:
        raise ValueError("project_not_allowed")
    return homecare_settings.write_rights(db, actor, ctx.actor_context)


def read_proposals(db, params, ctx):
    """候補の一覧と、収集の設定の状態。"""
    if not _rights(db, record_id(params.get("actor")), ctx)["admin"]:
        raise ValueError("admin_required")
    return adaptations.page(db, ctx.registry)


def write_collect(db, body, op, ctx):
    """確定の記録から候補を作る。"""
    actor = body.get("actor")
    with transaction(db):
        return {"created": adaptations.collect_tx(db, ctx.registry, actor, **_rights(db, actor, ctx))}


def write_decide(db, body, op, ctx):
    """1件の候補を承認するか見送る。"""
    actor = body.get("actor")
    decide = adaptations.approve_tx if op == "document-adaptation.approve" else adaptations.dismiss_tx
    with transaction(db):
        return {"record": decide(db, ctx.registry, record_id(body.get("id")), actor=actor,
                                 expected_version=body.get("expected_version"), reason=body.get("reason"),
                                 **_rights(db, actor, ctx))}


READS = {"document-adaptations": homecare_registry.read(read_proposals, subject="office")}
WRITES = {
    "document-adaptation.collect": homecare_registry.write(write_collect, level="nonclinical_write"),
    "document-adaptation.approve": homecare_registry.write(write_decide, level="nonclinical_write"),
    "document-adaptation.dismiss": homecare_registry.write(write_decide, level="nonclinical_write"),
}
ROW_REFS = {}
DIRECT = frozenset(WRITES)
ERRORS = frozenset()
