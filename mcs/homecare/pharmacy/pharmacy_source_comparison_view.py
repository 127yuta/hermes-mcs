"""変更箇所の原指示・今回入力・前回根拠と行のない薬を読み比べるモデル（純粋読取・保存や採用はしない）。"""
from __future__ import annotations

from copy import deepcopy
import math

from homecare_fields import InvalidFields, calendar_date
from local_chat_vocabulary import ACQUISITION_STATES

# 表示順。実績と交付案、残薬充当と交付減は別の種別として混ぜない。
ROLES = ("previous_regular", "previous_temporary", "do_source", "paper_qr", "original", "effective",
         "draft", "saved", "proposal", "actual", "notebook_actual", "residual_applied", "supply_reduction")
_IDS = ("patient_id", "prescription_id", "version")
_REVISIONS = (("original_revision", "source_replaced"), ("answer_revision", "answer_corrected"))
_ENTRY = ("role", "field", "value", "unit", "issued_on", "prescription_id", "prescription_version", "source_key")
_LABELS = {"days": "日数", "quantity": "数量", "times": "回数", "dose": "1回量"}
_STATES = {"blank": "空欄", "unfetched": ACQUISITION_STATES["not_fetched"], "unconfirmed": "未確認"}
_SHOWN = ("recorded", "explicit_zero")
# 今回分の根拠。別の処方・版・処方元のものは要約に使わない。
_CURRENT = ("paper_qr", "original", "effective", "draft", "saved", "proposal", "actual", "notebook_actual")
# 取消・別の処方や版・別の処方元。これらでない照会後指示があれば、原指示で代用しない。
_SET_ASIDE = ("cancelled", "same_day_cancelled", "other_source", "other_prescription")
_UNUSABLE = (*_SET_ASIDE, "unidentified")
# #1855 の evaluate が根拠に出す項目。これ以外は写さない。
_BASIS = ("adjustment_id", "version", "prescription_id", "prescription_version", "inquiry_id", "inquiry_version",
          "outcome", "evidence_revision")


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


def _date(value):
    return value is None or calendar_date(value)


def _number(value):
    return value is None or _positive(value)


def _check_rows(rows):
    _require(isinstance(rows, (list, tuple)) and all(isinstance(r, dict) for r in rows), "rows")
    numbers = [r.get("line_no") for r in rows]
    _require(all(map(_positive, numbers)) and len(set(numbers)) == len(numbers), "rows.line_no")
    for row in rows:
        entries = row.get("entries", [])
        _require(isinstance(row.get("manual", {}), dict), "rows.manual")
        _require(type(row.get("drug_name")) in (type(None), str), "rows.drug_name")
        _require(isinstance(entries, (list, tuple)), "rows.entries")
        for entry in entries:
            _require(isinstance(entry, dict) and entry.get("role") in ROLES, "rows.entries.role")
            _require(isinstance(entry.get("field"), str) and entry["field"], "rows.entries.field")
            value = entry.get("value")
            _require(type(value) in (type(None), str, int, float)
                     and (type(value) is not float or math.isfinite(value))
                     and (not isinstance(value, str) or not value or value.strip()), "rows.entries.value")
            _require(_date(entry.get("issued_on")), "rows.entries.issued_on")
            _require(type(entry.get("unit")) in (type(None), str), "rows.entries.unit")
            for key in ("fetched", "confirmed", "cancelled"):
                _require(type(entry.get(key)) in (type(None), bool), f"rows.entries.{key}")
            for key in ("prescription_id", "prescription_version", "source_key"):
                _require(_number(entry.get(key)), f"rows.entries.{key}")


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
        day = entry.get("issued_on")
        flags.append("same_day_cancelled" if day and day == context.get("issued_on") else "cancelled")
    source = entry.get("source_key")
    if source is not None and context.get("source_key") is not None and source != context["source_key"]:
        flags.append("other_source")
    if entry["role"] in _CURRENT:
        ids = ((entry.get("prescription_id"), context["prescription_id"]),
               (entry.get("prescription_version"), context["version"]))
        if any(mine is not None and mine != current for mine, current in ids):
            flags.append("other_prescription")
        # 処方ID・版がないか、処方元を照合できない根拠は今回分とみなさない。
        if any(mine is None for mine, _ in ids) or (source is not None and context.get("source_key") is None):
            flags.append("unidentified")
    if entry["role"] == "do_source":
        mine = entry.get("issued_on")
        days = [e.get("issued_on") for e in entries
                if e["role"] == "previous_temporary" and e.get("cancelled") is not True
                and e.get("prescription_id") != entry.get("prescription_id")]
        if mine and any(day and day > mine for day in days):
            flags.append("latest_is_other_temporary")
        elif days and not (mine and all(days)):
            flags.append("temporary_order_unknown")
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


def _usable(item):
    return not any(flag in _UNUSABLE for flag in item["flags"])


def _pick(evidence, field, roles, states, *, fallback):
    """先の種別から1値を選ぶ。同じ種別で食い違えば並び順で決めず、比較しない理由を返す。"""
    for role in roles:
        present = [item for item in evidence if item["role"] == role and item["field"] == field
                   and "cancelled" not in item["flags"] and "same_day_cancelled" not in item["flags"]]
        usable = [item for item in present if _usable(item) and item["state"] in states]
        if usable:
            if len({(item["value"], item["unit"]) for item in usable}) > 1:
                return None, "value_conflict"
            return usable[0], None
        if present and not fallback:
            break
    return None, "missing"


def _text(item):
    return _STATES.get(item["state"]) or f"{item['value']}{item['unit'] or ''}"


