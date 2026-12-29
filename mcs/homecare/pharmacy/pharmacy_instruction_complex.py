"""混合・軟膏・散液・注射・混注・持続注射・麻薬PCAの追加指示を検証する。暗黙の単位換算や自動確定を行わない。"""
from __future__ import annotations

from fractions import Fraction

import pharmacy_directions as directions
from pharmacy_instruction_fields import (
    FieldValueError,
    clean_bool,
    clean_choice,
    clean_confirmation,
    clean_iso_datetime,
    clean_number,
    clean_positive_int,
    clean_quantity,
    clean_text,
)
import pharmacy_rp as rp

MAX_COMPONENTS = 20
COMPLEX_KINDS = (
    "mixing",
    "topical_mix",
    "powder_liquid_mix",
    "injection",
    "injection_mix",
    "continuous_infusion",
    "narcotic_pca",
)

_MASS_UNITS = frozenset(("mg", "g", "μg"))
_VOLUME_UNITS = frozenset(("mL",))
_MIX_UNITS = ("錠", "カプセル", "包", "枚", "個", "本", "袋", "mg", "g", "μg", "mL", "単位")
_BASES = ("product", "ingredient", "potency")

MIX_METHODS = ("compound", "at_use")
MIX_SCOPES = ("same_rp", "explicit_split", "single_agent")
FINISH_MODES = ("each_amount", "total_amount", "q_s_to_total", "equal_ratio", "as_needed")
RATIO_BASES = ("mass", "volume", "equal", "other")
COMPONENT_ROLES = ("active", "base", "diluent", "additive", "other")

TOPICAL_CONTAINERS = ("jar", "tube", "bottle", "pump", "other")
LATERALITIES = ("left", "right", "bilateral", "unspecified")

POWDER_LIQUID_FORMS = ("powder", "granule", "dry_syrup", "liquid")
RECONSTITUTION_STAGES = ("before", "after")
MEASURE_UNITS = ("包", "mL", "g", "本", "回")

INJECTION_TECHNIQUES = ("single", "intermittent", "drip", "continuous", "self_injection")
INJECTION_DEVICES = ("pen", "cartridge", "vial", "ampoule", "syringe", "bag", "pump", "other")
ADMINISTRATORS = ("patient", "family", "nurse", "physician", "unknown")
DISPENSED_UNITS = ("本", "筒", "袋", "バッグ", "シリンジ", "アンプル", "バイアル", "ペン", "カートリッジ", "個")
INJECTION_AMOUNT_UNITS = ("単位", "mL", "mg", "μg", "g", "本", "筒", "アンプル", "バイアル")
CONCENTRATION_UNITS = ("mg/mL", "μg/mL", "単位/mL", "g/mL", "%", "mEq/mL")
INTERVAL_PATTERNS = ("once", "daily", "every_n_hours", "every_n_days", "weekly", "prn", "continuous")

INJECTION_MIX_MODES = ("admixture", "reconstitute_partial", "dilute_add", "dilute_to_volume", "single_fill", "at_use")
INJECTION_MIX_CONTAINERS = ("bag", "syringe", "cassette", "pump_reservoir", "bottle", "other")
INJECTION_MIX_ROLES = ("active", "base_solution", "additive", "diluent")

CONTINUOUS_ROUTES = ("continuous_sc", "continuous_iv", "central_venous", "epidural", "peripheral_iv_drip", "other")
CONTINUOUS_MODES = ("continuous", "intermittent")
CHANGE_KINDS = ("initial", "rate_change", "concentration_change", "pump_change", "resume", "hold")
RATE_NUMERATOR_UNITS = ("mL", "mg", "μg", "g", "単位")
DRUG_AMOUNT_UNITS = ("mg", "μg", "g", "単位")
TIME_UNITS = ("hour", "day", "minute")

NARCOTIC_STATUSES = ("narcotic", "unknown")
PCA_STATUSES = ("enabled", "disabled", "unknown")
NARCOTIC_ROUTES = ("continuous_sc", "continuous_iv", "central_venous", "epidural", "other")
DELIVERY_CONTAINERS = ("tamper_evident_pump", "prefilled_syringe", "ampoule", "vial", "bag", "other")
DELIVERY_RECIPIENTS = ("patient_or_family", "nurse_proxy", "pharmacy_to_nurse", "unknown")


def is_narcotic_pca_confirmed(item):
    """Return True only when a narcotic PCA instruction has an explicit pharmacist confirmation."""
    if not isinstance(item, dict) or item.get("kind") != "narcotic_pca" or item.get("status") != "confirmed":
        return False
    # A sealed older edition remains readable, but its status alone cannot authorize dispensing.
    try:
        value = _clean_narcotic_value(item.get("value"))
    except FieldValueError:
        return False
    return value.get("confirmation", {}).get("status") == "confirmed"


def _same_rp(positions, lines):
    rps = {lines[pos - 1].get("rp_no") for pos in positions}
    return len(rps) == 1 and None not in rps


def _ratio_dimension_conflicts(ratio_basis, unit):
    if ratio_basis == "mass" and unit in _VOLUME_UNITS:
        return True
    if ratio_basis == "volume" and unit in _MASS_UNITS:
        return True
    return False


def _clean_line_no(raw, selected, seen, field="components"):
    line_no = clean_positive_int(raw, field, maximum=60)
    if line_no not in selected or line_no in seen:
        raise FieldValueError(field)
    seen.add(line_no)
    return line_no


# --- X06 (#1636): mixing -----------------------------------------------------


def _clean_mix_components(raw, selected, *, min_items):
    if not isinstance(raw, list) or not min_items <= len(raw) <= MAX_COMPONENTS:
        raise FieldValueError("components")
    allowed = {"line_no", "order", "quantity", "ratio", "ratio_basis", "role"}
    components, seen_lines, seen_orders, ratio_bases = [], set(), set(), set()
    for entry in raw:
        if not isinstance(entry, dict) or entry.keys() - allowed or "line_no" not in entry:
            raise FieldValueError("components")
        line_no = _clean_line_no(entry["line_no"], selected, seen_lines, "components")
        if "quantity" not in entry and "ratio" not in entry:
            raise FieldValueError("components")
        comp = {"line_no": line_no}
        if "order" in entry:
            order = clean_positive_int(entry["order"], "components", maximum=len(raw))
            if order in seen_orders:
                raise FieldValueError("components")
            seen_orders.add(order)
            comp["order"] = order
        if "quantity" in entry:
            comp["quantity"] = clean_quantity(
                entry["quantity"], units=_MIX_UNITS, bases=_BASES,
                meanings=("preparation", "single", "day", "total"), allow_fraction=True)
        if "ratio" in entry:
            comp["ratio"] = clean_number(entry["ratio"], "components", allow_fraction=True)
        if "ratio_basis" in entry:
            rb = clean_choice(entry["ratio_basis"], "components", RATIO_BASES)
            if "quantity" in comp and _ratio_dimension_conflicts(rb, comp["quantity"]["unit"]):
                raise FieldValueError("components")
            ratio_bases.add(rb)
            comp["ratio_basis"] = rb
        if "role" in entry:
            comp["role"] = clean_choice(entry["role"], "components", COMPONENT_ROLES)
        components.append(comp)
    if {"mass", "volume"} <= ratio_bases:
        raise FieldValueError("components")
    return components


