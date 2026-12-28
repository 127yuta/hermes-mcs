"""在宅文書の下書きの保存と束縛、確定版の読取りと digest（documents B02・B04, #1104・#1106）。

文書1件は用途（種別・患者・訪問・期間・提供先）で決まり、下書きは項目の値と束縛を持つ。人が保存できるのは
rule でない項目だけで、rule の値は生成（homecare_document_pipeline）だけが置きかえる。確定版は
homecare_document_lifecycle が足し、ここで読む。規則の正本は docs/specs/homecare-document-pipeline.md と
homecare-document-lifecycle.md。例外と監査には ID・項目名・符号だけを入れ、値は入れない。
"""
import dataclasses
import hashlib
import json
import math
import time

import homecare_adaptation_rules as adaptation_rules
import homecare_document_context as context
import homecare_links as links
import homecare_records as records
import homecare_settings
from homecare_document_context import ContextError, ContextRequest, EvidencePin, GenerationSession, Recipient
from homecare_document_contract import ContractError
from homecare_store import Conflict, audit, in_values
from mcs_util import positive

MAX_DRAFT_CHARS = 100_000
# 人の保存と生成を受け付ける状態。
EDITABLE = ("draft", "correcting")
# 使わなかった選択を人が保存し直した印。digest と None のどちらとも一致しないので、作り直すまで selection_changed になる。
RESAVED = "resaved"


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---- 束縛の保存形式 ----

def dump_binding(session, evidence, choices=None, unused=(), uncompared=(), style=None):
    """束縛の保存形式。GenerationSession の全項目と、項目ごとの根拠（{項目: [[符号, 行ID], ...]}）。

    choices は作り手が読んだ人の選択（{項目: 正準化した値の digest か None}）で、読んだときだけ持つ。
    unused はそのうち、人が確かめ直すまで使わないと作り手が決めた項目。uncompared は、生成の途中で人が変えた項目のうち、
    この束縛が固定した版と見比べたと言えないもの。人の書いた文面は束縛に複製しない。
    style は生成に使った表し方と規則の版（homecare_adaptation_rules.Style.stored）で、使ったときだけ持つ。"""
    stored = {"session": dataclasses.asdict(session), "evidence": evidence}
    if choices:
        stored["choices"] = choices
    if unused:
        stored["unused"] = sorted(unused)
    if uncompared:
        stored["uncompared"] = sorted(uncompared)
    if style:
        stored["style"] = style
    return _dumps(stored)


def binding_style(text):
    """束縛に記録した表し方。記録の無い束縛では None。形の壊れたものは invalid_binding。"""
    try:
        style = json.loads(text).get("style")
    except (AttributeError, TypeError, ValueError):
        raise ContextError("invalid_binding") from None
    if style is not None and not adaptation_rules.is_stored(style):
        raise ContextError("invalid_binding")
    return style


def binding_choices(text):
    """束縛に記録した人の選択（{項目: digest か None}）。記録の無い束縛では空。形の壊れたものは invalid_binding。"""
    try:
        choices = json.loads(text).get("choices", {})
    except (AttributeError, TypeError, ValueError):
        choices = None
    if not isinstance(choices, dict):
        raise ContextError("invalid_binding")
    return choices


def _binding_items(text, key):
    try:
        items = json.loads(text).get(key, [])
    except (AttributeError, TypeError, ValueError):
        return []
    return items if isinstance(items, list) and all(isinstance(item, str) for item in items) else []


def binding_unused(text):
    """束縛に記録した、使わなかった選択の項目。記録の無い束縛と形の壊れたものでは空。"""
    return _binding_items(text, "unused")


