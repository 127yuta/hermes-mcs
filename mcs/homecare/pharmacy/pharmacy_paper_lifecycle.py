"""紙の院外処方箋（JAHIS11）の版付き原指示・再確認判定・v2読取キー・3層分離投影（R06〜R08）。"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import hashlib
from itertools import combinations
import json
import re
import sqlite3
import time
from typing import NamedTuple
import unicodedata

from homecare_records import InvalidFields, calendar_date
import pharmacy_directions as directions
from pharmacy_read_context import PaperRow
import pharmacy_read_sources as read_sources
from pharmacy_rx_products import excluded_medicines, product_key
import pharmacy_schedule_text as schedule_text
import pharmacy_usage_master as usage_master

# R06: 調剤作業・再監査に影響する項目と、受付・期間確認・資料関連・参考表示のみの項目を分離する。
DISPENSING_IMPACT_HEADER_FIELDS = frozenset({
    "issued_on", "prescription_kind", "institution", "department", "prescriber",
    "residual_instruction", "split", "refill_count", "note_prep", "note_divided",
    "prep_groups", "mixes",
})
DISPENSING_IMPACT_LINE_FIELDS = frozenset({
    "drug_name", "drug_code", "code_system", "code_type",
    "amount", "unit", "potency", "single", "portions", "portion_codes", "standard_unit", "conversion",
    "usage", "usage_code", "form", "route", "per_day", "days", "times",
    "split_current", "split_total", "change_restrictions", "brand_preference",
    "prep", "usage_supplements", "supplements",
})
NON_RECHECK_FIELDS = frozenset({
    "expires_on", "receipt", "received_at", "recorded_at", "created_at", "updated_at",
    "confirmed_at", "source_kind", "source_version", "read_source_kind", "read_source_version",
    "read_key", "read_key_version", "legacy_read_key", "read_source_id",
    "reference_note", "display_note", "document_id", "note", "version", "issued_on_basis",
})

_FIELD_CATEGORIES = {
    "amount": "dosage", "unit": "dosage", "potency": "dosage", "single": "dosage",
    "portions": "dosage", "portion_codes": "dosage", "standard_unit": "dosage", "conversion": "dosage",
    "usage": "usage", "usage_code": "usage", "form": "usage", "route": "usage",
    "per_day": "usage", "usage_supplements": "usage",
    "days": "days", "times": "days",
    "change_restrictions": "change_restriction", "brand_preference": "change_restriction",
    "prep": "prep", "note_prep": "prep", "prep_groups": "prep", "mixes": "prep",
    "split": "split", "split_current": "split", "split_total": "split", "note_divided": "split",
    "residual_instruction": "residual",
    "refill_count": "refill",
    "drug_name": "drug", "drug_code": "drug", "code_system": "drug", "code_type": "drug",
    "supplements": "usage",
    "issued_on": "header", "prescription_kind": "header", "institution": "header",
    "department": "header", "prescriber": "header",
}

_DECIMAL_TEXT = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")
_KEY_HEX = re.compile(r"^[0-9a-f]{64}$")


def _check_clean_text(value):
    """文字化け（置換文字）や制御文字を拒否する。"""
    if value is None:
        return ""
    if not isinstance(value, str) or _CONTROL_CHARS.search(value):
        raise InvalidFields(["read"])
    return value


def _normalize_decimal(value):
    """十進数の表記ゆれ（2.00 と 2 など）を正規化する。空値・分数・非数値はそのまま保持する。"""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = str(value)
    else:
        text = _check_clean_text(value).strip()
    if not text:
        return ""
    if not _DECIMAL_TEXT.fullmatch(text):
        return text
    try:
        dec = Decimal(text).normalize()
    except InvalidOperation:
        return text
    out = format(dec, "f")
    return "0" if out in ("-0", "0") else out


def _institution_name(value):
    if isinstance(value, dict):
        return value.get("name") or ""
    return value or ""


def _sorted_unique(items):
    return sorted({item for item in (items or ()) if item})


def _extract_supplements(items):
    out = []
    for entry in items or ():
        if isinstance(entry, dict):
            out.append({
                "seq": entry.get("seq"),
                "kind": entry.get("kind") or "",
                "label": entry.get("label") or "",
                "text": entry.get("text") or "",
                "code": entry.get("code") or None,
                **({"site": entry.get("site") or None} if "site" in entry else {}),
            })
        elif isinstance(entry, str) and entry:
            out.append({"seq": None, "kind": "", "label": "", "text": entry, "code": None})
    return out


# ---------------------------------------------------------------------------
# R06 (#1626): 原指示抽出・版付き保持・作業影響ダイジェスト・再確認対象判定
# ---------------------------------------------------------------------------


def extract_paper_origin(parsed, index=0):
    """``pharmacy_jahis_rx.parse_rx`` の結果から、許可された構造化原指示のみを抽出する。

    保険情報・公費・住所・電話・82 番号・備考の自由文本文は含めない。
    """
    if not isinstance(parsed, dict) or parsed.get("format") != "rx" or parsed.get("version") != "11":
        raise InvalidFields(["read"])
    rx_list = parsed.get("prescriptions") or []
    if not isinstance(rx_list, list) or not 0 <= index < len(rx_list):
        raise InvalidFields(["read"])
    rx = rx_list[index]
    source = parsed.get("source") or {}
    source_rps = source.get("rps") or []

    lines = []
    position = 0
    for rp_idx, block in enumerate(rx.get("rps") or (), 1):
        src_rp = source_rps[rp_idx - 1] if rp_idx - 1 < len(source_rps) else {}
        src_drugs = src_rp.get("drugs") or []
        usage = block.get("usage") or {}
        rp_no = src_rp.get("rp_no") or rp_idx
        rp_prep = _sorted_unique(block.get("prep"))
        usage_supps = _extract_supplements(src_rp.get("usage_supplements"))
        form = src_rp.get("form") or usage.get("form") or ""
        unit_label = usage.get("unit") or ""
        quantity = src_rp.get("quantity")
        split_current = src_rp.get("split_current")
        split_total = src_rp.get("split_total")
        effective_qty = split_current if split_current is not None else quantity
        days = effective_qty if unit_label == "日分" and "divided_total" not in block else None
        times = effective_qty if unit_label == "回分" and "divided_total" not in block else None

        for drug_idx, drug in enumerate(block.get("drugs") or (), 1):
            position += 1
            src_drug = src_drugs[drug_idx - 1] if drug_idx - 1 < len(src_drugs) else {}
            drug_prep = _sorted_unique([*rp_prep, *(drug.get("prep") or ())])
            lines.append({
                "origin_key": f"{rp_no}:{drug_idx}",
                "origin_position": position,
                "position": position,
                "rp_no": rp_no,
                "seq": src_drug.get("seq") or drug_idx,
                "drug_name": drug.get("name") or "",
                "drug_code": drug.get("code") or "",
                "code_type": drug.get("code_type") or "",
                "code_system": "mhlw_medicine" if drug.get("code_type") == "receipt" and drug.get("code") else "",
                "amount": _normalize_decimal(drug.get("amount")),
                "unit": drug.get("unit") or "",
                "potency": "2" if drug.get("potency") is True else "1",
                "single": _normalize_decimal(src_drug.get("single")) if src_drug.get("single") is not None else "",
                "portions": [_normalize_decimal(p) for p in (src_drug.get("portions") or ())],
                "portion_codes": [_check_clean_text(c) for c in (src_drug.get("portion_codes") or ())],
                "standard_unit": "",
                "conversion": _normalize_decimal(src_drug.get("conversion")) if src_drug.get("conversion") is not None else "",
                "usage": usage.get("name") or "",
                "usage_code": src_rp.get("code") or "",
                "form": form,
                "route": "",
                "per_day": (int(usage["frequency"]) if str(usage.get("frequency") or "").isdigit()
                            else src_drug.get("single_count")),
                "days": days,
                "times": times,
                "split_current": split_current,
                "split_total": split_total,
                "change_restrictions": _sorted_unique(src_drug.get("change_restrictions")),
                "brand_preference": bool(src_drug.get("brand_preference", False)),
                "prep": drug_prep,
                "usage_supplements": usage_supps,
                "supplements": _extract_supplements(src_drug.get("supplements")),
            })

    note_prep = sorted(
        [{"seq": item.get("seq"), "kind": item.get("kind")} for item in (source.get("note_prep") or ())],
        key=lambda x: (x["seq"] or 0, x["kind"] or ""),
    )
    split_val = dict(source["split"]) if isinstance(source.get("split"), dict) else None
    return {
        "source_kind": "rx",
        "source_version": parsed["version"],
        "issued_on": rx.get("issued_on") or "",
        "prescription_kind": "regular",
        "institution": _institution_name(rx.get("institution")),
        "department": rx.get("department") or "",
        "prescriber": rx.get("prescriber") or "",
        "expires_on": source.get("expires_on"),
        "residual_instruction": source.get("residual_instruction"),
        "split": split_val,
        "refill_count": source.get("refill_count"),
        "note_prep": note_prep,
        "note_divided": bool(source.get("note_divided", False)),
        "prep_groups": [],
        "mixes": [],
        "lines": lines,
    }


def _portion_codes(codes, portions):
    """221 の量と同じ順で空き枠も残す。1欄は原本と同じく最大8文字。"""
    if codes is None:
        return []
    if (not isinstance(codes, (list, tuple)) or codes and not 2 <= len(codes) == len(portions) <= 5
            or any(not isinstance(code, str) or len(code) > 8 or code != code.strip(" 　")
                   or "," in code or not code.isprintable() for code in codes)):
        raise InvalidFields(["paper_origin"])
    return [_check_clean_text(code) for code in codes]


def _normalize_line_entry(raw_line, index):
    """確定処方行または原指示行を共通比較表現へ正規化する。"""
    dosage = raw_line.get("dosage") if isinstance(raw_line.get("dosage"), dict) else {}
    direction = raw_line.get("direction") if isinstance(raw_line.get("direction"), dict) else {}
    rp_no = raw_line.get("rp_no") or 1
    seq = raw_line.get("seq") or index
    position = raw_line.get("position") or index
    origin_position = raw_line.get("origin_position", raw_line.get("source_position"))
    origin_key = raw_line.get("origin_key") or (
        f"pos:{origin_position}" if origin_position is not None else f"{rp_no}:{seq}"
    )

    raw_potency = raw_line.get("potency", dosage.get("potency", "1"))
    if isinstance(raw_potency, bool):
        potency = "2" if raw_potency else "1"
    else:
        potency = str(raw_potency or "1")

    raw_portions = raw_line.get("portions", dosage.get("portions")) or ()
    portions = [_normalize_decimal(p) for p in raw_portions]
    raw_single = raw_line.get("single", dosage.get("single"))
    raw_conv = raw_line.get("conversion", dosage.get("conversion"))

    return {
        "origin_key": str(origin_key),
        "origin_position": origin_position,
        "position": position,
        "rp_no": rp_no,
        "seq": seq,
        "drug_name": raw_line.get("drug_name", raw_line.get("name", "")) or "",
        "drug_code": raw_line.get("drug_code", raw_line.get("code", "")) or "",
        "code_system": raw_line.get("code_system") or "",
        "code_type": raw_line.get("code_type") or "",
        "amount": _normalize_decimal(raw_line.get("amount", dosage.get("amount", ""))) or "",
        "unit": raw_line.get("unit", dosage.get("unit", "")) or "",
        "potency": potency,
        "single": _normalize_decimal(raw_single) if raw_single not in (None, "") else "",
        "portions": portions,
        "portion_codes": _portion_codes(raw_line.get("portion_codes"), portions),
        "standard_unit": raw_line.get("standard_unit", dosage.get("standard_unit", "")) or "",
        "conversion": _normalize_decimal(raw_conv) if raw_conv not in (None, "") else "",
        "usage": raw_line.get("usage") or "",
        "usage_code": raw_line.get("usage_code", direction.get("code", "")) or "",
        "form": raw_line.get("form", direction.get("form", "")) or "",
        "route": raw_line.get("route") or "",
        "per_day": raw_line.get("per_day"),
        "days": raw_line.get("days"),
        "times": raw_line.get("times"),
        "split_current": raw_line.get("split_current"),
        "split_total": raw_line.get("split_total"),
        "change_restrictions": _sorted_unique(raw_line.get("change_restrictions")),
        "brand_preference": bool(raw_line.get("brand_preference", False)),
        "prep": _sorted_unique(raw_line.get("prep")),
        "usage_supplements": _extract_supplements(raw_line.get("usage_supplements")),
        "supplements": _extract_supplements(raw_line.get("supplements")),
    }


def _normalize_snapshot(data):
    """parse_rx 結果・版エントリ・原指示・登録処方を共通スナップショット形式へ揃える。"""
    if not isinstance(data, dict):
        raise InvalidFields(["read"])
    version = None
    if "snapshot" in data and isinstance(data["snapshot"], dict):
        version = data.get("version")
        data = data["snapshot"]
    if data.get("format") == "rx" and "prescriptions" in data:
        data = extract_paper_origin(data)
    if version is None:
        version = data.get("version")

    header = {
        "issued_on": data.get("issued_on") or "",
        "prescription_kind": data.get("prescription_kind") or "regular",
        "institution": _institution_name(data.get("institution")),
        "department": data.get("department") or "",
        "prescriber": data.get("prescriber") or "",
        "residual_instruction": data.get("residual_instruction"),
        "split": dict(data["split"]) if isinstance(data.get("split"), dict) else None,
        "refill_count": data.get("refill_count"),
        "note_prep": sorted(
            [{"seq": item.get("seq"), "kind": item.get("kind")} for item in (data.get("note_prep") or ())],
            key=lambda x: (x["seq"] or 0, x["kind"] or ""),
        ),
        "note_divided": bool(data.get("note_divided", False)),
        "prep_groups": deepcopy(data.get("prep_groups") or []),
        "mixes": deepcopy(data.get("mixes") or []),
    }
    meta = {k: data.get(k) for k in NON_RECHECK_FIELDS if k in data}
    raw_lines = data.get("lines") or []
    lines = [_normalize_line_entry(row, idx) for idx, row in enumerate(raw_lines, 1)]
    return {"version": version, "header": header, "meta": meta, "lines": lines}


def dispensing_work_digest(record_or_origin):
    """調剤作業に効く確定指示だけを安定順でハッシュ化する。

    期限（52）・受付時刻・読取元・参考表示など再確認対象外の差では変化しない。
    """
    snap = _normalize_snapshot(record_or_origin)
    trace = (record_or_origin.get("snapshot") or record_or_origin).get("trace")
    if trace:
        # Excluded rows do not affect work. Keep the slots of inserted rows so restrictions cannot move unnoticed.
        trace = _clean_trace(trace, snap["lines"])
        lines = [snap["lines"][pos - 1] if pos is not None else None for pos in trace["row_ids"]]
    else:
        lines = sorted(snap["lines"], key=lambda r: (r["rp_no"], r["position"], r["origin_key"]))
    payload = {
        "header": snap["header"],
        "lines": [
            None if row is None else {k: row[k] for k in sorted(DISPENSING_IMPACT_LINE_FIELDS)
                                      if k != "portion_codes" or any(row[k])}
            for row in lines
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def append_version(versions, snapshot, *, basis="rx_original", reason=None):
    """既存の版履歴を書き換えずに新しい版を追記して返す。"""
    history = list(versions or ())
    next_ver = (history[-1]["version"] + 1) if history else 1
    normalized = extract_paper_origin(snapshot) if (
        isinstance(snapshot, dict) and snapshot.get("format") == "rx" and "prescriptions" in snapshot
    ) else deepcopy(snapshot)
    entry = {
        "version": next_ver,
        "basis": basis,
        "reason": reason,
        "work_digest": dispensing_work_digest(normalized),
        "snapshot": normalized,
    }
    history.append(entry)
    return history


def _line_identity_keys(lines):
    """行対応用のキーを作る。同じ薬の朝夕（別RP・別seq）を混同しない。"""
    counts = {}
    keys = []
    for row in lines:
        base = row["origin_key"]
        seen = counts.get(base, 0) + 1
        counts[base] = seen
        keys.append(base if seen == 1 else f"{base}#{seen}")
    return keys


def recheck_targets(original, revised):
    """紙の原指示と訂正後の指示を比較し、調剤作業の再確認対象を判定する（R06）。

    用量・用法・日数・変更制限・残薬/分割/リフィル指示・調剤方法などの変更は再確認対象とし、
    使用期限（52）・受付・照合・記録時刻・読取元・参考表示だけの変更では再確認を発生させない。
    """
    if isinstance(revised, dict) and isinstance(revised.get("paper_origin"), dict):
        return _recheck_snapshots(_normalize_snapshot(original), _registered_snapshot(revised),
                                  registered_lines=revised.get("lines"))
    return _recheck_snapshots(_normalize_snapshot(original), _normalize_snapshot(revised))


def _recheck_snapshots(orig, rev, *, registered_lines=None):
    header_changes = []
    affected_targets = []
    non_recheck_changes = []
    impact = {
        "dosage": False, "usage": False, "days": False, "change_restriction": False,
        "prep": False, "split": False, "residual": False, "refill": False,
        "drug": False, "metadata_only": False,
    }

    # 1. 作業影響のあるヘッダ・全体指示
    for field in sorted(DISPENSING_IMPACT_HEADER_FIELDS):
        before, after = orig["header"].get(field), rev["header"].get(field)
        if before != after:
            cat = _FIELD_CATEGORIES.get(field, "header")
            item = {
                "scope": "header",
                "field": field,
                "original": before,
                "revised": after,
                "affects_dispensing": True,
                "category": cat,
            }
            header_changes.append(item)
            affected_targets.append(item)
            if cat in impact:
                impact[cat] = True

    # 2. 再確認不要なメタ項目（52期限・受付・記録時刻・読取元・参考表示）
    all_meta_keys = sorted((set(orig["meta"]) | set(rev["meta"])) - {"version"})
    for field in all_meta_keys:
        before, after = orig["meta"].get(field), rev["meta"].get(field)
        if before != after:
            item = {
                "scope": "metadata",
                "field": field,
                "original": before,
                "revised": after,
                "affects_dispensing": False,
                "category": "metadata",
            }
            header_changes.append(item)
            non_recheck_changes.append(item)

    # 3. 明細行の対応付けと差分（元位置キーで追跡し、位置変更・追加・削除を明示する）
    orig_keys = _line_identity_keys(orig["lines"])
    rev_keys = _line_identity_keys(rev["lines"])
    orig_map = dict(zip(orig_keys, orig["lines"], strict=True))
    rev_map = dict(zip(rev_keys, rev["lines"], strict=True))
    registered = dict(zip(rev_keys, registered_lines, strict=True)) if registered_lines else {}

    line_changes = []
    ordered_keys = list(orig_keys) + [k for k in rev_keys if k not in orig_map]
    for key in ordered_keys:
        o_row = orig_map.get(key)
        r_row = rev_map.get(key)
        if o_row is None:
            entry = {
                "origin_key": key,
                "status": "added",
                "original_position": None,
                "revised_position": r_row["position"],
                "drug_name": r_row["drug_name"],
                "fields": [],
                "affects_dispensing": True,
            }
            line_changes.append(entry)
            affected_targets.append({"scope": "line", "origin_key": key, "status": "added",
                                     "revised_position": r_row["position"], "drug_name": r_row["drug_name"]})
            impact["drug"] = True
            continue
        if r_row is None:
            entry = {
                "origin_key": key,
                "status": "removed",
                "original_position": o_row["position"],
                "revised_position": None,
                "drug_name": o_row["drug_name"],
                "fields": [],
                "affects_dispensing": True,
            }
            line_changes.append(entry)
            affected_targets.append({"scope": "line", "origin_key": key, "status": "removed",
                                     "original_position": o_row["position"], "drug_name": o_row["drug_name"]})
            impact["drug"] = True
            continue

        diffs = []
        derived = _registration_defaults(o_row, r_row, registered[key]) if key in registered else set()
        for field in sorted(DISPENSING_IMPACT_LINE_FIELDS - derived):
            before, after = o_row.get(field), r_row.get(field)
            if field == "portion_codes" and not any(before) and not any(after):
                continue
            if before != after:
                cat = _FIELD_CATEGORIES.get(field, "drug")
                diff = {
                    "field": field,
                    "original": before,
                    "revised": after,
                    "affects_dispensing": True,
                    "category": cat,
                }
                diffs.append(diff)
                if cat in impact:
                    impact[cat] = True

        moved = o_row["position"] != r_row["position"] or o_row["rp_no"] != r_row["rp_no"]
        if diffs or moved:
            status = "changed" if diffs else "moved"
            affects = bool(diffs)
            entry = {
                "origin_key": key,
                "status": status,
                "original_position": o_row["position"],
                "revised_position": r_row["position"],
                "drug_name": r_row["drug_name"] or o_row["drug_name"],
                "fields": diffs,
                "affects_dispensing": affects,
            }
            line_changes.append(entry)
            if affects:
                affected_targets.append({
                    "scope": "line",
                    "origin_key": key,
                    "status": status,
                    "original_position": o_row["position"],
                    "revised_position": r_row["position"],
                    "drug_name": entry["drug_name"],
                    "changed_fields": [d["field"] for d in diffs],
                })
            else:
                non_recheck_changes.append({
                    "scope": "line",
                    "origin_key": key,
                    "status": "moved",
                    "original_position": o_row["position"],
                    "revised_position": r_row["position"],
                    "affects_dispensing": False,
                    "category": "position",
                })

    recheck_required = bool(affected_targets)
    impact["metadata_only"] = (not recheck_required) and bool(non_recheck_changes)
    return {
        "recheck_required": recheck_required,
        "original_version": orig["version"],
        "revised_version": rev["version"],
        "header_changes": header_changes,
        "line_changes": line_changes,
        "affected_targets": affected_targets,
        "non_recheck_changes": non_recheck_changes,
        "impact_summary": impact,
    }


# ---------------------------------------------------------------------------
# R07 (#1627): 新方式読取キー paper_read_key_v2 と旧行互換照合
# ---------------------------------------------------------------------------


def _v2_projection(parsed, index=0):
    """R07 新方式読取キー用の明示列挙・正規化済み投影を作る。

    52使用期限・62残薬・63分割・64リフィル・81調剤方法種別・101/102/111/181/201/211/221/241/281
    の許可項目のみを含め、保険欄・82番号・備考自由文・写真分割・手補正は含めない。
    """
    if not isinstance(parsed, dict) or parsed.get("format") != "rx" or parsed.get("version") != "11":
        raise InvalidFields(["read"])
    rx_list = parsed.get("prescriptions") or []
    if not isinstance(rx_list, list) or type(index) is not int or not 0 <= index < len(rx_list):
        raise InvalidFields(["read"])
    rx = rx_list[index]
    patient = parsed.get("patient") or {}
    source = parsed.get("source") or {}
    source_rps = source.get("rps") or []

    rps = []
    for rp_idx, block in enumerate(rx.get("rps") or (), 1):
        src_rp = source_rps[rp_idx - 1] if rp_idx - 1 < len(source_rps) else {}
        src_drugs = src_rp.get("drugs") or []
        usage = block.get("usage") or {}
        drugs = []
        for drug_idx, drug in enumerate(block.get("drugs") or (), 1):
            src_drug = src_drugs[drug_idx - 1] if drug_idx - 1 < len(src_drugs) else {}
            portions = src_drug.get("portions")
            drugs.append({
                "seq": src_drug.get("seq") or drug_idx,
                "name": _check_clean_text(drug.get("name")),
                "code": _check_clean_text(drug.get("code")),
                "code_type": _check_clean_text(drug.get("code_type")),
                "amount": _normalize_decimal(drug.get("amount")),
                "unit": _check_clean_text(drug.get("unit")),
                "potency": bool(drug.get("potency", False)),
                "conversion": _normalize_decimal(src_drug.get("conversion")) if src_drug.get("conversion") is not None else None,
                "portions": [_normalize_decimal(p) for p in portions] if portions is not None else None,
                "portion_codes": [_check_clean_text(c) for c in (src_drug.get("portion_codes") or ())] if portions is not None else None,
                "single": _normalize_decimal(src_drug.get("single")) if src_drug.get("single") is not None else None,
                "single_count": src_drug.get("single_count"),
                "prep": _sorted_unique(drug.get("prep")),
                "change_restrictions": _sorted_unique(src_drug.get("change_restrictions")),
                "brand_preference": bool(src_drug.get("brand_preference", False)),
                "supplements": [
                    {
                        "seq": s.get("seq"),
                        "kind": _check_clean_text(s.get("kind")),
                        "text": _check_clean_text(s.get("text")),
                        "code": _check_clean_text(s.get("code")) or None,
                    }
                    for s in sorted(src_drug.get("supplements") or (), key=lambda x: (x.get("seq") or 0))
                ],
            })
        rps.append({
            "rp_no": src_rp.get("rp_no") or rp_idx,
            "form": _check_clean_text(src_rp.get("form") or usage.get("form")),
            "form_name": _check_clean_text(src_rp.get("form_name")) or None,
            "quantity": src_rp.get("quantity"),
            "split_current": src_rp.get("split_current"),
            "split_total": src_rp.get("split_total"),
            "usage": {
                "name": _check_clean_text(usage.get("name")),
                "frequency": _check_clean_text(block.get("_key_frequency", usage.get("frequency"))),
            },
            "prep": _sorted_unique(block.get("prep")),
            "usage_supplements": [
                {
                    "seq": s.get("seq"),
                    "kind": _check_clean_text(s.get("kind")),
                    "text": _check_clean_text(s.get("text")),
                    "code": _check_clean_text(s.get("code")) or None,
                    "site": _check_clean_text(s.get("site")) or None,
                }
                for s in sorted(src_rp.get("usage_supplements") or (), key=lambda x: (x.get("seq") or 0))
            ],
            "drugs": drugs,
        })

    split_val = source.get("split")
    return {
        "schema": "paper_rx_v2",
        "format": "rx",
        "version": "11",
        "index": index,
        "patient": {
            "name": _check_clean_text(patient.get("name")),
            "kana": _check_clean_text(patient.get("kana")),
            "birth_date": _check_clean_text(patient.get("birth_date")),
        },
        "institution": _check_clean_text(_institution_name(rx.get("institution"))),
        "institution_code": _check_clean_text(source.get("institution_code")) or None,
        "department": _check_clean_text(rx.get("department")),
        "prescriber": _check_clean_text(rx.get("prescriber")),
        "issued_on": _check_clean_text(rx.get("issued_on")),
        "expires_on": _check_clean_text(source.get("expires_on")) or None,
        "residual_instruction": _check_clean_text(source.get("residual_instruction")) or None,
        "split": {"total": split_val["total"], "current": split_val["current"]} if isinstance(split_val, dict) else None,
        "refill_count": source.get("refill_count"),
        "note_prep": sorted(
            [{"seq": item.get("seq"), "kind": _check_clean_text(item.get("kind"))}
             for item in (source.get("note_prep") or ())],
            key=lambda x: (x["seq"] or 0, x["kind"]),
        ),
        "note_divided": bool(source.get("note_divided", False)),
        "rps": rps,
    }


def paper_read_key_v2(parsed, index=0):
    """紙の JAHIS11 構造化項目（52期限・62残薬・63分割・64リフィル等）を含めた新方式読取キー（R07）。"""
    projection = _v2_projection(parsed, index=index)
    encoded = json.dumps(projection, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def paper_legacy_read_key(parsed, index=0):
    """Q01 互換投影（``legacy_projection``）から旧方式の読取キーを再現する。"""
    import pharmacy_jahis_rx as jahis_rx

    if not isinstance(parsed, dict) or parsed.get("format") != "rx":
        raise InvalidFields(["read"])
    rx_list = parsed.get("prescriptions") or []
    if type(index) is not int or not 0 <= index < len(rx_list):
        raise InvalidFields(["read"])
    doc_digest = hashlib.sha256(json.dumps(jahis_rx.legacy_projection(parsed), sort_keys=True).encode()).hexdigest()
    return hashlib.sha256(f"{doc_digest}:{index}".encode("ascii")).hexdigest()


def paper_read_keys(parsed, index=0):
    """``pharmacy_read_sources`` へそのまま渡せる紙の v2 + 旧互換キー情報を返す。"""
    v2_key = paper_read_key_v2(parsed, index=index)
    legacy_key = paper_legacy_read_key(parsed, index=index)
    rx = parsed["prescriptions"][index]
    return {
        "source_kind": "rx",
        "source_version": parsed["version"],
        "source_issued_on": rx["issued_on"],
        "dispensed_on": None,
        "read_key": v2_key,
        "read_key_version": 2,
        "legacy_read_key": legacy_key,
    }


def classify_key_relation(incoming, existing):
    """新旧読取キーの1対1関係を判定する（DB非依存の純粋判定）。

    ``incoming`` / ``existing`` は ``{"read_key": str, "read_key_version": 2 | None, "legacy_read_key": str | None}``。
    戻り値は ``"exact_legacy"`` / ``"exact_v2"`` / ``"new_matches_legacy"`` / ``"legacy_matches_new"`` /
    ``"legacy_projection_only"`` / ``"distinct"``。
    """
    in_key, in_ver, in_leg = incoming.get("read_key"), incoming.get("read_key_version"), incoming.get("legacy_read_key")
    ex_key, ex_ver, ex_leg = existing.get("read_key"), existing.get("read_key_version"), existing.get("legacy_read_key")
    if not (_KEY_HEX.fullmatch(in_key or "") and _KEY_HEX.fullmatch(ex_key or "")):
        raise InvalidFields(["read"])
    if in_ver is None and ex_ver is None:
        return "exact_legacy" if in_key == ex_key else "distinct"
    if in_ver == 2 and ex_ver is None:
        if in_key == ex_key or (in_leg is not None and in_leg == ex_key):
            return "new_matches_legacy"
        return "distinct"
    if in_ver is None and ex_ver == 2:
        if in_key == ex_key or (ex_leg is not None and ex_leg == in_key):
            return "legacy_matches_new"
        return "distinct"
    if in_ver == 2 and ex_ver == 2:
        if in_key == ex_key:
            return "exact_v2"
        if in_leg is not None and in_leg == ex_leg:
            return "legacy_projection_only"
        return "distinct"
    raise InvalidFields(["read"])


def check_paper_read_conflict(db, parsed, *, patient_id, index=0):
    """``pharmacy_read_sources.paper_conflicts`` を用いて紙の読取キー競合を判定する。

    主キー・旧互換キー・他患者の内部IDは戻り値へ露出しない。
    """
    v2_key = paper_read_key_v2(parsed, index=index)
    legacy_key = paper_legacy_read_key(parsed, index=index)
    conflicts = read_sources.paper_conflicts(db, {v2_key: legacy_key}, patient_id=patient_id)
    hit = conflicts.get(v2_key)
    if hit is None:
        return {
            "status": "available",
            "blocked": False,
            "requires_selection": False,
            "own": None,
            "shown": None,
        }
    return {
        "status": hit["kind"],
        "blocked": hit["blocked"],
        "requires_selection": hit["requires_selection"],
        "own": hit["own"],
        "shown": hit["shown"],
    }


# ---------------------------------------------------------------------------
# R08 (#1628): 原指示・登録処方・調剤結果の3層分離投影
# ---------------------------------------------------------------------------


def _extract_dispensed_layer(dispensed):
    """手帳解析結果または調剤資料レコードを調剤結果層へ正規化する。"""
    if dispensed is None:
        return {"present": False, "source_kind": None, "header": {}, "lines": []}
    if not isinstance(dispensed, dict):
        raise InvalidFields(["read"])

    # pharmacy_techo.parse の戻り値形式
    if "prescriptions" in dispensed and isinstance(dispensed["prescriptions"], list):
        if len(dispensed["prescriptions"]) != 1:
            raise InvalidFields(["read"])
        rx, = dispensed["prescriptions"]
        lines = []
        pos = 0
        for rp_idx, block in enumerate(rx.get("rps") or (), 1):
            usage = block.get("usage") or {}
            unit_label = usage.get("unit") or ""
            qty = usage.get("quantity")
            for drug_idx, drug in enumerate(block.get("drugs") or (), 1):
                pos += 1
                lines.append({
                    "position": pos,
                    "rp_no": block.get("rp_no") or rp_idx,
                    "seq": drug_idx,
                    "drug_name": drug.get("name") or "",
                    "drug_code": drug.get("code") or "",
                    "code_type": drug.get("code_type") or "",
                    "amount": _normalize_decimal(drug.get("amount")) or "",
                    "unit": drug.get("unit") or "",
                    "usage": usage.get("name") or "",
                    "form": usage.get("form") or "",
                    "days": qty if unit_label == "日分" else None,
                    "times": qty if unit_label == "回分" else None,
                    "quantity": qty,
                    "quantity_unit": unit_label,
                })
        return {
            "present": True,
            "source_kind": dispensed.get("format") or "techo",
            "header": {
                "dispensed_on": rx.get("dispensed_on"),
                "dispensing_no": rx.get("dispensing_no"),
                "institution": _institution_name(rx.get("institution")),
                "department": rx.get("department") or "",
                "prescriber": rx.get("prescriber") or "",
                "pharmacy": _institution_name(rx.get("pharmacy")),
            },
            "lines": lines,
        }

    # すでに構造化された調剤資料レコード（lines 配列あり）
    lines = []
    for idx, row in enumerate(dispensed.get("lines") or (), 1):
        dosage = row.get("dosage") if isinstance(row.get("dosage"), dict) else {}
        qty, label = row.get("quantity"), row.get("quantity_unit") or ""
        lines.append({
            "position": row.get("position") or idx,
            "rp_no": row.get("rp_no") or 1,
            "seq": row.get("seq") or idx,
            "drug_name": row.get("drug_name", row.get("name", "")) or "",
            "drug_code": row.get("drug_code", row.get("code", "")) or "",
            "code_type": row.get("code_type") or "",
            "amount": _normalize_decimal(row.get("amount", dosage.get("amount", ""))) or "",
            "unit": row.get("unit", dosage.get("unit", "")) or "",
            "usage": row.get("usage") or "",
            "form": row.get("form") or "",
            "days": row.get("days", qty if label == "日分" else None),
            "times": row.get("times", qty if label == "回分" else None),
            "quantity": qty,
            "quantity_unit": label,
            **{key: row[key] for key in ("generic_name", "strength", "amount_basis", "potency", "unknown_reasons")
               if key in row},
        })
    return {
        "present": True,
        "source_kind": dispensed.get("read_source_kind") or dispensed.get("source_kind") or "techo",
        "header": {
            "dispensed_on": dispensed.get("dispensed_on"),
            "dispensing_no": dispensed.get("dispensing_no"),
            "institution": _institution_name(dispensed.get("source_institution") or dispensed.get("institution")),
            "department": dispensed.get("source_department") or dispensed.get("department") or "",
            **{key: dispensed[key] for key in ("read_source_id", "version", "source_position", "read_source_version")
               if key in dispensed},
            "prescriber": dispensed.get("prescriber") or "",
            "pharmacy": _institution_name(dispensed.get("pharmacy")),
        },
        "lines": lines,
    }


# These fields live only in the registered paper edition. The prescription itself
# owns its editable header, product, dosage, direction, days and preparation groups.
_PAPER_HEADER_FIELDS = ("expires_on", "residual_instruction", "split", "refill_count", "note_prep", "note_divided")
_PAPER_INSTRUCTIONS = ("split_current", "split_total", "portion_codes", "change_restrictions", "brand_preference",
                       "prep", "usage_supplements", "supplements")
_PAPER_LINE_FIELDS = ("origin_key", "origin_position", "seq", "code_type", *_PAPER_INSTRUCTIONS)
_COURSE_NAMES = frozenset(PaperRow._fields) - {"product", "master_name"}


def _same_legacy_dose(target, line):
    """振り直した剤番号ではなく、用法・日数・用量と各回の内訳で旧版の原行を絞る。"""
    dose = line.get("dosage") or {}
    direction = line.get("direction") or {}
    amount = target.get("amount")
    return (target.get("form") in (None, "", direction.get("form"))
            and (not dose.get("portions") or direction.get("form") == "1")
            and target.get("route") in (None, "", line.get("route"))
            and target.get("usage") == line.get("usage")
            and target.get("usage_code") in (None, "", direction.get("code"))
            and target.get("per_day") in (None, line.get("per_day"))
            and target.get("days") == line.get("days") and target.get("times") == line.get("times")
            and target.get("unit") == dose.get("unit") and target.get("potency", "1") == dose.get("potency", "1")
            and (amount == dose.get("amount") if amount else bool(dose.get("portions")))
            and (target.get("single") or "") == (dose.get("single") or "")
            and target.get("standard_unit") in (None, "", dose.get("standard_unit"))
            and (target.get("conversion") or "") == (dose.get("conversion") or "")
            and (target.get("portions") or []) == (dose.get("portions") or []))


def _line_product(line):
    return line.get("code_system"), line.get("drug_code")


def _product_code_relation(line, other):
    """両側が同じ体系の有効な薬品コードを持つときだけ、同一か別製品かを返す。"""
    key = product_key(*_line_product(line))
    other_key = product_key(*_line_product(other))
    if not key or not other_key or key[0] != other_key[0]:
        return None
    return key == other_key


def _paper_candidates(line, paper_lines, registered):
    """原本と登録のどちらに同じ薬が複数あっても、剤番号だけで対応を決めない。"""
    key = product_key(*_line_product(line))
    if not key:
        return []
    matches = [row for row in paper_lines if _product_code_relation(line, row) is True]
    position = line.get("origin_position", line.get("source_position"))
    origin = line.get("origin_key")
    if origin or position is not None:
        return [row for row in matches if (not origin or row.get("origin_key") == origin)
                and (position is None or type(position) is int and row.get("origin_position") == position)]
    repeated = len(matches) > 1 or registered[key] > 1
    if repeated and not line.get("usage"):
        return []
    if repeated or (line.get("dosage") or {}).get("portions"):
        return [row for row in matches if _same_legacy_dose(row, line)]
    # 原本・登録ともに製品が1行なら、剤番号の振り直しや均等な用量の訂正後も対応を保つ。
    return matches


def _unique_targets(candidates):
    """原本と登録明細の両方向に一意な組だけを返す。"""
    counts = Counter(row["origin_key"] for group in candidates for row in group if row.get("origin_key"))
    return [group[0] if len(group) == 1 and counts[group[0].get("origin_key")] == 1 else None
            for group in candidates]


def trace_positions(origin, lines):
    """原本の行番号はその版の採否記録からだけ読む。追加した行の空欄も残す。"""
    if not origin or "trace" not in origin:
        return None
    trace = _clean_trace(origin["trace"], origin.get("lines") or [])
    if len(trace["row_ids"]) != len(lines):
        raise InvalidFields(["paper_origin"])
    return trace["row_ids"]


def traced_lines(lines, origin):
    """保存する明細は変えず、版をまたぐ照合にだけ原本の行番号を添える。"""
    positions = trace_positions(origin, lines)
    if positions is None:
        return lines
    return [{**line, "origin_position": pos} for line, pos in zip(lines, positions, strict=True)]


def _paper_targets(current, lines):
    """登録時の採否を優先する。対応表のない旧版だけ、従来どおり一意に照合できる薬に限る。"""
    paper_lines = current.get("lines") or []
    positions = trace_positions(current, lines)
    if positions is not None:
        return [paper_lines[pos - 1] if pos is not None else None for pos in positions]
    registered = Counter(map(_line_product, lines))
    return _unique_targets([_paper_candidates(line, paper_lines, registered) for line in lines])


PAPER_SCHEDULE_UNTRANSCRIBED = "paper_schedule_untranscribed"
_PAPER_USAGE_SCHEDULE_KINDS = {"1": "taper", "3": "alternate_day"}
_PAPER_SCHEDULE_TEXT = (
    ("alternate_day", schedule_text.ALTERNATE_DAY),
    ("drug_holiday", re.compile(r"休薬|服薬休止|服用休止")),
    ("taper", re.compile(r"漸減|(?:日目|日後|翌日)[^、。]{0,15}?減量")),
    ("taper_increase", re.compile(r"漸増|(?:日目|日後|翌日)[^、。]{0,15}?増量")),
    ("alternating", re.compile(r"交互")),
)


def _paper_schedule_text_kinds(text, *, dose_range=True):
    """用法の続きや補足用法にある日程語だけを種類へ写す。日付や周期はここで作らない。"""
    if not isinstance(text, str):
        return set()
    compact = schedule_text.compact_note(text)
    kinds = set()
    if schedule_text.STOP.search(compact):
        kinds.add(("stop", compact))
    for part in schedule_text.paper_clauses(compact):
        timed = schedule_text.course_timing(part)
        dosing = timed[0] if timed else part
        daily, timing = schedule_text.note_schedule(dosing)
        if daily:
            kinds.add("daily")
        if timed:
            kinds.add(("course_timings", dosing))
            part = timed[1]
        if stated := schedule_text.stated_end(part):
            kinds.add(("end", stated))
            continue
        if key := schedule_text.spacing_key(part):
            kinds.add(key)
            continue
        if schedule_text.has_course_limit(part):
            kinds.add(("course_text", part))
            continue
        # 過去の経過（済み・した）だけの句は今後の指示ではない。
        # 「発熱があった場合は休薬」「発熱した場合は休薬」のように、条件の指定（場合・とき・時）に続く過去形は
        # 今後の指示であって過去の経過ではないので、過去扱いから外す。
        # 「あした」（明日）の「した」は過去形ではない。部分一致で未来の日程語を落とさない。
        past_marker = re.compile(r"済み|済|(?<!あ)した(?!ら|り|場合|とき|時)|あった(?!ら|り|場合|とき|時)|ありました|していた|してた(?!ら)|繰り返し(?!たら|れば|たり)|ことがあった")
        # 理由の接続（のため）で区切られた後続の句は、前の叙述が過去でも独立した指示になりうる
        # （「減量済みのため翌日から休薬」）。区切りのない接続（〜済みで増量など）は一文全体を過去の叙述とみなす。
        # 「休薬のため再診した」のように結果の句が過去の報告なら、理由の句も現在の指示ではない。
        segments = [seg for seg in re.split(r"のため", part) if seg]
        if segments and past_marker.search(segments[-1]):
            forward = []
        else:
            forward = [seg for seg in segments if not past_marker.search(seg)]
        for seg in forward:
            seg_dose = re.search(r"(?:増量|減量)(?:済み|済|した)", seg)
            kinds.update(kind for kind, pattern in _PAPER_SCHEDULE_TEXT
                         if pattern.search(seg) and not (seg_dose and kind in ("taper", "taper_increase")))
        frequency = schedule_text.has_frequency(part, dose_range=dose_range)
        weekdays = schedule_text.has_weekdays(part)
        if frequency:
            kinds.add(("frequency_text", part))
        if weekdays:
            kinds.add(("weekday_text", part))
        # 「週に1回服用」など、すでに周期として扱った回数は含めない。
        if timing and not (timed or frequency or weekdays):
            kinds.add(("course_timings", timing))
    return kinds


def _paper_schedule_kinds(target, *, dose_range=True):
    """処方せんQRの用法と補足から、登録行で照合する日程を集める。"""
    if not isinstance(target, dict):
        return set()
    kinds = _paper_schedule_text_kinds(target.get("usage"), dose_range=dose_range)
    for key in ("usage_supplements", "supplements"):
        for item in target.get(key) or ():
            if not isinstance(item, dict):
                continue
            # 薬品補足区分の1・3は一包化・変更不可。用法補足の区分だけを日程に使う。
            if key == "usage_supplements" and (kind := _PAPER_USAGE_SCHEDULE_KINDS.get(item.get("kind"))):
                kinds.add(kind)
            for field in ("label", "text"):
                kinds.update(_paper_schedule_text_kinds(item.get(field), dose_range=dose_range))
    return kinds


def _transcribed_schedule_kinds(line):
    """登録行の用法補足と服用間隔に写された日程の種類。無関係な自由文では埋めない。"""
    kinds = set()
    interval, alternate = directions.spacing(line)
    if interval == 2 or alternate:
        kinds.add("alternate_day")
    for item in (line.get("direction") or {}).get("supplements", ()):
        if item["kind"] == "1":
            kinds.add("taper")
        if item["kind"] in ("1", "3", "5"):
            kinds.update(_paper_schedule_text_kinds(item.get("text")))
    return kinds


def _confirmed_schedule_kind(rule):
    """同じ日程の確定指示だけを転記とみなす。毎日の指示では原文の未転記を消さない。"""
    if rule.get("kind") != "schedule" or rule.get("status") != "confirmed":
        return None
    value = rule.get("value") or {}
    pattern = value.get("pattern")
    if pattern == "titration":
        return "taper_increase" if value.get("direction") == "increase" else "taper"
    return {"cycle": "drug_holiday", "alternating": "alternating"}.get(pattern)


def has_untranscribed_special_schedule(target, line, schedules, *, slots, ends=()):
    """登録行とその対象期間・時点に絞った追加指示を照合する。原本から日程は生成しない。"""
    needed = _paper_schedule_kinds(target, dose_range=line.get("line_kind") != "topical")
    return _schedule_conflict(needed, line, schedules, slots, ends, accept_copy=True)


def has_schedule_conflict(target, line, schedules, *, slots, ends):
    """旧包では原本と登録欄の両方を照合する。転記した文だけでは服用日を確定しない。"""
    needed = _paper_schedule_kinds(target)
    for field in ("usage", "comment"):
        needed.update(_paper_schedule_text_kinds(line.get(field)))
    needed.update(_transcribed_schedule_kinds(line))
    return _schedule_conflict(needed, line, schedules, slots, ends, accept_copy=False)


def _schedule_conflict(needed, line, schedules, slots, ends, *, accept_copy):
    if not needed:
        return False
    if "daily" in needed:
        # 交互量と漸減は服用量だけが変わる場合がある。段階の空白は日別の照合で確かめる。
        if any(directions.spacing(line)) or any(
                rule.get("status") not in ("none", "not_applicable")
                and (rule.get("value") or {}).get("pattern") not in ("daily", "alternating", "titration")
                for rule in schedules or ()):
            return True
        needed.remove("daily")
    transcribed = _transcribed_schedule_kinds(line) if accept_copy else set()
    original = {k for k in needed if isinstance(k, tuple) and k[0] == "course_timings"}
    if original:
        # 期限や周期と併記した時点は登録欄での照合が必要。独立した記載も同じ薬の全欄で比べる。
        if not slots and needed - original:
            return True
        notes = original | transcribed
        if accept_copy:
            notes.update(_paper_schedule_text_kinds(line.get("comment")))
        timings = {k[1] for k in notes if isinstance(k, tuple) and k[0] == "course_timings"}
        if not schedule_text.matches_course_timings(timings, slots, line, standalone=len(timings) == 1):
            return True
        needed -= original
    for kind in tuple(needed):
        if isinstance(kind, tuple) and kind[0] == "end":
            if not all(schedule_text.matches_end(kind[1], end) for end in ends or [line.get("ended_on")]):
                return True
            needed.remove(kind)
    if schedules:
        # 同じ種類の用法補足があっても、一部の期間・時点だけの追加指示では原文を満たさない。
        transcribed.discard("alternate_day")
        transcribed = {kind for kind in transcribed if not isinstance(kind, frozenset)}
    # 回数や日数も指定した句は、同文の転記だけでは確定とみなさない。
    structured = ("week_count", "interval", "cycle", "course_text")
    needed -= {k for k in transcribed if not isinstance(k, tuple) or k[0] not in structured}
    needed.difference_update(map(_confirmed_schedule_kind, schedules))
    return any(not schedule_text.matches_spacing(kind, line, schedules, slots) for kind in needed)


def _legacy_codes(target, line):
    """旧版は薬と用法、内訳まで一致しなければ、元のコードを現在の量に割り当てない。"""
    if target and (line.get("dosage") or {}).get("portions") and _same_legacy_dose(target, line):
        return target.get("portion_codes") or []
    return []


def registered_codes(record):
    """確定明細の順で時点コードを読む。旧版の行や指紋自体には補完しない。"""
    lines = record["lines"]
    origin = record.get("paper_origin") or {}
    if "trace" not in origin and any(any(row.get("portion_codes") or ()) for row in origin.get("lines", ())):
        return [line.get("portion_codes") or _legacy_codes(target, line)
                for line, target in zip(lines, _paper_targets(origin, lines), strict=True)]
    return [line.get("portion_codes") or [] for line in lines]


def _registered_snapshot(registered):
    """処方自身が持つ確定値を優先し、当該版の対応先からのみ紙固有の項目を読む。"""
    current = registered.get("paper_origin") if isinstance(registered, dict) else None
    if not isinstance(current, dict):
        return _normalize_snapshot(registered)
    lines = registered.get("lines") or []
    targets = _paper_targets(current, lines)
    snap = _normalize_snapshot({**{k: current[k] for k in _PAPER_HEADER_FIELDS if k in current}, **registered})
    for line, row, target in zip(lines, snap["lines"], targets, strict=True):
        if target:
            source = _normalize_line_entry(target, row["position"])
            for key in _PAPER_LINE_FIELDS:
                if key not in target or key in line:
                    continue
                if key in ("split_current", "split_total") and not current.get("split"):
                    # 分割指示を取り消した版では、原行に残った数量を今回分として扱わない。
                    continue
                if key == "portion_codes":
                    if "trace" not in current and not _legacy_codes(target, line):
                        continue
                    if len(source[key]) != len(row["portions"]):
                        continue
                row[key] = source[key]
        else:
            # An inserted or unresolved row must not claim a paper key derived from a reused Rp number.
            row["origin_key"] = f"registered:{row['position']}"
            row["origin_position"] = None
    return snap


def _registration_defaults(original, registered, line):
    """同じレセプトコードの薬名や正式用法名から一意に決まる登録時の表記差を区別する。"""
    derived = set()
    if (not original["drug_name"] and original["drug_code"] and original["code_type"] == "receipt"
            and all(original[k] == registered[k] for k in ("drug_code", "code_system", "code_type"))):
        derived.add("drug_name")
    direction = line.get("direction") if isinstance(line.get("direction"), dict) else {}
    if (direction.get("edition") == usage_master.EDITION and original["usage"] == registered["usage"]
            and registered["usage_code"] and registered["usage_code"] == direction.get("code")
            and (not original["usage_code"] or original["per_day"] is None)):
        entry = usage_master.official_name(registered["usage"])
        if entry and entry["code"] == registered["usage_code"]:
            if not original["usage_code"]:
                derived.add("usage_code")
            if original["per_day"] is None and registered["per_day"] == entry["per_day"]:
                derived.add("per_day")
    return derived


def _extract_registered_layer(registered, snap):
    """確定・登録処方を登録処方層へ正規化する。非公開キーは含めない。"""
    if registered is None:
        return {"present": False, "source_kind": None, "header": {}, "lines": []}
    header = {
        **snap["header"],
        **({"expires_on": snap["meta"]["expires_on"]} if "expires_on" in snap["meta"] else {}),
        "prescription_id": registered.get("prescription_id"),
        "version": snap["version"],
        "issued_on_basis": registered.get("issued_on_basis"),
        "read_source_kind": registered.get("read_source_kind"),
    }
    return {
        "present": True,
        "source_kind": registered.get("read_source_kind") or "manual",
        "header": header,
        "lines": snap["lines"],
        **({"trace": deepcopy(registered["paper_origin"]["trace"])}
           if "trace" in (registered.get("paper_origin") or {}) else {}),
    }


def _extract_paper_layer(paper_data):
    """紙の原指示を原指示層へ正規化する。"""
    if paper_data is None:
        return {"present": False, "source_kind": None, "header": {}, "lines": []}
    origin = extract_paper_origin(paper_data) if (
        isinstance(paper_data, dict) and paper_data.get("format") == "rx" and "prescriptions" in paper_data
    ) else _normalize_snapshot(paper_data)
    if "header" in origin:
        header = {**origin["header"], "version": origin["version"], "expires_on": origin["meta"].get("expires_on")}
        lines = origin["lines"]
    else:
        header = {
            "issued_on": origin["issued_on"],
            "institution": origin["institution"],
            "department": origin["department"],
            "prescriber": origin["prescriber"],
            "expires_on": origin["expires_on"],
            "residual_instruction": origin["residual_instruction"],
            "split": origin["split"],
            "refill_count": origin["refill_count"],
            "note_prep": origin["note_prep"],
            "note_divided": origin["note_divided"],
        }
        lines = origin["lines"]
    return {"present": True, "source_kind": "rx", "header": header, "lines": lines}


def _compare_with_dispensed(left_lines, dispensed_lines):
    """処方（原指示または登録処方）と調剤結果の行差分を返す。差異の理由は推測しない。"""
    def _norm_name(text):
        return unicodedata.normalize("NFKC", text or "").strip()

    diffs = []
    max_len = max(len(left_lines), len(dispensed_lines))
    for idx in range(max_len):
        left = left_lines[idx] if idx < len(left_lines) else None
        right = dispensed_lines[idx] if idx < len(dispensed_lines) else None
        if left is None:
            diffs.append({"index": idx + 1, "status": "dispensed_only",
                          "dispensed": {"drug_name": right["drug_name"], "amount": right["amount"],
                                        "unit": right["unit"], "days": right["days"]}})
            continue
        if right is None:
            diffs.append({"index": idx + 1, "status": "not_in_dispensed",
                          "prescribed": {"drug_name": left["drug_name"], "amount": left["amount"],
                                         "unit": left["unit"], "days": left["days"]}})
            continue
        changed = []
        if _norm_name(left["drug_name"]) != _norm_name(right["drug_name"]) or (
            left.get("drug_code") and right.get("drug_code") and left["drug_code"] != right["drug_code"]
        ):
            changed.append("drug")
        if left.get("amount") != right.get("amount") or left.get("unit") != right.get("unit"):
            changed.append("amount")
        if left.get("days") != right.get("days"):
            changed.append("days")
        if left.get("times") != right.get("times"):
            changed.append("times")
        if _norm_name(left.get("usage")) != _norm_name(right.get("usage")):
            changed.append("usage")
        diffs.append({
            "index": idx + 1,
            "status": "different" if changed else "same",
            "changed_fields": changed,
            "prescribed": {"drug_name": left["drug_name"], "drug_code": left.get("drug_code") or "",
                           "amount": left.get("amount") or "", "unit": left.get("unit") or "",
                           "days": left.get("days"), "usage": left.get("usage") or ""},
            "dispensed": {"drug_name": right["drug_name"], "drug_code": right.get("drug_code") or "",
                          "amount": right.get("amount") or "", "unit": right.get("unit") or "",
                          "days": right.get("days"), "usage": right.get("usage") or ""},
        })
    return {
        "has_differences": any(d["status"] != "same" for d in diffs),
        "line_count_diff": len(dispensed_lines) - len(left_lines),
        "rows": diffs,
    }


def _reviewed_comparison(review, left_lines, dispensed_lines):
    """A proposal never establishes row identity. Use the checked, potentially many-to-many edges."""
    if not review["pairs"]:
        return None
    rows = []
    for result in review["comparisons"]:
        changed = [name for name, value in result["fields"].items() if value["status"] == "different"]
        unknown = any(value["status"] == "unknown" for value in result["fields"].values())
        rows.append({"prescription_position": result["prescription_position"],
                     "source_position": result["source_position"], "changed_fields": changed,
                     "status": "different" if changed else "unknown" if unknown else "same"})
    for edge in review["pairs"]:
        if edge.get("unmatched_reason"):
            rows.append({**edge, "status": "dispensed_only" if edge.get("source_position") else "not_in_dispensed"})
    return {"has_differences": any(row["status"] not in ("same", "unknown") for row in rows),
            "line_count_diff": len(dispensed_lines) - len(left_lines), "rows": rows}


def three_layer_view(paper, registered, dispensed, *, review=None, creating=False, saved=False):
    """紙と手帳を同時に読んでも、原指示・登録処方・調剤結果の3層を混ぜずに構造化して返す（R08）。"""
    origin_layer = _extract_paper_layer(paper)
    registered_snap = _registered_snapshot(registered) if registered is not None else None
    registered_layer = _extract_registered_layer(registered, registered_snap)
    dispensed_layer = _extract_dispensed_layer(dispensed)
    registered_lines = None
    if registered is not None and isinstance(registered.get("paper_origin"), dict):
        registered_lines = registered.get("lines")

    comparisons = {
        "origin_vs_registered": (
            _recheck_snapshots(_normalize_snapshot(paper), registered_snap, registered_lines=registered_lines)
            if origin_layer["present"] and registered_layer["present"] else None
        ),
        "registered_vs_dispensed": (
            _reviewed_comparison(review, registered_layer["lines"], dispensed_layer["lines"]) if review is not None
            else _compare_with_dispensed(registered_layer["lines"], dispensed_layer["lines"])
            if registered_layer["present"] and dispensed_layer["present"] else None
        ),
        "origin_vs_dispensed": (
            _compare_with_dispensed(origin_layer["lines"], dispensed_layer["lines"])
            if review is None and origin_layer["present"] and dispensed_layer["present"] else None
        ),
    }

    has_paper = origin_layer["present"]
    has_reg = registered_layer["present"]
    has_disp = dispensed_layer["present"]

    if creating:
        mode = "simultaneous" if has_paper and has_disp else "paper_first" if has_paper else "techo_first"
        action = "register_and_link_dispensed" if has_disp else "register_paper"
        counts = {"prescriptions": 1, "orders": 1,
                  "dispensing_documents": int(has_disp and dispensed.get("read_source_id") is None)}
    elif saved:
        mode = "registered_with_both" if has_paper and has_disp else "view_registered"
        action = "review_three_layers" if has_paper and has_disp else "view_only"
        counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
    elif not has_reg:
        if has_paper and has_disp:
            mode, action = "simultaneous", "register_paper_and_link_dispensed"
            counts = {"prescriptions": 1, "orders": 1, "dispensing_documents": 1}
        elif has_paper:
            mode, action = "paper_first", "register_paper"
            counts = {"prescriptions": 1, "orders": 1, "dispensing_documents": 0}
        elif has_disp:
            mode, action = "techo_first", "hold_or_register_from_original"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 1}
        else:
            mode, action = "empty", "none"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
    else:
        if has_disp and not has_paper:
            mode, action = "link_dispensed_to_existing", "link_dispensed"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 1}
        elif has_paper and not has_disp:
            # 既存登録済みに対する後着の紙は調剤資料化せず、比較・正式訂正の導線に限定する。
            mode, action = "paper_after_registered", "compare_or_correct"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
        elif has_paper and has_disp:
            mode, action = "registered_with_both", "review_three_layers"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}
        else:
            mode, action = "view_registered", "view_only"
            counts = {"prescriptions": 0, "orders": 0, "dispensing_documents": 0}

    return {
        "layers": {
            "paper_origin": origin_layer,
            "registered": registered_layer,
            "dispensed": dispensed_layer,
        },
        "comparisons": comparisons,
        "workflow": {
            "mode": mode,
            "action": action,
            "projected_counts": counts,
            "layers_separated": True,
        },
    }


# ---------------------------------------------------------------------------
# R06/R08 永続化・読戻し・一括取得・旧クライアント保護・コピー非複写（0080）
# ---------------------------------------------------------------------------

_PAPER_ORIGIN_KEYS = frozenset({
    "source_kind", "source_version", "issued_on", "prescription_kind",
    "institution", "department", "prescriber", "expires_on", "residual_instruction",
    "split", "refill_count", "note_prep", "note_divided", "prep_groups", "mixes",
    "lines", "version", "basis", "work_digest", "trace",
})
_PAPER_LINE_KEYS = frozenset({
    "origin_key", "origin_position", "position", "rp_no", "seq",
    "drug_name", "drug_code", "code_type", "code_system",
    "amount", "unit", "potency", "single", "portions", "portion_codes",
    "standard_unit", "conversion", "usage", "usage_code", "form", "route",
    "per_day", "days", "times", "split_current", "split_total",
    "change_restrictions", "brand_preference", "prep", "usage_supplements", "supplements",
})
_ALLOWED_PREP_KINDS = frozenset({"one_pack", "crush"})
_ALLOWED_RESTRICTIONS = frozenset({
    "generic_prohibited", "form_prohibited", "strength_prohibited", "form_and_strength_prohibited",
})


def _clean_positive_int_opt(value, low, high):
    if value is None:
        return None
    if type(value) is not int or not low <= value <= high:
        raise InvalidFields(["paper_origin"])
    return value


def _clean_trace(trace, lines):
    """元行は採用または除外のどちらか1回。追加した処方行だけが対応先を持たない。"""
    if not isinstance(trace, dict) or set(trace) != {"row_ids", "excluded"}:
        raise InvalidFields(["paper_origin"])
    row_ids, excluded = trace["row_ids"], trace["excluded"]
    if not isinstance(row_ids, list) or not isinstance(excluded, list):
        raise InvalidFields(["paper_origin"])
    positions = [pos for pos in row_ids if pos is not None] + excluded
    if (any(type(pos) is not int for pos in positions)
            or sorted(positions) != list(range(1, len(lines) + 1))
            or any(type(row.get("origin_position")) is not int or row["origin_position"] != index
                   for index, row in enumerate(lines, 1))
            or len({row.get("origin_key") for row in lines}) != len(lines)):
        raise InvalidFields(["paper_origin"])
    return {"row_ids": list(row_ids), "excluded": sorted(excluded)}


def read_origin(read):
    """読取セッションが検証した採否だけを保存し、読取キーや患者欄を転記しない。"""
    origin = clean_paper_origin(read["paper_origin"])
    terms = read["terms"]
    origin["trace"] = _clean_trace({"row_ids": terms.get("row_ids"), "excluded": terms.get("excluded", [])},
                                   origin["lines"])
    return origin


def _checked_codes(line, index, codes, previous):
    """通常の用量・用法検証済みの各回にだけコードを結び付ける。"""
    dose = line.get("dosage") or {}
    portions = dose.get("portions") or []
    if ((line.get("direction") or {}).get("form") != "1" or len(portions) != len(codes)
            or previous and any((previous.get("dosage") or {}).get(k) != dose.get(k)
                                for k in ("portions", "unit", "potency"))):
        raise InvalidFields([f"lines.{index}.dosage.portions"])
    if previous and any(previous.get(key) != line.get(key) for key in
                        ("usage", "direction", "per_day", "timings", "interval_days")):
        raise InvalidFields([f"lines.{index}.timings"])
    return _portion_codes(codes, portions)


def _paper_row_id(target):
    return (target["origin_key"], target.get("origin_position")) if target else None


def paper_row(line, *, source=None, master_name=None):
    """読取時の確定値と、登録・訂正した明細を同じ単位で比べる。"""
    if source is not None:
        # 211・221・241 と総量の反映後に、登録と同じ用法・回数・用量の正規化を通す。
        # 未確定の欄は空のまま残し、入力後の通常検査で必須項目を確かめる。
        master_name = line.get("drug_name") or master_name
        normalized = dict(line)
        directions.clean(line, normalized, [])
        line = normalized
    direction, dose = line.get("direction") or {}, line.get("dosage") or {}
    code = direction.get("code")
    entry = usage_master.direction_masters([line]).get(code)
    timings = line.get("timings") or (entry or {}).get("timings", ())
    # 原本に記載のある211・221・241を空欄で保留した場合、記載なしを示す値を照合に使わない。
    conversion = dose.get("conversion")
    single, portions = dose.get("single"), tuple(dose.get("portions") or ())
    if source is not None:
        if source.has_conversion and not conversion:
            conversion = None
        if source.single_count and not single:
            single = None
        if source.has_portions and not portions:
            portions = None
    return PaperRow(product=product_key(*_line_product(line)), master_name=master_name,
                    form=None if source and source.form_unresolved else direction.get("form") or None,
                    form_name=direction.get("form_name") or None, route=line.get("route") or None,
                    usage=(code, line["usage"]) if code else None,
                    supplements=tuple((s["kind"], s["text"]) for s in direction.get("supplements", ())) or None,
                    timings=tuple(sorted(timings)) or None, interval_days=line.get("interval_days"),
                    per_day=line.get("per_day"), days=line.get("days"), times=line.get("times"),
                    amount=dose.get("amount") or None, unit=dose.get("unit") or None, potency=dose.get("potency") or None,
                    standard_unit=dose.get("standard_unit") if conversion is not None else None, conversion=conversion,
                    single=single, portions=portions)


def _read_products(rows):
    """旧版と共通の形式で、読取時に確定した製品と辞書名を原行順で保持する。"""
    return tuple((row.product, row.master_name) for row in rows)


def _drug_evidence(product, name, master):
    """辞書名を含む薬名は取り違えの検出に限って使い、製品の対応を確定しない。"""
    return product, tuple(dict.fromkeys(value for value in (name, master) if value))


def _original_course(line):
    """読取時の確定値がない旧版では、原本の明記と正式用法名から分かる範囲で比べる。"""
    name = line.get("usage")
    entry = usage_master.official_name(name)
    code = line.get("usage_code") or (entry or {}).get("code") or (usage_master.DUMMY_CODE if name else None)
    direction = {"form": line.get("form"), "code": code, "edition": usage_master.EDITION}
    return paper_row({**line, "direction": direction, "dosage": line})


def _course_values(row):
    return {name: getattr(row, name) for name in _COURSE_NAMES}


def _read_courses(rows):
    """原文とは別に、読取時に照合した項目だけを保存する。未確定の欄は補わない。"""
    return list(map(_course_values, rows))


def _course_tuple(value):
    return tuple(map(_course_tuple, value)) if isinstance(value, list) else value


def _stored_rows(original):
    """旧版に欠けている照合値は第1版の原文から読めるものだけを使う。"""
    lines = original["lines"]
    products, courses = original.get("read_products"), original.get("read_courses")
    for entries in (products, courses):
        if entries is not None and (not isinstance(entries, list) or len(entries) != len(lines)):
            raise InvalidFields(["paper_origin"])
    rows = []
    for index, line in enumerate(lines):
        entry = products[index] if products is not None else (None, None)
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            raise InvalidFields(["paper_origin"])
        product, master = entry
        if master is not None and not isinstance(master, str):
            raise InvalidFields(["paper_origin"])
        if product is not None:
            if not isinstance(product, list) or len(product) != 2 or not product_key(*product):
                raise InvalidFields(["paper_origin"])
            product = tuple(product)
        if courses is None:
            row = _original_course(line)._replace(product=product, master_name=master)
        else:
            course = courses[index]
            if not isinstance(course, dict) or course.keys() != _COURSE_NAMES:
                raise InvalidFields(["paper_origin"])
            row = PaperRow(product, master, **{k: _course_tuple(v) for k, v in course.items()})
        rows.append(row)
    return lines, rows


def _course_key(origin, product):
    """手入力の追加行は原行を持たないので、製品ごとに分ける。"""
    return origin or (None, product)


def _related_keys(origin, groups, possible):
    """薬名などでしか比べられない行から先は、原コードか製品が共通の別行を経由する。"""
    related = groups[origin].copy()
    pending = related.copy()
    checked = set()
    while pending:
        key = pending.pop()
        checked.add(key)
        for peer in possible[key]:
            related.update(groups[peer])
            # 同じ行の薬名だけで推測を重ねない。たとえば屋号なしの1行から別々の屋号を結ばない。
            pending.update(groups[peer] - checked - {peer})
    return related


class _Course(NamedTuple):
    """同じ製品の別明細と区別できる項目だけを持つ。原文や保存用の読取値は変えない。"""
    product: tuple[str, str] | None
    master_name: str | None
    fields: dict


def _confirmed_course(row, *, registered=None):
    """原本の未確定値は比較しない。検証済みの登録明細では「指定なし」も確定した値。"""
    fields = _course_values(row)
    if registered is None or not registered.get("direction"):
        fields = {name: value for name, value in fields.items() if value is not None}
    else:
        # 用法から分かる時点とは別に、登録明細同士では時点欄が空かどうかも照合する。
        fields["entered_timings"] = tuple(sorted(registered.get("timings") or ()))
    return _Course(row.product, row.master_name, fields)


class _PaperProducts:
    """原コードによる取り違えの検出と、読取時に確定した製品の対応を分ける。"""

    def __init__(self, price_links, lines, read_rows):
        from pharmacy_read_draft import PRICE_CODE_TYPES

        self.aliases = {}
        self.names = {}
        for system, code, receipt, name in price_links:
            key = system, code
            product = product_key("mhlw_medicine", receipt)
            if not product or system not in PRICE_CODE_TYPES or self.aliases.get(key, product) != product:
                raise InvalidFields(["paper_origin"])
            self.aliases[key] = product
            self.names.setdefault(product, set()).add(name)
        self.linked_systems = {(system, product) for (system, _), product in self.aliases.items()}
        if read_rows is None:
            read_rows = list(map(_original_course, lines))
        if len(read_rows) != len(lines):
            raise InvalidFields(["paper_origin"])
        excluded = excluded_medicines()
        self.sources = []
        rows = []
        for line, row in zip(lines, read_rows, strict=True):
            system, code = line.get("code_type") or line.get("code_system"), line.get("drug_code")
            source = (system, code) if system and code and code.strip("0") and code not in excluded else None
            self.sources.append(source)
            product = self.aliases.get(source) or row.product or product_key(line.get("code_system") or system, code)
            rows.append(_confirmed_course(row._replace(product=product)))
        self.original = _PaperBindings(self.normalized(lines), lines, rows)

    def normalized(self, lines):
        """照合用の複製だけコードをそろえる。屋号のない薬名を介して異なる屋号を結ばない。"""
        from pharmacy_read_draft import drug_name_conflict

        result = []
        for line in lines:
            key = line.get("code_system") or line.get("code_type"), line.get("drug_code")
            product = self.aliases.get(key, key)
            name = line.get("drug_name")
            if name and product in self.names:
                names = self.names[product]
                if any(drug_name_conflict(name, known) for known in names):
                    raise InvalidFields(["paper_origin"])
                names.add(name)
            if product != _line_product(line) and product_key(*product):
                line = {**line, "code_system": product[0], "drug_code": product[1]}
            result.append(line)
        return result

    def bindings(self, lines, targets):
        # 製品コードをそろえるのは照合値だけ。時点を引き継ぐ先には保存する明細を渡す。
        rows = [_confirmed_course(paper_row(line), registered=line) for line in self.normalized(lines)]
        return _PaperBindings(lines, targets, rows)

    def comparable(self, left, right):
        """別製品と判別できない組では、除外や選び直しの前後で指示の取り違えを調べる。"""
        from pharmacy_read_draft import drug_name_conflict

        product, names = left
        other, other_names = right
        if product and other:
            if product == other:
                return True
            if (product[0] == other[0] or (product[0], other) in self.linked_systems
                    or (other[0], product) in self.linked_systems):
                return False
        # 原本と辞書の両方が空欄でも、別製品と断定できない。
        return not any(drug_name_conflict(a, b) for a in names for b in other_names)

    def course_links(self, previous, current):
        """原本全体と登録前後の行をつなぎ、用法・用量を照合する範囲を両方向でそろえる。"""
        by_code = defaultdict(set)
        drugs = defaultdict(set)

        def include(origin, source, drug):
            key = _course_key(origin, drug[0])
            drugs[key].add(drug)
            for kind, code in (("original", source), ("product", drug[0])):
                if code is not None:
                    by_code[kind, code].add(key)

        for source, (origin, _, drug) in zip(self.sources, self.original.courses, strict=True):
            include(origin, source, drug)
        for edition in (previous, current):
            for origin, _, drug in edition.courses:
                include(origin, None, drug)

        # 除外した原行も経由する。製品の確定と、指示を取り違える可能性のある範囲は別に扱う。
        groups = {key: {key} for key in drugs}
        for keys in by_code.values():
            group = set().union(*(groups[key] for key in keys))
            for key in group:
                groups[key] = group

        possible = defaultdict(set)
        for left, right in combinations(drugs, 2):
            if right not in groups[left] and any(
                    self.comparable(a, b) for a in drugs[left] for b in drugs[right]):
                possible[left].add(right)
                possible[right].add(left)
        related = {key: _related_keys(key, groups, possible) for key in current.by_origin}
        # 製品を選び直すと同時に別の薬が消えた場合は、薬だけではどちらを残したか決められない。
        for edition, receiving in ((previous, current), (current, previous)):
            replaced, removed = edition.changed_courses(receiving, self.comparable)
            for key in replaced:
                for peer in removed | replaced:
                    related[key].update(groups[peer])
        return related


class _PaperBindings:
    """採用した原行、同じ製品の別明細、対応のない追加行を同じ版の中で照合する。"""

    def __init__(self, lines, targets, rows):
        self.lines = lines
        self.targets = targets
        self.rows = rows
        self.by_origin = {}
        self.origin_products = {}
        self.by_product = {}
        self.groups = {}
        self.courses = []
        for index, (row, target) in enumerate(zip(lines, targets, strict=True), 1):
            course = rows[index - 1]
            product = course.product
            origin = _paper_row_id(target)
            entry = (index, row, target)
            self.courses.append((origin, course, _drug_evidence(product, row.get("drug_name"), course.master_name)))
            if origin:
                self.by_origin[origin] = entry
                self.origin_products[origin] = product
            self.by_product.setdefault(product, []).append(entry)
            self.groups.setdefault((product, origin), []).append(entry)

    def counts(self):
        return Counter({key: len(rows) for key, rows in self.groups.items()})

    def _drug(self, origin):
        index = self.by_origin[origin][0]
        return self.courses[index - 1][2]

    def loses_origin(self, receiving, comparable):
        """原行や保存済みの時点が消えるとき、削除か訂正かを区別できない組を探す。"""
        missing = [self._drug(key) for key in self.by_origin.keys() - receiving.by_origin.keys()]
        # 原行のない旧明細でも、製品が変わって時点の引継ぎ先がなくなる場合は同じ照合が必要。
        missing.extend(drug for line, (origin, row, drug) in zip(self.lines, self.courses, strict=True)
                       if origin is None and line.get("portion_codes") and row.product not in receiving.by_product)
        unmatched = [drug for origin, _, drug in receiving.courses if origin is None]
        return any(comparable(old, new) for old in missing for new in unmatched)

    def changed_courses(self, receiving, comparable):
        """薬を選び直した行と、もう一方の版に残っていない行を分ける。"""
        replaced, removed = set(), set()
        for key, row, drug in self.courses:
            if receiving._counterpart(key, row) is None:
                removed.add(_course_key(key, row.product))
            elif key and not comparable(drug, receiving._drug(key)):
                replaced.add(key)
        return replaced, removed

    def related_courses(self, keys):
        """取り違えの可能性がある行を、その版の順に返す。"""
        return [(key, row) for key, row, _ in self.courses if _course_key(key, row.product) in keys]

    def _counterpart(self, origin, row):
        """もう一方の版に残った原行。原行のない手入力分は内容が同じ場合だけ参照する。"""
        if origin:
            entry = self.by_origin.get(origin)
            return self.rows[entry[0] - 1] if entry else None
        if any(self.rows[i - 1] == row for i, _, _ in self.groups.get((row.product, None), ())):
            return row
        return None

    def matching_origins(self, original):
        """原行の対応を推定し直すには、製品と原本で確定した用法・用量がともに一致する必要がある。"""
        candidates = [
            [line for line, source in zip(original.lines, original.rows, strict=True)
             if source.product and source.product == row.product
             and (source.fields.get("usage") or source.fields.get("amount") or source.fields.get("portions"))
             and source.fields.items() <= row.fields.items()]
            for row in self.rows
        ]
        # 追加明細も一意性の検査に含めるが、原行の移動元にはしない。
        return {_paper_row_id(target): origin
                for target, (origin, _, _) in zip(_unique_targets(candidates), self.courses, strict=True)
                if target and origin}


def _distinguishes(expected, other, actual, retained, *, reverse):
    """別行を示す値が一つでもあれば False、区別できる値がなければ None を返す。"""
    identified = None
    for field in expected.keys() & other.keys() & actual.keys():
        wanted, alternative, value = expected[field], other[field], actual[field]
        if wanted == alternative:
            continue
        # 訂正で初めて差が付いた項目は、訂正前の行を区別できない。
        known = retained is not None and field in retained
        if reverse and retained is not None and (not known or retained[field] == value):
            continue
        if value == alternative:
            return False
        if value == wanted or known and retained[field] == alternative:
            identified = True
    return identified


def _course_checks(origin, left, right, peers, *, reverse, previous):
    """原行ごとに照合結果を返す。手入力の行はそれぞれ別の候補として扱う。"""
    index, _, target = left.by_origin[origin]
    expected = left.rows[index - 1]
    actual = right.rows[right.by_origin[origin][0] - 1]
    for i, (other_id, other) in enumerate(peers):
        if other_id == origin:
            continue
        # 手入力の行が以前からあったかは、紙の原本からは分からない。
        receiving = previous if reverse and not other_id else right
        retained = receiving._counterpart(other_id, other)
        result = _distinguishes(expected.fields, other.fields, actual.fields,
                                retained.fields if retained else None, reverse=reverse)
        peer = left.by_origin[other_id][2] if other_id else None
        if result is not None or any((target.get(k) or None) != ((peer or {}).get(k) or None) for k in _PAPER_INSTRUCTIONS):
            yield (reverse, other_id or i), result


def _courses_agree(origin, original, previous, current, keys, *, excluded, restored):
    """原本か直前版で区別でき、どちらの確定値とも矛盾しないことを双方向で確かめる。"""
    old, new = previous.related_courses(keys), current.related_courses(keys)
    if previous is not original and old == new and origin not in restored:
        # コメントだけの訂正などでは、既に決まった対応を推定し直さない。
        return True
    sources = [(previous, old)]
    if previous is not original and origin in original.by_origin:
        sources.append((original, original.related_courses(keys)))
    identified, ambiguous = set(), set()
    for source, courses in sources:
        for left, right, peers, reverse in ((source, current, courses, False), (current, source, new, True)):
            for pair, result in _course_checks(origin, left, right, peers, reverse=reverse, previous=previous):
                if result is False:
                    return False
                if result:
                    identified.add(pair)
                # 以前に除外した行との矛盾は調べる。対応を戻すときは除外行とも区別できる必要がある。
                elif origin in restored or pair[1] not in excluded:
                    ambiguous.add(pair)
    return ambiguous <= identified


def _same_registered_course(before, after):
    """登録明細同士では、原本にない時点や間隔も照合する。コメントや振り直した番号は含めない。"""
    return all(before.get(key) == after.get(key) for key in (
        "usage", "direction", "line_kind", "route", "per_day", "timings", "interval_days", "days", "times", "dosage"))


def _restore_bindings(original, previous, current, conflicts):
    """一意に判明した採用行同士の入れ替わりだけを直し、直前版を再照合できる形にする。"""
    old, new = previous.matching_origins(original), current.matching_origins(original)
    targets = list(previous.targets)
    # 一方の行だけの付け替えで、別の原行や手入力の行が失われないようにする。
    pending, restored = set(conflicts), set()
    while pending:
        origin = pending.pop()
        if origin in restored:
            continue
        assigned = old.get(origin)
        if not assigned or assigned == origin:
            raise InvalidFields(["paper_origin"])
        target = previous.by_origin[origin][2]
        if origin in current.by_origin:
            revised = current.by_origin[origin][2]
            if new.get(origin) != origin or (target.get("portion_codes") or []) != (revised.get("portion_codes") or []):
                raise InvalidFields(["paper_origin"])
        targets[previous.by_origin[assigned][0] - 1] = target
        restored.add(origin)
        pending.add(assigned)
    return _PaperBindings(previous.lines, targets, previous.rows), restored


def _binding_conflicts(products, previous, current, *, trace, excluded, restored=()):
    """製品の移動と指示の移動を、原行を推定し直した場合も同じ条件で調べる。"""
    before, after = previous.counts(), current.counts()
    moved = {product for product, _ in before - after} & {product for product, _ in after - before}
    links = products.course_links(previous, current)
    conflicts = set()
    for origin, (_, line, _) in current.by_origin.items():
        product, replacement = previous.origin_products[origin], current.origin_products[origin]
        if product != replacement and (not trace or product in moved or replacement in moved):
            conflicts.add(origin)
            continue
        if not trace and (len(previous.by_product[product]) > 1 or len(current.by_product[product]) > 1):
            # 対応表がない旧版の同一製品は、用法・用量が同じ明細だけを引き継ぐ。
            same = _same_legacy_dose if previous is products.original else _same_registered_course
            if not same(previous.by_origin[origin][1], line):
                conflicts.add(origin)
                continue
        if not _courses_agree(origin, products.original, previous, current, links[origin],
                              excluded=excluded, restored=restored):
            conflicts.add(origin)
    return conflicts


def _paper_sources(products, previous, current, *, prior, trace, excluded):
    """原行の受け手を検証し、用法と各回の量を比較する直前版の明細を返す。"""
    if not current.by_origin.keys() <= previous.by_origin.keys():
        raise InvalidFields(["paper_origin"])
    if prior and not trace and previous.loses_origin(current, products.comparable):
        raise InvalidFields(["paper_origin"])
    conflicts = _binding_conflicts(products, previous, current, trace=trace, excluded=excluded)
    if conflicts:
        if not prior or not trace or trace == prior["trace"]:
            raise InvalidFields(["paper_origin"])
        previous, restored = _restore_bindings(products.original, previous, current, conflicts)
        if _binding_conflicts(products, previous, current, trace=trace, excluded=excluded, restored=restored):
            raise InvalidFields(["paper_origin"])
    return {key: previous.by_origin[key][1] for key in current.by_origin} if prior else {}


def _bind_legacy_correction(saved, current):
    """照合済みの明細から旧版で保存した時点を引き継ぐ。"""
    for (product, origin), sources in saved.groups.items():
        if product not in current.by_product:
            continue
        for _, source, prior in sources:
            previous = _legacy_codes(prior, source)
            stored = source.get("portion_codes")
            if not (stored or any(previous)):
                continue
            matches = current.groups.get((product, origin), [])
            if not prior:
                # 原本と対応しなくても、訂正前後で登録済みの用法・用量が一意なら時点を保つ。
                if sum(_same_registered_course(source, row) for _, row, _ in sources) != 1:
                    raise InvalidFields(["paper_origin"])
                matches = [item for item in matches if _same_registered_course(source, item[1])]
            if len(matches) != 1:
                raise InvalidFields(["paper_origin"])
            index, line, target = matches[0]
            codes = _legacy_codes(target, line)
            if stored and codes == previous:
                codes = stored
            if not any(codes):
                raise InvalidFields(["paper_origin"])
            checked = _checked_codes(line, index, codes, source)
            if stored:
                # 原本から参照するだけの旧明細に新しい項目を書き込まない。
                line["portion_codes"] = checked


def bind_paper_lines(origin, lines, *, before=None, editing_lines=False, read_rows=None, price_links=(),
                     original_rows=None):
    """原本の行識別を固定し、採用した行の時点だけを登録処方へ渡す。"""
    prior = (before or {}).get("paper_origin") or {}
    trace = origin.get("trace")
    old = prior.get("trace")
    if old:
        if not trace:
            raise ValueError("stale_client")
        if (not editing_lines and old != trace or not set(old["excluded"]) <= set(trace["excluded"])
                or [row["origin_key"] for row in prior["lines"]] != [row["origin_key"] for row in origin["lines"]]):
            raise InvalidFields(["paper_origin"])
    elif before and trace:
        raise InvalidFields(["paper_origin"])
    if (prior and not old and origin["lines"] == prior["lines"]
            and (not editing_lines or lines == [{k: v for k, v in row.items() if k != "portion_codes"}
                                                for row in before["lines"]])):
        # 旧版の保存済み時点は、現在の原行照合と異なることがある。明細を再送する画面でも再割当てしない。
        for index, (line, saved) in enumerate(zip(lines, before["lines"], strict=True), 1):
            if codes := saved.get("portion_codes"):
                line["portion_codes"] = _checked_codes(line, index, codes, saved)
        return
    targets = _paper_targets(origin, lines)
    originals, read_rows = original_rows or ((prior or origin)["lines"], read_rows)
    products = _PaperProducts(price_links, originals, read_rows)
    current = products.bindings(lines, targets)
    previous = products.original
    if prior:
        previous = products.bindings(before["lines"], _paper_targets(prior, before["lines"]))
    # 読取直後は全行が候補。保存済みの対応表だけを適用する場合は、その採否を引き継ぐ。
    accepted = previous if prior or read_rows is not None else current
    excluded = products.original.by_origin.keys() - accepted.by_origin.keys()
    sources = _paper_sources(products, previous, current, prior=prior, trace=trace, excluded=excluded)
    if prior and not old:
        _bind_legacy_correction(previous, current)
        return
    for row_id, (index, line, target) in current.by_origin.items():
        source = sources.get(row_id)
        codes = target.get("portion_codes") if trace else _legacy_codes(target, line)
        if not any(codes or ()):
            if source and source.get("portion_codes"):
                raise InvalidFields(["paper_origin"])
            continue
        line["portion_codes"] = _checked_codes(line, index, codes, source)


def bind_copied_codes(before, lines, row_ids, codes):
    """前回Do・その後の訂正で、指定した複写元の時点だけを再検査して継ぐ。"""
    source = before["lines"]
    if (not isinstance(row_ids, list) or len(row_ids) != len(lines)
            or any(pos is not None and (type(pos) is not int or not 1 <= pos <= len(source)) for pos in row_ids)):
        raise InvalidFields(["copy_row_ids"])
    used = [pos for pos in row_ids if pos is not None]
    if len(set(used)) != len(used):
        raise InvalidFields(["copy_row_ids"])
    for index, (line, pos) in enumerate(zip(lines, row_ids, strict=True), 1):
        if pos is None or not any(codes[pos - 1]):
            continue
        previous = source[pos - 1]
        if any(line[key] != previous[key] for key in ("drug_code", "code_system")):
            raise InvalidFields([f"lines.{index}.drug_code"])
        line["portion_codes"] = _checked_codes(line, index, codes[pos - 1], previous)


def clean_paper_origin(raw):
    """紙の原指示入力を許可項目のみで正規化・検証する。保険・82番号・自由文は拒否する。"""
    if isinstance(raw, dict) and raw.get("format") == "rx" and "prescriptions" in raw:
        return extract_paper_origin(raw)
    if not isinstance(raw, dict) or raw.keys() - _PAPER_ORIGIN_KEYS:
        raise InvalidFields(["paper_origin"])
    source_kind = raw.get("source_kind", "rx")
    source_version = raw.get("source_version", "11")
    if source_kind != "rx" or source_version != "11":
        raise InvalidFields(["paper_origin"])
    issued_on = _check_clean_text(raw.get("issued_on") or "")
    if issued_on and not calendar_date(issued_on):
        raise InvalidFields(["paper_origin"])
    expires_on = raw.get("expires_on")
    if expires_on is not None:
        expires_on = _check_clean_text(expires_on)
        if not calendar_date(expires_on) or (issued_on and expires_on < issued_on):
            raise InvalidFields(["paper_origin"])
    residual = raw.get("residual_instruction")
    if residual is not None and residual not in ("inquiry", "reduce_inform"):
        raise InvalidFields(["paper_origin"])
    split = raw.get("split")
    if split is not None:
        if not isinstance(split, dict) or set(split) != {"total", "current"}:
            raise InvalidFields(["paper_origin"])
        total = _clean_positive_int_opt(split["total"], 2, 99)
        current = _clean_positive_int_opt(split["current"], 1, 99)
        if current > total:
            raise InvalidFields(["paper_origin"])
        split = {"total": total, "current": current}
    refill = raw.get("refill_count")
    if refill is not None and (type(refill) is not int or refill not in (2, 3)):
        raise InvalidFields(["paper_origin"])
    raw_note_prep = raw.get("note_prep") or []
    if not isinstance(raw_note_prep, list):
        raise InvalidFields(["paper_origin"])
    note_prep = []
    for item in raw_note_prep:
        if (not isinstance(item, dict) or set(item) - {"seq", "kind"}
                or item.get("kind") not in _ALLOWED_PREP_KINDS):
            raise InvalidFields(["paper_origin"])
        seq = _clean_positive_int_opt(item.get("seq"), 1, 999) if item.get("seq") is not None else None
        note_prep.append({"seq": seq, "kind": item["kind"]})
    note_prep.sort(key=lambda x: (x["seq"] or 0, x["kind"]))
    note_divided = raw.get("note_divided", False)
    if type(note_divided) is not bool:
        raise InvalidFields(["paper_origin"])

    raw_lines = raw.get("lines") or []
    if not isinstance(raw_lines, list):
        raise InvalidFields(["paper_origin"])
    lines = []
    for idx, entry in enumerate(raw_lines, 1):
        if not isinstance(entry, dict) or entry.keys() - _PAPER_LINE_KEYS:
            raise InvalidFields(["paper_origin"])
        norm = _normalize_line_entry(entry, idx)
        for text_key in ("origin_key", "drug_name", "drug_code", "code_system", "code_type",
                         "unit", "standard_unit", "usage", "usage_code", "form", "route"):
            _check_clean_text(norm.get(text_key))
        restrictions = norm["change_restrictions"]
        if any(r not in _ALLOWED_RESTRICTIONS for r in restrictions):
            raise InvalidFields(["paper_origin"])
        sc = _clean_positive_int_opt(norm.get("split_current"), 1, 999)
        st = _clean_positive_int_opt(norm.get("split_total"), 1, 999)
        if (sc is None) != (st is None) or (sc is not None and sc > st):
            raise InvalidFields(["paper_origin"])
        norm["split_current"], norm["split_total"] = sc, st
        lines.append(norm)

    return {
        "source_kind": "rx",
        "source_version": "11",
        "issued_on": issued_on,
        "prescription_kind": _check_clean_text(raw.get("prescription_kind") or "regular") or "regular",
        "institution": _check_clean_text(_institution_name(raw.get("institution"))),
        "department": _check_clean_text(raw.get("department") or ""),
        "prescriber": _check_clean_text(raw.get("prescriber") or ""),
        "expires_on": expires_on,
        "residual_instruction": residual,
        "split": split,
        "refill_count": refill,
        "note_prep": note_prep,
        "note_divided": note_divided,
        "prep_groups": deepcopy(raw.get("prep_groups") or []),
        "mixes": deepcopy(raw.get("mixes") or []),
        "lines": lines,
        **({"trace": _clean_trace(raw["trace"], lines)} if "trace" in raw else {}),
    }


def check_not_copied_ephemeral(raw):
    """コピー／前回Do 時に当回の期限・分割回・リフィル・原資料メタの無条件複写を拒否する（R06）。"""
    if not isinstance(raw, dict):
        raise InvalidFields(["paper_origin"])
    if ("trace" in raw or raw.get("expires_on") is not None
            or raw.get("split") is not None
            or raw.get("refill_count") is not None
            or raw.get("source_kind") is not None
            or raw.get("source_version") is not None):
        raise InvalidFields(["paper_origin"])
    for line in raw.get("lines") or ():
        if isinstance(line, dict) and (line.get("split_current") is not None or line.get("split_total") is not None):
            raise InvalidFields(["paper_origin"])


def has_line_dependent_origin(origin):
    """明細変更時に旧クライアントが paper_origin を省略すると失われる指示があるか判定する。"""
    if not isinstance(origin, dict):
        return False
    if any(origin.get(k) for k in ("residual_instruction", "split", "refill_count", "note_prep", "note_divided")):
        return True
    for line in origin.get("lines") or ():
        if any(line.get(k) for k in ("split_current", "split_total", "change_restrictions",
                                     "brand_preference", "portions", "portion_codes", "conversion", "single")):
            return True
    return False


def edition_work_digest(db, prescription_id, origin):
    """旧版で指紋に含めなかった時点は、実際に作業指示が変わるまで旧指紋を維持する。"""
    digest = dispensing_work_digest(origin)
    if "trace" not in origin and any(any(row.get("portion_codes") or ()) for row in origin.get("lines", ())):
        previous = load_paper_origins(db, [prescription_id]).get(prescription_id)
        if previous and dispensing_work_digest(previous) == digest:
            return previous["work_digest"]
    return digest


def save_paper_origin_tx(db, prescription_id, version, patient_id, actor, snapshot, *, basis="rx_original",
                         price_links=(), read_rows=None):
    """紙の許可済み構造化原指示を処方版ごとに 0080 テーブルへ追記保存する（R06）。"""
    if not db.in_transaction:
        raise RuntimeError("paper origin write outside transaction")
    if basis not in ("rx_original", "corrected"):
        raise InvalidFields(["paper_origin"])
    origin = clean_paper_origin(snapshot)
    work_digest = edition_work_digest(db, prescription_id, origin)
    split = origin.get("split")
    # 読取時の照合値は第1版の内部資料。編集対象の原指示や調剤作業の指紋に含めない。
    stored = dict(origin)
    if price_links:
        stored["price_links"] = price_links
    if version == 1 and basis == "rx_original" and read_rows is not None:
        stored["read_products"] = _read_products(read_rows)
        stored["read_courses"] = _read_courses(read_rows)
    encoded = json.dumps(stored, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    db.execute(
        """INSERT INTO pharmacy_paper_prescriptions(
            prescription_id, version, patient_id, basis, source_version,
            expires_on, residual_instruction, split_total, split_current, refill_count,
            work_digest, origin_json, actor_staff_id, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            prescription_id, version, patient_id, basis, origin["source_version"],
            origin["expires_on"], origin["residual_instruction"],
            split["total"] if split else None, split["current"] if split else None,
            origin["refill_count"], work_digest, encoded, actor, time.time(),
        ),
    )
    return {**origin, "version": version, "basis": basis, "work_digest": work_digest}


