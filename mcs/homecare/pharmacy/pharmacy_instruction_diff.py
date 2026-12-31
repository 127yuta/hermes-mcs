"""複雑処方の追加指示を版・構成薬・時点・注射指示単位で比較・投影・要約し、紙処方せんから抽出する。"""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
import hashlib
import json
import re

from pharmacy_instruction_fields import FieldValueError
from pharmacy_instructions import confirmation_blocker, is_narcotic_pca_confirmed, is_processing_confirmed, positions
import pharmacy_rp as rp

__all__ = [
    "SECTION_ORDER",
    "compare_instructions",
    "compare_paper_and_book_instructions",
    "compare_prior_instructions",
    "prn_interval_review",
    "prior_notices",
    "prior_timeline_changes",
    "extract_from_paper_rx",
    "required_detail_sections",
    "summarize_instruction_changes",
    "summarize_prior_instructions",
    "review_needs_lines",
    "summarize_staff_review",
]

SECTION_ORDER = (
    "schedule",
    "packing",
    "processing",
    "mixing",
    "topical_mix",
    "powder_liquid_mix",
    "injection",
    "injection_mix",
    "continuous_infusion",
    "narcotic_pca",
)

_KIND_LABELS = {
    "schedule": "服用スケジュール",
    "packing": "一包化・別包・包外",
    "processing": "粉砕・分割・簡易懸濁",
    "mixing": "混合調製",
    "topical_mix": "外用混合",
    "powder_liquid_mix": "散剤・液剤混合",
    "injection": "注射",
    "injection_mix": "注射混注",
    "continuous_infusion": "持続注射",
    "narcotic_pca": "麻薬持続注射・PCA",
}

# 画面（pharmacy_lines.js の RX_IX_AXES）と同じ項目名。内部キーや生の状態値は利用者に出さない（#1934）。
_AXIS_LABELS = {
    "period": "期間", "timings": "服用時点", "method": "方法", "quantity": "数量", "route": "経路",
    "pattern": "服用パターン", "components": "構成薬", "dose": "用量", "concentration": "濃度", "diluent": "希釈液",
    "rate": "流量", "basal_rate": "基礎流量", "bolus": "追加投与", "duration": "投与時間", "total_volume": "総液量",
    "administrator": "投与者", "applied_at": "適用日時", "bags": "調製数", "base": "基剤", "calendar_days": "暦日数",
    "change_kind": "変更区分", "confirmation": "薬剤師確認", "container": "容器", "containers": "容器",
    "cycle": "周期", "dates": "指定日", "delivery_form": "交付形態", "device": "器具", "device_kind": "器具の種類",
    "direction": "用法", "dispensed_units": "交付数", "dosage_form": "剤形", "dose_days": "服用日数",
    "excipient": "賦形剤", "exclusion_reason": "除外理由", "finish_mode": "仕上げ方", "finish_quantity": "仕上がり量",
    "group_label": "包の名称", "hourly_limit": "追加投与の上限", "interval": "間隔", "lockout_minutes": "追加投与の間隔",
    "mix_scope": "混合の範囲", "mode": "指示方法", "narcotic_status": "麻薬の区分", "packets": "分包",
    "pca_status": "PCAの使用", "per_day": "1日の回数", "prep_mode": "調製方法", "prn": "頓用条件",
    "product_digest": "製品", "ratio_text": "配合比", "reason": "理由", "site": "部位", "start_basis": "開始の基準",
    "status": "指示の状態", "steps": "投与の順序", "target_ingredient": "対象成分", "technique": "手技",
    "total_drug": "薬剤の総量", "value": "内容", "weekdays": "曜日", "note": "指示の補足", "exclusion_note": "包外の補足",
    "presence": "指示の有無", "targets": "対象",
}
UNKNOWN_AXES_NOTE = "比較できない項目あり"


def axis_labels(axes):
    """比較の軸を既存の項目名で返す。未知の軸は落とさず『比較できない項目あり』に寄せ、内部キーは出さない。"""
    out, unknown = [], False
    for key in axes or ():
        label = _AXIS_LABELS.get(key)
        if label is None:
            unknown = True
        elif label not in out:
            out.append(label)
    if unknown and UNKNOWN_AXES_NOTE not in out:
        out.append(UNKNOWN_AXES_NOTE)
    return out

# X14: 前回Doから自動確定せず必ず再確認すべき項目
_MUST_RECONFIRM_FIELDS = {
    "schedule": ("starts_on", "ends_on", "dates"),
    "processing": ("confirmation", "product_digest"),
    "injection": ("device", "concentration", "dispensed_units"),
    "injection_mix": ("container", "diluent"),
    "continuous_infusion": ("applied_at", "rate", "concentration", "duration"),
    "narcotic_pca": (
        "applied_at", "basal_rate", "concentration", "device_kind",
        "bolus", "lockout_minutes", "hourly_limit", "delivery_form", "confirmation",
    ),
}

# X17: 紙の自由文に含まれる場合、自動確定せず原本確認へ回すキーワード
_FREE_TEXT_HINTS = (
    ("narcotic_pca", re.compile(r"PCA|麻薬|ロックアウト|ボーラス|レスキュー", re.IGNORECASE)),
    ("continuous_infusion", re.compile(r"持続|流速|流量|mL/h|mg/h|μg/h|ポンプ", re.IGNORECASE)),
    ("injection_mix", re.compile(r"混注|溶解|希釈|生食|輸液|バッグ")),
    ("topical_mix", re.compile(r"軟膏|クリーム|基剤|ワセリン|貼付")),
    ("powder_liquid_mix", re.compile(r"賦形|乳糖|分包|ドライシロップ|シロップ")),
    ("mixing", re.compile(r"混合|混和|等量|比率|1:|１：")),
    ("packing", re.compile(r"別包|包外|ヒート|PTP")),
    ("processing", re.compile(r"脱カプセル|簡易懸濁|経管|半錠|分割")),
)

_INJECTION_ROUTES = frozenset(rp.ROUTES)


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(payload):
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _as_instruction_list(raw, field):
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise FieldValueError(field)
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
            raise FieldValueError(field)
    return list(raw)


def _fraction(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, Fraction)):
        return Fraction(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return Fraction(text)
        except ValueError:
            return None
    return None


def _axis(status, prescribed, dispensed, *, reason=None):
    return {
        "status": status,
        "reason": reason,
        "prescribed": prescribed,
        "dispensed": dispensed,
    }


def _compare_exact(a, b, *, missing_reason="not_recorded"):
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason=missing_reason)
    if a == b:
        return _axis("same", a, b)
    return _axis("different", a, b, reason="value_mismatch")


def _compare_number(a, b):
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    fa, fb = _fraction(a), _fraction(b)
    if fa is None or fb is None:
        return _axis("uncomparable", a, b, reason="invalid_number")
    if fa == fb:
        return _axis("same", a, b)
    return _axis("different", a, b, reason="amount_mismatch")


def _compare_quantity(a, b):
    """Compare structured quantities without implicit unit, basis, or meaning conversion."""
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return _axis("uncomparable", a, b, reason="invalid_quantity")
    if a.get("unit") != b.get("unit"):
        return _axis("uncomparable", a, b, reason="different_unit")
    if a.get("basis") != b.get("basis"):
        return _axis("uncomparable", a, b, reason="different_basis")
    if a.get("meaning") != b.get("meaning"):
        return _axis("uncomparable", a, b, reason="different_meaning")
    fa, fb = _fraction(a.get("amount")), _fraction(b.get("amount"))
    if fa is None or fb is None:
        return _axis("uncomparable", a, b, reason="invalid_amount")
    if fa == fb:
        return _axis("same", a, b)
    return _axis("different", a, b, reason="amount_mismatch")


def _compare_rate(a, b):
    """Compare infusion rates without implicit unit or time-unit conversion."""
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return _axis("uncomparable", a, b, reason="invalid_rate")
    if a.get("numerator_unit") != b.get("numerator_unit"):
        return _axis("uncomparable", a, b, reason="different_unit")
    if a.get("time_unit") != b.get("time_unit"):
        return _axis("uncomparable", a, b, reason="different_time_unit")
    if bool(a.get("per_kg")) != bool(b.get("per_kg")):
        return _axis("uncomparable", a, b, reason="different_rate_basis")
    if bool(a.get("per_kg")):
        wa, wb = _fraction(a.get("weight_kg")), _fraction(b.get("weight_kg"))
        if wa is None or wb is None:
            return _axis("uncomparable", a, b, reason="not_recorded")
        if wa != wb:
            return _axis("different", a, b, reason="weight_mismatch")
    fa, fb = _fraction(a.get("amount")), _fraction(b.get("amount"))
    if fa is None or fb is None:
        return _axis("uncomparable", a, b, reason="invalid_amount")
    if fa == fb:
        return _axis("same", a, b)
    return _axis("different", a, b, reason="rate_mismatch")