def _mark_saved(text, items):
    """人が items を保存した後の (束縛, 見比べ直した項目)。保存した項目は、この束縛が固定した版と見比べたものになる。

    見比べ直した項目は、使わなかった選択と、固定した版と見比べたと言えなかった選択のうち、保存したもの。
    使わなかった選択には保存し直した印を付ける。同じ値の保存は digest に現れないので、この印で次の生成が
    人の採り直しと分かる。"""
    unused, uncompared = binding_unused(text), _binding_items(text, "uncompared")
    again = [item for item in unused if item in items]
    reviewed = {*again, *(item for item in uncompared if item in items)}
    if not reviewed:
        return text, reviewed
    stored = json.loads(text)
    stored["choices"] = binding_choices(text) | dict.fromkeys(again, RESAVED)
    stored["unused"] = [item for item in unused if item not in again]
    stored["uncompared"] = [item for item in uncompared if item not in items]
    return _dumps(stored), reviewed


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


def compared(text, session, item, refs):
    """人が item を保存したときに見ていた版が、session の固定した版と同じと示せるか。text はその保存のときの束縛。

    refs の行（[符号, 行ID] の並び）がすべて同じ版で固定されているときだけ真。行か束縛が無ければ示せない。"""
    try:
        before, _ = load_binding(text)
        binding_choices(text)
    except ContextError:
        return False
    seen, now = ({(pin.source, pin.row_id): pin.version for pin in pins} for pins in (before.pins, session.pins))
    return bool(refs) and item not in _binding_items(text, "uncompared") and all(
        now.get(tuple(ref)) is not None and seen.get(tuple(ref)) == now[tuple(ref)] for ref in refs)


def _carry_saved(text, values, session, evidence, choices, unused):
    """生成の途中で人が保存した選択を、生成の束縛へ引き継ぐ。(choices, unused, uncompared) を返す。

    text は生成が置きかえる前の束縛、values は今の下書き。見比べた版が同じなら、使わなかった選択の採り直しに印を付ける。
    同じと示せなければ、変わった項目を uncompared に残し、人が保存し直すまで見比べた選択として扱わせない。
    根拠の行を持たない選択（載せない処方など）には見比べる版が無いので、uncompared に残さない。"""
    choices, unused, uncompared = dict(choices or {}), set(unused), set()
    for item, chosen in choices.items():
        if not compared(text, session, item, evidence.get(item)):
            if item in evidence and choice_digest(values.get(item)) != chosen:
                uncompared.add(item)
        elif item in unused and binding_choices(text).get(item) != chosen:
            choices[item] = RESAVED
            unused.discard(item)
    return choices, unused, uncompared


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


def chosen_value(value):
    """作り手が読む人の選択の正規形。未記入と既定（偽・空の並び）は同じ None にし、選んでいないのと区別しない。"""
    return None if is_blank(value) or value is False else value


def choice_digest(value):
    """束縛に残す人の選択。既定で正規化し（chosen_value）、選んだ値は正準化した JSON の digest にする。"""
    chosen = chosen_value(value)
    return None if chosen is None else hashlib.sha256(_dumps(chosen).encode("utf-8")).hexdigest()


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


def draft_values(row):
    """下書きの値。下書きを持たない文書では空。"""
    return json.loads(row["draft_json"]) if row["draft_json"] is not None else {}


# ---- 見出しと digest ----

# 見出しに出す事業所の設定。どの種別の書面にも同じものが入る。
OFFICE_SETTINGS = {"name": "core.office.name", "address": "core.office.address", "phone": "core.office.phone",
                   "fax": "core.office.fax"}


def office(db):
    office = {}
    for part, key in OFFICE_SETTINGS.items():
        stored = homecare_settings.stored_value(db, homecare_settings.CORE_SCHEMA, key)
        office[part] = stored.strip() if isinstance(stored, str) else ""
    return office


def header(db, registry, row):
    """保存済みの文書が指す用途から、今の見出しを読む。"""
    return _request_header(db, registry, request_of(row))


