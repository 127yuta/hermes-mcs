"""在宅文書の下書きの保存と、生成のときに固定した根拠の束縛（documents B02, #1104）。

文書1件は用途（種別・患者・訪問・期間・提供先）で決まり、下書きは項目の値と束縛を持つ。人が保存できるのは
rule でない項目だけで、rule の値は生成（homecare_document_pipeline）だけが置きかえる。規則の正本は
docs/specs/homecare-document-pipeline.md。例外と監査には ID・項目名・符号だけを入れ、値は入れない。
"""
import dataclasses
import json
import math
import time

import homecare_document_context as context
import homecare_links as links
import homecare_records as records
from homecare_document_context import ContextError, ContextRequest, EvidencePin, GenerationSession, Recipient
from homecare_document_contract import ContractError
from homecare_store import Conflict, audit
from mcs_util import positive

MAX_DRAFT_CHARS = 100_000
# 人の保存と生成を受け付ける状態。
EDITABLE = ("draft", "correcting")


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---- 束縛の保存形式 ----

def dump_binding(session, evidence):
    """束縛の保存形式。GenerationSession の全項目と、項目ごとの根拠（{項目: [[符号, 行ID], ...]}）。"""
    return _dumps({"session": dataclasses.asdict(session), "evidence": evidence})


def _known(cls, stored):
    """保存された値のうち、今の dataclass にある項目だけ。項目が増減しても前の束縛を読めるようにする。"""
    return {f.name: stored[f.name] for f in dataclasses.fields(cls) if f.name in stored}


def _is_evidence_map(stored):
    """項目ごとの根拠（{項目: [[符号, 行ID], ...]}）の形をしているか。"""
    return isinstance(stored, dict) and all(
        isinstance(refs, list) and all(
            isinstance(ref, list) and len(ref) == 2 and isinstance(ref[0], str) and positive(ref[1])
            for ref in refs) for refs in stored.values())


def load_binding(text):
    """保存した束縛を読む。壊れているもの、固定していない行を根拠に挙げるもの、入力 digest を計算し直して
    合わないものは使わない。"""
    try:
        stored = json.loads(text)
        evidence = stored["evidence"]
        values = _known(GenerationSession, stored["session"])
        values["period"] = None if values["period"] is None else tuple(values["period"])
        if values["recipient"] is not None:
            values["recipient"] = Recipient(**_known(Recipient, values["recipient"]))
        values["pins"] = tuple(EvidencePin(**_known(EvidencePin, pin)) for pin in values["pins"])
        session = GenerationSession(**values)
        pinned = {(pin.source, pin.row_id) for pin in session.pins}
        intact = (_is_evidence_map(evidence)
                  and all((code, row_id) in pinned for refs in evidence.values() for code, row_id in refs)
                  and context.input_digest(session) == session.input_digest)
    except (AttributeError, KeyError, TypeError, ValueError):
        intact = False
    if not intact:
        raise ContextError("invalid_binding")
    return session, evidence


# ---- 用途と項目 ----

def allowed_items(schema, recipient):
    """この文書が持てる項目。提供先があれば、その関係の組に挙げた項目だけになる（どちらもスキーマの順）。"""
    items = tuple(f.item for f in schema.fields)
    if recipient is None:
        return items
    provided = schema.provided_items(recipient.relation) or ()
    return tuple(item for item in items if item in provided)


def request_of(row):
    """文書の行が表す用途。"""
    recipient = None
    if row["recipient_organization_id"] is not None:
        recipient = Recipient(row["recipient_organization_id"], row["recipient_contact_id"], row["recipient_relation"])
    period = None if row["period_start"] is None else (row["period_start"], row["period_end"])
    return ContextRequest(patient_id=row["patient_id"], kind=row["kind"], version=row["schema_version"],
                          visit_id=row["visit_id"], period=period, recipient=recipient)


def _check_recipient(schema, recipient):
    if not schema.audiences:
        if recipient is not None:
            raise ContextError("unsupported_context", f"{schema.kind}: 提供先を取る文書でない")
        return
    if recipient is None:
        raise ContextError("recipient_required")
    if not recipient.relation:
        raise ContextError("recipient_relation_required")
    if schema.provided_items(recipient.relation) is None:
        raise ContextError("recipient_not_allowed")


