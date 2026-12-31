"""JP Core処方・調剤4プロファイルの変換結果だけを、外部送信なしで構造検査する。

JP Core 1.2.0 の定義と各解説の必須要素に沿って、内服・外用と注射を区別する。
変換先の受入方針として、調剤は完了実績のみ、禁止指示は対象外、患者識別子は
system と value の組、対象の数量は単位付きの正の有限値（比較演算子なし）とする。
汎用FHIR検証、辞書照合、外部参照の解決、任意の拡張の意味の検証は行わない。
返すのは入力値や配列位置を含まない要素パスのみ。
"""
from datetime import date, datetime
import math
import re

JP_MEDICATION_REQUEST = "http://jpfhir.jp/fhir/core/StructureDefinition/JP_MedicationRequest"
JP_MEDICATION_DISPENSE = "http://jpfhir.jp/fhir/core/StructureDefinition/JP_MedicationDispense"
JP_MEDICATION_REQUEST_INJECTION = "http://jpfhir.jp/fhir/core/StructureDefinition/JP_MedicationRequest_Injection"
JP_MEDICATION_DISPENSE_INJECTION = "http://jpfhir.jp/fhir/core/StructureDefinition/JP_MedicationDispense_Injection"
JP_MEDICATION = "http://jpfhir.jp/fhir/core/StructureDefinition/JP_Medication"

SUPPORTED_PROFILES = (
    JP_MEDICATION_REQUEST,
    JP_MEDICATION_DISPENSE,
    JP_MEDICATION_REQUEST_INJECTION,
    JP_MEDICATION_DISPENSE_INJECTION,
)

_RP_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/IdSystem/Medication-RPGroupNumber"
_ORDER_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/IdSystem/MedicationAdministrationIndex"
_DRUG_NO_EXTENSION = "http://jpfhir.jp/fhir/core/Extension/StructureDefinition/JP_Medication_Ingredient_DrugNo"
_STRENGTH_TYPE_EXTENSION = (
    "http://jpfhir.jp/fhir/core/Extension/StructureDefinition/JP_Medication_IngredientStrength_StrengthType"
)
# 出力には NamingSystem の preferred URI を使い、入力では解説本文の表記も受け付ける。
STRENGTH_TYPE_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationIngredientStrengthStrengthType"
_STRENGTH_TYPE_SYSTEMS = (
    STRENGTH_TYPE_SYSTEM,
    "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationIngredientStrengthType",
)
_USAGE_DURATION = "http://jpfhir.jp/fhir/core/Extension/StructureDefinition/JP_MedicationDosage_UsageDuration"
_DAY = {"unit": "日", "system": "http://unitsofmeasure.org", "code": "d"}
_ID = r"[A-Za-z0-9.-]{1,64}"
_MERIT9_UNIT_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationUnitMERIT9Code"

_PROFILE_KIND = {
    JP_MEDICATION_REQUEST: ("MedicationRequest", False),
    JP_MEDICATION_DISPENSE: ("MedicationDispense", False),
    JP_MEDICATION_REQUEST_INJECTION: ("MedicationRequest", True),
    JP_MEDICATION_DISPENSE_INJECTION: ("MedicationDispense", True),
}
_REQUEST_STATUS = ("active", "on-hold", "cancelled", "completed", "entered-in-error", "stopped", "draft", "unknown")
_REQUEST_INTENT = ("proposal", "plan", "order", "original-order", "reflex-order", "filler-order", "instance-order", "option")
_MEDICATION_STATUS = ("active", "inactive", "entered-in-error")

_NUMBER_TEXT = re.compile(r"[1-9][0-9]*\Z")
_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_FULL_DATETIME_TEXT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))\Z"
)