def _compare_concentration(a, b):
    """Compare concentrations only when units match exactly (no mg<->μg conversion)."""
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return _axis("uncomparable", a, b, reason="invalid_concentration")
    if "unit" in a and "unit" in b:
        if a.get("unit") != b.get("unit"):
            return _axis("uncomparable", a, b, reason="different_unit")
        fa, fb = _fraction(a.get("amount")), _fraction(b.get("amount"))
        if fa is None or fb is None:
            return _axis("uncomparable", a, b, reason="invalid_amount")
        return _axis("same" if fa == fb else "different", a, b, reason=None if fa == fb else "concentration_mismatch")
    if "numerator_unit" in a and "numerator_unit" in b:
        if a.get("numerator_unit") != b.get("numerator_unit") or a.get("denominator_unit") != b.get("denominator_unit"):
            return _axis("uncomparable", a, b, reason="different_unit")
        na, da = _fraction(a.get("numerator_amount")), _fraction(a.get("denominator_amount"))
        nb, db = _fraction(b.get("numerator_amount")), _fraction(b.get("denominator_amount"))
        if None in (na, da, nb, db) or da == 0 or db == 0:
            return _axis("uncomparable", a, b, reason="invalid_amount")
        if na / da == nb / db:
            return _axis("same", a, b)
        return _axis("different", a, b, reason="concentration_mismatch")
    return _axis("uncomparable", a, b, reason="different_representation")


def _compare_bolus(a, b):
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return _axis("uncomparable", a, b, reason="invalid_bolus")
    if a.get("unit") != b.get("unit"):
        return _axis("uncomparable", a, b, reason="different_unit")
    if a.get("basis") != b.get("basis"):
        return _axis("uncomparable", a, b, reason="different_basis")
    fa, fb = _fraction(a.get("amount")), _fraction(b.get("amount"))
    if fa is None or fb is None:
        return _axis("uncomparable", a, b, reason="invalid_amount")
    if fa == fb:
        return _axis("same", a, b)
    return _axis("different", a, b, reason="bolus_mismatch")


def _compare_confirmation(a_item, b_item, checker, reason_code):
    a_ok = checker(a_item)
    b_ok = checker(b_item)
    a_conf = (a_item.get("value") or {}).get("confirmation")
    b_conf = (b_item.get("value") or {}).get("confirmation")
    if not a_ok or not b_ok:
        return _axis("uncomparable", a_conf, b_conf, reason=reason_code)
    return _axis("same", a_conf, b_conf)


def _build_line_map(line_pairs):
    """Keep only edges unique at both ends, including when no such edge exists."""
    by_rx, by_source = {}, {}
    for pair in line_pairs:
        if not isinstance(pair, dict):
            raise FieldValueError("line_pairs")
        rx_pos = pair.get("prescription_position")
        src_pos = pair.get("source_position")
        if rx_pos is not None:
            by_rx.setdefault(rx_pos, set()).add(src_pos)
        if src_pos is not None:
            by_source.setdefault(src_pos, set()).add(rx_pos)
    return {rx: src for rx, sources in by_rx.items() if len(sources) == 1
            for src in sources if src is not None and len(by_source[src]) == 1}


def _local_target(item):
    """Only comparisons without a correspondence use the same local numbering on both sides."""
    targets = item.get("targets") or []
    if not targets:
        return ("empty",)
    scope = targets[0].get("scope")
    if scope == "prescription":
        return ("prescription",)
    return scope, tuple(sorted(t.get("number", 0) for t in targets))


def _discriminator(item):
    if item.get("status") != "confirmed" or not isinstance(item.get("value"), dict):
        return None
    kind, val = item["kind"], item["value"]
    if kind == "processing":
        return val.get("method")
    if kind == "topical_mix":
        site = val.get("site") or {}
        return (site.get("location"), site.get("laterality"))
    if kind in ("continuous_infusion", "narcotic_pca"):
        return val.get("applied_at")
    return None


def _combined_axis(a, b, checks, *, default_reason=None):
    """Keep the first difference and whether any sibling could not be compared."""
    difference = unknown = None
    for check in checks:
        if check["status"] == "different" and difference is None:
            difference = check
        if check["status"] == "uncomparable" or check.get("_partial"):
            unknown = unknown or check
    if difference:
        axis = _axis("different", a, b, reason=difference["reason"] or default_reason)
        if unknown:
            axis["_partial"] = True
        return axis
    if unknown:
        return _axis("uncomparable", a, b, reason=unknown["reason"])
    return _axis("same", a, b)


def _compare_component_list(a_list, b_list, src_to_rx, *, kind):
    if not a_list and not b_list:
        return _axis("same", a_list, b_list)
    if not a_list or not b_list:
        return _axis("uncomparable", a_list, b_list, reason="not_recorded")
    # The edition resolver has already verified every component against its own targets.
    a_map = {c["line_no"]: c for c in a_list}
    b_map = {c["line_no"] if src_to_rx is None else src_to_rx[c["line_no"]]: c for c in b_list}
    if set(a_map) != set(b_map):
        return _axis("different", a_list, b_list, reason="component_set_mismatch")

    checks = []
    for key in sorted(a_map, key=str):
        ca, cb = a_map[key], b_map[key]
        if kind == "mixing":
            checks.extend((
                _compare_quantity(ca.get("quantity"), cb.get("quantity")),
                _compare_number(ca.get("ratio"), cb.get("ratio")),
                _compare_exact(ca.get("ratio_basis"), cb.get("ratio_basis")),
                _compare_exact(ca.get("role"), cb.get("role")),
                _compare_exact(ca.get("order"), cb.get("order")),
            ))
        elif kind == "topical_mix":
            checks.extend((
                _compare_exact(ca.get("strength"), cb.get("strength")),
                _compare_quantity(ca.get("quantity"), cb.get("quantity")),
                _compare_number(ca.get("ratio"), cb.get("ratio")),
                _compare_exact(ca.get("ratio_basis"), cb.get("ratio_basis")),
                _compare_quantity(ca.get("tube_size"), cb.get("tube_size")),
                _compare_exact(ca.get("tube_count"), cb.get("tube_count")),
            ))
        elif kind == "powder_liquid_mix":
            # 片方が製剤量のみ・片方が原薬量のみの場合は暗黙換算せず different_basis
            a_has_prod, b_has_prod = "product_quantity" in ca, "product_quantity" in cb
            a_has_ing, b_has_ing = "ingredient_quantity" in ca, "ingredient_quantity" in cb
            if (a_has_prod != b_has_prod) and (a_has_ing != b_has_ing):
                checks.append(_axis("uncomparable", ca, cb, reason="different_basis"))
            else:
                checks.append(_compare_quantity(ca.get("product_quantity"), cb.get("product_quantity")))
                checks.append(_compare_quantity(ca.get("ingredient_quantity"), cb.get("ingredient_quantity")))
            checks.extend((
                _compare_exact(ca.get("strength"), cb.get("strength")),
                _compare_exact(ca.get("reconstitution"), cb.get("reconstitution")),
                _compare_exact(ca.get("separate_pack"), cb.get("separate_pack")),
            ))
        elif kind == "injection_mix":
            checks.extend((
                _compare_exact(ca.get("role"), cb.get("role")),
                _compare_exact(ca.get("strength"), cb.get("strength")),
                _compare_quantity(ca.get("withdraw_volume"), cb.get("withdraw_volume")),
                _compare_quantity(ca.get("ingredient_amount"), cb.get("ingredient_amount")),
                _compare_exact(ca.get("dispensed_units_used"), cb.get("dispensed_units_used")),
            ))
    return _combined_axis(a_list, b_list, checks, default_reason="component_mismatch")


_PRN_EXACT_KEYS = ("condition", "max_times", "max_per_day")
_PRN_ALL_KEYS = (*_PRN_EXACT_KEYS, "min_interval_hours", "min_interval_minutes")


