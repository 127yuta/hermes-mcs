"""在宅文書の確定・訂正・取り下げ（documents B04, #1106）。

確定は、画面が見た下書きの版と digest を今の台帳と照合してから、確定版を1行足す。確定版は直さず、訂正は
最新の確定版を下書きへ写して次の版として確定する。どの操作も呼出し側の transaction の中で動き、監査を書けなければ
全体が取り消される。規則の正本は docs/specs/homecare-document-lifecycle.md。
例外と監査には ID・版・digest・項目名・符号だけを入れ、項目の値・氏名・訂正の理由は入れない。
"""
import time
from dataclasses import replace

import homecare_auth
import homecare_document_context as context
import homecare_document_feedback as feedback
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_records as records
import homecare_states as states
from homecare_document_context import ContextError
from homecare_document_contract import ContractError
from homecare_store import Conflict, audit
from mcs_util import canonical


def _update(db, row, now, **columns):
    """文書の行の列を書きかえ、版を1つ進める。状態と下書きの組は表の CHECK が見るので、1回の UPDATE で変える。"""
    assigned = "".join(f"{column}=?," for column in columns)
    db.execute(f"UPDATE documents SET {assigned}version=version+1,updated_at=? WHERE document_id=?",
               (*columns.values(), now, row["document_id"]))


def _audit_status(db, actor, kind, row, status):
    audit(db, actor, kind, row["document_id"], {"status": row["status"]},
          {"status": status, "version": row["version"] + 1})


# ---- 確定 ----

def _require_confirmer(db, schema, row, actor):
    """種別が宣言した資格と、その患者のケアチームで今就いている役割を確かめる。宣言が無ければ誰でも通る。"""
    qualification, role = schema.confirmation.qualification, schema.confirmation.role
    if not qualification and not role:
        return
    homecare_auth.require_level("clinical_confirm")
    if qualification and qualification not in records.qualifications(db, actor):
        raise ValueError("not_qualified")
    if role and not db.execute(
            "SELECT 1 FROM care_team WHERE patient_id=? AND staff_id=? AND role=? AND ended_at IS NULL",
            (row["patient_id"], actor, role)).fetchone():
        raise ValueError("not_qualified")


def _is_resent(latest, expected_version, expected_digest, actor):
    """最新の確定版が、同じ人・同じ下書きの版・同じ digest でできているか。"""
    return (latest is not None and type(expected_version) is int
            and (latest["draft_version"], latest["digest"], latest["confirmed_by"])
            == (expected_version, expected_digest, actor))


def _require_binding(db, registry, schema, row, values, *, actor, allowed, today):
    """下書きの束縛が台帳と合い、rule の値がその束縛の出力であること。"""
    problems = documents.binding_problems(db, registry, row, actor=actor, allowed=allowed, today=today, values=values)
    if problems:
        raise ContextError(problems[0])
    rules = {f.item for f in schema.fields if schema.method(f.item) == "rule"}
    generated = {item: value for item, value in values.items() if item in rules}
    if row["binding_json"] is None:
        if generated:
            raise ContextError("invalid_binding")
        return
    session, _evidence = documents.load_binding(row["binding_json"])
    if context.digest_output(generated) != session.output_digest:
        raise ContextError("invalid_binding")


def _require_complete(registry, schema, row, values):
    """この文書が持てる項目だけで、様式の版の型に合い、必須が埋まっていること。"""
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    if any(item not in items for item in values):
        raise ContractError("item_not_allowed")
    if documents.clean_values(registry, row, values) != values:
        raise ContractError("invalid_instance")
    missing = documents.missing_items(row, schema, items, values)
    if missing:
        raise ContractError("document_incomplete", "、".join(missing))


def confirm_tx(db, registry, document_id, *, expected_version, expected_digest, actor, allowed=None, today=None,
               expected_notice=None):
    """下書きを確定し、確定版と候補の扱いの記録を足す。同じ確定の再送は、何も書かずに今の文書を返す。"""
    row, schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    _require_confirmer(db, schema, row, actor)
    if _is_resent(documents.latest_row(db, row), expected_version, expected_digest, actor):
        return documents.get(db, registry, document_id, allowed=allowed, today=today)
    records.require_same_version(row, expected_version)
    if not states.allows(states.DOCUMENT, row["status"], "confirmed"):
        raise Conflict("document_not_editable")
    values, header = documents.draft_values(row), documents.header(db, registry, row)
    number = row["confirmed_version"] + 1
    digest = documents.content_digest(row, values, header, row["binding_json"],
                                      confirmed_version=number, reason=row["correction_reason"])
    if digest != expected_digest:
        raise Conflict("version_conflict")
    context.validate_request(db, registry.document_contract, documents.request_of(row), actor=actor, allowed=allowed,
                             today=today)
    _require_binding(db, registry, schema, row, values, actor=actor, allowed=allowed, today=today)
    _require_complete(registry, schema, row, values)
    # 作り手が明示確認を求めたときだけ、この文書の宛先・内容・根拠を見た回答を受け取る。
    if (header.get("drafter") or {}).get("confirmation_notice") and expected_notice != digest:
        raise ContractError("check_required")
    now = time.time()
    db.execute("INSERT INTO document_versions(document_id,confirmed_version,schema_version,values_json,header_json,"
               "binding_json,digest,draft_version,reason,confirmed_by,confirmed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (document_id, number, row["schema_version"], row["draft_json"], canonical(header).decode("utf-8"),
                row["binding_json"], digest, row["version"], row["correction_reason"], actor, now))
    feedback.record_tx(db, registry, schema, row, number, values, actor=actor, now=now,
                       retention=pipeline.SESSION_RETENTION)
    _update(db, row, now, status="confirmed", draft_json=None, binding_json=None, correction_reason="",
            confirmed_version=number)
    audit(db, actor, "document.confirm", document_id,
          {"status": row["status"], "confirmed_version": row["confirmed_version"]},
          {"status": "confirmed", "confirmed_version": number, "version": row["version"] + 1, "digest": digest})
    return documents.get(db, registry, document_id, allowed=allowed, today=today)