_QUANTITY_KEYS = frozenset((
    "quantity", "daysSupply", "expectedSupplyDuration", "dispenseInterval", "boundsDuration", "valueDuration",
    "valueQuantity", "valueAge", "valueCount", "valueDistance", "doseQuantity", "rateQuantity",
    "numerator", "denominator", "low", "high",
    "maxDosePerAdministration", "maxDosePerLifetime",
))
_QUANTITY_CONTAINER_KEYS = frozenset((
    "additionalInstruction", "amount", "asNeededCodeableConcept", "boundsDuration", "boundsRange",
    "coding", "contained", "daysSupply", "denominator", "dispenseInterval", "dispenseRequest",
    "dosageInstruction", "doseAndRate", "doseQuantity", "doseRange", "duration", "expectedSupplyDuration",
    "extension", "modifierExtension", "form", "identifier", "ingredient", "initialFill", "itemCodeableConcept", "low", "high",
    "maxDosePerAdministration", "maxDosePerLifetime", "maxDosePerPeriod", "medicationCodeableConcept",
    "medicationReference", "meta", "method", "numerator", "quantity", "rateQuantity", "rateRange",
    "rateRatio", "repeat", "route", "site", "strength", "subject", "timing", "type", "valueCodeableConcept",
    "valueAge", "valueCount", "valueDistance", "valueDuration", "valueQuantity", "valueRange", "valueRatio",
))


def validate(resource) -> list[str]:
    """Return the deduplicated logical paths that keep one conversion resource from the scoped shape."""
    errors = []
    if not isinstance(resource, dict):
        return ["resource"]

    resource_type = resource.get("resourceType")
    profiles = _profiles(resource)
    supported = [url for url in dict.fromkeys(profiles or ()) if url in _PROFILE_KIND]
    if resource_type not in ("MedicationRequest", "MedicationDispense"):
        _add(errors, "resourceType")
    if profiles is None or len(supported) != 1:
        _add(errors, "meta.profile")
    if errors:
        return errors

    expected_type, injection = _PROFILE_KIND[supported[0]]
    if resource_type != expected_type:
        return ["resourceType"]

    _validate_status_and_intent(resource, expected_type, errors)
    _validate_identifiers(resource, injection, errors)
    _validate_subject(resource, errors)
    _validate_optional_fields(resource, errors)
    if injection:
        _validate_injection_medication(resource, errors)
    else:
        _validate_oral_medication(resource, errors)
    _validate_dosage_instruction(resource, injection, errors)
    if expected_type == "MedicationRequest":
        if not _full_datetime(resource.get("authoredOn")):
            _add(errors, "authoredOn")
        dispense_request = resource.get("dispenseRequest", {})
        if not isinstance(dispense_request, dict):
            _add(errors, "dispenseRequest")
        if not injection and (not isinstance(dispense_request, dict) or "quantity" not in dispense_request):
            _add(errors, "dispenseRequest.quantity")
    else:
        _validate_dates(resource, "whenPrepared", "whenHandedOver", "", errors)
        if "whenHandedOver" not in resource:
            _add(errors, "whenHandedOver")
        if "quantity" not in resource:
            _add(errors, "quantity")
    _scan_quantities(resource, injection, errors)
    return errors


def _add(errors, path):
    if path not in errors:
        errors.append(path)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _profiles(resource):
    meta = resource.get("meta")
    if not isinstance(meta, dict):
        return None
    profiles = meta.get("profile")
    if not isinstance(profiles, list) or not profiles or any(not _text(url) for url in profiles):
        return None
    return [url.removesuffix("|1.2.0") for url in profiles]


def _validate_status_and_intent(resource, resource_type, errors):
    if resource_type == "MedicationRequest":
        if resource.get("status") not in _REQUEST_STATUS:
            _add(errors, "status")
        if resource.get("intent") not in _REQUEST_INTENT:
            _add(errors, "intent")
        if resource.get("doNotPerform", False) is not False:
            _add(errors, "doNotPerform")
    elif resource.get("status") != "completed":
        _add(errors, "status")