def _compare_prn_interval(va, vb):
    """Compare PRN minimum intervals without implicit hour<->minute rewriting."""
    a_h, a_m = va.get("min_interval_hours"), va.get("min_interval_minutes")
    b_h, b_m = vb.get("min_interval_hours"), vb.get("min_interval_minutes")
    a_val = {k: va[k] for k in ("min_interval_hours", "min_interval_minutes") if va.get(k) is not None} or None
    b_val = {k: vb[k] for k in ("min_interval_hours", "min_interval_minutes") if vb.get(k) is not None} or None
    if a_val is None and b_val is None:
        return _axis("same", None, None)
    if a_val is None or b_val is None:
        return _axis("uncomparable", a_val, b_val, reason="not_recorded")
    if (a_h is not None and a_m is not None) or (b_h is not None and b_m is not None):
        return _axis("uncomparable", a_val, b_val, reason="different_time_unit")
    if a_h is not None and b_h is not None:
        if type(a_h) is not int or type(b_h) is not int:
            return _axis("uncomparable", a_val, b_val, reason="invalid_number")
        return _compare_exact(a_h, b_h)
    if a_m is not None and b_m is not None:
        if type(a_m) is not int or type(b_m) is not int:
            return _axis("uncomparable", a_val, b_val, reason="invalid_number")
        return _compare_exact(a_m, b_m)
    # 1時間と60分など単位が異なる場合は原表記を書き換えず比較不能とする。
    return _axis("uncomparable", a_val, b_val, reason="different_time_unit")


def _compare_prn_block(va, vb):
    a_block = {k: va[k] for k in _PRN_ALL_KEYS if k in va} or None
    b_block = {k: vb[k] for k in _PRN_ALL_KEYS if k in vb} or None
    if a_block is None and b_block is None:
        return _axis("same", None, None)
    if a_block is None or b_block is None:
        return _axis("uncomparable", a_block, b_block, reason="not_recorded")
    checks = [_compare_exact(va.get(key), vb.get(key)) for key in _PRN_EXACT_KEYS]
    checks.append(_compare_prn_interval(va, vb))
    return _combined_axis(a_block, b_block, checks)


def _compare_dict_block(a, b, quantity_keys=(), number_keys=(), exact_keys=()):
    if a is None and b is None:
        return _axis("same", None, None)
    if a is None or b is None:
        return _axis("uncomparable", a, b, reason="not_recorded")
    groups = ((_compare_quantity, quantity_keys), (_compare_number, number_keys), (_compare_exact, exact_keys))
    return _combined_axis(a, b, (compare(a.get(key), b.get(key)) for compare, keys in groups for key in keys))


def _compare_steps(a_steps, b_steps):
    if a_steps is None and b_steps is None:
        return _axis("same", None, None)
    if a_steps is None or b_steps is None:
        return _axis("uncomparable", a_steps, b_steps, reason="not_recorded")
    if len(a_steps) != len(b_steps):
        return _axis("different", a_steps, b_steps, reason="step_count_mismatch")
    checks = (_compare_dict_block(sa, sb, quantity_keys=("quantity",),
                                  exact_keys=("days", "starts_on", "ends_on", "per_day", "timings"))
              for sa, sb in zip(a_steps, b_steps, strict=True))
    return _combined_axis(a_steps, b_steps, checks)


def _compare_values(kind, a_item, b_item, src_to_rx):
    va = a_item.get("value") or {}
    vb = b_item.get("value") or {}
    axes = {}
    if kind == "schedule":
        axes["pattern"] = _compare_exact(va.get("pattern"), vb.get("pattern"))
        axes["start_basis"] = _compare_exact(va.get("start_basis"), vb.get("start_basis"))
        axes["calendar_days"] = _compare_exact(va.get("calendar_days"), vb.get("calendar_days"))
        axes["dose_days"] = _compare_exact(va.get("dose_days"), vb.get("dose_days"))
        axes["per_day"] = _compare_exact(va.get("per_day"), vb.get("per_day"))
        axes["quantity"] = _compare_quantity(va.get("quantity"), vb.get("quantity"))
        axes["weekdays"] = _compare_exact(va.get("weekdays"), vb.get("weekdays"))
        axes["dates"] = _compare_exact(va.get("dates"), vb.get("dates"))
        axes["cycle"] = _compare_dict_block(
            {k: va[k] for k in ("on_days", "off_days", "cycles", "phase") if k in va} or None,
            {k: vb[k] for k in ("on_days", "off_days", "cycles", "phase") if k in vb} or None,
            exact_keys=("on_days", "off_days", "cycles", "phase"),
        )
        axes["steps"] = _compare_steps(va.get("steps"), vb.get("steps"))
        axes["direction"] = _compare_exact(va.get("direction"), vb.get("direction"))
        axes["prn"] = _compare_prn_block(va, vb)
    elif kind == "packing":
        axes["method"] = _compare_exact(va.get("method"), vb.get("method"))
        axes["group_label"] = _compare_exact(va.get("group_label"), vb.get("group_label"))
        axes["reason"] = _compare_exact(va.get("reason"), vb.get("reason"))
        axes["exclusion_reason"] = _compare_exact(va.get("exclusion_reason"), vb.get("exclusion_reason"))
    elif kind == "processing":
        axes["method"] = _compare_exact(va.get("method"), vb.get("method"))
        axes["quantity"] = _compare_quantity(va.get("quantity"), vb.get("quantity"))
        axes["product_digest"] = _compare_exact(va.get("product_digest"), vb.get("product_digest"))
        axes["route"] = _compare_exact(va.get("route"), vb.get("route"))
        axes["confirmation"] = _compare_confirmation(a_item, b_item, is_processing_confirmed, "unconfirmed_processing")
    elif kind == "mixing":
        axes["method"] = _compare_exact(va.get("method"), vb.get("method"))
        axes["mix_scope"] = _compare_exact(va.get("mix_scope"), vb.get("mix_scope"))
        axes["quantity"] = _compare_quantity(va.get("quantity"), vb.get("quantity"))
        axes["components"] = _compare_component_list(
            va.get("components"), vb.get("components"), src_to_rx, kind="mixing")
        axes["finish_mode"] = _compare_exact(va.get("finish_mode"), vb.get("finish_mode"))
        axes["finish_quantity"] = _compare_quantity(va.get("finish_quantity"), vb.get("finish_quantity"))
        axes["ratio_text"] = _compare_exact(va.get("ratio_text"), vb.get("ratio_text"))
    elif kind == "topical_mix":
        axes["method"] = _compare_exact(va.get("method"), vb.get("method"))
        axes["components"] = _compare_component_list(
            va.get("components"), vb.get("components"), src_to_rx, kind="topical_mix")
        axes["base"] = _compare_dict_block(
            va.get("base"), vb.get("base"), quantity_keys=("quantity",), exact_keys=("name", "mode"))
        axes["finish_mode"] = _compare_exact(va.get("finish_mode"), vb.get("finish_mode"))
        axes["finish_quantity"] = _compare_quantity(va.get("finish_quantity"), vb.get("finish_quantity"))
        axes["site"] = _compare_dict_block(
            va.get("site"), vb.get("site"), exact_keys=("location", "laterality", "frequency", "condition"))
        axes["containers"] = _compare_dict_block(
            va.get("containers"), vb.get("containers"),
            quantity_keys=("per_container",), exact_keys=("count", "kind", "dispensing_changed"))
    elif kind == "powder_liquid_mix":
        axes["dosage_form"] = _compare_exact(va.get("dosage_form"), vb.get("dosage_form"))
        axes["method"] = _compare_exact(va.get("method"), vb.get("method"))
        axes["components"] = _compare_component_list(
            va.get("components"), vb.get("components"), src_to_rx, kind="powder_liquid_mix")
        axes["excipient"] = _compare_dict_block(
            va.get("excipient"), vb.get("excipient"), quantity_keys=("quantity",), exact_keys=("name", "mode"))
        axes["finish_quantity"] = _compare_quantity(va.get("finish_quantity"), vb.get("finish_quantity"))
        axes["packets"] = _compare_dict_block(
            va.get("packets"), vb.get("packets"),
            quantity_keys=("per_packet",), exact_keys=("count", "packets_per_dose", "uneven", "measure_unit"))
    elif kind == "injection":
        axes["route"] = _compare_exact(va.get("route"), vb.get("route"))
        axes["technique"] = _compare_exact(va.get("technique"), vb.get("technique"))
        axes["device"] = _compare_exact(va.get("device"), vb.get("device"))
        axes["administrator"] = _compare_exact(va.get("administrator"), vb.get("administrator"))
        axes["dispensed_units"] = _compare_dict_block(
            va.get("dispensed_units"), vb.get("dispensed_units"),
            quantity_keys=("per_unit", "total_quantity"), exact_keys=("count", "unit"))
        axes["dose"] = _compare_quantity(va.get("dose"), vb.get("dose"))
        axes["concentration"] = _compare_concentration(va.get("concentration"), vb.get("concentration"))
        axes["interval"] = _compare_dict_block(
            va.get("interval"), vb.get("interval"), exact_keys=("pattern", "every", "times_per_day", "condition"))
        axes["site"] = _compare_exact(va.get("site"), vb.get("site"))
    elif kind == "injection_mix":
        axes["prep_mode"] = _compare_exact(va.get("prep_mode"), vb.get("prep_mode"))
        axes["container"] = _compare_exact(va.get("container"), vb.get("container"))
        axes["bags"] = _compare_exact(va.get("bags"), vb.get("bags"))
        axes["components"] = _compare_component_list(
            va.get("components"), vb.get("components"), src_to_rx, kind="injection_mix")
        axes["diluent"] = _compare_dict_block(
            va.get("diluent"), vb.get("diluent"), quantity_keys=("volume",), exact_keys=("name", "mode"))
        axes["total_volume"] = _compare_quantity(va.get("total_volume"), vb.get("total_volume"))
    elif kind == "continuous_infusion":
        axes["route"] = _compare_exact(va.get("route"), vb.get("route"))
        axes["mode"] = _compare_exact(va.get("mode"), vb.get("mode"))
        axes["applied_at"] = _compare_exact(va.get("applied_at"), vb.get("applied_at"))
        axes["change_kind"] = _compare_exact(va.get("change_kind"), vb.get("change_kind"))
        axes["target_ingredient"] = _compare_exact(va.get("target_ingredient"), vb.get("target_ingredient"))
        axes["rate"] = _compare_rate(va.get("rate"), vb.get("rate"))
        axes["concentration"] = _compare_concentration(va.get("concentration"), vb.get("concentration"))
        axes["total_volume"] = _compare_quantity(va.get("total_volume"), vb.get("total_volume"))
        axes["total_drug"] = _compare_quantity(va.get("total_drug"), vb.get("total_drug"))
        axes["duration"] = _compare_dict_block(
            va.get("duration"), vb.get("duration"), number_keys=("amount",), exact_keys=("unit",))
        # duration の単位違いは暗黙換算禁止で uncomparable
        if (isinstance(va.get("duration"), dict) and isinstance(vb.get("duration"), dict)
                and va["duration"].get("unit") != vb["duration"].get("unit")):
            axes["duration"] = _axis("uncomparable", va["duration"], vb["duration"], reason="different_time_unit")
    elif kind == "narcotic_pca":
        axes["narcotic_status"] = _compare_exact(va.get("narcotic_status"), vb.get("narcotic_status"))
        axes["route"] = _compare_exact(va.get("route"), vb.get("route"))
        axes["device_kind"] = _compare_exact(va.get("device_kind"), vb.get("device_kind"))
        axes["applied_at"] = _compare_exact(va.get("applied_at"), vb.get("applied_at"))
        axes["basal_rate"] = _compare_rate(va.get("basal_rate"), vb.get("basal_rate"))
        axes["concentration"] = _compare_concentration(va.get("concentration"), vb.get("concentration"))
        axes["pca_status"] = _compare_exact(va.get("pca_status"), vb.get("pca_status"))
        axes["bolus"] = _compare_bolus(va.get("bolus"), vb.get("bolus"))
        axes["lockout_minutes"] = _compare_exact(va.get("lockout_minutes"), vb.get("lockout_minutes"))
        axes["hourly_limit"] = _compare_dict_block(
            va.get("hourly_limit"), vb.get("hourly_limit"),
            quantity_keys=("max_amount",), exact_keys=("window_hours", "max_boluses"))
        axes["delivery_form"] = _compare_dict_block(
            va.get("delivery_form"), vb.get("delivery_form"),
            exact_keys=(
                "container", "recipient", "tamper_evident_checked", "flow_lock_checked",
                "patient_request_confirmed", "prescriber_order_confirmed",
            ))
        axes["confirmation"] = _compare_confirmation(a_item, b_item, is_narcotic_pca_confirmed, "unconfirmed_narcotic_pca")
    else:
        axes["value"] = _compare_exact(va, vb)
    # 両方 None の軸は出力を簡潔に保つため省略する
    return {k: v for k, v in axes.items() if not (v["prescribed"] is None and v["dispensed"] is None and v["status"] == "same")}


