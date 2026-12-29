"""書面の照合と承認済みの行をまとめ、出力時に同じ指摘への確認を求める（#719）。"""
import hashlib
import re
from collections import Counter
from dataclasses import asdict, dataclass

import homecare_document_context as context
import homecare_documents as documents
import homecare_visits as visits
import homecare_precheck as precheck
from homecare_document_contract import ContractError
from homecare_store import Conflict
from mcs_util import canonical, fold_map, positive

VERSION = 2
_KINDS = {"party", "drug", "amount", "date", "source_changed", "required"}
_CODE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,31}")


@dataclass(frozen=True)
class Inputs:
    texts: tuple[precheck.Text, ...]
    material: precheck.Material
    issues: tuple[precheck.Issue, ...] = ()
    notices: tuple[str, ...] = ()
    table: int = 0
    checklist_rows: tuple[tuple[str, int], ...] = ()


def _identity(db, document, issues, today):
    """確定時の表示名と現在の同じIDの表記を比較する。他の患者や失効した提供先は確認で通さない。"""
    pid = document["patient_id"]
    patient = db.execute("SELECT name,birth_date,version FROM patients WHERE patient_id=?", (pid,)).fetchone()
    if patient is None:
        raise context.ContextError("unknown_patient")
    if document["visit_id"] is not None:
        visit = db.execute("SELECT patient_id FROM visits WHERE visit_id=?", (document["visit_id"],)).fetchone()
        if not visit:
            raise context.ContextError("unknown_visit")
        if visit["patient_id"] != pid:
            raise context.ContextError("visit_other_patient")

    def compare(section, current, labels):
        shown = document["header"][section]
        for key, label in labels:
            found, now = shown[key], current[key] or ""
            if fold_map(found)[0] != fold_map(now)[0]:
                issues.append(precheck.Issue("party", f"header.{section}.{key}", 0, len(found), found,
                                             label + "を確かめる（台帳では" + (now or "未登録") + "）"))

    compare("patient", patient, (("name", "患者氏名"), ("birth_date", "生年月日")))
    versions = None
    if document["recipient"]:
        recipient, versions = context.recipient_state(
            db, pid, context.Recipient(**document["recipient"]), today or visits.site_today())
        compare("recipient", recipient, (("organization", "事業所"), ("contact", "担当者"), ("contact_role", "担当者の職種")))
    return patient["version"], versions


def require_shareable(registry, document):
    """共有許可を含む根拠が失効した版は、通常の変更確認では出力・提供できない。"""
    if not document["problems"]:
        return
    drafter = registry.document_drafters.get(document["kind"])
    if document["changed"] is None or not drafter or "unknown_evidence_source" in document["problems"]:
        raise Conflict("invalid_binding")
    protected = {source.code for source in drafter.sources if source.requires_current_permission}
    protected.add(documents.DISCLOSURE)
    if any(code in protected for code, _ in document["changed"]):
        raise Conflict("evidence_missing")


def inspect(db, registry, document, *, allowed, observations=(), today=None):
    """職種は閲覧範囲にある材料だけを渡す。下書きでは必須事項を出さない。"""
    for code in document["problems"]:
        if code in {"evidence_other_patient", "visit_other_patient", "project_not_allowed"}:
            raise context.ContextError(code)
    confirmed = "current" in document or document["status"] == "confirmed"
    if confirmed:
        require_shareable(registry, document)
    provider = registry.document_reviews.get(document["kind"])
    inputs = provider(db, registry, document, allowed=allowed) if provider else Inputs((), precheck.Material())
    result = precheck.compare_output("document", inputs.texts, inputs.material)
    issues = list(result.issues)
    if document["problems"]:
        issues.append(precheck.Issue("source_changed", "", 0, 0, "元の記録を確かめてください。", "生成時の記録"))
    parties = _identity(db, document, issues, today) if confirmed else None
    if confirmed:
        issues.extend(inputs.issues)
    table = inputs.table if confirmed else 0
    if type(table) is not int or not 0 <= table < 2**63:
        raise ValueError("invalid_fields")
    review = {"issues": [asdict(issue) for issue in issues], "unread_dates": result.unread_dates,
              "notices": list(result.notices + inputs.notices), "table": table}
    if confirmed and inputs.checklist_rows:
        codes = set()
        for code, edition in inputs.checklist_rows:
            if not _CODE.fullmatch(code) or code in codes or not positive(edition) or edition >= 2**63:
                raise ValueError("invalid_fields")
            codes.add(code)
        review["checklist_rows"] = inputs.checklist_rows
    identity = (VERSION, parties, document["document_id"], document["version"], document["confirmed_version"],
                document["digest"], document["problems"], observations, review)
    return {**review, "digest": hashlib.sha256(canonical(identity)).hexdigest()}


def read(db, registry, document_id, confirmed_version=None, *, allowed=None):
    observed = []
    if confirmed_version is None:
        record = documents.get(db, registry, document_id, allowed=allowed, observations=observed)
    else:
        record = documents.version(db, registry, document_id, confirmed_version, allowed=allowed, observations=observed)
    return inspect(db, registry, record, allowed=allowed, observations=observed)


def receipt(review, expected_check, checked):
    """記録に入れるのはサーバーの宣言にある符号だけ。確認の対象が消えた場合も読み直す。"""
    if expected_check is not None and expected_check != review["digest"]:
        raise Conflict("version_conflict")
    counts = Counter(issue["kind"] for issue in review["issues"])
    if not counts.keys() <= _KINDS:
        raise ValueError("invalid_fields")
    required = {}
    for issue in review["issues"]:
        if issue["kind"] == "required":
            code = issue["row"]
            if not _CODE.fullmatch(code) or code in required:
                raise ValueError("invalid_fields")
            required[code] = {key for key, _ in issue["choices"] if _CODE.fullmatch(key)}
    kinds = sorted(counts.keys() - {"required"})
    if counts and (not expected_check or not isinstance(checked, dict)):
        raise ContractError("check_required")
    if checked is None:
        checked = {}
    if not isinstance(checked, dict) or not checked.keys() <= {"kinds", "rows"}:
        raise ValueError("invalid_fields")
    seen, answers = checked.get("kinds", []), checked.get("rows", {})
    if (not isinstance(seen, list) or not all(isinstance(k, str) for k in seen) or sorted(seen) != kinds
            or not isinstance(answers, dict) or answers.keys() != required.keys()
            or any(not isinstance(answer, str) or answer not in required[key] for key, answer in answers.items())):
        raise ContractError("check_required")
    record = {"v": VERSION, "n": dict(counts), "ok": kinds, "table": review["table"], "rows": answers}
    if editions := review.get("checklist_rows"):
        record["checklist_rows"] = editions
    return record
