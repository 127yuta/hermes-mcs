"""在宅文書の経路（api/hc/document…）の handler。登録と段階は homecare_api の READS・WRITES が持つ（documents, #1098）。

どの handler も要求の値を文書の関数へ渡すだけで、規則は渡す先が持つ（homecare_documents・homecare_document_pipeline・
homecare_document_lifecycle・homecare_document_delivery）。文書を開く経路はここに置かず、職種が自分の条件を課して開く。
"""
import homecare_document_review as review
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_records as records
from homecare_records import record_id as _id
from homecare_store import transaction


# ---- 読取り ----

def _document_id(db, params, ctx):
    """要求が指す文書。制限起動では、範囲外の文書と存在しない文書を同じ符号で拒む。"""
    document_id = _id(params.get("id"))
    links.require_row_patient_scope(db, "documents", "document_id", document_id, ctx.allowed)
    return document_id


def read_list(db, params, ctx):
    return {"documents": documents.of_patient(db, _id(params.get("patient_id")), allowed=ctx.allowed)}


def read_one(db, params, ctx):
    return {"record": documents.get(db, ctx.registry, _document_id(db, params, ctx), allowed=ctx.allowed)}


def read_version(db, params, ctx):
    document_id = _document_id(db, params, ctx)
    number = _id(params["confirmed_version"]) if "confirmed_version" in params else None
    return {"record": documents.version(db, ctx.registry, document_id, number, allowed=ctx.allowed)}


def read_review(db, params, ctx):
    if "bundle" in params:
        # A preview is already recorded. Recheck the exact editions in one read snapshot,
        # without returning any document text or creating another output event.
        raw = params["bundle"]
        # The signed-in GET handler adds the session's operator, even to a read-only check.
        # A client-supplied actor is never an independent grant to read another patient's paper.
        if params.keys() - {"bundle", "actor"} or not isinstance(raw, str) or len(raw) > 40 * delivery.BUNDLE_LIMIT:
            raise ValueError("bad_request")
        if "actor" in params and _id(params["actor"]) != (ctx.actor_context or {}).get("staff_id"):
            raise ValueError("bad_request")
        editions = {}
        for item in raw.split(","):
            key, _, number = item.partition(".")
            document_id, version = _id(key), _id(number)
            if (item != f"{document_id}.{version}" or document_id in editions
                    or len(editions) >= delivery.BUNDLE_LIMIT):
                raise ValueError("bad_request")
            editions[document_id] = version
        for key in editions:
            links.require_row_patient_scope(db, "documents", "document_id", key, ctx.allowed)
        return {"digests": [review.read(db, ctx.registry, key, version, allowed=ctx.allowed)["digest"]
                            for key, version in editions.items()]}
    document_id = _document_id(db, params, ctx)
    number = _id(params["confirmed_version"]) if "confirmed_version" in params else None
    if number is None and "expected_version" in params:
        observed = []
        record = documents.get(db, ctx.registry, document_id, allowed=ctx.allowed, observations=observed)
        records.require_same_version(record, _id(params["expected_version"]))
        return review.inspect(db, ctx.registry, record, allowed=ctx.allowed, observations=observed)
    return review.read(db, ctx.registry, document_id, number, allowed=ctx.allowed)


def read_versions(db, params, ctx):
    return {"versions": documents.versions(db, _document_id(db, params, ctx), allowed=ctx.allowed)}


def read_provisions(db, params, ctx):
    """提供の記録と、入力に使う方法の表示名・備考の上限。画面は方法の表を持たず、ここから受け取る。"""
    return {"provisions": delivery.provisions(db, _document_id(db, params, ctx), allowed=ctx.allowed,
                                                         registry=ctx.registry),
            "methods": dict(delivery.METHODS), "note_limit": delivery.NOTE_LIMIT}


# ---- 下書き ----

def write_save(db, body, op, ctx):
    with transaction(db):
        return {"record": documents.save_draft_tx(
            db, ctx.registry, _id(body.get("id")), body.get("values"), expected_version=body.get("expected_version"),
            actor=body.get("actor"), allowed=ctx.allowed, removed_hearing_uses=body.get("removed_hearing_uses", ()))}