def is_blank(value):
    """未記入として扱う値。偽と 0 は記入された値。"""
    return value is None or isinstance(value, str) and not value.strip() or isinstance(value, (list, tuple)) and not value


def clean_values(registry, row, values):
    """未記入を除き、記録した版のスキーマで型を確かめた値。必須の欠落は下書きでは問題にしない。"""
    cleaned = registry.document_contract.read_instance(
        row["kind"], row["schema_version"], {item: value for item, value in values.items() if not is_blank(value)},
        partial=True)
    try:
        _dumps(cleaned).encode("utf-8")
    except ValueError:  # 単独のサロゲートや桁の多すぎる整数。元の例外は値を持つので連ねない
        raise ContractError("invalid_instance", f"{row['kind']}: 保存できない値") from None
    return cleaned


def _draft_text(values):
    text = _dumps(values)
    if len(text) > MAX_DRAFT_CHARS:
        raise ContractError("document_too_large")
    return text


def _draft_values(row):
    return json.loads(row["draft_json"]) if row["draft_json"] is not None else {}


# ---- 書込み ----

def row(db, document_id):
    """文書の行。無ければ not_found。"""
    found = db.execute("SELECT * FROM documents WHERE document_id=?",
                       (document_id,)).fetchone() if positive(document_id) else None
    if found is None:
        raise ValueError("not_found")
    return found


def _require_transaction(db):
    if not db.in_transaction:
        raise RuntimeError("document write outside transaction")


def open_draft_tx(db, registry, request, *, actor, allowed=None, today=None):
    """用途の文書を開く。同じ用途の文書があればそれを返し、無ければ空の下書きを作る。"""
    _require_transaction(db)
    context.validate_request(db, registry.document_contract, request, actor=actor, allowed=allowed, today=today)
    schema = registry.document_schema(request.kind, request.version)
    _check_recipient(schema, request.recipient)
    start, end = request.period or (None, None)
    recipient = request.recipient
    organization_id, contact_id, relation = (
        (recipient.organization_id, recipient.contact_id, recipient.relation) if recipient else (None, None, ""))
    # 一意索引（documents_bound_subject・documents_draft_subject）と同じ条件で探す。スキーマの版は用途に入らない。
    bound = request.visit_id is not None or request.period is not None
    held = db.execute(
        "SELECT document_id FROM documents WHERE kind=? AND patient_id=? AND visit_id IS ? AND period_start IS ? "
        "AND period_end IS ? AND recipient_organization_id IS ? AND recipient_contact_id IS ? "
        "AND recipient_relation=? AND " + ("status<>'discarded'" if bound else "status='draft'"),
        (request.kind, request.patient_id, request.visit_id, start, end, organization_id, contact_id,
         relation)).fetchone()
    if held is not None:
        return get(db, registry, held["document_id"], allowed=allowed, today=today)
    now = time.time()
    document_id = db.execute(
        "INSERT INTO documents(patient_id,kind,schema_version,visit_id,period_start,period_end,"
        "recipient_organization_id,recipient_contact_id,recipient_relation,status,draft_json,created_by,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'draft','{}',?,?,?)",
        (request.patient_id, request.kind, request.version, request.visit_id, start, end, organization_id, contact_id,
         relation, actor, now, now)).lastrowid
    audit(db, actor, "document.create", document_id, None,
          {"patient_id": request.patient_id, "kind": request.kind, "schema_version": request.version,
           "visit_id": request.visit_id, "period": None if start is None else [start, end],
           "organization_id": organization_id, "contact_id": contact_id, "relation": relation})
    return get(db, registry, document_id, allowed=allowed, today=today)


def save_draft_tx(db, registry, document_id, values, *, expected_version, actor, allowed=None):
    """人の入力の保存。渡された項目だけを置きかえ、rule の項目は受け付けない。"""
    _require_transaction(db)
    records.require_actor(db, actor)
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    records.require_same_version(held, expected_version)
    if held["status"] not in EDITABLE:
        raise Conflict("document_not_editable")
    schema = registry.document_schema(held["kind"], held["schema_version"])
    if not isinstance(values, dict):
        raise records.InvalidFields(["values"])
    items = allowed_items(schema, request_of(held).recipient)
    for item in values:
        if schema.method(item) == "rule":
            raise ContractError("locked_item", item)
        if item not in items:
            raise ContractError("item_not_allowed", item)
    before = _draft_values(held)
    after = {item: value for item, value in before.items() if item not in values}
    after |= clean_values(registry, held, values)
    db.execute("UPDATE documents SET draft_json=?,version=version+1,updated_at=? WHERE document_id=?",
               (_draft_text(after), time.time(), document_id))
    audit(db, actor, "document.save", document_id, None,
          {"version": held["version"] + 1,
           "items": sorted(item for item in values if before.get(item) != after.get(item))})
    return get(db, registry, document_id, allowed=allowed)