def _clean_mixing(value, scope, selected, lines, groups, targets):
    allowed = {"method", "quantity", "mix_scope", "components", "finish_mode", "finish_quantity", "ratio_text", "note"}
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    method = clean_choice(value.get("method"), "method", MIX_METHODS)
    if scope == "group" and any(groups[ref["number"] - 1]["kind"] != method for ref in targets):
        raise FieldValueError("targets")
    mix_scope = None
    if "mix_scope" in value:
        mix_scope = clean_choice(value["mix_scope"], "mix_scope", MIX_SCOPES)

    if mix_scope == "single_agent":
        if len(selected) != 1:
            raise FieldValueError("targets")
    elif mix_scope == "explicit_split":
        if scope not in ("line", "mix") or len(selected) < 2 or not _same_rp(selected, lines):
            raise FieldValueError("targets")
    elif method == "compound" and (scope != "mix" or len(targets) != 1):
        raise FieldValueError("targets")

    result = {"method": method}
    if mix_scope is not None:
        result["mix_scope"] = mix_scope
    if "quantity" in value:
        result["quantity"] = clean_quantity(
            value["quantity"], units=_MIX_UNITS, bases=_BASES,
            meanings=("container", "preparation"), allow_fraction=False)
    if "ratio_text" in value:
        result["ratio_text"] = clean_text(value["ratio_text"], "ratio_text", max_length=40)
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=100)

    components = None
    if "components" in value:
        min_items = 1 if mix_scope == "single_agent" else 2
        components = _clean_mix_components(value["components"], selected, min_items=min_items)
        result["components"] = components

    finish_mode = None
    if "finish_mode" in value:
        finish_mode = clean_choice(value["finish_mode"], "finish_mode", FINISH_MODES)
        result["finish_mode"] = finish_mode

    if "finish_quantity" in value:
        result["finish_quantity"] = clean_quantity(
            value["finish_quantity"], units=_MIX_UNITS, bases=_BASES,
            meanings=("preparation", "total", "container"), allow_fraction=False)
    return result


# --- X07 (#1637): topical_mix ------------------------------------------------


def _clean_topical_component(entry, selected, seen):
    allowed = {"line_no", "strength", "quantity", "ratio", "ratio_basis", "tube_size", "tube_count"}
    if not isinstance(entry, dict) or entry.keys() - allowed or "line_no" not in entry:
        raise FieldValueError("components")
    line_no = _clean_line_no(entry["line_no"], selected, seen, "components")
    comp = {"line_no": line_no}
    if "strength" in entry:
        comp["strength"] = clean_text(entry["strength"], "components", max_length=60)
    if "quantity" in entry:
        comp["quantity"] = clean_quantity(
            entry["quantity"], units=_MIX_UNITS, bases=_BASES,
            meanings=("preparation", "total", "single"), allow_fraction=True)
    if "ratio" in entry:
        comp["ratio"] = clean_number(entry["ratio"], "components", allow_fraction=True)
    if "ratio_basis" in entry:
        comp["ratio_basis"] = clean_choice(entry["ratio_basis"], "components", ("mass", "volume", "equal"))
    if "tube_size" in entry:
        comp["tube_size"] = clean_quantity(
            entry["tube_size"], units=_MIX_UNITS, bases=_BASES,
            meanings=("container", "total"), allow_fraction=True)
    if "tube_count" in entry:
        comp["tube_count"] = clean_positive_int(entry["tube_count"], "components", maximum=999)
    if "quantity" not in comp and "ratio" not in comp and "tube_size" not in comp:
        raise FieldValueError("components")
    return comp


def _clean_topical_base(raw):
    if not isinstance(raw, dict) or raw.keys() - {"name", "quantity", "mode"}:
        raise FieldValueError("base")
    result = {"name": clean_text(raw.get("name"), "base", max_length=80)}
    if "quantity" in raw:
        result["quantity"] = clean_quantity(
            raw["quantity"], units=_MIX_UNITS, bases=_BASES,
            meanings=("preparation", "total"), allow_fraction=True)
    if "mode" in raw:
        result["mode"] = clean_choice(raw["mode"], "base", ("added", "q_s_to_total"))
    return result


def _clean_topical_site(raw):
    if not isinstance(raw, dict) or raw.keys() - {"location", "laterality", "frequency", "condition"}:
        raise FieldValueError("site")
    result = {"location": clean_text(raw.get("location"), "site", max_length=80)}
    if "laterality" in raw:
        result["laterality"] = clean_choice(raw["laterality"], "site", LATERALITIES)
    if "frequency" in raw:
        result["frequency"] = clean_text(raw["frequency"], "site", max_length=60)
    if "condition" in raw:
        result["condition"] = clean_text(raw["condition"], "site", max_length=120)
    return result


def _clean_topical_containers(raw):
    if not isinstance(raw, dict) or raw.keys() - {"count", "per_container", "kind", "dispensing_changed"}:
        raise FieldValueError("containers")
    count = clean_positive_int(raw.get("count"), "containers", maximum=999)
    result = {"count": count}
    if "per_container" in raw:
        per = clean_quantity(
            raw["per_container"], units=_MIX_UNITS, bases=_BASES,
            meanings=("container", "preparation"), allow_fraction=True)
        result["per_container"] = per
    if "kind" in raw:
        result["kind"] = clean_choice(raw["kind"], "containers", TOPICAL_CONTAINERS)
    if "dispensing_changed" in raw:
        result["dispensing_changed"] = clean_bool(raw["dispensing_changed"], "containers")
    return result


def _check_counted_amount(per, count, total, field):
    if per["unit"] != total["unit"] or per["basis"] != total["basis"]:
        raise FieldValueError(field)
    if Fraction(per["amount"]) * count != Fraction(total["amount"]):
        raise FieldValueError(field)