def _compare_pair(a_item, b_item, src_to_rx, *, include_partial=False):
    kind = a_item["kind"]
    axes = {}

    # 適用期間と服用時点の比較
    a_period = (a_item.get("starts_on"), a_item.get("ends_on"))
    b_period = (b_item.get("starts_on"), b_item.get("ends_on"))
    if a_period != (None, None) or b_period != (None, None):
        axes["period"] = _compare_exact(
            {"starts_on": a_period[0], "ends_on": a_period[1]} if a_period != (None, None) else None,
            {"starts_on": b_period[0], "ends_on": b_period[1]} if b_period != (None, None) else None,
        )
    a_timings = tuple(sorted(a_item.get("timings") or ()))
    b_timings = tuple(sorted(b_item.get("timings") or ()))
    if a_timings or b_timings:
        axes["timings"] = _compare_exact(list(a_timings) or None, list(b_timings) or None)

    sa, sb = a_item.get("status"), b_item.get("status")
    if sa != "confirmed" or sb != "confirmed":
        # 未確認項目（unknown / omitted / conflict / none / not_applicable）を同一視しない
        reason = "status_mismatch" if sa != sb else f"unconfirmed_status_{sa}"
        axes["status"] = _axis("uncomparable", sa, sb, reason=reason)
        return {
            "kind": kind,
            "status": "uncomparable",
            "reason": reason,
            "prescribed": a_item,
            "dispensed": b_item,
            "axes": axes,
            "changed_axes": [k for k, v in axes.items() if v["status"] == "different"],
            "uncomparable_axes": [k for k, v in axes.items() if v["status"] == "uncomparable"],
        }

    axes.update(_compare_values(kind, a_item, b_item, src_to_rx))
    changed = [k for k, v in axes.items() if v["status"] == "different"]
    # Dispensing keeps one status per axis. Prior prescriptions can show both facts.
    partial = {key for key, axis in axes.items() if axis.pop("_partial", False)}
    uncomparable = [k for k, v in axes.items() if v["status"] == "uncomparable" or (include_partial and k in partial)]
    if changed:
        status = "different"
        reason = axes[changed[0]]["reason"] or "value_mismatch"
    elif uncomparable:
        status = "uncomparable"
        reason = axes[uncomparable[0]]["reason"] or "uncomparable"
    else:
        status = "same"
        reason = None
    return {
        "kind": kind,
        "status": status,
        "reason": reason,
        "prescribed": a_item,
        "dispensed": b_item,
        "axes": axes,
        "changed_axes": changed,
        "uncomparable_axes": uncomparable,
    }


def _match_buckets(left_entries, right_entries, key_fn):
    left_by_key: dict[object, list[int]] = {}
    right_by_key: dict[object, list[int]] = {}
    for idx, entry in left_entries:
        left_by_key.setdefault(key_fn(entry), []).append(idx)
    for idx, entry in right_entries:
        right_by_key.setdefault(key_fn(entry), []).append(idx)
    matched, used_left, used_right = [], set(), set()
    for key, l_idxs in left_by_key.items():
        r_idxs = right_by_key.get(key)
        if r_idxs and len(l_idxs) == 1 and len(r_idxs) == 1:
            matched.append((l_idxs[0], r_idxs[0]))
            used_left.add(l_idxs[0])
            used_right.add(r_idxs[0])
    return matched, used_left, used_right


