"""変更箇所の原指示・今回入力・前回根拠と行のない薬を読み比べるモデル（純粋読取・保存や採用はしない）。"""
from __future__ import annotations

from copy import deepcopy

from homecare_records import InvalidFields

# 表示順。実績と交付案、残薬充当と交付減は別の種別として混ぜない。
ROLES = ("previous_regular", "previous_temporary", "do_source", "paper_qr", "original", "effective",
         "draft", "saved", "proposal", "actual", "notebook_actual", "residual_applied", "supply_reduction")
_IDS = ("patient_id", "prescription_id", "version")
_REVISIONS = (("original_revision", "source_replaced"), ("answer_revision", "answer_corrected"))
_ENTRY = ("role", "field", "value", "unit", "issued_on", "prescription_id", "prescription_version", "source_key")
_LABELS = {"days": "日数", "quantity": "数量", "times": "回数", "dose": "1回量"}
_STATES = {"blank": "空欄", "unfetched": "未取得", "unconfirmed": "未確認"}
_SHOWN = ("recorded", "explicit_zero")


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _require(condition, field):
    if not condition:
        raise InvalidFields([field])


def value_state(entry) -> str:
    """空欄・未取得・未確認・明示ゼロを区別する。0 や None を真偽値でまとめない。"""
    if entry.get("fetched") is False:
        return "unfetched"
    if entry.get("confirmed") is False:
        return "unconfirmed"
    value = entry.get("value")
    if value is None or value == "":
        return "blank"
    return "explicit_zero" if type(value) in (int, float) and value == 0 else "recorded"


def _check_rows(rows):
    _require(isinstance(rows, (list, tuple)) and all(isinstance(r, dict) for r in rows), "rows")
    numbers = [r.get("line_no") for r in rows]
    _require(all(map(_positive, numbers)) and len(set(numbers)) == len(numbers), "rows.line_no")
    for row in rows:
        entries = row.get("entries", [])
        _require(isinstance(row.get("manual", {}), dict), "rows.manual")
        _require(isinstance(entries, (list, tuple)), "rows.entries")
        for entry in entries:
            _require(isinstance(entry, dict) and entry.get("role") in ROLES, "rows.entries.role")
            _require(isinstance(entry.get("field"), str) and entry["field"], "rows.entries.field")
            _require(type(entry.get("value")) in (type(None), str, int, float), "rows.entries.value")
            _require(type(entry.get("issued_on")) in (type(None), str), "rows.entries.issued_on")


def _stale(context, expected, rows):
    """根拠を集めた時点と今が違えば、旧根拠をすべて使わない理由を返す。"""
    reasons = []
    if context.get("disabled") is True:
        reasons.append("turned_off")
    if context.get("allowed") is not True:
        reasons.append("permission_lost")
    entries = [e for row in rows for e in row.get("entries", ())]
    if not _positive(expected.get("patient_id")) or expected["patient_id"] != context["patient_id"] or any(
            type(e.get("patient_id")) is not int or e["patient_id"] != context["patient_id"] for e in entries):
        reasons.append("patient_mismatch")
    if any(not _positive(expected.get(key)) or expected[key] != context[key] for key in _IDS[1:]):
        reasons.append("version_conflict")
    reasons.extend(reason for key, reason in _REVISIONS if expected.get(key) != context.get(key))
    return reasons


def _flags(entry, context, entries):
    flags = []
    if entry.get("cancelled") is True:
        flags.append("same_day_cancelled" if entry.get("issued_on") == context.get("issued_on") else "cancelled")
    source = entry.get("source_key")
    if source is not None and context.get("source_key") is not None and source != context["source_key"]:
        flags.append("other_source")
    if entry["role"] == "do_source" and any(
            e["role"] == "previous_temporary" and e.get("cancelled") is not True
            and e.get("prescription_id") != entry.get("prescription_id")
            and (e.get("issued_on") or "") > (entry.get("issued_on") or "") for e in entries):
        flags.append("latest_is_other_temporary")
    return flags


def _evidence(row, context):
    """行に属する根拠だけを種別順に並べる。別の行の根拠は他の薬へ混ぜない。"""
    own = [e for e in row.get("entries", ())
           if type(e.get("line_no")) is int and e["line_no"] == row["line_no"]]
    result = []
    for entry in sorted(own, key=lambda e: ROLES.index(e["role"])):
        shown = {key: deepcopy(entry.get(key)) for key in _ENTRY}
        state = value_state(entry)
        # 反映済みと確認できない照会後指示は確定値にしない。
        if entry["role"] == "effective" and state in _SHOWN and context.get("inquiry_status") != "reflected":
            state = "unconfirmed"
        result.append(dict(shown, state=state, flags=_flags(entry, context, own)))
    return result, len(row.get("entries", ())) - len(own)