def _counted_quantity(per, count, meaning="total"):
    return {**per, "amount": Fraction(per["amount"]) * count, "meaning": meaning}


def _measure(quantity, course=None):
    """Keep the unit, basis and time span attached to every exact amount."""
    meaning = quantity["meaning"]
    amount = Fraction(quantity["amount"])
    if course and meaning in course:
        meaning, amount = "total", amount * course[meaning]
    return (quantity["unit"], quantity["basis"], meaning), amount


def _check_same_amount(stated, field, key, amount):
    source, expected = stated.setdefault(key, (field, amount))
    if amount != expected:
        raise FieldValueError(source)


def _check_mixture_totals(sources, targets, *, fill_to, course=None):
    """Each source contributes at most once per measure. Missing quantities only allow a lower bound."""
    if not targets:
        return
    stated = {}
    for field, target in targets:
        _check_same_amount(stated, field, *_measure(target, course))

    # Relate daily or single inputs to a course only when the entire product sum is known.
    # A missing product amount or a different basis must not erase a same-kind subtotal.
    quantities = [q for source in sources for q in source if q]
    inputs = [_measure(q, course) for q in quantities]
    if course and (len(inputs) != len(sources) or len({key for key, _ in inputs}) != 1):
        course = None
        inputs = [_measure(q) for q in quantities]
    for field, target in targets:
        key, amount = _measure(target, course)
        comparable = [value for kind, value in inputs if kind == key]
        if not comparable:
            continue
        subtotal = sum(comparable)
        exact = not fill_to and len(comparable) == len(sources)
        if subtotal > amount or (exact and subtotal != amount):
            raise FieldValueError(field)


def _check_tube_amount(quantity, available):
    # Only a single application can take a fraction of the stated supply.
    amount = Fraction(quantity["amount"])
    if amount > available or (amount < available and quantity["meaning"] != "single"):
        raise FieldValueError("components")


def _topical_amounts(component):
    """Keep counted commercial tubes distinct from prepared containers and count each drug once."""
    quantity = component.get("quantity")
    tube = component.get("tube_size")
    count = component.get("tube_count")
    per_tube = tube and tube["meaning"] == "container"
    total = None
    if tube and (not per_tube or count):
        total = _counted_quantity(tube, count if per_tube else 1)
    # The explicit product count is comparable even when the tube contents are given in grams.
    def stated_count(amount):
        return count and amount and amount["unit"] == "本" and amount["basis"] == "product"

    for stated in (quantity, total):
        if stated_count(stated):
            _check_tube_amount(stated, count)
    if not total:
        return (quantity,) if quantity else ()
    if not quantity:
        return (total,)
    if total["unit"] == quantity["unit"] and total["basis"] == quantity["basis"]:
        _check_tube_amount(quantity, total["amount"])
        if quantity["meaning"] == "total":
            return (total,)
    elif per_tube and quantity["meaning"] == "total" and not stated_count(quantity):
        raise FieldValueError("components")
    return quantity, total


def _mixture_sources(value, component_amounts):
    """Check comparable components before adding any base, even without a stated finish."""
    sources = []
    amounts, ratios, shares = {}, {}, {}
    for component in value.get("components", ()):
        source = component_amounts(component)
        sources.append(source)
        basis = component.get("ratio_basis")
        ratio = Fraction(component["ratio"]) if "ratio" in component else None
        equal = value.get("finish_mode") == "equal_ratio" or basis == "equal"
        # An explicit equal-parts direction constrains the dimensionless shares even without a unit.
        if equal and ratio:
            _check_same_amount(ratios, "components", "equal", ratio)
        for quantity in source:
            unit = quantity["unit"]
            if _ratio_dimension_conflicts(basis, unit):
                raise FieldValueError("components")
            key, amount = _measure(quantity)
            if equal:
                _check_same_amount(amounts, "components", key, amount)
            if ratio and ((basis == "mass" and unit in _MASS_UNITS)
                          or (basis == "volume" and unit in _VOLUME_UNITS)):
                _check_same_amount(shares, "components", key, amount / ratio)
    return sources


def _check_mixing_finish(value):
    # Never infer amounts from free-text ratios. The two totals may still contradict each other.
    sources = _mixture_sources(value, lambda c: (c["quantity"],) if "quantity" in c else ())
    targets = [(name, value[name]) for name in ("quantity", "finish_quantity") if name in value]
    fill_to = value.get("finish_mode") in ("q_s_to_total", "as_needed")
    _check_mixture_totals(sources, targets, fill_to=fill_to)


def _check_topical_finish(value):
    containers = value.get("containers", {})
    finish = value.get("finish_quantity")
    per = containers.get("per_container")
    base = value.get("base", {})
    if per and finish:
        factor = 1 if finish["meaning"] == "container" else containers["count"]
        _check_counted_amount(per, factor, finish, "containers")

    # A commercial tube count cannot supply a missing count of prepared jars.
    targets = []
    if finish and finish["meaning"] == "container":
        finish = _counted_quantity(finish, containers["count"]) if containers else None
    if finish:
        targets.append(("finish_quantity", finish))
    if per:
        targets.append(("containers", _counted_quantity(per, containers["count"])))
    fill_to = value.get("finish_mode") == "q_s_to_total" or base.get("mode") == "q_s_to_total"
    sources = _mixture_sources(value, _topical_amounts)
    if base.get("mode") == "q_s_to_total" and "quantity" in base:
        targets.append(("base", base["quantity"]))
    elif base and (not fill_to or base.get("mode") == "added"):
        sources.append((base.get("quantity"),))
    _check_mixture_totals(sources, targets, fill_to=fill_to)