def _request_header(db, registry, request):
    """見出しに出す、今の台帳の表示名。患者の氏名・生年月日・性別・住所・電話、事業所の名前と連絡先、
    提供先の事業所・担当者の名前。性別が未登録なら「未登録」と出し、決め込まない。

    種別の作り手が見出しの関数（Drafter.header）を持てば、その値を drafter の下に足す。作り手が無い
    （モジュールが無効な）ときは、その分なしで返す。作成前から確定後まで、同じ用途と台帳から決める。"""
    patient = db.execute("SELECT name,birth_date,sex,postal_code,address,phone FROM patients WHERE patient_id=?",
                         (request.patient_id,)).fetchone()
    recipient = None
    if request.recipient is not None:
        organization = db.execute("SELECT name FROM organizations WHERE organization_id=?",
                                  (request.recipient.organization_id,)).fetchone()
        contact = db.execute("SELECT name,role FROM organization_contacts WHERE contact_id=?",
                             (request.recipient.contact_id,)).fetchone()
        recipient = {"organization": organization["name"], "contact": contact["name"] if contact else "",
                     "contact_role": contact["role"] if contact else ""}
    shown = {"patient": {"name": patient["name"], "birth_date": patient["birth_date"] or "",
                         "sex": records.SEX_LABELS[patient["sex"]], "postal_code": patient["postal_code"],
                         "address": patient["address"], "phone": patient["phone"]},
             "office": office(db), "recipient": recipient}
    drafter = registry.document_drafters.get(request.kind)
    own = getattr(drafter, "header", None)
    if own is not None:
        shown["drafter"] = own(db, request)
    return shown


def content_digest(row, values, header, binding, *, confirmed_version=None, reason=None):
    """文書の用途・確定版の番号・訂正の理由・見出し・値・束縛（保存した文字列そのもの）の digest。確定した人と時刻は含めない。"""
    if confirmed_version is None:
        confirmed_version = row["confirmed_version"] + (1 if row["status"] in EDITABLE else 0)
    if reason is None:
        reason = row["correction_reason"]
    recipient = None
    if row["recipient_organization_id"] is not None:
        recipient = [row["recipient_organization_id"], row["recipient_contact_id"], row["recipient_relation"]]
    purpose = {"document_id": row["document_id"], "patient_id": row["patient_id"], "kind": row["kind"],
               "schema_version": row["schema_version"], "visit_id": row["visit_id"],
               "period": None if row["period_start"] is None else [row["period_start"], row["period_end"]],
               "recipient": recipient, "confirmed_version": confirmed_version, "reason": reason}
    return hashlib.sha256(_dumps([purpose, header, values, binding]).encode("utf-8")).hexdigest()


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


def operable(db, registry, document_id, *, actor, allowed=None):
    """確定・訂正・取り下げ・出力・提供の記録に共通の最初の確認。(文書の行, スキーマ) を返す。"""
    _require_transaction(db)
    records.require_actor(db, actor)
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    return held, registry.document_schema(held["kind"], held["schema_version"])


def draft_schema(registry, request):
    """初稿の作成と事前表示で、同じ様式・提供先の組を確かめる。"""
    schema = registry.document_schema(request.kind, request.version)
    _check_recipient(schema, request.recipient)
    return schema


def preview_paper(db, registry, request, schema, items, values):
    """開示の点検が済んだ初稿から、紙面の項目だけを返す。文書番号や保存用の束縛は作らない。"""
    _draft_text(values)
    form = [entry for entry in schema.form(items) if entry["paper"] != "none"]
    return {"kind": request.kind, "schema_version": request.version, "patient_id": request.patient_id,
            "visit_id": request.visit_id, "recipient": dataclasses.asdict(request.recipient) if request.recipient else None,
            "status": "draft", "form": form, "header": _request_header(db, registry, request),
            "values": {f["item"]: values[f["item"]] for f in form if f["item"] in values}}