def _dispensing_text(evidence, field):
    """同じ項目の調剤記録を並べる。電子お薬手帳の調剤日や量から交付は判断しない。"""
    records = [item for item in evidence if item["field"] == field and _usable(item)]
    actual = [_text(item) for item in records if item["role"] == "actual"]
    notebook = [_text(item) for item in records if item["role"] == "notebook_actual"]
    if not notebook:
        return "・".join(f"実績{value}" for value in actual) or "実績記録なし"
    details = [f"調剤実績{value}" for value in actual]
    details.extend(f"電子お薬手帳の調剤記録{value}" for value in notebook)
    return "・".join([*details, "交付実績は未確認"])


def _summary(evidence, reflected):
    """変更した項目を単位付きで1行にし、比較できなかった項目と分ける。実績がない量を交付済みとは表さない。"""
    changes, held, compared = [], [], 0
    for field in dict.fromkeys(item["field"] for item in evidence
                               if item["role"] in ("effective", "original", "draft", "saved")):
        instructed = reflected and any(
            item["role"] == "effective" and item["field"] == field and not set(item["flags"]) & set(_SET_ASIDE)
            for item in evidence)
        base, base_reason = _pick(evidence, field, ("effective",) if instructed else ("effective", "original"),
                                  _SHOWN, fallback=True)
        # 画面の入力が未取得・未確認なら、保存版で代わりに「一致」と言わない。
        now, now_reason = _pick(evidence, field, ("draft", "saved"), (*_SHOWN, "blank"), fallback=False)
        if not base or not now:
            reason = ("value_conflict" if "value_conflict" in (base_reason, now_reason)
                      else "no_base" if not base else "no_input")
            held.append({"field": field, "reason": reason})
            continue
        # 文字列と数は同じ量か判断できないので、変更とも一致とも言わない。
        if now["state"] in _SHOWN and isinstance(base["value"], str) != isinstance(now["value"], str):
            held.append({"field": field, "reason": "type_mismatch"})
            continue
        compared += 1
        if (base["value"], base["unit"]) == (now["value"], now["unit"]):
            continue
        changes.append(f"{_LABELS.get(field, field)} {'照会後指示' if base['role'] == 'effective' else '原指示'}"
                       f"{_text(base)}→{'入力' if now['role'] == 'draft' else '保存版'}{_text(now)}"
                       f"（{_dispensing_text(evidence, field)}）")
    status = "changed" if changes else "not_compared" if held or not compared else "unchanged"
    return "／".join(changes) or None, status, held


def _input_path(evidence):
    roles = {item["role"] for item in evidence} - {"draft", "saved"}
    return "manual_only" if not roles else "notebook_only" if roles == {"notebook_actual"} else "sources"


def _row(row, context):
    evidence, foreign = _evidence(row, context)
    summary, status, held = _summary(evidence, context.get("inquiry_status") == "reflected")
    target = {"prescription_id": context["prescription_id"], "version": context["version"],
              "old_line": row["line_no"]} if summary else None
    return {"line_no": row["line_no"], "drug_name": row.get("drug_name"), "summary": summary,
            "summary_status": status, "not_compared": held, "input_path": _input_path(evidence),
            "evidence": evidence, "excluded_entries": foreign,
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
        display = "display_context" in followups
        if display and followups["display_context"] != {k: context.get(k) for k in ("patient_id", "issued_on", "source_key")}:
            return "stale", [], None
        items = []
        for found in followups["candidates"]:
            source = {key: found[key] for key in ("source_prescription_id", "source_prescription_version", "source_position")}
            if display:
                info = found["source_info"]
                source.update({k: info[k] if isinstance(info.get(k), str) else None
                               for k in ("drug_name", "strength", "issued_on", "institution", "department", "usage")})
            keys = (*_BASIS, "issued_on", "reason") if display else _BASIS
            basis = [{key: deepcopy(e[key]) for key in keys if key in e} for e in found["evidence"]]
            previous = dict.fromkeys((e["prescription_id"], e["prescription_version"]) for e in basis)
            prescriptions = [{"prescription_id": i, "version": v} for i, v in previous]
            items.append({"non_dispensed_prescription": prescriptions,
                          "non_dispensed_basis": basis, "current_listing": "not_listed",
                          "source": source, "return_ref": None})
            if display:
                items[-1].update(state=found["state"], revision=found["revision"])
        return "ok", items, len(followups["unresolved"])
    except (KeyError, TypeError):
        return failed


def build(context, expected, rows, *, followups=None):
    """context は現在の画面、expected は根拠を読んだ時点。失効時は当回の手入力だけを返す。"""
    _require(isinstance(context, dict) and all(_positive(context.get(k)) for k in _IDS), "context")
    _require(_date(context.get("issued_on")) and _number(context.get("source_key")), "context")
    _require(all(type(context.get(key)) in (type(None), bool) for key in ("allowed", "disabled")), "context")
    _require(isinstance(expected, dict), "expected")
    _require(followups is None or isinstance(followups, dict), "followups")
    _check_rows(rows)
    reasons = _stale(context, expected, rows)
    status, unlisted, held = ("stale", [], None) if reasons else _unlisted(followups, context)
    if reasons:
        shown = [{"line_no": row["line_no"], "drug_name": None, "summary": None, "input_path": None,
                  "summary_status": "not_compared", "not_compared": [], "evidence": [], "excluded_entries": 0,
                  "manual": deepcopy(row.get("manual", {})),
                  "return_ref": None} for row in rows]
    else:
        shown = [_row(row, context) for row in rows]
    return {"disabled": bool(reasons), "reasons": reasons, "rows": shown, "row_count": len(shown),
            "unlisted_status": status, "unlisted": unlisted, "unlisted_held": held}