def _validate_optional_fields(resource, errors):
    request = resource["resourceType"] == "MedicationRequest"
    if "substitution" in resource:
        substitution = resource["substitution"]
        if not isinstance(substitution, dict):
            _add(errors, "substitution")
        elif request:
            if "allowedBoolean" in substitution:
                _add(errors, "substitution.allowedBoolean")
            concept = substitution.get("allowedCodeableConcept")
            if not isinstance(concept, dict) or not concept:
                _add(errors, "substitution.allowedCodeableConcept")
        elif not isinstance(substitution.get("wasSubstituted"), bool):
            _add(errors, "substitution.wasSubstituted")
    if not request and "performer" in resource:
        performers = resource["performer"]
        if not isinstance(performers, list) or not performers:
            _add(errors, "performer")
        else:
            for performer in performers:
                actor = performer.get("actor") if isinstance(performer, dict) else None
                if not isinstance(actor, dict) or not actor:
                    _add(errors, "performer.actor")
    if "contained" in resource:
        contained = resource["contained"]
        if not isinstance(contained, list) or not contained:
            _add(errors, "contained")
            return
        references = _local_references(resource)
        ids = set()
        for item in contained:
            key = item.get("id") if isinstance(item, dict) else None
            if not _text(key) or not re.fullmatch(_ID, key) or key in ids:
                _add(errors, "contained.id")
            else:
                ids.add(key)
                if "#" + key not in references and "#" not in _local_references(item):
                    _add(errors, "contained")


def _local_references(resource):
    references = set()
    stack = [resource]
    seen = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            ref = node.get("reference")
            if isinstance(ref, str) and ref.startswith("#"):
                references.add(ref)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return references


def _validate_identifiers(resource, injection, errors):
    identifiers = resource.get("identifier")
    identifiers = identifiers if isinstance(identifiers, list) else []
    _identifier_slice(identifiers, "rpNumber", _RP_SYSTEM, True, errors)
    _identifier_slice(identifiers, "orderInRp", _ORDER_SYSTEM, not injection, errors)


def _identifier_slice(identifiers, slice_name, system, required, errors):
    matches = [item for item in identifiers if isinstance(item, dict) and item.get("system") == system]
    if len(matches) != 1:
        if required or matches:
            _add(errors, "identifier:" + slice_name)
        return
    value = matches[0].get("value")
    if not isinstance(value, str) or not _NUMBER_TEXT.fullmatch(value):
        _add(errors, "identifier:" + slice_name + ".value")


def _validate_subject(resource, errors):
    subject = resource.get("subject")
    if not isinstance(subject, dict):
        _add(errors, "subject")
        return
    if subject.get("type", "Patient") != "Patient":
        _add(errors, "subject.type")
    if "reference" in subject:
        ref = subject["reference"]
        if not _text(ref) or not re.fullmatch(f"Patient/{_ID}", ref):
            patient = _resolve_contained(resource, ref)
            if not patient or patient.get("resourceType") != "Patient":
                _add(errors, "subject.reference")
                _add(errors, "subject")
    if "identifier" in subject:
        identifier = subject["identifier"]
        if not isinstance(identifier, dict) or not all(_text(identifier.get(k)) for k in ("system", "value")):
            _add(errors, "subject.identifier")
            _add(errors, "subject")
    elif "reference" not in subject:
        _add(errors, "subject")


def _resolve_contained(resource, ref):
    contained = resource.get("contained")
    if not isinstance(contained, list) or not _text(ref) or not re.fullmatch(f"#{_ID}", ref):
        return None
    matches = [item for item in contained if isinstance(item, dict) and item.get("id") == ref[1:]]
    return matches[0] if len(matches) == 1 else None


def _validate_oral_medication(resource, errors):
    if "medicationReference" in resource:
        _add(errors, "medicationReference")
    _validate_codeable_concept(resource.get("medicationCodeableConcept"), "medicationCodeableConcept", errors, display=True)


def _validate_codeable_concept(concept, path, errors, *, display):
    if not isinstance(concept, dict):
        _add(errors, path)
        return
    coding = concept.get("coding")
    if not isinstance(coding, list) or not coding:
        _add(errors, path + ".coding")
        return
    required = ["system", "code"] + (["display"] if display else [])
    for item in coding:
        if not isinstance(item, dict):
            _add(errors, path + ".coding")
            continue
        for field in required:
            if not _text(item.get(field)):
                _add(errors, path + ".coding." + field)