def _clean_topical_mix(value, scope, selected, lines, _groups, _targets):
    if scope not in ("mix", "line", "rp"):
        raise FieldValueError("targets")
    allowed = {"method", "components", "base", "finish_mode", "finish_quantity", "site", "containers", "note"}
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    raw_components = value.get("components")
    if not isinstance(raw_components, list) or not 1 <= len(raw_components) <= MAX_COMPONENTS:
        raise FieldValueError("components")
    if len(raw_components) >= 2 and not _same_rp(selected, lines):
        raise FieldValueError("targets")

    seen, components, ratio_bases = set(), [], set()
    for entry in raw_components:
        comp = _clean_topical_component(entry, selected, seen)
        if "ratio_basis" in comp:
            ratio_bases.add(comp["ratio_basis"])
        components.append(comp)
    if {"mass", "volume"} <= ratio_bases:
        raise FieldValueError("components")

    result = {"components": components}
    if "method" in value:
        result["method"] = clean_choice(value["method"], "method", MIX_METHODS)
    base = _clean_topical_base(value["base"]) if "base" in value else None
    if base is not None:
        result["base"] = base
    finish_mode = clean_choice(value["finish_mode"], "finish_mode", FINISH_MODES) if "finish_mode" in value else None
    if finish_mode is not None:
        result["finish_mode"] = finish_mode

    if "finish_quantity" in value:
        result["finish_quantity"] = clean_quantity(
            value["finish_quantity"], units=_MIX_UNITS, bases=_BASES,
            meanings=("preparation", "total", "container"), allow_fraction=False)
    if "site" in value:
        result["site"] = _clean_topical_site(value["site"])
    if "containers" in value:
        result["containers"] = _clean_topical_containers(value["containers"])
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)
    return result


# --- X08 (#1638): powder_liquid_mix ------------------------------------------


def _clean_powder_component(entry, selected, seen, dosage_form):
    allowed = {"line_no", "strength", "product_quantity", "ingredient_quantity", "reconstitution", "separate_pack"}
    if not isinstance(entry, dict) or entry.keys() - allowed or "line_no" not in entry:
        raise FieldValueError("components")
    line_no = _clean_line_no(entry["line_no"], selected, seen, "components")
    comp = {"line_no": line_no}
    if "strength" in entry:
        comp["strength"] = clean_text(entry["strength"], "components", max_length=60)
    if "product_quantity" in entry:
        comp["product_quantity"] = clean_quantity(
            entry["product_quantity"], units=_MIX_UNITS, bases=("product",),
            meanings=("single", "day", "total", "preparation"), allow_fraction=True)
    if "ingredient_quantity" in entry:
        comp["ingredient_quantity"] = clean_quantity(
            entry["ingredient_quantity"], units=_MIX_UNITS, bases=("ingredient", "potency"),
            meanings=("single", "day", "total", "preparation"), allow_fraction=True)
    if "reconstitution" in entry:
        if dosage_form not in ("dry_syrup", "liquid"):
            raise FieldValueError("components")
        comp["reconstitution"] = clean_choice(entry["reconstitution"], "components", RECONSTITUTION_STAGES)
    if "separate_pack" in entry:
        comp["separate_pack"] = clean_bool(entry["separate_pack"], "components")
    return comp


def _clean_excipient(raw):
    if not isinstance(raw, dict) or raw.keys() - {"name", "quantity", "mode"}:
        raise FieldValueError("excipient")
    result = {
        "name": clean_text(raw.get("name"), "excipient", max_length=80),
        "quantity": clean_quantity(
            raw.get("quantity"), units=_MIX_UNITS, bases=("product",),
            meanings=("single", "day", "total", "preparation"), allow_fraction=True),
    }
    if "mode" in raw:
        result["mode"] = clean_choice(raw["mode"], "excipient", ("added", "q_s_to_total"))
    return result


def _clean_packets(raw):
    allowed = {"count", "per_packet", "packets_per_dose", "uneven", "measure_unit"}
    if not isinstance(raw, dict) or raw.keys() - allowed:
        raise FieldValueError("packets")
    count = clean_positive_int(raw.get("count"), "packets", maximum=999)
    result = {"count": count}
    if "uneven" in raw:
        result["uneven"] = clean_bool(raw["uneven"], "packets")
    if "packets_per_dose" in raw:
        result["packets_per_dose"] = clean_positive_int(raw["packets_per_dose"], "packets", maximum=20)
    if "measure_unit" in raw:
        result["measure_unit"] = clean_choice(raw["measure_unit"], "packets", MEASURE_UNITS)
    if "per_packet" in raw:
        result["per_packet"] = clean_quantity(
            raw["per_packet"], units=_MIX_UNITS, bases=("product",),
            meanings=("preparation", "container", "single"), allow_fraction=True)
    return result


def _powder_course(mixed, lines, period, uneven):
    """Only explicit common days and fixed daily frequencies relate inputs to a full course."""
    if not mixed or period:
        return {}
    rows = [lines[c["line_no"] - 1] for c in mixed]
    days = rows[0].get("days")
    if type(days) is not int or days <= 0 or any(
        row.get("line_kind") != "regular" or row.get("days") != days for row in rows
    ):
        return {}
    per_day = rows[0].get("per_day")
    if uneven or type(per_day) is not int or per_day <= 0 or any(
        row.get("per_day") != per_day or row.get("unreadable_direction")
        or any(directions.spacing(row)) or (row.get("dosage") or {}).get("portions")
        for row in rows
    ):
        return {"day": days}
    return {"day": days, "single": days * per_day}


def _check_powder_finish(value, lines, period):
    mixed = [c for c in value["components"] if not c.get("separate_pack")]
    finish = value.get("finish_quantity")
    packets = value.get("packets", {})
    course = _powder_course(mixed, lines, period, packets.get("uneven"))
    per_dose = packets.get("packets_per_dose")
    if per_dose and (per_dose > packets["count"]
                     or ("single" in course and per_dose * course["single"] != packets["count"])):
        raise FieldValueError("packets")
    excipient = value.get("excipient", {})
    fill_to = excipient.get("mode") == "q_s_to_total"
    targets = []
    if finish:
        targets.append(("finish_quantity", finish))
    if "per_packet" in packets and not packets.get("uneven"):
        per = packets["per_packet"]
        if finish and finish["meaning"] in ("preparation", "total"):
            _check_counted_amount(per, packets["count"], finish, "packets")
        targets.append(("packets", _counted_quantity(per, packets["count"])))
        if per_dose:
            targets.append(("packets", _counted_quantity(per, per_dose, "single")))
    if fill_to:
        targets.append(("excipient", excipient["quantity"]))

    # Explicit stages apply even on ingredient-only rows. Never infer a stage for an unmarked product.
    stages = {c["reconstitution"] for c in mixed if "reconstitution" in c}
    products = [c for c in mixed if "product_quantity" in c]
    # Packet counts are independent of reconstitution. Do not extrapolate quantities across stages.
    if stages:
        course = None
    if len(stages) > 1 or len({c.get("reconstitution") for c in products}) > 1:
        # Known product subtotals form separate lower bounds. The excipient might already
        # be in a dissolved product, and before/after masses cannot be added together.
        for stage in ("after", None):
            subtotal = [(c["product_quantity"],) for c in products if c.get("reconstitution") == stage]
            if subtotal:
                _check_mixture_totals(subtotal, targets, fill_to=True)
        sources = [()]
    else:
        # An unknown product must not make an excipient the entire product.
        sources = [(c.get("product_quantity"),) for c in mixed] or [()]
    if excipient and not fill_to:
        sources.append((excipient["quantity"],))
    _check_mixture_totals(sources, targets, fill_to=fill_to, course=course)