# ---- 訂正と取り下げ ----

def start_correction_tx(db, registry, document_id, reason, *, expected_version, actor, allowed=None, today=None):
    """訂正を始める。最新の確定版の値と束縛を下書きへ写し、確定版は残す。その文書で動いている生成は無効にする。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if not states.allows(states.DOCUMENT, row["status"], "correcting"):
        raise Conflict("not_confirmed")
    # 確定と同じ用途の検査。担当の交代などで今の提供先でなくなった文書は、訂正を始めても確定できないので始めない。
    context.validate_request(db, registry.document_contract, documents.request_of(row), actor=actor, allowed=allowed,
                             today=today)
    bad = []
    reason = records.text_field({"reason": reason}, bad, "reason", 200, required=True)
    if bad:
        raise records.InvalidFields(bad)
    latest, now = documents.latest_row(db, row), time.time()
    pipeline.retire_running_tx(db, document_id, now)
    _update(db, row, now, status="correcting", draft_json=latest["values_json"],
            binding_json=latest["binding_json"], correction_reason=reason)
    _audit_status(db, actor, "document.correct", row, "correcting")
    return documents.get(db, registry, document_id, allowed=allowed, today=today)


def retarget_draft_tx(db, registry, document_id, contact_id, *, expected_version, actor, allowed=None, today=None):
    """まだ確定していない下書きの担当者を、同じ事業所・関係の今の担当者に替える（担当の交代）。

    人が書いた項目は残し、束縛を外して根拠を作り直させる。新しい宛先は今の結びつきで確かめる。その文書で動いている
    生成は無効にする。版を1つ進め、監査には担当者の番号だけを残す。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if row["status"] != "draft":
        raise Conflict("document_not_editable")
    if documents.manual_references(row["binding_json"]):
        raise Conflict("version_conflict")
    request = documents.request_of(row)
    if request.recipient is None:
        raise ContextError("invalid_context", "recipient")
    target = replace(request, recipient=replace(request.recipient, contact_id=contact_id))
    context.validate_request(db, registry.document_contract, target, actor=actor, allowed=allowed, today=today)
    now = time.time()
    pipeline.retire_running_tx(db, document_id, now)
    _update(db, row, now, recipient_contact_id=contact_id, binding_json=None)
    audit(db, actor, "document.retarget", document_id, {"contact_id": row["recipient_contact_id"]},
          {"contact_id": contact_id, "version": row["version"] + 1})
    return documents.get(db, registry, document_id, allowed=allowed, today=today)


def cancel_correction_tx(db, registry, document_id, *, expected_version, actor, allowed=None, today=None):
    """訂正をやめる。訂正の下書きを捨てて確定へ戻し、確定版は増やさない。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if row["status"] != "correcting":  # 遷移表では draft も confirmed へ進めるので、表には尋ねない
        raise Conflict("not_correcting")
    _update(db, row, time.time(), status="confirmed", draft_json=None, binding_json=None, correction_reason="")
    _audit_status(db, actor, "document.correct_cancel", row, "confirmed")
    return documents.get(db, registry, document_id, allowed=allowed, today=today)


def discard_tx(db, registry, document_id, *, expected_version, actor, allowed=None, today=None):
    """一度も確定していない下書きを取り下げる。値と束縛は消さずに残す。"""
    row, _schema = documents.operable(db, registry, document_id, actor=actor, allowed=allowed)
    records.require_same_version(row, expected_version)
    if not states.allows(states.DOCUMENT, row["status"], "discarded"):
        raise Conflict("already_confirmed" if row["confirmed_version"] else "document_not_editable")
    _update(db, row, time.time(), status="discarded")
    _audit_status(db, actor, "document.withdraw", row, "discarded")
    return documents.get(db, registry, document_id, allowed=allowed, today=today)