def write_generate(db, body, op, ctx):
    """生成は自分で transaction を区切るので、ここでは開かない。"""
    document_id, actor = _id(body.get("id")), body.get("actor")
    records.require_actor(db, actor)  # ほかの書込みと同じ actor_required で拒む（生成の側では unknown_actor になる）
    return pipeline.generate(db, ctx.registry, document_id, actor=actor, allowed=ctx.allowed)


def write_discard(db, body, op, ctx):
    with transaction(db):
        return {"record": lifecycle.discard_tx(
            db, ctx.registry, _id(body.get("id")), expected_version=body.get("expected_version"),
            actor=body.get("actor"), allowed=ctx.allowed)}


# ---- 確定と訂正 ----

def write_confirm(db, body, op, ctx):
    with transaction(db):
        return {"record": lifecycle.confirm_tx(
            db, ctx.registry, _id(body.get("id")), expected_version=body.get("expected_version"),
            expected_digest=body.get("expected_digest"), expected_notice=body.get("expected_notice"),
            actor=body.get("actor"), allowed=ctx.allowed)}


def write_correct(db, body, op, ctx):
    with transaction(db):
        return {"record": lifecycle.start_correction_tx(
            db, ctx.registry, _id(body.get("id")), body.get("reason"), expected_version=body.get("expected_version"),
            actor=body.get("actor"), allowed=ctx.allowed)}


def write_correct_cancel(db, body, op, ctx):
    with transaction(db):
        return {"record": lifecycle.cancel_correction_tx(
            db, ctx.registry, _id(body.get("id")), expected_version=body.get("expected_version"),
            actor=body.get("actor"), allowed=ctx.allowed)}


# ---- 出力と提供の記録 ----

def write_output(db, body, op, ctx):
    with transaction(db):
        return {"record": delivery.output_tx(
            db, ctx.registry, _id(body.get("id")), _id(body.get("confirmed_version")),
            expected_version=body.get("expected_version"), expected_digest=body.get("expected_digest"),
            expected_check=body.get("expected_check"), checked=body.get("checked"),
            actor=body.get("actor"), allowed=ctx.allowed)}


def write_output_bundle(db, body, op, ctx):
    """文書の並びを1つの transaction で出力する。制限起動では、範囲外の文書と存在しない文書を、どれか1件でも
    同じ符号で拒み、何も記録しない。"""
    entries = delivery.bundle_entries(body.get("documents"))
    for entry in entries:
        links.require_row_patient_scope(db, "documents", "document_id", entry["id"], ctx.allowed)
    with transaction(db):
        return {"records": delivery.output_bundle_tx(db, ctx.registry, entries, actor=body.get("actor"),
                                                     allowed=ctx.allowed)}


def write_provided(db, body, op, ctx):
    with transaction(db):
        return {"record": delivery.provide_tx(
            db, ctx.registry, _id(body.get("id")), _id(body.get("confirmed_version")), body.get("values"),
            expected_version=body.get("expected_version"), actor=body.get("actor"), allowed=ctx.allowed)}


def write_provision_reverse(db, body, op, ctx):
    """id は文書でなく、打ち消す提供の記録の番号。"""
    with transaction(db):
        return {"record": delivery.reverse_provision_tx(
            db, ctx.registry, _id(body.get("id")), actor=body.get("actor"), allowed=ctx.allowed)}


def write_suggest(db, body, op, ctx):
    actor = body.get("actor")
    records.require_actor(db, actor)
    staff = (ctx.actor_context or {}).get("staff_id")
    if staff is not None and staff != actor:
        raise ValueError("actor_required")
    document_id = _document_id(db, body, ctx)
    row = documents.row(db, document_id)
    drafter = ctx.registry.document_drafters.get(row["kind"])
    code = getattr(drafter, "candidate_purpose", None)
    if not ctx.inference_runs or not code or not getattr(drafter, "candidates", None):
        return {"state": "unavailable"}
    schema = ctx.registry.document_schema(row["kind"], row["schema_version"])
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    qualification = schema.confirmation.qualification
    if (not any(schema.method(item) == "llm_candidate" for item in items)
            or qualification and qualification not in records.qualifications(db, actor)):
        return {"state": "unavailable"}
    return ctx.inference_runs.suggest(db, actor, row["patient_id"], code, document_id, ctx.allowed)