def _comparison_items(previous, current, line_map, *, include_partial=False):
    """Only an omitted mapping allows local numbers to match across editions."""
    prescribed, dispensed = previous.get("instructions", ()), current.get("instructions", ())
    reverse = None
    resolve = {"prescribed": _local_target, "dispensed": _local_target}
    if line_map is not None:
        reverse = {new: old for old, new in line_map.items()}
        resolve = {"prescribed": _edition_target(previous, {old: old for old in line_map}),
                   "dispensed": _edition_target(current, reverse)}

    def _meta(item, side):
        tkey = resolve[side](item)
        return {
            "kind": item["kind"],
            # An unresolved target must never pair with another unresolved target.
            "target_key": tkey if tkey is not None else (side, None),
            "timings_key": tuple(sorted(item.get("timings") or ())),
            "period_key": (item.get("starts_on"), item.get("ends_on")),
            "disc": _discriminator(item),
        }

    left = [(i, _meta(item, "prescribed")) for i, item in enumerate(prescribed)]
    right = [(j, _meta(item, "dispensed")) for j, item in enumerate(dispensed)]

    pairs = []
    for key_fn in (
        lambda m: (m["kind"], m["target_key"], m["timings_key"], m["period_key"], m["disc"]),
        lambda m: (m["kind"], m["target_key"], m["timings_key"], m["period_key"]),
        lambda m: (m["kind"], m["target_key"]),
    ):
        found, used_l, used_r = _match_buckets(left, right, key_fn)
        pairs.extend(found)
        left = [(i, m) for i, m in left if i not in used_l]
        right = [(j, m) for j, m in right if j not in used_r]

    items = []
    for i, j in sorted(pairs):
        items.append(_compare_pair(prescribed[i], dispensed[j], reverse, include_partial=include_partial))
    for i, _ in left:
        # 調剤側の未記載は指示解除や中止ではない（prescribed_only として保持）
        items.append({
            "kind": prescribed[i]["kind"],
            "status": "uncomparable",
            "reason": "prescribed_only",
            "prescribed": prescribed[i],
            "dispensed": None,
            "axes": {},
            "changed_axes": [],
            "uncomparable_axes": ["presence"],
        })
    for j, _ in right:
        items.append({
            "kind": dispensed[j]["kind"],
            "status": "uncomparable",
            "reason": "dispensed_only",
            "prescribed": None,
            "dispensed": dispensed[j],
            "axes": {},
            "changed_axes": [],
            "uncomparable_axes": ["presence"],
        })

    return items


def compare_instructions(prescribed_instructions, dispensed_instructions, *, line_pairs=None,
                         prescribed_lines=(), dispensed_lines=()):
    """Compare local numbers only when line_pairs is omitted.

    An explicit correspondence, even an empty one, requires a unique edge for every target row.
    Resolve an RP or a whole prescription against the lines of its own edition.
    """
    prescribed = _as_instruction_list(prescribed_instructions, "prescribed_instructions")
    dispensed = _as_instruction_list(dispensed_instructions, "dispensed_instructions")
    pairs = None if line_pairs is None else _build_line_map(line_pairs)
    items = _comparison_items({"instructions": prescribed, "lines": prescribed_lines},
                              {"instructions": dispensed, "lines": dispensed_lines}, pairs)
    same_count = sum(1 for x in items if x["status"] == "same")
    diff_count = sum(1 for x in items if x["status"] == "different")
    uncomp_count = sum(1 for x in items if x["status"] == "uncomparable")
    prescribed_only = sum(1 for x in items if x["reason"] == "prescribed_only")
    dispensed_only = sum(1 for x in items if x["reason"] == "dispensed_only")
    unconfirmed = sum(
        1 for x in items
        if x["reason"] in ("unconfirmed_processing", "unconfirmed_narcotic_pca")
        or (x["reason"] or "").startswith("unconfirmed_status_")
    )

    if diff_count:
        overall = "different"
    elif uncomp_count:
        overall = "uncomparable"
    else:
        overall = "same"

    digest_payload = {
        "status": overall,
        "items": [
            {
                "kind": x["kind"],
                "status": x["status"],
                "reason": x["reason"],
                "changed_axes": x["changed_axes"],
                "uncomparable_axes": x["uncomparable_axes"],
                "prescribed": x["prescribed"],
                "dispensed": x["dispensed"],
            }
            for x in items
        ],
    }
    return {
        "status": overall,
        "summary": {
            "total": len(items),
            "same": same_count,
            "different": diff_count,
            "uncomparable": uncomp_count,
            "prescribed_only": prescribed_only,
            "dispensed_only": dispensed_only,
            "unconfirmed": unconfirmed,
        },
        "items": items,
        "digest": _digest(digest_payload),
    }


def _edition_target(course, identities):
    """Resolve each local reference in its own edition, keeping group boundaries and ordered mix members."""
    lines, groups = course["lines"], course.get("prep_groups", ())
    group_keys = {group["group_no"]: (group["kind"], tuple(group["timings"]), tuple(sorted(group["positions"])))
                  for group in groups}
    counts = Counter(group_keys.values())
    mixes = {mix["mix_no"] for mix in course.get("mixes", ())}
    rows_by_target = {}

    def resolve(item):
        if not item.get("targets"):
            return None
        scope = item["targets"][0]["scope"]
        bound = []
        selected = set()
        for ref in item["targets"]:
            # Several timings can refer to the same RP. Keep the lookup local to this edition.
            target = (scope, ref.get("number"))
            if target not in rows_by_target:
                rows_by_target[target] = sorted(positions([ref], lines, groups))
            rows = rows_by_target[target]
            if not rows or any(pos not in identities for pos in rows):
                return None
            selected.update(rows)
            members = [identities[pos] for pos in rows]
            context = ()
            if scope == "group":
                key = group_keys.get(ref["number"])
                if counts[key] != 1:
                    return None
                context = key[:2]  # 同じ薬の朝の組と夕の組を区別する。
            elif scope == "mix" and ref["number"] not in mixes:
                return None
            if scope != "mix":
                members.sort()
            bound.append((context, tuple(members)))
        # Component and diluent references must also belong to the instruction's proven targets.
        value = item.get("value", {})
        diluent = value.get("diluent", {}).get("line_no")
        if ((diluent is not None and diluent not in selected)
                or any(part.get("line_no") not in selected for part in value.get("components", ()))):
            return None
        return scope, tuple(sorted(bound)), identities.get(diluent)

    return resolve


def _prior_entry(entry, previous, current, unmatched_kinds):
    """Only row numbers and axis names leave the comparison, never instructions or confirmation evidence."""
    def rows(item, course):
        return sorted(positions(item["targets"], course["lines"], course.get("prep_groups", ()))) if item else []

    old, new = entry["prescribed"], entry["dispensed"]
    changed, unresolved = list(entry["changed_axes"]), list(entry["uncomparable_axes"])
    if (not old or not new) and entry["kind"] in unmatched_kinds:
        unresolved = ["targets"]
    if old and new and old["status"] == new["status"] == "confirmed":
        # Notes and changes of confirmation evidence are private to the prescription comparison.
        for key in ("note", "exclusion_note", "confirmation"):
            if key in unresolved:
                continue
            comparison = _compare_exact(old.get("value", {}).get(key), new.get("value", {}).get(key))
            if comparison["status"] == "different":
                changed.append(key)
            elif comparison["status"] == "uncomparable":
                unresolved.append(key)
    status = "different" if changed else "uncomparable" if unresolved else "same"
    return {"kind": entry["kind"], "status": status, "changed_axes": changed, "uncomparable_axes": unresolved,
            "previous_positions": rows(old, previous), "current_positions": rows(new, current)}


def _prior_rows(previous, current, pairs):
    """Compare selected prescription editions using only proven, one-based previous → current line pairs."""
    compared = _comparison_items(previous, current, pairs, include_partial=True)
    # Two unmatched entries of the same kind are not evidence of a removal and a new instruction.
    unmatched_kinds = ({e["kind"] for e in compared if e["dispensed"] is None}
                       & {e["kind"] for e in compared if e["prescribed"] is None})
    for entry in compared:
        yield _prior_entry(entry, previous, current, unmatched_kinds), entry


def prn_interval_review(entry):
    """Expose only integer intervals of an already matched PRN pair, never the condition or evidence."""
    if "prn" not in entry["axes"]:
        return {}
    intervals = {}
    for key, side in (("before", "prescribed"), ("after", "dispensed")):
        value = entry[side].get("value") or {}
        if value.get("pattern") != "prn_conditional":
            return {}
        interval = {k: value[k] for k in ("min_interval_hours", "min_interval_minutes") if k in value}
        if len(interval) > 1 or any(type(n) is not int or n < 1 for n in interval.values()):
            return {}
        intervals[key] = interval
    # Leave the public shape of hour-only comparisons unchanged.
    return {"prn_intervals": intervals} if any("min_interval_minutes" in i for i in intervals.values()) else {}