def load_read_products(db, prescription_id):
    """除外した原行も含め、製品の対応と読取時の用法・用量を第1版から一緒に読む。"""
    row = db.execute(
        """SELECT origin_json FROM pharmacy_paper_prescriptions
           WHERE prescription_id=? AND version=1 AND basis='rx_original'""", (prescription_id,)).fetchone()
    if not row:
        return (), None
    original = json.loads(row[0])
    return original.get("price_links", ()), _stored_rows(original)


def load_price_links(db, prescription_id):
    """読取時に確定した製品コードの対応だけを返す。"""
    return load_read_products(db, prescription_id)[0]


def _decode_paper_row(row):
    data = json.loads(row["origin_json"])
    data.pop("price_links", None)
    data.pop("read_products", None)
    data.pop("read_courses", None)
    data.update(version=row["version"], basis=row["basis"], work_digest=row["work_digest"])
    return data


def load_paper_origins(db, prescription_ids, *, first=False):
    """指定した処方ID群の最新または最初の紙原指示を一括取得する。旧スキーマでは空を返す。"""
    ids = [pid for pid in prescription_ids if type(pid) is int and pid > 0]
    if not ids:
        return {}
    edition = "MIN" if first else "MAX"
    try:
        rows = db.execute(
            f"""SELECT p.prescription_id, p.version, p.basis, p.work_digest, p.origin_json
               FROM pharmacy_paper_prescriptions p
               JOIN (
                   SELECT prescription_id, {edition}(version) AS selected_version
                   FROM pharmacy_paper_prescriptions
                   WHERE prescription_id IN (SELECT value FROM json_each(?))
                   GROUP BY prescription_id
               ) chosen ON chosen.prescription_id = p.prescription_id AND chosen.selected_version = p.version""",
            (json.dumps(ids),),
        )
    except sqlite3.OperationalError:
        return {}
    return {row["prescription_id"]: _decode_paper_row(row) for row in rows}