def open_draft_tx(db, registry, request, *, actor, allowed=None, today=None):
    """用途の文書を開く。同じ用途の文書があればそれを返し、無ければ空の下書きを作る。"""
    _require_transaction(db)
    context.validate_request(db, registry.document_contract, request, actor=actor, allowed=allowed, today=today)
    draft_schema(registry, request)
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


def manual_references(binding):
    """Recipient-specific sources chosen by hand. A generation cannot author or discard these references."""
    return json.loads(binding).get("manual", {}) if binding else {}


def _bind_manual(binding, references, pins):
    stored = json.loads(binding)
    session, evidence = load_binding(binding)
    old = manual_references(binding)
    for field, refs in old.items():
        evidence[field] = [ref for ref in evidence.get(field, ()) if ref not in refs]
        if not evidence[field]:
            del evidence[field]
    for field, refs in references.items():
        evidence.setdefault(field, []).extend(refs)
    previous = {tuple(ref) for refs in old.values() for ref in refs}
    wanted = {tuple(ref) for refs in references.values() for ref in refs}
    kept = [p for p in session.pins if (p.source, p.row_id) not in previous | wanted]
    kept.extend(p for p in pins if (p.source, p.row_id) in wanted)
    session = dataclasses.replace(session, pins=tuple(kept))
    session = dataclasses.replace(session, input_digest=context.input_digest(session))
    stored.update(session=dataclasses.asdict(session), evidence=evidence, manual=references)
    result = _dumps(stored)
    load_binding(result)
    return result


def pin_manual_tx(db, registry, document_id, item, source, row_id, *, actor, allowed=None):
    """Bind an adopted range in the transaction which saved the field, preserving the generated rule digest."""
    _require_transaction(db)
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    schema = registry.document_schema(held["kind"], held["schema_version"])
    drafter = registry.document_drafters[held["kind"]]
    if (held["status"] not in EDITABLE or schema.method(item) != "manual" or source not in drafter.sources
            or not draft_values(held).get(item) or not held["binding_json"]):
        raise ContextError("invalid_binding")
    session, _ = load_binding(held["binding_json"])
    probe = dataclasses.replace(session, closed_at=0.0, expires_at=math.inf, actor_staff_id=actor)
    probe = context.pin_evidence(db, probe, source, row_id, allowed=allowed)
    issues = context.inspect_session(db, probe, drafter.sources, allowed=allowed)
    if issues:
        raise ContextError(issues[0])
    refs = manual_references(held["binding_json"])
    refs.setdefault(item, []).append([source.code, row_id])
    binding = _bind_manual(held["binding_json"], refs, probe.pins)
    db.execute("UPDATE documents SET binding_json=? WHERE document_id=?", (binding, document_id))


def _manual_reader(drafter, refs):
    codes = {code for items in refs.values() for code, _ in items}
    return next((source for source in drafter.sources
                 if source.code in codes and hasattr(source, "review_adoptions")), None)