def compare_prior_instructions(previous, current, pairs, *, include_numbers=False):
    """Return instruction ordinals only for callers that tie each change to an edition or a draft."""
    if include_numbers:
        # Pairing keeps the original objects, even when two orders share every drug row.
        def numbers(course):
            return {id(item): number for number, item in enumerate(course.get("instructions") or (), 1)}

        old, new = numbers(previous), numbers(current)
    items = []
    for item, entry in _prior_rows(previous, current, pairs):
        item = {**item, **prn_interval_review(entry)}
        if include_numbers:
            item.update(previous_number=old.get(id(entry["prescribed"])), current_number=new.get(id(entry["dispensed"])))
            for side, key in (("prescribed", "before_timings"), ("dispensed", "timings")):
                if slots := (entry[side] or {}).get("timings"):
                    item[key] = list(slots)
        items.append(item)
    if include_numbers:
        items.sort(key=lambda item: item["current_number"] or len(new) + item["previous_number"])
    states = {item["status"] for item in items}
    status = "different" if "different" in states else "uncomparable" if "uncomparable" in states else "same"
    return {"status": status, "items": items}


def prior_notices(comparison):
    """Group by comparison state without disclosing instructions or counting unmatched rows as changes."""
    entries = comparison.get("instruction_comparison", {}).get("items", ())

    def kinds(axes):
        names = (_KIND_LABELS.get(entry["kind"], "種類不明") for entry in entries if entry[axes])
        return "、".join(dict.fromkeys(names))

    if changed := kinds("changed_axes"):
        yield f"追加指示（{changed}）に変更があります。", False
    if unresolved := kinds("uncomparable_axes"):
        yield f"追加指示（{unresolved}）に前回と比べられない項目があります。", True


def prior_timeline_changes(previous, current, pairs):
    """Use current targets for display. A previous-only target belongs to the course, not a current row."""
    for item, entry in _prior_rows(previous, current, pairs):
        after = entry["dispensed"]
        reason = _unconfirmed_reason(after) if after else None
        if item["status"] == "same" and not reason:
            continue
        label = _KIND_LABELS[item["kind"]]
        notes = []
        if item["changed_axes"]:
            notes.append("変更あり")
        if reason:
            notes.append("薬剤師未確認（要確認）")
        elif item["uncomparable_axes"]:
            notes.append("照合不能・要確認")
        yield {**item, "label": label, "summary": label + "：" + "、".join(notes),
               "reason": reason or entry["reason"], "targets": list(after["targets"]) if after else [],
               "unconfirmed": bool(reason), "before_present": entry["prescribed"] is not None,
               "after_present": after is not None}


# --- X14 (#1644): 必要な詳細欄だけを開く投影 -----------------------------------


def _must_reconfirm_present(item):
    kind = item.get("kind")
    fields = _MUST_RECONFIRM_FIELDS.get(kind, ())
    val = item.get("value") if isinstance(item.get("value"), dict) else {}
    found = []
    for field in fields:
        if field in ("starts_on", "ends_on"):
            if item.get(field) is not None:
                found.append(field)
        elif field == "confirmation":
            found.append(field)
        elif field in val:
            found.append(field)
    return found


def required_detail_sections(lines, instructions=None, *, previous_instructions=None, book_instructions=None):
    """Return only the complex detail sections that need to be opened for input or confirmation."""
    if not isinstance(lines, (list, tuple)):
        raise FieldValueError("lines")
    current = _as_instruction_list(instructions, "instructions")
    previous = _as_instruction_list(previous_instructions, "previous_instructions")
    book = _as_instruction_list(book_instructions, "book_instructions")

    sections: dict[str, dict] = {}

    def _ensure(section):
        if section not in sections:
            sections[section] = {
                "section": section,
                "targets": [],
                "reasons": [],
                "needs_confirmation": False,
                "reusable_from_previous": False,
                "must_reconfirm_fields": [],
            }
        return sections[section]

    def _add_reason(entry, reason):
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)

    def _add_target(entry, target):
        if target not in entry["targets"]:
            entry["targets"].append(target)

    # 1. 行属性から必要になる最小限のセクション（単純処方には何も開かない）
    for pos, row in enumerate(lines, 1):
        if not isinstance(row, dict):
            continue
        target = {"scope": "line", "number": pos}
        if row.get("one_pack") or row.get("pack_exclusion"):
            sec = _ensure("packing")
            _add_target(sec, target)
            _add_reason(sec, "line_attribute")
        if row.get("mix_no"):
            sec = _ensure("mixing")
            _add_target(sec, {"scope": "mix", "number": row["mix_no"]})
            _add_reason(sec, "line_attribute")
        if row.get("line_kind") == "injection" or row.get("route") in _INJECTION_ROUTES:
            sec = _ensure("injection")
            _add_target(sec, target)
            _add_reason(sec, "line_attribute")
        dosage = row.get("dosage") if isinstance(row.get("dosage"), dict) else {}
        if row.get("interval_days") or dosage.get("portions"):
            sec = _ensure("schedule")
            _add_target(sec, target)
            _add_reason(sec, "line_attribute")

    # 2. 現行の追加指示
    for item in current:
        sec = _ensure(item["kind"])
        for t in item.get("targets") or ():
            _add_target(sec, dict(t))
        _add_reason(sec, "has_instruction")
        if _unconfirmed_reason(item):
            sec["needs_confirmation"] = True
            _add_reason(sec, "unconfirmed")

    # 3. 前回Doとの比較（安定した構成は再利用可、適用日・濃度・流量・機器・PCA・加工確認は再確認必須）
    reusable_count = 0
    if previous:
        prev_diff = compare_instructions(previous, current)
        for entry in prev_diff["items"]:
            kind = entry["kind"]
            sec = _ensure(kind)
            source_item = entry["dispensed"] or entry["prescribed"]
            for t in (source_item or {}).get("targets") or ():
                _add_target(sec, dict(t))
            reconfirm = _must_reconfirm_present(source_item or {})
            for field in reconfirm:
                if field not in sec["must_reconfirm_fields"]:
                    sec["must_reconfirm_fields"].append(field)
            if entry["status"] == "same" and not reconfirm:
                sec["reusable_from_previous"] = True
                _add_reason(sec, "reusable_from_previous")
                reusable_count += 1
            else:
                if reconfirm:
                    sec["needs_confirmation"] = True
                    _add_reason(sec, "must_reconfirm")
                if entry["status"] != "same":
                    sec["needs_confirmation"] = True
                    _add_reason(sec, "diff_from_previous")

    # 4. 手帳側との差分
    if book:
        book_diff = compare_instructions(current, book)
        for entry in book_diff["items"]:
            if entry["status"] != "same":
                sec = _ensure(entry["kind"])
                source_item = entry["prescribed"] or entry["dispensed"]
                for t in (source_item or {}).get("targets") or ():
                    _add_target(sec, dict(t))
                sec["needs_confirmation"] = True
                _add_reason(sec, "diff_from_book")

    ordered = [sections[k] for k in SECTION_ORDER if k in sections]
    # SECTION_ORDER 外の未知 kind があれば末尾に保持
    for k, v in sections.items():
        if k not in SECTION_ORDER:
            ordered.append(v)

    return {
        "open_sections": ordered,
        "section_names": [s["section"] for s in ordered],
        "has_complex_details": bool(ordered),
        "unconfirmed_count": sum(1 for s in ordered if s["needs_confirmation"]),
        "reusable_count": reusable_count,
    }


# --- X15 (#1645): 調剤ボード・訪問票・報告・薬歴向けの変更サマリ ---------------


def _unconfirmed_reason(item):
    if item.get("status") != "confirmed":
        return f"status_{item.get('status')}"
    return confirmation_blocker(item)


def _entry_summary_text(kind, status, changed_axes, unconfirmed_reason, uncomparable_axes=()):
    """確かな変更を先に、比べられない項目を続けて一度だけ示す。比較不能を『変更なし』に丸めない（#1934）。"""
    label = _KIND_LABELS.get(kind, kind)
    if unconfirmed_reason:
        return f"{label}：薬剤師未確認（要確認）"
    parts = []
    if status == "different" or changed_axes:
        changed = axis_labels(changed_axes)
        parts.append(f"変更あり（{'・'.join(changed) if changed else '内容'}）")
    uncomparable = axis_labels(uncomparable_axes)
    if uncomparable:
        parts.append(f"照合不能・要確認（{'・'.join(uncomparable)}）")
    elif status == "uncomparable":
        parts.append("照合不能・要確認")
    if parts:
        return f"{label}：" + "・".join(parts) if len(parts) == 1 else f"{label}：" + "、".join(parts)
    return f"{label}：変更なし"


def summarize_instruction_changes(before_instructions, after_instructions, *, line_pairs=None):
    """Summarize complex instruction changes safely for board, visit sheet, report, and timeline."""
    before = _as_instruction_list(before_instructions, "before_instructions")
    after = _as_instruction_list(after_instructions, "after_instructions")
    diff = compare_instructions(before, after, line_pairs=line_pairs)
    return {**_summaries(after, diff["items"]), "diff": diff}