def attach_paper_origins(db, records):
    """処方一覧・単票へ紙原指示を一括付与する。紙由来でない処方にはキーを追加しない。"""
    ids = [row["prescription_id"] for row in records if "prescription_id" in row]
    loaded = load_paper_origins(db, ids)
    for row in records:
        origin = loaded.get(row["prescription_id"])
        if origin is not None:
            row["paper_origin"] = origin


def original_paper_origin(db, prescription_id):
    """保存した紙原指示の最古の版を返す。読取原本は version=1 かつ basis=rx_original に限る。"""
    return load_paper_origins(db, [prescription_id], first=True).get(prescription_id)


def history_for_prescription(db, prescription_id):
    """処方の紙原指示の全版履歴を版昇順で返す。"""
    try:
        rows = db.execute(
            """SELECT prescription_id, version, basis, work_digest, origin_json
               FROM pharmacy_paper_prescriptions
               WHERE prescription_id=? ORDER BY version ASC""",
            (prescription_id,),
        )
    except sqlite3.OperationalError:
        return []
    return [_decode_paper_row(row) for row in rows]


def three_layer_view_for_prescription(db, prescription_id, registered, *, dispensed=None, paper=None, reviews=()):
    """DB保存済みの紙原指示（第1版）・登録処方・調剤結果から3層分離投影を返す（R08）。"""
    paper_src = paper if paper is not None else original_paper_origin(db, prescription_id)
    # Multiple dispensing documents are independent. Never silently select one or combine their rows.
    single = reviews[0] if len(reviews) == 1 else None
    view = three_layer_view(paper_src, registered, single["source"] if single else dispensed,
                            review=single, saved=True)
    view["dispensing_sources"] = [
        {"read_source_id": review["source"]["read_source_id"], "version": review["source"]["version"],
         "prescription_id": prescription_id, "prescription_version": review["relation"]["prescription_version"],
         "layer": _extract_dispensed_layer(review["source"]), "pairs": review["pairs"],
         **({"instruction_comparison": review["instruction_comparison"]} if "instruction_comparison" in review else {}),
         "fields": review["fields"], "comparisons": review["comparisons"]}
        for review in reviews]
    return view