def save_draft_tx(db, registry, document_id, values, *, expected_version, actor, allowed=None, removed_hearing_uses=()):
    """人の入力の保存。渡された項目だけを置きかえ、rule の項目は受け付けない。

    前の生成が使わなかった選択は、同じ値を保存しても採り直しとして扱う（作り直すまで selection_changed）。
    監査では、値が変わった項目を items、見比べ直して同じ値で保存した項目（_mark_saved）を resaved に分けて残す。"""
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
    held_by = {f.item: f.qualification for f in schema.fields}
    for item in values:
        method = schema.method(item)
        if method == "rule":
            raise ContractError("locked_item", item)
        if item not in items:
            raise ContractError("item_not_allowed", item)
        # 資格を宣言した人の項目と、推論の候補（文書の確定の資格）は、その資格を持つ職員だけが保存・解除できる。
        required = held_by.get(item) or (schema.confirmation.qualification if method == "llm_candidate" else "")
        if required and required not in records.qualifications(db, actor):
            raise ValueError("not_qualified")
    before = draft_values(held)
    after = {item: value for item, value in before.items() if item not in values}
    after |= clean_values(registry, held, values)
    binding, reviewed = _mark_saved(held["binding_json"], values)
    refs = manual_references(binding)
    reader = _manual_reader(registry.document_drafters[held["kind"]], refs) if refs else None
    review = reader.review_adoptions(db, held, refs, before, after, removed_hearing_uses, values) if reader else {}
    removed = review.get("removed_hearing_uses", ())
    if removed_hearing_uses and not removed:
        raise Conflict("version_conflict")
    if removed or any(not after.get(key) for key in refs):
        kept = {k: [ref for ref in entries if ref[1] not in removed or ref[0] != reader.code]
                for k, entries in refs.items() if after.get(k)}
        binding = _bind_manual(binding, {k: v for k, v in kept.items() if v}, load_binding(binding)[0].pins)
    db.execute("UPDATE documents SET draft_json=?,binding_json=?,version=version+1,updated_at=? WHERE document_id=?",
               (_draft_text(after), binding, time.time(), document_id))
    changed = sorted(item for item in values if before.get(item) != after.get(item))
    event = {"version": held["version"] + 1, "items": changed, **review}
    resaved = sorted(reviewed.difference(changed))
    if resaved:
        event["resaved"] = resaved
    audit(db, actor, "document.save", document_id, None, event)
    return get(db, registry, document_id, allowed=allowed)


def apply_generation_tx(db, registry, row, values, session, evidence, *, actor, now, choices=None, unused=(),
                        style=None):
    """生成の終了が呼ぶ。rule の値をすべて作り直した値に替え、閉じた束縛を写して、その保存形式を返す。

    人が書いた項目は変えない。choices は開始のときに作り手が読んだ人の選択、unused はそのうち使わなかった項目、style は開始のときに
    固定した表し方で、束縛に残す。
    生成の途中で人が保存した項目は、同じ版の行と見比べたものに限り、見比べた選択として引き継ぐ（_carry_saved）。"""
    _require_transaction(db)
    schema = registry.document_schema(row["kind"], row["schema_version"])
    drafted = draft_values(row)
    kept = {item: value for item, value in drafted.items() if schema.method(item) != "rule"}
    text = _draft_text(kept | values)
    binding = dump_binding(session, evidence,
                           *_carry_saved(row["binding_json"], drafted, session, evidence, choices, unused), style=style)
    if refs := manual_references(row["binding_json"]):
        binding = _bind_manual(binding, refs, load_binding(row["binding_json"])[0].pins)
    db.execute("UPDATE documents SET draft_json=?,binding_json=?,version=version+1,updated_at=? WHERE document_id=?",
               (text, binding, now, row["document_id"]))
    audit(db, actor, "document.generate", row["document_id"], None,
          {"session_id": session.session_id, "version": row["version"] + 1, "items": sorted(values),
           "pins": len(session.pins)})
    return binding


# ---- 読取り ----

def binding_problems(db, registry, row, *, actor=None, allowed=None, today=None, values=None, observations=None):
    """下書きの束縛を今の台帳と照合した問題の符号。期限と閉じ済みは、終わった生成の束縛では問題にしない。

    row は kind と binding_json を持つ文書の行。
    actor は確かめる職員。渡さなければ、下書きを作った職員が退職していても問題にしない。
    values は見せている値（下書きか確定版）。作り手が読んだ人の選択と違えば selection_changed とする。
    作り手が無い（モジュールが無効）ときは根拠を読めないので、照合せずに drafter_unavailable とする。"""
    return _binding_review(db, registry, row, actor=actor, allowed=allowed, today=today,
                           values=values, observations=observations, drafting=True)[0]


# The document's permission to disclose its saved values can change independently of the versioned pins.
DISCLOSURE = "core.disclosure"