def review_needs_lines(course, *, comparing):
    """Read full courses for embedded references and row numbers visible in a staff review."""
    for item in course.get("instructions", ()):
        value = item.get("value") or {}
        if value.get("components") or value.get("diluent"):
            return True
        if (comparing or _unconfirmed_reason(item)) and any(ref["scope"] == "line" for ref in item["targets"]):
            return True
    return False


def summarize_staff_review(previous, current, sealed):
    """A missing reference cannot establish a change, but does not clear outstanding checks."""
    missing = current.get("unreadable_targets")
    prior_missing = (previous or {}).get("unreadable_targets")
    if not (missing or prior_missing or current.get("instructions") or (previous or {}).get("instructions")):
        return None
    # An unreadable edition is neither an empty seal nor evidence of an addition or removal.
    # Keep outstanding checks from the current seal but never link its original row numbers.
    if missing:
        current = {**current, "instructions": [{**item, "targets": []} for item in sealed.get("instructions", ())]}
    partner = None if missing or prior_missing else previous
    summary = summarize_prior_instructions(partner, current)
    for failed, reason, label in ((missing, "missing_target", "今回の処方"),
                                  (prior_missing, "missing_previous_target", "比較元の処方")):
        if not failed:
            continue
        notice = {"kind": "instruction", "status": "uncomparable", "reason": reason, "targets": [],
                  "changed_axes": [], "unconfirmed": True, "label": label,
                  "summary": f"{label}で指示の対象薬を特定できません。原本を確認してください。"}
        summary["visit_sheet"]["requires_attention"] = True
        summary["visit_sheet"]["items"].append({**notice, "check_required": True})
        summary["report"]["items"].append({**notice, "preserves_past_records": True})
        summary["report"]["has_unconfirmed"] = summary["has_unconfirmed"] = True
        summary["unconfirmed_items"].append(notice)
    return summary


def summarize_prior_instructions(previous, current):
    """Use the preview's proven drug pairs and each edition's own groups, mixes and targets."""
    after = current.get("instructions") or []
    if previous is None or previous.get("patient_id") != current.get("patient_id"):
        # No selected partner (or no work started): only current confirmations are known.
        return _summaries(after, (_compare_pair(item, item, None) for item in after if _unconfirmed_reason(item)))
    if not previous.get("instructions") or not after:
        # One-sided presence requires no drug rows and cannot make a pair.
        return _summaries(after, _comparison_items(previous, current, None))

    # pharmacy_copy also uses this module for the prescription preview.
    import pharmacy_copy as copying

    pairs = {}
    if (previous["lines"] and current["lines"]
            and not any(line.get("unreadable_direction") for rx in (previous, current) for line in rx["lines"])):
        pairs = copying.compare_details(copying.registered_lines(previous), copying.registered_lines(current),
                                        include_line_pairs=True)["line_pairs"]
    entries = ({**entry, **review} for review, entry in _prior_rows(previous, current, pairs))
    return _summaries(after, entries)


def _summaries(after, entries):
    unconfirmed_items = []
    blocking_reasons = []
    blocked_steps: list[str] = []

    for item in after:
        u_reason = _unconfirmed_reason(item)
        if u_reason is not None:
            record = {
                "kind": item["kind"],
                "label": _KIND_LABELS.get(item["kind"], item["kind"]),
                "targets": list(item.get("targets") or ()),
                "reason": u_reason,
                "unconfirmed": True,
            }
            unconfirmed_items.append(record)
            if item.get("status") == "confirmed" or u_reason == "status_conflict":
                blocking_reasons.append(record)
                for step in ("packaging", "audit", "set"):
                    if step not in blocked_steps:
                        blocked_steps.append(step)

    board_items = []
    visit_items = []
    report_items = []
    timeline_items = []

    has_changes = False
    for entry in entries:
        kind = entry["kind"]
        after_item = entry["dispensed"]
        before_item = entry["prescribed"]
        u_reason = _unconfirmed_reason(after_item) if after_item is not None else None
        if u_reason is None and entry["status"] == "same":
            continue
        # Unresolved targets on both sides are not evidence of a removal and an addition.
        if entry["status"] == "different" or entry["uncomparable_axes"] == ["presence"]:
            has_changes = True
        targets = list((after_item or before_item or {}).get("targets") or ())
        summary_text = _entry_summary_text(kind, entry["status"], entry["changed_axes"], u_reason,
                                           entry.get("uncomparable_axes"))
        base = {
            "kind": kind,
            "label": _KIND_LABELS.get(kind, kind),
            "status": entry["status"],
            "reason": u_reason or entry["reason"],
            "targets": targets,
            "changed_axes": list(entry["changed_axes"]),
            "uncomparable_axes": list(entry.get("uncomparable_axes") or ()),
            "previous_positions": list(entry.get("previous_positions") or ()),
            "current_positions": list(entry.get("current_positions") or ()),
            "unconfirmed": u_reason is not None,
            "summary": summary_text,
        }
        board_items.append(base)
        visit_items.append({
            **base,
            "check_required": bool(u_reason or entry["status"] == "uncomparable"
                                   or kind in ("continuous_infusion", "narcotic_pca", "injection", "topical_mix")),
        })
        report_items.append({
            **base,
            "preserves_past_records": True,
        })
        timeline_items.append({
            **base,
            "before_present": before_item is not None,
            "after_present": after_item is not None,
        })

    has_unconfirmed = bool(unconfirmed_items)

    return {
        "has_changes": has_changes,
        "has_unconfirmed": has_unconfirmed,
        "unconfirmed_items": unconfirmed_items,
        "dispensing_board": {
            "changed": has_changes,
            "requires_recheck": bool(board_items),
            "blocked_steps": blocked_steps,
            "blocking_reasons": blocking_reasons,
            "items": board_items,
        },
        "visit_sheet": {
            "requires_attention": bool(visit_items),
            "items": visit_items,
            "auto_generated_administration": False,
        },
        "report": {
            "has_unconfirmed": has_unconfirmed,
            "preserves_past_records": True,
            "items": report_items,
        },
        "drug_timeline": {
            "has_changes": has_changes,
            "items": timeline_items,
        },
    }


# --- X17 (#1647): 紙の院外処方せんからの抽出と手帳との比較 ---------------------


def _check_free_text_hints(text, scope, number, unresolved):
    if not text:
        return
    for hint_kind, pattern in _FREE_TEXT_HINTS:
        if pattern.search(text):
            unresolved.append({
                "kind": hint_kind,
                "scope": scope,
                "number": number,
                "reason": "free_text_requires_review",
                "raw_text": text,
            })