def apply_generation_tx(db, registry, row, values, session, evidence, *, actor, now):
    """生成の終了が呼ぶ。rule の値をすべて作り直した値に替え、閉じた束縛を写して、その保存形式を返す。

    人が書いた項目は変えない。"""
    _require_transaction(db)
    schema = registry.document_schema(row["kind"], row["schema_version"])
    kept = {item: value for item, value in _draft_values(row).items() if schema.method(item) != "rule"}
    text = _draft_text(kept | values)
    binding = dump_binding(session, evidence)
    db.execute("UPDATE documents SET draft_json=?,binding_json=?,version=version+1,updated_at=? WHERE document_id=?",
               (text, binding, now, row["document_id"]))
    audit(db, actor, "document.generate", row["document_id"], None,
          {"session_id": session.session_id, "version": row["version"] + 1, "items": sorted(values),
           "pins": len(session.pins)})
    return binding


# ---- 読取り ----

def binding_problems(db, registry, row, *, actor=None, allowed=None, today=None):
    """下書きの束縛を今の台帳と照合した問題の符号。期限と閉じ済みは、終わった生成の束縛では問題にしない。

    actor は確かめる職員。渡さなければ、下書きを作った職員が退職していても問題にしない。
    作り手が無い（モジュールが無効）ときは根拠を読めないので、照合せずに drafter_unavailable とする。"""
    if row["binding_json"] is None:
        return []
    try:
        session, _evidence = load_binding(row["binding_json"])
    except ContextError as problem:
        return [problem.code]
    drafter = registry.document_drafters.get(row["kind"])
    if drafter is None:
        return ["drafter_unavailable"]
    probe = dataclasses.replace(session, closed_at=0.0, expires_at=math.inf,
                                actor_staff_id=session.actor_staff_id if actor is None else actor)
    problems = context.inspect_session(db, probe, drafter.sources, allowed=allowed, today=today)
    return [code for code in problems if actor is not None or code != "unknown_actor"]


def _summary(row):
    recipient = request_of(row).recipient
    return {"document_id": row["document_id"], "patient_id": row["patient_id"], "kind": row["kind"],
            "schema_version": row["schema_version"], "visit_id": row["visit_id"],
            "period": None if row["period_start"] is None else [row["period_start"], row["period_end"]],
            "recipient": None if recipient is None else dataclasses.asdict(recipient),
            "status": row["status"], "confirmed_version": row["confirmed_version"], "version": row["version"],
            "created_by": row["created_by"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "generated": row["binding_json"] is not None}


def _missing_items(row, schema, items, values):
    """確定までに要る未記入の項目（スキーマの順）。直せない状態の文書では空。"""
    if row["status"] not in EDITABLE:
        return []
    return [f.item for f in schema.fields if f.required and f.item in items and is_blank(values.get(f.item))]


def get(db, registry, document_id, *, allowed=None, today=None):
    """文書1件。下書きの値、未記入の必須項目、項目ごとの根拠、束縛の問題を含む。無効なモジュールの文書も読める。"""
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    schema = registry.document_contract.schema(held["kind"], held["schema_version"])
    problems = binding_problems(db, registry, held, allowed=allowed, today=today)
    evidence = {}
    if held["binding_json"] is not None and "invalid_binding" not in problems:
        evidence = load_binding(held["binding_json"])[1]
    items, values = allowed_items(schema, request_of(held).recipient), _draft_values(held)
    return {**_summary(held), "items": list(items), "values": values,
            "missing": _missing_items(held, schema, items, values), "evidence": evidence, "problems": problems}


def of_patient(db, patient_id, *, allowed=None):
    """患者の文書の一覧（新しい順）。値と根拠は1件を開いたときに読む。"""
    links.require_patient_scope(db, patient_id, allowed)
    return [_summary(found) for found in db.execute(
        "SELECT * FROM documents WHERE patient_id=? ORDER BY created_at DESC,document_id DESC", (patient_id,))]
