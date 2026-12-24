"""書面の照合と承認済みの行をまとめ、出力時に同じ指摘への確認を求める（#719）。"""
import hashlib
import re
from collections import Counter
from dataclasses import asdict, dataclass

import homecare_documents as documents
import homecare_precheck as precheck
from homecare_document_contract import ContractError
from homecare_store import Conflict
from mcs_util import canonical

VERSION = 1
_KINDS = {"party", "drug", "amount", "date", "source_changed", "required"}
_CODE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,31}")


@dataclass(frozen=True)
class Inputs:
    texts: tuple[precheck.Text, ...]
    material: precheck.Material
    issues: tuple[precheck.Issue, ...] = ()
    notices: tuple[str, ...] = ()
    table: int = 0


def inspect(db, registry, document, *, allowed, observations=()):
    """職種は閲覧範囲にある材料だけを渡す。下書きでは必須事項を出さない。"""
    provider = registry.document_reviews.get(document["kind"])
    inputs = provider(db, registry, document, allowed=allowed) if provider else Inputs((), precheck.Material())
    result = precheck.compare(inputs.texts, inputs.material)
    issues = list(result.issues)
    if document["problems"]:
        issues.append(precheck.Issue("source_changed", "", 0, 0, "元の記録を確かめてください。", "生成時の記録"))
    confirmed = "current" in document or document["status"] == "confirmed"
    if confirmed:
        issues.extend(inputs.issues)
    table = inputs.table if confirmed else 0
    if type(table) is not int or not 0 <= table < 2**63:
        raise ValueError("invalid_fields")
    review = {"issues": [asdict(issue) for issue in issues], "unread_dates": result.unread_dates,
              "notices": list(result.notices + inputs.notices), "table": table}
    identity = (VERSION, document["document_id"], document["version"], document["confirmed_version"],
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
    return {"v": VERSION, "n": dict(counts), "ok": kinds, "table": review["table"], "rows": answers}