def _validate_injection_medication(resource, errors):
    if "medicationCodeableConcept" in resource:
        _add(errors, "medicationCodeableConcept")
    reference = resource.get("medicationReference")
    reference_text = reference.get("reference") if isinstance(reference, dict) else None
    medication = _resolve_contained(resource, reference_text)
    if not isinstance(resource.get("contained"), list):
        _add(errors, "contained")
    if medication is None:
        _add(errors, "medicationReference.reference")
        return
    _validate_contained_medication(medication, errors)


def _validate_contained_medication(medication, errors):
    if medication.get("resourceType") != "Medication":
        _add(errors, "contained.resourceType")
    profiles = _profiles(medication)
    if profiles is None or JP_MEDICATION not in profiles:
        _add(errors, "contained.meta.profile")
    if medication.get("status") not in _MEDICATION_STATUS:
        _add(errors, "contained.status")
    ingredients = medication.get("ingredient")
    if not isinstance(ingredients, list) or not ingredients:
        _add(errors, "contained.ingredient")
        return
    numbers = set()
    for ingredient in ingredients:
        if not isinstance(ingredient, dict):
            _add(errors, "contained.ingredient")
            continue
        _validate_codeable_concept(
            ingredient.get("itemCodeableConcept"), "contained.ingredient.itemCodeableConcept", errors, display=False
        )
        if "itemReference" in ingredient:
            _add(errors, "contained.ingredient.itemReference")
        _validate_ingredient_strength(ingredient, errors)
        _validate_drug_number(ingredient, numbers, errors)


def _validate_ingredient_strength(ingredient, errors):
    strength = ingredient.get("strength")
    if not isinstance(strength, dict):
        _add(errors, "contained.ingredient.strength")
        return
    if "numerator" not in strength:
        _add(errors, "contained.ingredient.strength.numerator")
    elif isinstance(strength["numerator"], dict) and strength["numerator"].get("system") != _MERIT9_UNIT_SYSTEM:
        _add(errors, "contained.ingredient.strength.numerator.system")
    if "denominator" not in strength:
        _add(errors, "contained.ingredient.strength.denominator")
    else:
        _validate_once_denominator(strength["denominator"], errors)
    _validate_strength_type(strength, errors)


def _validate_once_denominator(quantity, errors):
    if not isinstance(quantity, dict):
        return
    path = "contained.ingredient.strength.denominator"
    value = quantity.get("value")
    if not _positive_finite(value) or value != 1:
        _add(errors, path + ".value")
    if quantity.get("unit") != "回":
        _add(errors, path + ".unit")
    if quantity.get("system") != _MERIT9_UNIT_SYSTEM:
        _add(errors, path + ".system")
    if quantity.get("code") != "TIME":
        _add(errors, path + ".code")


def _validate_drug_number(ingredient, numbers, errors):
    if "extension" not in ingredient:
        return
    extensions = ingredient["extension"]
    if not isinstance(extensions, list):
        _add(errors, "contained.ingredient.extension")
        return
    for extension in extensions:
        if not isinstance(extension, dict):
            _add(errors, "contained.ingredient.extension")
            continue
        if extension.get("url") != _DRUG_NO_EXTENSION:
            continue
        value = extension.get("valueInteger")
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or value in numbers:
            _add(errors, "contained.ingredient.extension:drugNo.valueInteger")
        else:
            numbers.add(value)


def _validate_strength_type(strength, errors):
    if "extension" not in strength:
        return
    extensions = strength["extension"]
    path = "contained.ingredient.strength.extension:strengthType"
    if not isinstance(extensions, list):
        _add(errors, "contained.ingredient.strength.extension")
        return
    for extension in extensions:
        if not isinstance(extension, dict):
            _add(errors, "contained.ingredient.strength.extension")
            continue
        if extension.get("url") != _STRENGTH_TYPE_EXTENSION:
            continue
        _validate_strength_code(extension.get("valueCodeableConcept"), path + ".valueCodeableConcept", errors)


