"""文書の表し方の改善候補の集約と、人による承認・見送り（documents D03, #1113）。

確定の記録（homecare_document_feedback）のうち文体・書式だけの修正を、範囲・文書の種別・設定の key・値で集約する。
承認しても候補の状態が変わるだけで、文書の生成に効かせるには別の適用の操作が要る（homecare_adaptation_rules）。表・監査・例外・応答に文面と患者を入れない。
規則の正本は docs/specs/homecare-document-feedback.md。
"""
from collections import defaultdict
import json
import time

import homecare_document_contract as contract
import homecare_document_feedback as feedback
import homecare_records as records
import homecare_settings as settings
import homecare_states as states
from homecare_store import Conflict, audit

COLLECT_KEY = "core.documents.collect_adaptations"
# どちらも所有者の決定を待つ間の控えめな値。
MIN_PATIENTS = 3
RETENTION = 90 * 24 * 3600  # 候補の期限、見送った値を出さない期間、根拠にする修正の新しさ
MIN_STAFF = 2               # 資格・事業所の範囲では、1人の癖を全体の候補にしない
REASON_LIMIT = 200
_TYPES = ("bool", "int", "number", "enum")
_FIELDS = {"label", "type", "default", "documents", "level", "observe"}


# ---- 許可リスト ----

def _refuse_malformed(module, key, declared):
    """1件の宣言の形を確かめる。自由文の型と、自分の職種でない文書は許さない。"""
    where = f"{module.name} declares an invalid document adaptation: {key}"
    if (not contract.is_qualified_name(key) or not key.startswith(module.name + ".") or not isinstance(declared, dict)
            or not _FIELDS <= set(declared) <= _FIELDS | {"enum", "min", "max", "items"} or declared["type"] not in _TYPES):
        raise ValueError(where)
    kinds, choices = declared["documents"], declared.get("enum")
    if (not isinstance(declared["label"], str) or not declared["label"].strip() or not callable(declared["observe"])
            or declared["level"] not in (feedback.STYLE, feedback.FORMAT) or not isinstance(kinds, tuple) or not kinds
            or not set(kinds) <= {schema.kind for schema in module.documents}
            or (declared["type"] == "enum") != (choices is not None)):
        raise ValueError(where)
    items = declared.get("items")
    if items is not None and (not isinstance(items, tuple) or not items or not set(items) <= {
            entry.item for schema in module.documents if schema.kind in kinds for entry in schema.fields}):
        raise ValueError(where)
    if choices is not None and (not isinstance(choices, dict) or len(choices) < 2 or any(
            not isinstance(text, str) or not text.strip() for pair in choices.items() for text in pair)):
        raise ValueError(where)
    try:
        settings.validate(declared, declared["default"])
    except (TypeError, ValueError):
        raise ValueError(where) from None


def declarations(registry):
    """有効なモジュールが api.DOCUMENT_ADAPTATIONS に宣言した表し方（key → 宣言）。形の違う宣言は ValueError。

    宣言は設定と同じ label・type・default・min・max に、enum（値 → 表示名）、documents（文書の種別の組）、
    level（L0 か L1）、observe を加えたもの。items（項目の組）があれば、その項目の修正だけを根拠にする。
    observe は確定した文面を受け取り、その文面の表し方の値を返す。
    決められなければ None を返す。書込み transaction の中で呼ぶので、台帳・ファイル・通信に触れないこと。"""
    found = {}
    for module in registry.modules:
        declared = getattr(module.api, "DOCUMENT_ADAPTATIONS", None)
        if declared is None:
            continue
        if not isinstance(declared, dict):
            raise ValueError(f"{module.name} requires a dict of document adaptations")
        for key, entry in declared.items():
            _refuse_malformed(module, key, entry)
            found[key] = entry
    return found


def _observed(declared, text):
    """文面の表し方の値。読めない・例外・型や範囲の合わない値は None で、根拠に数えない。"""
    try:
        value = declared["observe"](text)
        settings.validate(declared, value)
        return value
    except Exception:
        return None


# ---- 集約 ----

def require_manager(db, *, admin, resident):
    """候補を作る・決める権限。設定の書込みと同じく、呼出し側がサーバーで求めた値だけを受け取る。"""
    if not db.in_transaction:
        raise RuntimeError("document adaptation write outside transaction")
    if not admin:
        raise ValueError("admin_required")
    if not resident:
        raise ValueError("resident_required")