def _binding_review(db, registry, row, *, actor=None, allowed=None, today=None, values=None, observations=None,
                    drafting=False):
    """(問題の符号, 変わった根拠)。drafting は、まだ確定していない下書きの束縛のとき真にする。

    使った表し方が停止・失効したか、作った職員に当たらなくなったことは、下書きでだけ adaptation_changed にする。確定版は、その時の表し方のまま正しい。"""
    if row["binding_json"] is None:
        return [], []
    try:
        session, _evidence = load_binding(row["binding_json"])
    except ContextError as problem:
        return [problem.code], None
    try:
        choices = binding_choices(row["binding_json"])
        style = binding_style(row["binding_json"])
    except ContextError as problem:
        return [problem.code], None
    drafter = registry.document_drafters.get(row["kind"])
    if drafter is None:
        return ["drafter_unavailable"], None
    changed = []
    probe = dataclasses.replace(session, closed_at=0.0, expires_at=math.inf,
                                actor_staff_id=session.actor_staff_id if actor is None else actor)
    problems = [code for code in context.inspect_session(db, probe, drafter.sources, allowed=allowed, today=today,
                                                         observations=observations, changed=changed)
                if actor is not None or code != "unknown_actor"]
    check = getattr(drafter, "can_share", None)
    if values is not None and check and not check(db, session, values, generating=False):
        if "evidence_missing" not in problems:
            problems.append("evidence_missing")
        changed.append([DISCLOSURE, row["document_id"]])
    if drafting and values is not None and (refs := manual_references(row["binding_json"])):
        reader = _manual_reader(drafter, refs)
        if reader and (unresolved := reader.unresolved_adoptions(db, row, refs, values)):
            if "evidence_corrected" not in problems:
                problems.append("evidence_corrected")
            changed.extend(ref for ref in unresolved if ref not in changed)
    if values is not None and any(choice_digest(values.get(item)) != chosen for item, chosen in choices.items()):
        problems.append("selection_changed")
    if drafting and style is not None and not adaptation_rules.still_applies(
            db, registry, style, session.actor_staff_id):
        problems.append("adaptation_changed")
    return problems, sorted(changed)


def changed_evidence(db, registry, row, *, allowed=None):
    """今の台帳と違う根拠の行 [[符号, 行ID], ...]（その順に並べる）。束縛を持たない文書では空。

    作り手が無い（モジュールが無効）ときと、束縛が使えないときは確かめられないので None。読めなくなった根拠
    （部屋の結びつきや範囲が変わった投稿）と、作り手が読めない符号の根拠は、変わったものに入れる。"""
    if row["binding_json"] is None:
        return []
    drafter = registry.document_drafters.get(row["kind"])
    if drafter is None:
        return None
    try:
        session, _evidence = load_binding(row["binding_json"])
    except ContextError:
        return None
    return sorted([pin.source, pin.row_id] for pin, seen, state, _error in context.observe_pins(
        db, session, drafter.sources, allowed=allowed)
        if state != context.PIN_UNCHANGED or (seen is not None and seen.patient_id != session.patient_id))


def _summary(row, generated):
    """文書の要約。generated は、見せる値（下書きか、確定した文書では最新の確定版）が生成の束縛を持つかどうか。"""
    recipient = request_of(row).recipient
    return {"document_id": row["document_id"], "patient_id": row["patient_id"], "kind": row["kind"],
            "schema_version": row["schema_version"], "visit_id": row["visit_id"],
            "period": None if row["period_start"] is None else [row["period_start"], row["period_end"]],
            "recipient": None if recipient is None else dataclasses.asdict(recipient),
            "status": row["status"], "confirmed_version": row["confirmed_version"], "version": row["version"],
            "created_by": row["created_by"], "created_at": row["created_at"], "updated_at": row["updated_at"],
            "generated": generated}


def missing_items(row, schema, items, values):
    """確定までに要る未記入の項目（スキーマの順）。直せない状態の文書では空。"""
    if row["status"] not in EDITABLE:
        return []
    return [f.item for f in schema.fields if f.required and f.item in items and is_blank(values.get(f.item))]