def _validate_strength_code(concept, path, errors):
    if not isinstance(concept, dict):
        _add(errors, path)
        return
    coding = concept.get("coding")
    if not isinstance(coding, list) or not coding:
        _add(errors, path + ".coding")
        return
    for item in coding:
        if not isinstance(item, dict):
            _add(errors, path + ".coding")
            continue
        if item.get("system") not in _STRENGTH_TYPE_SYSTEMS:
            _add(errors, path + ".coding.system")
        if item.get("code") not in ("1", "2"):
            _add(errors, path + ".coding.code")


def _validate_dosage_instruction(resource, injection, errors):
    optional = injection and resource["resourceType"] == "MedicationDispense"
    if optional and "dosageInstruction" not in resource:
        return
    dosages = resource.get("dosageInstruction")
    if not isinstance(dosages, list) or not dosages:
        _add(errors, "dosageInstruction")
        return
    for dosage in dosages:
        if not isinstance(dosage, dict):
            _add(errors, "dosageInstruction")
            continue
        if (not optional or "text" in dosage) and not _text(dosage.get("text")):
            _add(errors, "dosageInstruction.text")
        if "asNeededCodeableConcept" in dosage:
            _add(errors, "dosageInstruction.asNeededCodeableConcept")
        if not isinstance(dosage.get("asNeededBoolean", False), bool):
            _add(errors, "dosageInstruction.asNeededBoolean")
        rates = dosage.get("doseAndRate", [])
        if not isinstance(rates, list):
            _add(errors, "dosageInstruction.doseAndRate")
        else:
            for rate in rates:
                if not isinstance(rate, dict) or not rate:
                    _add(errors, "dosageInstruction.doseAndRate")
                    continue
                if not injection and "type" in rate:
                    _validate_strength_code(rate["type"], "dosageInstruction.doseAndRate.type", errors)
                if "doseRange" in rate:
                    _add(errors, "dosageInstruction.doseAndRate.doseRange")
                _check_choice(rate, ("rateRatio", "rateRange", "rateQuantity"), "dosageInstruction.doseAndRate.", errors)
        if optional and "timing" not in dosage:
            continue
        timing = dosage.get("timing")
        if not isinstance(timing, dict) or not timing:
            _add(errors, "dosageInstruction.timing")
            continue
        if not injection or "code" in timing:
            _validate_codeable_concept(timing.get("code"), "dosageInstruction.timing.code", errors, display=False)
        if "repeat" in timing:
            _validate_repeat(timing["repeat"], errors)


def _check_choice(node, fields, prefix, errors):
    present = [field for field in fields if field in node]
    if len(present) > 1:
        for field in present:
            _add(errors, prefix + field)


def _validate_repeat(repeat, errors):
    prefix = "dosageInstruction.timing.repeat."
    if not isinstance(repeat, dict) or not repeat:
        _add(errors, prefix[:-1])
        return
    _check_choice(repeat, ("boundsDuration", "boundsRange", "boundsPeriod"), prefix, errors)
    if "boundsPeriod" in repeat:
        period = repeat["boundsPeriod"]
        if not isinstance(period, dict) or not period:
            _add(errors, prefix + "boundsPeriod")
        else:
            _validate_dates(period, "start", "end", prefix + "boundsPeriod.", errors)
    for key in ("duration", "period"):
        unit = key + "Unit"
        if (key in repeat or unit in repeat) and repeat.get(unit) not in ("s", "min", "h", "d", "wk", "mo", "a"):
            _add(errors, prefix + unit)
        for field in (key, key + "Max"):
            if field in repeat and not _nonnegative_finite(repeat[field]):
                _add(errors, prefix + field)
    for field in ("count", "countMax", "frequency", "frequencyMax", "offset"):
        value = repeat.get(field)
        if field in repeat and (type(value) is not int or value < (0 if field == "offset" else 1)):
            _add(errors, prefix + field)
    for key in ("period", "duration", "count"):
        if key + "Max" in repeat and key not in repeat:
            _add(errors, prefix + key)
    when = repeat.get("when")
    if "when" in repeat and (not isinstance(when, list) or not when or not all(map(_text, when))):
        _add(errors, prefix + "when")
    if "offset" in repeat and (not isinstance(when, list) or not when or any(
        code in ("C", "CM", "CD", "CV") for code in when
    )):
        _add(errors, prefix + "offset")
    if "when" in repeat and "timeOfDay" in repeat:
        _add(errors, prefix + "timeOfDay")