def extract_from_paper_rx(parsed):
    """Extract X02-X12 compatible instruction drafts from pharmacy_jahis_rx.parse_rx output without inferring missing values."""
    if not isinstance(parsed, dict) or parsed.get("format") != "rx" or not parsed.get("prescriptions"):
        raise FieldValueError("parsed")
    rx = parsed["prescriptions"][0]
    source = parsed.get("source") or {}
    source_rps = source.get("rps") or []

    instructions = []
    unresolved = []
    change_restrictions = []
    sites = []
    dosage_details = []
    seen_keys = set()

    def _add_instruction(item):
        key = (
            item["kind"],
            item["status"],
            tuple((t["scope"], t.get("number", 0)) for t in item["targets"]),
            _canonical_json(item.get("value")),
        )
        if key not in seen_keys:
            seen_keys.add(key)
            instructions.append(item)

    # 内服 RP の一覧（81 備考の一包化・粉砕は内服 RP が1つだけのときだけ対象特定可）
    oral_rps = [idx for idx, block in enumerate(rx.get("rps") or (), 1)
                if (block.get("usage") or {}).get("form") == "1"]
    single_oral_rp = oral_rps[0] if len(oral_rps) == 1 else None

    # 81: 処方全体の備考（一包化・粉砕）
    for note_prep in source.get("note_prep") or ():
        prep_kind = note_prep.get("kind")
        if prep_kind not in ("one_pack", "crush"):
            continue
        if single_oral_rp is None:
            inst_kind = "packing" if prep_kind == "one_pack" else "processing"
            _add_instruction({
                "kind": inst_kind,
                "status": "unknown",
                "origin": {"kind": "manual"},
                "targets": [{"scope": "prescription"}],
            })
            unresolved.append({
                "kind": inst_kind,
                "scope": "prescription",
                "number": None,
                "reason": "ambiguous_rx_scope" if len(oral_rps) > 1 else "no_oral_rp",
                "prep_kind": prep_kind,
            })
        elif prep_kind == "one_pack":
            _add_instruction({
                "kind": "packing",
                "status": "confirmed",
                "origin": {"kind": "manual"},
                "targets": [{"scope": "rp", "number": single_oral_rp}],
                "value": {"method": "one_pack"},
            })
        else:
            # 粉砕は紙に明示があっても薬剤師の加工可否確認は未確認
            _add_instruction({
                "kind": "processing",
                "status": "confirmed",
                "origin": {"kind": "manual"},
                "targets": [{"scope": "rp", "number": single_oral_rp}],
                "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}},
            })
            unresolved.append({
                "kind": "processing",
                "scope": "rp",
                "number": single_oral_rp,
                "reason": "processing_unconfirmed",
            })

    # 分割調剤（63 / 102 / 81 種別3）
    split_dispensing = None
    if source.get("split") or source.get("note_divided"):
        split_dispensing = {
            "total": (source.get("split") or {}).get("total"),
            "current": (source.get("split") or {}).get("current"),
            "note_divided": bool(source.get("note_divided")),
            "rps": [],
        }

    position = 0
    for rp_no, block in enumerate(rx.get("rps") or (), 1):
        source_rp = source_rps[rp_no - 1] if rp_no - 1 < len(source_rps) else {}
        if split_dispensing is not None:
            split_dispensing["rps"].append({
                "rp_no": rp_no,
                "split_current": source_rp.get("split_current"),
                "split_total": source_rp.get("split_total"),
                "divided_total": block.get("divided_total"),
            })

        # 181: 用法補足（当該 RP にのみ適用し、処方全体へ広げない）
        for sup in source_rp.get("usage_supplements") or ():
            sup_kind = sup.get("kind") or ""
            text = sup.get("text") or ""
            if sup_kind == "2":  # 一包化
                _add_instruction({
                    "kind": "packing",
                    "status": "confirmed",
                    "origin": {"kind": "manual"},
                    "targets": [{"scope": "rp", "number": rp_no}],
                    "value": {"method": "one_pack"},
                })
            elif sup_kind == "4":  # 粉砕（未確認）
                _add_instruction({
                    "kind": "processing",
                    "status": "confirmed",
                    "origin": {"kind": "manual"},
                    "targets": [{"scope": "rp", "number": rp_no}],
                    "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}},
                })
                unresolved.append({
                    "kind": "processing",
                    "scope": "rp",
                    "number": rp_no,
                    "reason": "processing_unconfirmed",
                })
            elif sup_kind == "3":  # 隔日（開始基準・実投与日数は推測しない）
                _add_instruction({
                    "kind": "schedule",
                    "status": "confirmed",
                    "origin": {"kind": "manual"},
                    "targets": [{"scope": "rp", "number": rp_no}],
                    "value": {"pattern": "every_other_day"},
                })
            elif sup_kind == "1":  # 漸減（段階量・日数は紙構造に無いため unknown）
                _add_instruction({
                    "kind": "schedule",
                    "status": "unknown",
                    "origin": {"kind": "manual"},
                    "targets": [{"scope": "rp", "number": rp_no}],
                })
                unresolved.append({
                    "kind": "schedule",
                    "scope": "rp",
                    "number": rp_no,
                    "reason": "titration_steps_missing",
                    "raw_text": text,
                })
            elif sup_kind in ("6", "9"):  # 部位
                sites.append({
                    "rp_no": rp_no,
                    "text": text,
                    "site_code": sup.get("site"),
                })
            else:
                _check_free_text_hints(text, "rp", rp_no, unresolved)

        source_drugs = source_rp.get("drugs") or ()
        for drug_idx, drug in enumerate(block.get("drugs") or ()):
            position += 1
            drug_source = source_drugs[drug_idx] if drug_idx < len(source_drugs) else {}

            # 211 / 221 / 241 の原指示詳細
            if any(drug_source.get(k) is not None for k in ("conversion", "portions", "single")):
                dosage_details.append({
                    "line": position,
                    "rp_no": rp_no,
                    "drug_name": drug.get("name") or "",
                    "potency": bool(drug.get("potency")),
                    "conversion": drug_source.get("conversion"),
                    "portions": list(drug_source["portions"]) if drug_source.get("portions") is not None else None,
                    "portions_conflict": drug_source.get("portions_conflict"),
                    "single": drug_source.get("single"),
                    "single_count": drug_source.get("single_count"),
                })

            # 281: 薬品補足
            if drug_source.get("change_restrictions") or drug_source.get("brand_preference"):
                change_restrictions.append({
                    "line": position,
                    "rp_no": rp_no,
                    "restrictions": list(drug_source.get("change_restrictions") or ()),
                    "brand_preference": bool(drug_source.get("brand_preference")),
                })
            for sup in drug_source.get("supplements") or ():
                sup_kind = sup.get("kind") or ""
                text = sup.get("text") or ""
                if sup_kind == "1":  # 一包化
                    _add_instruction({
                        "kind": "packing",
                        "status": "confirmed",
                        "origin": {"kind": "manual"},
                        "targets": [{"scope": "line", "number": position}],
                        "value": {"method": "one_pack"},
                    })
                elif sup_kind == "2":  # 粉砕（未確認）
                    _add_instruction({
                        "kind": "processing",
                        "status": "confirmed",
                        "origin": {"kind": "manual"},
                        "targets": [{"scope": "line", "number": position}],
                        "value": {"method": "crush", "confirmation": {"status": "unconfirmed"}},
                    })
                    unresolved.append({
                        "kind": "processing",
                        "scope": "line",
                        "number": position,
                        "reason": "processing_unconfirmed",
                    })
                elif sup_kind not in ("3", "4", "5", "6", "8"):
                    _check_free_text_hints(text, "line", position, unresolved)

    return {
        "digest": parsed.get("digest"),
        "instructions": instructions,
        "unresolved": unresolved,
        "change_restrictions": change_restrictions,
        "split_dispensing": split_dispensing,
        "sites": sites,
        "dosage_details": dosage_details,
    }


def _extract_book_supplements(parsed_book):
    """Collect notebook 281/311 supplements for review without fabricating structured instructions."""
    supplements = []
    for rx in parsed_book.get("prescriptions") or ():
        position = 0
        for rp_no, block in enumerate(rx.get("rps") or (), 1):
            for drug in block.get("drugs") or ():
                position += 1
                for text in drug.get("supplements") or ():
                    supplements.append({"scope": "line", "number": position, "text": text})
            for text in (block.get("usage") or {}).get("supplements") or ():
                supplements.append({"scope": "rp", "number": rp_no, "text": text})
    return supplements


def compare_paper_and_book_instructions(paper, book, *, line_pairs=None):
    """Compare paper prescription instructions with notebook instructions without overwriting paper originals."""
    if isinstance(paper, dict) and paper.get("format") == "rx":
        paper_extracted = extract_from_paper_rx(paper)
    elif isinstance(paper, dict) and "instructions" in paper:
        paper_extracted = paper
    elif isinstance(paper, (list, tuple)):
        paper_extracted = {
            "digest": None,
            "instructions": list(paper),
            "unresolved": [],
            "change_restrictions": [],
            "split_dispensing": None,
            "sites": [],
            "dosage_details": [],
        }
    else:
        raise FieldValueError("paper")

    book_supplements = []
    if isinstance(book, dict) and (
        book.get("format") == "techo"
        or ("prescriptions" in book and "output_class" in book and book.get("format") != "rx")
    ):
        # 手帳の自由文補足（281/311）から確定指示を自動生成しない
        book_instructions = []
        book_supplements = _extract_book_supplements(book)
    elif isinstance(book, dict) and "instructions" in book:
        book_instructions = list(book.get("instructions") or ())
        book_supplements = list(book.get("supplements") or ())
    elif isinstance(book, (list, tuple)) or book is None:
        book_instructions = list(book or ())
    else:
        raise FieldValueError("book")

    diff = compare_instructions(paper_extracted["instructions"], book_instructions, line_pairs=line_pairs,
                                prescribed_lines=paper_extracted.get("lines", ()),
                                dispensed_lines=book.get("lines", ()) if isinstance(book, dict) else ())
    return {
        "status": diff["status"],
        "diff": diff,
        "paper": paper_extracted,
        "book_instructions": book_instructions,
        "book_supplements": book_supplements,
        "paper_preserved": True,
        "has_unresolved_paper": bool(paper_extracted.get("unresolved")),
    }