def _evidence(row, problems):
    if row["binding_json"] is None or "invalid_binding" in problems:
        return {}
    return load_binding(row["binding_json"])[1]


def _adaptations(registry, row, problems):
    """生成に使った表し方。使っていない文書では欄ごと足さず、標準の生成と同じ応答にする。"""
    if row["binding_json"] is None or "invalid_binding" in problems:
        return {}
    style = binding_style(row["binding_json"])
    return {} if style is None else {"adaptations": adaptation_rules.described(registry, style)}


def _as_confirmed(row, found):
    """文書の行に、確定版 found の番号・様式の版・束縛を当てた写し。"""
    return {**dict(row), "confirmed_version": found["confirmed_version"], "schema_version": found["schema_version"],
            "binding_json": found["binding_json"]}


def verified_values(version, *, document=None):
    """確定時の用途、見出し、値、束縛を照合する。文書の用途を結合して読んだ場合はその行だけで足りる。"""
    try:
        purpose = version if document is None else _as_confirmed(document, version)
        values = json.loads(version["values_json"])
        intact = version["digest"] == content_digest(
            purpose, values, json.loads(version["header_json"]), version["binding_json"],
            confirmed_version=version["confirmed_version"], reason=version["reason"])
    except ValueError:
        intact = False
    if not intact:
        raise ContextError("version_altered")
    return values


def confirmed_row(db, row, number):
    """文書の確定版の行。無ければ None。digest を計算し直し、合わない行は読ませない（version_altered）。"""
    found = db.execute("SELECT * FROM document_versions WHERE document_id=? AND confirmed_version=?",
                       (row["document_id"], number)).fetchone() if positive(number) else None
    if found is not None:
        verified_values(found, document=row)
    return found


def confirmed_values_reader(rows, document_ids):
    """患者の範囲を絞った文書の確定版をまとめて読み、呼出元の順序と時間制限に従って1通ずつ照合する。"""
    ids = [key for key in document_ids if positive(key)]
    versions = {}
    if ids:
        marks, args = in_values(ids)
        # 用途は文書、様式の版と束縛は確定版から取る（単独の読取りの _as_confirmed と同じ）。
        batch = rows(
            "SELECT d.patient_id,d.kind,d.visit_id,d.period_start,d.period_end,d.recipient_organization_id,"
            "d.recipient_contact_id,d.recipient_relation,v.document_id,v.confirmed_version,v.schema_version,"
            "v.values_json,v.header_json,v.binding_json,v.digest,v.reason "
            "FROM documents d JOIN document_versions v USING(document_id,confirmed_version) "
            f"WHERE d.status='confirmed' AND d.document_id IN ({marks})", args)
        versions = {(row["document_id"], row["patient_id"]): row for row in batch}

    def read(document_id, patient_id):
        version = versions.get((document_id, patient_id))
        if version is None or not positive(version["confirmed_version"]):
            raise ContextError("version_altered")
        return verified_values(version)

    return read


def latest_row(db, row):
    """最新の確定版の行。一度も確定していなければ None。文書の行が指す確定版が無ければ、書き換えとして拒む。"""
    found = confirmed_row(db, row, row["confirmed_version"])
    if found is None and row["confirmed_version"]:
        raise ContextError("version_altered")
    return found


def _confirmation(found):
    """確定版の要約。値と見出しは含めない。"""
    return {key: found[key] for key in ("confirmed_version", "digest", "confirmed_by", "confirmed_at", "reason")}