def _transition(db, row, actor, target, now, *, expires_at, reason=None):
    """状態を変えて監査に残す。人が決めたときだけ理由を持つ。"""
    decided = (actor, now) if reason is not None else (None, None)
    db.execute("UPDATE document_adaptation_proposals SET status=?,expires_at=?,decided_by=?,decided_at=?,"
               "version=version+1,updated_at=? WHERE proposal_id=?",
               (target, expires_at, *decided, now, row["proposal_id"]))
    verb = {"approved": "approve", "dismissed": "dismiss", "expired": "expire"}[target]
    audit(db, actor, f"document_adaptation.{verb}", row["proposal_id"],
          {"status": row["status"], "version": row["version"]},
          {"status": target, "version": row["version"] + 1, **({} if reason is None else {"reason": reason})})


def _events(db, since):
    """since より後に確定した、文体・書式だけの修正。同じ文書の同じ項目を後の版で直していれば、前の版は数えない。

    候補を作り直さない訂正は記録が増えないので、latest_json（最新の確定版の値）も返し、_grouped で比べる。"""
    return db.execute(
        "SELECT f.feedback_id,f.item,f.level,f.actor,d.patient_id,d.kind,v.values_json,"
        "latest.values_json AS latest_json FROM document_feedback f "
        "JOIN documents d USING(document_id) JOIN document_versions v USING(document_id,confirmed_version) "
        "JOIN document_versions latest ON latest.document_id=d.document_id AND latest.confirmed_version=d.confirmed_version "
        "JOIN staff s ON s.staff_id=f.actor AND s.active=1 "
        "WHERE f.outcome=? AND f.level IN (?,?) AND f.created_at>? AND NOT EXISTS (SELECT 1 FROM document_feedback later "
        "WHERE later.document_id=f.document_id AND later.item=f.item AND later.confirmed_version>f.confirmed_version) "
        "ORDER BY f.feedback_id", (feedback.EDITED, feedback.STYLE, feedback.FORMAT, since)).fetchall()


def scopes_of(db, staff_id):
    """この職員に当たる範囲の (範囲, 範囲の値)。資格は今持つもの。"""
    return [("staff", str(staff_id)), ("office", ""),
            *(("qualification", code) for code in records.qualifications(db, staff_id))]


def _grouped(db, declared, since):
    """(範囲, 範囲の値, 種別, key) → {値の JSON: [(記録の番号, 患者, 職員)]}。"""
    groups = defaultdict(lambda: defaultdict(list))
    held = {}
    for event in _events(db, since):
        text = json.loads(event["values_json"]).get(event["item"])
        if json.loads(event["latest_json"]).get(event["item"]) != text:
            continue  # 訂正で置き換わった文面は、今の書き方の根拠にならない
        actor = event["actor"]
        if actor not in held:
            held[actor] = scopes_of(db, actor)
        for key, entry in declared.items():
            if event["kind"] not in entry["documents"] or event["level"] != entry["level"] or (
                    entry.get("items") is not None and event["item"] not in entry["items"]):
                continue
            value = _observed(entry, text)
            if value is None:
                continue
            for scope in held[actor]:
                group = (*scope, event["kind"], key)
                groups[group][json.dumps(value)].append(
                    (event["feedback_id"], event["patient_id"], actor))
    return groups


def _is_blocked(db, identity, now):
    """同じ候補が未決か承認済みか、見送りの期限の中か。"""
    return db.execute(
        "SELECT 1 FROM document_adaptation_proposals WHERE scope=? AND scope_value=? AND document_kind=? AND setting_key=? "
        "AND value_json=? AND (status IN ('proposed','approved') OR status='dismissed' AND expires_at>?)",
        (*identity, now)).fetchone() is not None


