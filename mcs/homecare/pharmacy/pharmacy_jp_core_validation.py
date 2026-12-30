"""JP Core処方・調剤4プロファイルの変換結果だけを、外部送信なしで構造検査する。

対象は JP_MedicationRequest、JP_MedicationDispense、JP_MedicationRequest_Injection、
JP_MedicationDispense_Injection の4プロファイルに宣言された単一リソースである。プロファイル宣言、
資源種別、状態と意図、RP番号と薬剤番号、患者、医薬品の選択、用法、処方日時、払い出し日時、
調剤量、注射の contained Medication と成分・力価を検査する。数量は正の有限値で単位を持ち、
comparator を使わないことをすべての数量に対して確認する。汎用FHIR検証、医薬品・用法辞書の実在性、
ここに挙げた以外の拡張の意味までは保証しない。返り値のパスは入力値を写さず、配列位置を
含めない必要要素の論理パスである。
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
_STRENGTH_TYPE_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationIngredientStrengthType"
_MERIT9_UNIT_SYSTEM = "http://jpfhir.jp/fhir/core/mhlw/CodeSystem/MedicationUnitMERIT9Code"

_PROFILE_KIND = {
    JP_MEDICATION_REQUEST: ("MedicationRequest", False),
    JP_MEDICATION_DISPENSE: ("MedicationDispense", False),
    JP_MEDICATION_REQUEST_INJECTION: ("MedicationRequest", True),
    JP_MEDICATION_DISPENSE_INJECTION: ("MedicationDispense", True),
}
_REQUEST_STATUS = frozenset(("active", "on-hold", "cancelled", "completed", "entered-in-error", "stopped", "draft", "unknown"))
_REQUEST_INTENT = frozenset(("proposal", "plan", "order", "original-order", "reflex-order", "filler-order", "instance-order", "option"))
_DISPENSE_STATUS = frozenset(("preparation", "in-progress", "cancelled", "on-hold", "completed", "entered-in-error", "stopped", "unknown"))
_MEDICATION_STATUS = frozenset(("active", "inactive", "entered-in-error"))

_NUMBER_TEXT = re.compile(r"[1-9][0-9]*\Z")
_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_FULL_DATETIME_TEXT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})\Z"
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
    "extension", "form", "identifier", "ingredient", "initialFill", "itemCodeableConcept", "low", "high",
    "maxDosePerAdministration", "maxDosePerLifetime", "maxDosePerPeriod", "medicationCodeableConcept",
    "medicationReference", "meta", "method", "numerator", "quantity", "rateQuantity", "rateRange",
    "rateRatio", "repeat", "route", "site", "strength", "subject", "timing", "type", "valueCodeableConcept",
    "valueAge", "valueCount", "valueDistance", "valueDuration", "valueQuantity", "valueRange", "valueRatio",
))


def validate(resource):
    """Return the deduplicated logical paths that keep one conversion resource from the scoped shape."""
    errors = []
    if not isinstance(resource, dict):
        return ["resource"]

    resource_type = resource.get("resourceType")
    profiles = _profiles(resource)
    supported = [url for url in dict.fromkeys(profiles or ()) if url in _PROFILE_KIND]
    if resource_type not in {"MedicationRequest", "MedicationDispense"}:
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
    if injection:
        _validate_injection_medication(resource, errors)
    else:
        _validate_oral_medication(resource, errors)
    _validate_dosage_instruction(resource, errors)
    if expected_type == "MedicationRequest":
        if not _full_datetime(resource.get("authoredOn")):
            _add(errors, "authoredOn")
        dispense_request = resource.get("dispenseRequest")
        if not isinstance(dispense_request, dict) or "quantity" not in dispense_request:
            _add(errors, "dispenseRequest.quantity")
    elif not _date_or_full_datetime(resource.get("whenHandedOver")):
        _add(errors, "whenHandedOver")
    if expected_type == "MedicationDispense" and "quantity" not in resource:
        _add(errors, "quantity")
    _scan_quantities(resource, errors)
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
    return profiles


def _validate_status_and_intent(resource, resource_type, errors):
    if resource_type == "MedicationRequest":
        if resource.get("status") not in _REQUEST_STATUS:
            _add(errors, "status")
        if resource.get("intent") not in _REQUEST_INTENT:
            _add(errors, "intent")
    elif resource.get("status") not in _DISPENSE_STATUS:
        _add(errors, "status")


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
    reference = _text(subject.get("reference"))
    identifier = subject.get("identifier")
    if not (reference or isinstance(identifier, dict) and identifier):
        _add(errors, "subject")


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
    if not _text(reference_text):
        _add(errors, "medicationReference.reference")
        return
    if not reference_text.startswith("#") or len(reference_text) == 1:
        _add(errors, "medicationReference.reference")
        return
    contained = resource.get("contained")
    if not isinstance(contained, list):
        _add(errors, "contained")
        return
    matches = [item for item in contained if isinstance(item, dict) and item.get("id") == reference_text[1:]]
    if len(matches) != 1:
        _add(errors, "medicationReference.reference")
        return
    _validate_contained_medication(matches[0], errors)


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
    for ingredient in ingredients:
        if not isinstance(ingredient, dict):
            _add(errors, "contained.ingredient")
            continue
        _validate_codeable_concept(
            ingredient.get("itemCodeableConcept"), "contained.ingredient.itemCodeableConcept", errors, display=False
        )
        _validate_ingredient_strength(ingredient, errors)
        _validate_drug_number(ingredient, errors)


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


def _validate_drug_number(ingredient, errors):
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
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            _add(errors, "contained.ingredient.extension:drugNo.valueInteger")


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
        concept = extension.get("valueCodeableConcept")
        if not isinstance(concept, dict):
            _add(errors, path + ".valueCodeableConcept")
            continue
        coding = concept.get("coding")
        if not isinstance(coding, list) or not coding:
            _add(errors, path + ".valueCodeableConcept.coding")
            continue
        for item in coding:
            if not isinstance(item, dict):
                _add(errors, path + ".valueCodeableConcept.coding")
                continue
            if item.get("system") != _STRENGTH_TYPE_SYSTEM:
                _add(errors, path + ".valueCodeableConcept.coding.system")
            if item.get("code") not in {"1", "2"}:
                _add(errors, path + ".valueCodeableConcept.coding.code")


def _validate_dosage_instruction(resource, errors):
    dosages = resource.get("dosageInstruction")
    if not isinstance(dosages, list) or not dosages:
        _add(errors, "dosageInstruction")
        return
    for dosage in dosages:
        if not isinstance(dosage, dict):
            _add(errors, "dosageInstruction")
            continue
        if not _text(dosage.get("text")):
            _add(errors, "dosageInstruction.text")
        timing = dosage.get("timing")
        if not isinstance(timing, dict):
            _add(errors, "dosageInstruction.timing")
            continue
        code = timing.get("code")
        if not isinstance(code, dict):
            _add(errors, "dosageInstruction.timing.code")
        else:
            _validate_codeable_concept(code, "dosageInstruction.timing.code", errors, display=False)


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


def _positive_finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value > 0 and (not isinstance(value, float) or math.isfinite(value))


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


def _scan_quantities(resource, errors):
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
        for key, value in node.items():
            if not isinstance(key, str):
                continue
            child = key if not path else path + "." + key
            if key in _QUANTITY_KEYS or (key == "duration" and isinstance(value, dict)):
                _validate_quantity(value, child, errors)
            if isinstance(value, (dict, list)) and key in _QUANTITY_CONTAINER_KEYS:
                stack.append((value, child, child_ancestors))