def _first(evidence, field, *roles, states=_SHOWN):
    for role in roles:
        for item in evidence:
            if (item["role"] == role and item["field"] == field and item["state"] in states
                    and not any(flag.endswith("cancelled") for flag in item["flags"])):
                return item


def _text(item):
    return _STATES.get(item["state"]) or f"{item['value']}{item['unit'] or ''}"


def _summary(evidence):
    """変更した項目を単位付きで1行にする。実績がない量を交付済みとは表さない。"""
    changes = []
    for field in dict.fromkeys(item["field"] for item in evidence):
        base = _first(evidence, field, "effective", "original")
        now = _first(evidence, field, "draft", "saved", states=(*_SHOWN, "blank"))
        if not base or not now or (base["value"], base["unit"]) == (now["value"], now["unit"]):
            continue
        actual = [f"{name}{_text(item)}" for role, name in (("actual", "実績"), ("notebook_actual", "手帳実績"))
                  for item in evidence if item["role"] == role and item["field"] == field
                  and not any(flag.endswith("cancelled") for flag in item["flags"])]
        changes.append(f"{_LABELS.get(field, field)} {'照会後指示' if base['role'] == 'effective' else '原指示'}"
                       f"{_text(base)}→{'入力' if now['role'] == 'draft' else '保存版'}{_text(now)}"
                       f"（{'・'.join(actual) or '実績記録なし'}）")
    return "／".join(changes) or None


def _input_path(evidence):
    roles = {item["role"] for item in evidence} - {"draft", "saved"}
    return "manual_only" if not roles else "notebook_only" if roles == {"notebook_actual"} else "sources"


def _row(row, context):
    evidence, foreign = _evidence(row, context)
    summary = _summary(evidence)
    target = {"prescription_id": context["prescription_id"], "version": context["version"],
              "old_line": row["line_no"]} if summary else None
    return {"line_no": row["line_no"], "drug_name": row.get("drug_name"), "summary": summary,
            "input_path": _input_path(evidence), "evidence": evidence, "excluded_entries": foreign,
            "manual": deepcopy(row.get("manual", {})), "return_ref": target}


def _unlisted(followups, context):
    """#1855 が候補にした薬だけを返す。行は作らず、中止や再開も判断しない。"""
    failed = "unfetched", [], None
    if followups is None or followups.get("status") != "ok":
        return failed
    try:
        if (followups["current_id"] != context["prescription_id"]
                or [context["prescription_id"], context["version"]] not in followups["issue_versions"]):
            return "stale", [], None
        items = []
        for found in followups["candidates"]:
            basis = deepcopy(found["evidence"])
            previous = dict.fromkeys((e["prescription_id"], e["prescription_version"]) for e in basis)
            items.append({"previous_regular": [{"prescription_id": i, "version": v} for i, v in previous],
                          "non_dispensed_basis": basis, "current_listing": "not_listed",
                          "source": {key: found[key] for key in
                                     ("source_prescription_id", "source_prescription_version", "source_position")},
                          "return_ref": None})
        return "ok", items, len(followups["unresolved"])
    except (KeyError, TypeError):
        return failed


def build(context, expected, rows, *, followups=None):
    """context は現在の画面、expected は根拠を読んだ時点。失効時は当回の手入力だけを返す。"""
    _require(isinstance(context, dict) and all(_positive(context.get(k)) for k in _IDS), "context")
    _require(isinstance(expected, dict), "expected")
    _require(followups is None or isinstance(followups, dict), "followups")
    _check_rows(rows)
    reasons = _stale(context, expected, rows)
    status, unlisted, held = ("stale", [], None) if reasons else _unlisted(followups, context)
    if reasons:
        shown = [{"line_no": row["line_no"], "drug_name": None, "summary": None, "input_path": None,
                  "evidence": [], "excluded_entries": 0, "manual": deepcopy(row.get("manual", {})),
                  "return_ref": None} for row in rows]
    else:
        shown = [_row(row, context) for row in rows]
    return {"disabled": bool(reasons), "reasons": reasons, "rows": shown, "row_count": len(shown),
            "unlisted_status": status, "unlisted": unlisted, "unlisted_held": held}