def _clean_powder_liquid_mix(value, scope, selected, _lines, _groups, _targets):
    if scope not in ("mix", "line", "rp"):
        raise FieldValueError("targets")
    allowed = {"dosage_form", "method", "components", "excipient", "finish_quantity", "packets", "note"}
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    dosage_form = clean_choice(value.get("dosage_form"), "dosage_form", POWDER_LIQUID_FORMS)
    raw_components = value.get("components")
    if not isinstance(raw_components, list) or not 1 <= len(raw_components) <= MAX_COMPONENTS:
        raise FieldValueError("components")

    seen, components = set(), []
    for entry in raw_components:
        components.append(_clean_powder_component(entry, selected, seen, dosage_form))

    result = {"dosage_form": dosage_form, "components": components}
    if "method" in value:
        result["method"] = clean_choice(value["method"], "method", MIX_METHODS)
    excipient = _clean_excipient(value["excipient"]) if "excipient" in value else None
    if excipient is not None:
        result["excipient"] = excipient

    if "finish_quantity" in value:
        result["finish_quantity"] = clean_quantity(
            value["finish_quantity"], units=_MIX_UNITS, bases=("product",),
            meanings=("preparation", "total", "day", "single"), allow_fraction=True)

    if "packets" in value:
        result["packets"] = _clean_packets(value["packets"])
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)
    return result


# --- X09 (#1639): injection --------------------------------------------------


def _clean_dispensed_units(raw):
    if not isinstance(raw, dict) or raw.keys() - {"count", "unit", "per_unit", "total_quantity"}:
        raise FieldValueError("dispensed_units")
    count = clean_positive_int(raw.get("count"), "dispensed_units", maximum=999)
    unit = clean_choice(raw.get("unit"), "dispensed_units", DISPENSED_UNITS)
    result = {"count": count, "unit": unit}
    if "per_unit" in raw:
        # Preserve the old "total" spelling on an unchanged edition. The shared check rejects its use.
        result["per_unit"] = clean_quantity(
            raw["per_unit"], units=("mL", "mg", "μg", "g", "単位"), bases=_BASES,
            meanings=("container", "total"), allow_fraction=True)
    if "total_quantity" in raw:
        result["total_quantity"] = clean_quantity(
            raw["total_quantity"], units=("mL", "mg", "μg", "g", "単位"), bases=_BASES,
            meanings=("total",), allow_fraction=True)
    return result


def _check_dispensed_units(units):
    per = units.get("per_unit")
    if not per:
        return
    if per["meaning"] != "container":
        raise FieldValueError("dispensed_units")
    total = units.get("total_quantity")
    if total:
        _check_counted_amount(per, units["count"], total, "dispensed_units")


def _clean_interval(raw):
    if not isinstance(raw, dict) or raw.keys() - {"pattern", "every", "times_per_day", "condition"}:
        raise FieldValueError("interval")
    pattern = clean_choice(raw.get("pattern"), "interval", INTERVAL_PATTERNS)
    result = {"pattern": pattern}
    if pattern in ("every_n_hours", "every_n_days"):
        result["every"] = clean_positive_int(raw.get("every"), "interval", maximum=365)
    elif "every" in raw:
        raise FieldValueError("interval")
    if "times_per_day" in raw:
        if pattern in ("once", "continuous"):
            raise FieldValueError("interval")
        result["times_per_day"] = clean_positive_int(raw["times_per_day"], "interval", maximum=24)
    if "condition" in raw:
        result["condition"] = clean_text(raw["condition"], "interval", max_length=120)
    return result


def _check_injection_targets(selected, lines, route=None):
    for pos in selected:
        line = lines[pos - 1]
        if line.get("line_kind") != "injection":
            raise FieldValueError("targets")
        if route and ((line.get("route") and line["route"] != route) or directions.route_conflicts(line, route)):
            raise FieldValueError("route")


def _clean_injection(value, scope, _selected, _lines, _groups, _targets):
    if scope not in ("line", "rp"):
        raise FieldValueError("targets")
    allowed = {
        "route", "technique", "device", "administrator", "dispensed_units",
        "dose", "concentration", "interval", "site", "note",
    }
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    route = clean_choice(value.get("route"), "route", rp.ROUTES)
    technique = clean_choice(value.get("technique"), "technique", INJECTION_TECHNIQUES)
    if route in ("continuous_sc", "continuous_iv") and technique != "continuous":
        raise FieldValueError("technique")
    if route == "peripheral_iv_drip" and technique not in ("drip", "intermittent", "continuous"):
        raise FieldValueError("technique")
    if technique == "self_injection" and route in (
        "central_venous", "epidural", "continuous_iv", "peripheral_iv_drip"
    ):
        raise FieldValueError("route")

    result = {"route": route, "technique": technique}
    if "device" in value:
        result["device"] = clean_choice(value["device"], "device", INJECTION_DEVICES)
    if "administrator" in value:
        result["administrator"] = clean_choice(value["administrator"], "administrator", ADMINISTRATORS)
    if "dispensed_units" in value:
        result["dispensed_units"] = _clean_dispensed_units(value["dispensed_units"])
    if "dose" in value:
        result["dose"] = clean_quantity(
            value["dose"], units=INJECTION_AMOUNT_UNITS, bases=_BASES,
            meanings=("single", "day"), allow_fraction=True)
    if "concentration" in value:
        raw_conc = value["concentration"]
        if not isinstance(raw_conc, dict) or raw_conc.keys() != {"amount", "unit"}:
            raise FieldValueError("concentration")
        result["concentration"] = {
            "amount": clean_number(raw_conc["amount"], "concentration"),
            "unit": clean_choice(raw_conc["unit"], "concentration", CONCENTRATION_UNITS),
        }
    if "interval" in value:
        interval = _clean_interval(value["interval"])
        if route in ("continuous_sc", "continuous_iv") and interval["pattern"] != "continuous":
            raise FieldValueError("interval")
        result["interval"] = interval
    if "site" in value:
        result["site"] = clean_text(value["site"], "site", max_length=80)
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)
    return result


# --- X10 (#1640): injection_mix ----------------------------------------------