def _validate_dates(node, start, end, prefix, errors):
    valid = True
    for key in (start, end):
        if key in node and not _date_or_full_datetime(node[key]):
            valid = False
            _add(errors, prefix + key)
    if not valid or start not in node or end not in node:
        return
    first, last = node[start], node[end]
    if len(first) == 10 or len(last) == 10:
        reversed_order = first[:10] > last[:10]
    else:
        reversed_order = datetime.fromisoformat(first) > datetime.fromisoformat(last)
    if reversed_order:
        _add(errors, prefix + end)


def _full_datetime(value):
    if not isinstance(value, str) or not _FULL_DATETIME_TEXT.fullmatch(value):
        return False
    candidate = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        datetime.fromisoformat(candidate)
    except ValueError:
        return False
    return True


def _date_or_full_datetime(value):
    if isinstance(value, str) and _DATE_TEXT.fullmatch(value):
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
        return True
    return _full_datetime(value)


def _nonnegative_finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value >= 0 and (not isinstance(value, float) or math.isfinite(value))


def _positive_finite(value):
    return _nonnegative_finite(value) and value > 0


def _validate_quantity(quantity, path, errors):
    if not isinstance(quantity, dict):
        _add(errors, path)
        return
    if not _positive_finite(quantity.get("value")):
        _add(errors, path + ".value")
    for field in ("code", "system", "unit"):
        if not _text(quantity.get(field)):
            _add(errors, path + "." + field)
    if "comparator" in quantity:
        _add(errors, path + ".comparator")


def _validate_composite(value, path, errors, *, ratio):
    fields = ("numerator", "denominator") if ratio else ("low", "high")
    if not isinstance(value, dict) or not any(k in value for k in fields):
        _add(errors, path)
        return
    if ratio:
        for field in fields:
            if field not in value:
                _add(errors, path + "." + field)
    else:
        low, high = value.get("low"), value.get("high")
        if isinstance(low, dict) and isinstance(high, dict):
            a, b = low.get("value"), high.get("value")
            if _positive_finite(a) and _positive_finite(b) and a > b:
                _add(errors, path + ".high.value")


def _scan_quantities(resource, injection, errors):
    """Validate quantity-shaped members without recursing into a cyclic or deeply nested input."""
    stack = [(resource, "", frozenset())]
    while stack:
        node, path, ancestors = stack.pop()
        if isinstance(node, (dict, list)):
            identity = id(node)
            if identity in ancestors:
                continue
            child_ancestors = ancestors | {identity}
        else:
            child_ancestors = ancestors
        if isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    stack.append((item, path, child_ancestors))
            continue
        if not isinstance(node, dict):
            continue
        usage = path.endswith("extension") and node.get("url") == _USAGE_DURATION
        if usage and "valueDuration" not in node:
            _add(errors, path + ".valueDuration")
        for key, value in node.items():
            if not isinstance(key, str):
                continue
            child = key if not path else path + "." + key
            if key in _QUANTITY_KEYS or (key == "duration" and isinstance(value, dict)):
                _validate_quantity(value, child, errors)
                daily = not injection and child == "dosageInstruction.doseAndRate.rateRatio.denominator"
                if isinstance(value, dict) and (
                    daily or (not injection and child == "dosageInstruction.timing.repeat.boundsDuration")
                    or child == "dispenseRequest.expectedSupplyDuration" or (usage and key == "valueDuration")
                ):
                    for field, expected in _DAY.items():
                        if value.get(field) != expected:
                            _add(errors, child + "." + field)
                    if daily and value.get("value") != 1:
                        _add(errors, child + ".value")
            elif key in ("rateRatio", "valueRatio", "maxDosePerPeriod", "amount"):
                _validate_composite(value, child, errors, ratio=True)
            elif key in ("rateRange", "boundsRange", "valueRange"):
                _validate_composite(value, child, errors, ratio=False)
            if isinstance(value, (dict, list)) and key in _QUANTITY_CONTAINER_KEYS:
                stack.append((value, child, child_ancestors))