def collect_tx(db, registry, actor, *, admin, resident, now=None):
    """修正の記録から候補を作り、作った件数を返す。収集の設定が無効なら拒む。

    患者の数は異なる患者で数える。同じ範囲で値が割れた表し方と、既定と同じ値は候補にしない。"""
    require_manager(db, admin=admin, resident=resident)
    if settings.value(db, registry, COLLECT_KEY) is not True:
        raise ValueError("module_disabled")
    now = time.time() if now is None else now
    for row in db.execute("SELECT * FROM document_adaptation_proposals WHERE status='proposed' AND expires_at<=?",
                          (now,)).fetchall():
        _transition(db, row, actor, "expired", now, expires_at=row["expires_at"])
    declared, created = declarations(registry), 0
    for (scope, scope_value, kind, key), values in _grouped(db, declared, now - RETENTION).items():
        if len(values) != 1:
            continue
        ((value_json, evidence),) = values.items()
        patients = {patient for _event, patient, _staff in evidence}
        identity = (scope, scope_value, kind, key, value_json)
        if (json.loads(value_json) == declared[key]["default"] or len(patients) < MIN_PATIENTS
                or scope != "staff" and len({staff for *_rest, staff in evidence}) < MIN_STAFF
                or _is_blocked(db, identity, now)):
            continue
        proposal_id = db.execute(
            "INSERT INTO document_adaptation_proposals(scope,scope_value,document_kind,setting_key,value_json,"
            "evidence_count,patient_count,expires_at,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (*identity, len(evidence), len(patients), now + RETENTION, actor, now, now)).lastrowid
        db.executemany("INSERT INTO document_adaptation_evidence(proposal_id,feedback_id) VALUES(?,?)",
                       [(proposal_id, event) for event, _patient, _staff in evidence])
        audit(db, actor, "document_adaptation.propose", proposal_id, None,
              {"scope": scope, "scope_value": scope_value, "document_kind": kind, "key": key,
               "value": json.loads(value_json), "evidence_count": len(evidence), "patient_count": len(patients)})
        created += 1
    return created


# ---- 承認と見送り ----

def fits(entry, value):
    """値が宣言の型・選択肢・範囲に合うか。"""
    try:
        settings.validate(entry, value)
    except (TypeError, ValueError):
        return False
    return True


def usable(declared, row):
    """候補か規則の key と値が、今の許可リストでも使えるか。"""
    entry = declared.get(row["setting_key"])
    if entry is None or row["document_kind"] not in entry["documents"]:
        return False
    return fits(entry, json.loads(row["value_json"]))


def clean_reason(reason):
    """決定の理由。必須で、上限を超えるものは拒む。"""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason_required")
    if len(reason.strip()) > REASON_LIMIT:
        raise records.InvalidFields(["reason"])
    return reason.strip()


def _decide_tx(db, registry, proposal_id, target, *, actor, admin, resident, expected_version, reason, now):
    require_manager(db, admin=admin, resident=resident)
    reason = clean_reason(reason)
    row = db.execute("SELECT * FROM document_adaptation_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_same_version(row, expected_version)
    now = time.time() if now is None else now
    if not states.allows(states.DOCUMENT_ADAPTATION, row["status"], target) or row["expires_at"] <= now:
        raise Conflict("already_decided")
    if not usable(declarations(registry), row):
        raise ValueError("module_disabled")
    # 見送りの期限は決めた時から数え直す。それまでの修正だけでは、期限の後も同じ候補は出ない。
    _transition(db, row, actor, target, now, reason=reason,
                expires_at=now + RETENTION if target == "dismissed" else row["expires_at"])
    return {"proposal_id": proposal_id, "status": target, "version": row["version"] + 1}


def approve_tx(db, registry, proposal_id, *, actor, admin, resident, expected_version, reason, now=None):
    """候補を承認する。状態と監査だけを書き、文書の生成と設定は変えない。"""
    return _decide_tx(db, registry, proposal_id, "approved", actor=actor, admin=admin, resident=resident,
                      expected_version=expected_version, reason=reason, now=now)


def dismiss_tx(db, registry, proposal_id, *, actor, admin, resident, expected_version, reason, now=None):
    """候補を見送る。同じ値は、見送りの期限まで候補にしない。"""
    return _decide_tx(db, registry, proposal_id, "dismissed", actor=actor, admin=admin, resident=resident,
                      expected_version=expected_version, reason=reason, now=now)


# ---- 読取り ----

def value_label(declared, value):
    if declared["type"] == "bool":
        return "する" if value else "しない"
    return declared["enum"][value] if declared["type"] == "enum" else str(value)


def row_value_label(declared, row):
    """候補か規則の行の値の表示名。停止の版は値を持たない。"""
    return None if row["value_json"] is None else value_label(declared, json.loads(row["value_json"]))


def scope_label(db, registry, row):
    if row["scope"] == "office":
        return "事業所全体"
    if row["scope"] == "qualification":
        return registry.qualification_labels.get(row["scope_value"], "今は使っていない資格")
    return db.execute("SELECT name FROM staff WHERE staff_id=?", (int(row["scope_value"]),)).fetchone()["name"]


def page(db, registry, *, now=None):
    """設定の画面に出す候補。期限の切れたものと、今の許可リストに無いものは出さない。患者と文面は含まない。"""
    now, declared = time.time() if now is None else now, declarations(registry)
    items = []
    for row in db.execute("SELECT * FROM document_adaptation_proposals WHERE status='approved' "
                          "OR status IN ('proposed','dismissed') AND expires_at>? ORDER BY proposal_id DESC", (now,)):
        if not usable(declared, row):
            continue
        entry = declared[row["setting_key"]]
        items.append({**{name: row[name] for name in ("proposal_id", "version", "status", "patient_count",
                                                      "evidence_count", "expires_at")},
                      "scope_label": scope_label(db, registry, row), "label": entry["label"],
                      "document_label": registry.drafters.get(row["document_kind"], "文書"),
                      "value_label": row_value_label(entry, row),
                      "default_label": value_label(entry, entry["default"])})
    return {"available": bool(declared), "collecting": settings.value(db, registry, COLLECT_KEY) is True, "items": items}