def _clean_injection_mix_component(entry, selected, seen):
    allowed = {"line_no", "role", "strength", "withdraw_volume", "ingredient_amount", "dispensed_units_used"}
    if not isinstance(entry, dict) or entry.keys() - allowed or "line_no" not in entry:
        raise FieldValueError("components")
    line_no = _clean_line_no(entry["line_no"], selected, seen, "components")
    role = clean_choice(entry.get("role"), "components", INJECTION_MIX_ROLES)
    if "withdraw_volume" not in entry and "ingredient_amount" not in entry:
        raise FieldValueError("components")
    comp = {"line_no": line_no, "role": role}
    if "strength" in entry:
        comp["strength"] = clean_text(entry["strength"], "components", max_length=60)
    if "withdraw_volume" in entry:
        comp["withdraw_volume"] = clean_quantity(
            entry["withdraw_volume"], units=("mL",), bases=("product",),
            meanings=("preparation", "single"), allow_fraction=True)
    if "ingredient_amount" in entry:
        comp["ingredient_amount"] = clean_quantity(
            entry["ingredient_amount"], units=("mg", "μg", "g", "単位", "mEq"),
            bases=("ingredient", "potency"), meanings=("preparation", "single"), allow_fraction=True)
    if "dispensed_units_used" in entry:
        comp["dispensed_units_used"] = clean_positive_int(
            entry["dispensed_units_used"], "components", maximum=999)
    return comp


def _clean_diluent(raw, selected, seen_component_lines):
    if not isinstance(raw, dict) or raw.keys() - {"name", "line_no", "volume", "mode"}:
        raise FieldValueError("diluent")
    result = {
        "name": clean_text(raw.get("name"), "diluent", max_length=80),
        "volume": clean_quantity(
            raw.get("volume"), units=("mL",), bases=("product",),
            meanings=("preparation", "single"), allow_fraction=True),
        "mode": clean_choice(raw.get("mode"), "diluent", ("added", "q_s_to_total")),
    }
    if "line_no" in raw:
        line_no = clean_positive_int(raw["line_no"], "diluent", maximum=60)
        if line_no not in selected or line_no in seen_component_lines:
            raise FieldValueError("diluent")
        result["line_no"] = line_no
    return result


def _clean_injection_mix(value, scope, selected, _lines, _groups, _targets):
    if scope not in ("mix", "line", "rp"):
        raise FieldValueError("targets")
    allowed = {"prep_mode", "container", "bags", "components", "diluent", "total_volume", "note"}
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    prep_mode = clean_choice(value.get("prep_mode"), "prep_mode", INJECTION_MIX_MODES)
    bags = clean_positive_int(value.get("bags"), "bags", maximum=999)
    raw_components = value.get("components")
    if not isinstance(raw_components, list) or not 1 <= len(raw_components) <= MAX_COMPONENTS:
        raise FieldValueError("components")
    if prep_mode == "single_fill" and len(raw_components) != 1:
        raise FieldValueError("components")
    if prep_mode == "admixture" and len(raw_components) < 2:
        raise FieldValueError("components")

    seen, components = set(), []
    for entry in raw_components:
        components.append(_clean_injection_mix_component(entry, selected, seen))

    result = {"prep_mode": prep_mode, "bags": bags, "components": components}
    if "container" in value:
        result["container"] = clean_choice(value["container"], "container", INJECTION_MIX_CONTAINERS)
    diluent = _clean_diluent(value["diluent"], selected, seen) if "diluent" in value else None
    if diluent is not None:
        result["diluent"] = diluent

    if "total_volume" in value:
        result["total_volume"] = clean_quantity(
            value["total_volume"], units=("mL",), bases=("product",),
            meanings=("preparation", "container"), allow_fraction=True)

    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)
    return result


def _check_injection_volume(value):
    """Compare the stated mL for one preparation, never a bag count or an ingredient dose."""
    total = value.get("total_volume")
    diluent = value.get("diluent")
    mode = {"dilute_add": "added", "dilute_to_volume": "q_s_to_total"}.get(value["prep_mode"])
    if diluent and mode and mode != diluent["mode"]:
        raise FieldValueError("diluent")
    target = diluent["volume"] if diluent and diluent["mode"] == "q_s_to_total" else None
    if not total and not target:
        return
    if total and target and total["meaning"] == target["meaning"] and _measure(total) != _measure(target):
        raise FieldValueError("total_volume")
    parts = [c.get("withdraw_volume") for c in value["components"]]
    if diluent and not target:
        parts.append(diluent["volume"])
    # An ingredient-only row supplies no volume. Its absence cannot reduce the known subtotal.
    known = sum(Fraction(q["amount"]) for q in parts if q)
    for bound in (target, total):
        if bound and known > Fraction(bound["amount"]):
            raise FieldValueError("total_volume")
    solvent_row = value["prep_mode"] == "dilute_add" and any(c["role"] == "diluent" for c in value["components"])
    exact = not target and (diluent or solvent_row or value["prep_mode"] in ("admixture", "single_fill"))
    if exact and all(parts) and known != Fraction(total["amount"]):
        raise FieldValueError("total_volume")


# --- X11 (#1641): continuous_infusion ----------------------------------------


def rate_missing_weight(rate):
    """Preserve a transcribed per-kg rate, but do not use it without its recorded weight."""
    return bool(isinstance(rate, dict) and rate.get("per_kg") and not rate.get("weight_kg"))


def _clean_rate(raw, field="rate"):
    allowed = {"amount", "numerator_unit", "time_unit", "per_kg", "weight_kg"}
    if not isinstance(raw, dict) or raw.keys() - allowed:
        raise FieldValueError(field)
    result = {
        "amount": clean_number(raw.get("amount"), field),
        "numerator_unit": clean_choice(raw.get("numerator_unit"), field, RATE_NUMERATOR_UNITS),
        "time_unit": clean_choice(raw.get("time_unit"), field, TIME_UNITS),
    }
    per_kg = False
    if "per_kg" in raw:
        per_kg = clean_bool(raw["per_kg"], field)
        result["per_kg"] = per_kg
    if "weight_kg" in raw:
        if not per_kg:
            raise FieldValueError(field)
        result["weight_kg"] = clean_number(raw["weight_kg"], field)
    return result