def version(db, registry, document_id, confirmed_version=None, *, allowed=None, today=None, observations=None):
    """確定版1件。番号を省くと最新。値と見出しは確定のときのまま、problems だけを今の台帳と照合する。"""
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    found = latest_row(db, held) if confirmed_version is None else confirmed_row(db, held, confirmed_version)
    if found is None:
        raise ValueError("not_found")
    shown = _as_confirmed(held, found)
    schema = registry.document_contract.schema(shown["kind"], shown["schema_version"])
    values = json.loads(found["values_json"])
    problems, changed = _binding_review(db, registry, shown, allowed=allowed, today=today, values=values,
                                         observations=observations)
    items = allowed_items(schema, request_of(shown).recipient)
    return {**_summary(shown, shown["binding_json"] is not None), **_confirmation(found),
            "current": found["confirmed_version"] == held["confirmed_version"],
            "items": list(items), "form": schema.form(items), "values": values,
            "header": json.loads(found["header_json"]), "evidence": _evidence(shown, problems), "problems": problems,
            "changed": changed, **_adaptations(registry, shown, problems)}


def versions(db, document_id, *, allowed=None):
    """確定版の一覧（新しい順）。値は1件を開いたときに読む。"""
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    numbers = [found["confirmed_version"] for found in db.execute(
        "SELECT confirmed_version FROM document_versions WHERE document_id=? ORDER BY confirmed_version DESC",
        (document_id,))]
    return [{**_confirmation(confirmed_row(db, held, number)), "current": number == held["confirmed_version"]}
            for number in numbers]


def get(db, registry, document_id, *, allowed=None, today=None, observations=None):
    """文書1件。確定した文書では最新の確定版、それ以外では下書きの値・見出し・根拠・束縛の問題を返す。

    digest は確定に渡す値で、確定した文書では確定版の値、取り下げた文書では None。無効なモジュールの文書も読める。"""
    held = row(db, document_id)
    links.require_patient_scope(db, held["patient_id"], allowed)
    latest = latest_row(db, held)
    if held["status"] == "confirmed":
        shown, values = _as_confirmed(held, latest), json.loads(latest["values_json"])
        shown_header, digest = json.loads(latest["header_json"]), latest["digest"]
    else:
        shown, values, shown_header = held, draft_values(held), header(db, registry, held)
        digest = (None if held["status"] == "discarded"
                  else content_digest(held, values, shown_header, held["binding_json"]))
    schema = registry.document_contract.schema(shown["kind"], shown["schema_version"])
    problems, changed = _binding_review(db, registry, shown, allowed=allowed, today=today, values=values,
                                         observations=observations, drafting=held["status"] in EDITABLE)
    items = allowed_items(schema, request_of(shown).recipient)
    return {**_summary(shown, shown["binding_json"] is not None), "items": list(items), "form": schema.form(items),
            "values": values,
            "missing": missing_items(held, schema, items, values), "evidence": _evidence(shown, problems),
            "problems": problems, "changed": changed, **_adaptations(registry, shown, problems),
            "header": shown_header, "digest": digest,
            "confirmed": None if latest is None else _confirmation(latest),
            "correction_reason": held["correction_reason"]}


def of_patient(db, patient_id, *, allowed=None):
    """患者の文書の一覧（新しい順）。訪問の文書には訪問日と訪問の作成時刻を添え、値と根拠は1件を開いたときに読む。"""
    links.require_patient_scope(db, patient_id, allowed)
    # 確定した文書の束縛は、文書の行でなく最新の確定版が持つ。
    return [{**_summary(found, bool(found["generated"])), "visit_date": found["visit_date"],
             "visit_created_at": found["visit_created_at"]} for found in db.execute(
        "SELECT d.*,COALESCE(d.binding_json,v.binding_json) IS NOT NULL AS generated,"
        "vi.visit_date,vi.created_at AS visit_created_at FROM documents d "
        "LEFT JOIN document_versions v ON d.status='confirmed' AND v.document_id=d.document_id "
        "AND v.confirmed_version=d.confirmed_version "
        "LEFT JOIN visits vi ON vi.visit_id=d.visit_id AND vi.patient_id=d.patient_id WHERE d.patient_id=? "
        "ORDER BY d.created_at DESC,d.document_id DESC", (patient_id,))]