def _clean_ratio_concentration(raw, field="concentration"):
    allowed = {"numerator_amount", "numerator_unit", "denominator_amount", "denominator_unit"}
    if not isinstance(raw, dict) or raw.keys() != allowed:
        raise FieldValueError(field)
    return {
        "numerator_amount": clean_number(raw["numerator_amount"], field),
        "numerator_unit": clean_choice(raw["numerator_unit"], field, DRUG_AMOUNT_UNITS),
        "denominator_amount": clean_number(raw["denominator_amount"], field),
        "denominator_unit": clean_choice(raw["denominator_unit"], field, ("mL",)),
    }


def _clean_duration(raw):
    if not isinstance(raw, dict) or raw.keys() != {"amount", "unit"}:
        raise FieldValueError("duration")
    return {
        "amount": clean_number(raw["amount"], "duration"),
        "unit": clean_choice(raw["unit"], "duration", TIME_UNITS),
    }


def _clean_continuous_infusion(value, scope, _selected, _lines, _groups, _targets):
    if scope not in ("line", "rp", "mix"):
        raise FieldValueError("targets")
    allowed = {
        "route", "mode", "applied_at", "change_kind", "target_ingredient",
        "rate", "concentration", "total_volume", "total_drug", "duration", "note",
    }
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    route = clean_choice(value.get("route"), "route", CONTINUOUS_ROUTES)
    rate = _clean_rate(value.get("rate"), "rate")
    result = {"route": route, "rate": rate}
    if "mode" in value:
        result["mode"] = clean_choice(value["mode"], "mode", CONTINUOUS_MODES)
    if "applied_at" in value:
        result["applied_at"] = clean_iso_datetime(value["applied_at"], "applied_at")
    if "change_kind" in value:
        result["change_kind"] = clean_choice(value["change_kind"], "change_kind", CHANGE_KINDS)
    if "target_ingredient" in value:
        result["target_ingredient"] = clean_text(value["target_ingredient"], "target_ingredient", max_length=80)

    conc = _clean_ratio_concentration(value["concentration"]) if "concentration" in value else None
    if conc is not None:
        result["concentration"] = conc
    total_vol = None
    if "total_volume" in value:
        total_vol = clean_quantity(
            value["total_volume"], units=("mL",), bases=("product",),
            meanings=("preparation", "total", "container"), allow_fraction=True)
        result["total_volume"] = total_vol
    total_drug = None
    if "total_drug" in value:
        total_drug = clean_quantity(
            value["total_drug"], units=DRUG_AMOUNT_UNITS, bases=("ingredient", "potency"),
            meanings=("preparation", "total"), allow_fraction=True)
        result["total_drug"] = total_drug
    duration = _clean_duration(value["duration"]) if "duration" in value else None
    if duration is not None:
        result["duration"] = duration
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)

    # 暗黙の単位換算（mg<->μg, hour<->day 等）を一切行わず、完全一致する次元・時間単位のみ厳密照合する。
    if conc is not None and total_drug is not None and total_vol is not None:
        if conc["numerator_unit"] != total_drug["unit"]:
            raise FieldValueError("concentration")
        conc_ratio = Fraction(conc["numerator_amount"]) / Fraction(conc["denominator_amount"])
        bag_ratio = Fraction(total_drug["amount"]) / Fraction(total_vol["amount"])
        if conc_ratio != bag_ratio:
            raise FieldValueError("concentration")

    if duration is not None and not rate.get("per_kg"):
        if rate["numerator_unit"] == "mL" and total_vol is not None:
            if rate["time_unit"] != duration["unit"]:
                raise FieldValueError("duration")
            if Fraction(rate["amount"]) * Fraction(duration["amount"]) != Fraction(total_vol["amount"]):
                raise FieldValueError("rate")
        elif rate["numerator_unit"] in DRUG_AMOUNT_UNITS and total_drug is not None:
            if rate["numerator_unit"] != total_drug["unit"]:
                raise FieldValueError("total_drug")
            if rate["time_unit"] != duration["unit"]:
                raise FieldValueError("duration")
            if Fraction(rate["amount"]) * Fraction(duration["amount"]) != Fraction(total_drug["amount"]):
                raise FieldValueError("rate")
    return result


# --- X12 (#1642): narcotic_pca -----------------------------------------------


def _clean_bolus(raw):
    if not isinstance(raw, dict) or raw.keys() != {"amount", "unit", "basis"}:
        raise FieldValueError("bolus")
    amount = clean_number(raw["amount"], "bolus")
    unit = clean_choice(raw["unit"], "bolus", ("mL", "mg", "μg", "単位"))
    basis = clean_choice(raw["basis"], "bolus", _BASES)
    if unit == "mL" and basis != "product":
        raise FieldValueError("bolus")
    if unit in DRUG_AMOUNT_UNITS and basis == "product":
        raise FieldValueError("bolus")
    return {"amount": amount, "unit": unit, "basis": basis}


def _clean_hourly_limit(raw, bolus, lockout_minutes):
    if not isinstance(raw, dict) or raw.keys() - {"max_boluses", "max_amount", "window_hours"}:
        raise FieldValueError("hourly_limit")
    if "max_boluses" not in raw and "max_amount" not in raw:
        raise FieldValueError("hourly_limit")
    window_hours = clean_positive_int(raw.get("window_hours"), "hourly_limit", minimum=1, maximum=24)
    result = {"window_hours": window_hours}
    max_boluses = None
    if "max_boluses" in raw:
        max_boluses = clean_positive_int(raw["max_boluses"], "hourly_limit", minimum=1, maximum=60)
        if (max_boluses - 1) * lockout_minutes >= window_hours * 60:
            raise FieldValueError("hourly_limit")
        result["max_boluses"] = max_boluses
    if "max_amount" in raw:
        max_amount = clean_quantity(
            raw["max_amount"], units=("mL", "mg", "μg", "単位"), bases=_BASES,
            meanings=("total",), allow_fraction=True)
        if max_amount["unit"] != bolus["unit"] or max_amount["basis"] != bolus["basis"]:
            raise FieldValueError("hourly_limit")
        if max_boluses is not None and Fraction(bolus["amount"]) * max_boluses > Fraction(max_amount["amount"]):
            raise FieldValueError("hourly_limit")
        result["max_amount"] = max_amount
    return result


def _clean_delivery_form(raw):
    allowed = {
        "container", "recipient", "tamper_evident_checked", "flow_lock_checked",
        "patient_request_confirmed", "prescriber_order_confirmed",
    }
    if not isinstance(raw, dict) or raw.keys() - allowed:
        raise FieldValueError("delivery_form")
    result = {
        "container": clean_choice(raw.get("container"), "delivery_form", DELIVERY_CONTAINERS),
        "recipient": clean_choice(raw.get("recipient"), "delivery_form", DELIVERY_RECIPIENTS),
    }
    for flag in (
        "tamper_evident_checked", "flow_lock_checked",
        "patient_request_confirmed", "prescriber_order_confirmed",
    ):
        if flag in raw:
            result[flag] = clean_bool(raw[flag], "delivery_form")
    return result


def _check_narcotic_confirmation_gates(value):
    if value["narcotic_status"] != "narcotic":
        raise FieldValueError("narcotic_status")
    if value["pca_status"] == "unknown":
        raise FieldValueError("pca_status")
    delivery_form = value["delivery_form"]
    recipient = delivery_form["recipient"]
    if recipient == "unknown":
        raise FieldValueError("delivery_form")
    if recipient == "patient_or_family":
        if delivery_form["container"] != "tamper_evident_pump":
            raise FieldValueError("delivery_form")
        if not (delivery_form.get("tamper_evident_checked") and delivery_form.get("flow_lock_checked")):
            raise FieldValueError("delivery_form")
    elif recipient == "nurse_proxy":
        if not (delivery_form.get("patient_request_confirmed") and delivery_form.get("prescriber_order_confirmed")):
            raise FieldValueError("delivery_form")
    elif recipient == "pharmacy_to_nurse":
        if not delivery_form.get("prescriber_order_confirmed"):
            raise FieldValueError("delivery_form")
    # The continuous dose needs its own settings even when no additional bolus is ordered.
    for field in ("applied_at", "device_kind", "basal_rate", "concentration"):
        if field not in value:
            raise FieldValueError(field)
    if rate_missing_weight(value["basal_rate"]):
        raise FieldValueError("basal_rate")
    # A single bolus must fit even when the order gives no count limit. Do not infer a count.
    limit = value.get("hourly_limit", {})
    if "max_amount" in limit and Fraction(value["bolus"]["amount"]) > Fraction(limit["max_amount"]["amount"]):
        raise FieldValueError("hourly_limit")


def _clean_narcotic_pca(value, scope, _selected, _lines, _groups, _targets):
    if scope not in ("line", "rp", "mix"):
        raise FieldValueError("targets")
    return _clean_narcotic_value(value)


def _clean_narcotic_value(value):
    allowed = {
        "narcotic_status", "route", "device_kind", "applied_at", "basal_rate", "concentration",
        "pca_status", "bolus", "lockout_minutes", "hourly_limit", "delivery_form", "confirmation", "note",
    }
    if not isinstance(value, dict) or value.keys() - allowed:
        raise FieldValueError("value")
    narcotic_status = clean_choice(value.get("narcotic_status"), "narcotic_status", NARCOTIC_STATUSES)
    route = clean_choice(value.get("route"), "route", NARCOTIC_ROUTES)
    pca_status = clean_choice(value.get("pca_status"), "pca_status", PCA_STATUSES)
    delivery_form = _clean_delivery_form(value.get("delivery_form"))

    result = {
        "narcotic_status": narcotic_status,
        "route": route,
        "pca_status": pca_status,
        "delivery_form": delivery_form,
    }
    if "device_kind" in value:
        result["device_kind"] = clean_text(value["device_kind"], "device_kind", max_length=60)
    if "applied_at" in value:
        result["applied_at"] = clean_iso_datetime(value["applied_at"], "applied_at")
    if "basal_rate" in value:
        result["basal_rate"] = _clean_rate(value["basal_rate"], "basal_rate")
    if "concentration" in value:
        result["concentration"] = _clean_ratio_concentration(value["concentration"])

    if pca_status == "enabled":
        bolus = _clean_bolus(value.get("bolus"))
        lockout_minutes = clean_positive_int(
            value.get("lockout_minutes"), "lockout_minutes", minimum=1, maximum=1440)
        result["bolus"] = bolus
        result["lockout_minutes"] = lockout_minutes
        if "hourly_limit" in value:
            result["hourly_limit"] = _clean_hourly_limit(value["hourly_limit"], bolus, lockout_minutes)
    else:
        for forbidden in ("bolus", "lockout_minutes", "hourly_limit"):
            if forbidden in value:
                raise FieldValueError(forbidden)

    if "confirmation" in value:
        confirmation = clean_confirmation(value["confirmation"])
        if confirmation["status"] == "confirmed":
            _check_narcotic_confirmation_gates(result)
        result["confirmation"] = confirmation
    if "note" in value:
        result["note"] = clean_text(value["note"], "note", max_length=200)
    return result


_DISPATCH = {
    "mixing": _clean_mixing,
    "topical_mix": _clean_topical_mix,
    "powder_liquid_mix": _clean_powder_liquid_mix,
    "injection": _clean_injection,
    "injection_mix": _clean_injection_mix,
    "continuous_infusion": _clean_continuous_infusion,
    "narcotic_pca": _clean_narcotic_pca,
}


def check_complex(kind, value, scope, selected, lines, period):
    """Check the same targets and quantities on new writes and before advancing an older order."""
    # A numbered mixture names its entire membership. An RP can also contain unrelated rows.
    if (scope == "mix" and "components" in value) or kind == "powder_liquid_mix":
        members = {part["line_no"] for part in value["components"]}
        if solvent := value.get("diluent", {}).get("line_no"):
            members.add(solvent)
        if members != selected:
            raise FieldValueError("components")
    if kind in ("injection", "continuous_infusion", "narcotic_pca", "injection_mix"):
        _check_injection_targets(selected, lines, value.get("route"))
    if kind == "mixing":
        if value.get("mix_scope") == "same_rp" and not _same_rp(selected, lines):
            raise FieldValueError("targets")
        _check_mixing_finish(value)
    elif kind == "injection_mix":
        _check_injection_volume(value)
    elif kind == "injection":
        _check_dispensed_units(value.get("dispensed_units", {}))
    elif kind == "topical_mix":
        _check_topical_finish(value)
    elif kind == "powder_liquid_mix":
        if any("product_quantity" not in c and "ingredient_quantity" not in c for c in value["components"]):
            raise FieldValueError("components")
        _check_powder_finish(value, lines, period)


def clean_complex(kind, value, scope, selected, lines, groups, targets, *, unchanged=False, period=None):
    """Dispatch validation for mixing, topical, powder/liquid, injection and PCA instructions."""
    handler = _DISPATCH.get(kind)
    if handler is None:
        raise FieldValueError("kind")
    result = handler(value, scope, selected, lines, groups, targets)
    if not unchanged:
        check_complex(kind, result, scope, selected, lines, period)
    return result
