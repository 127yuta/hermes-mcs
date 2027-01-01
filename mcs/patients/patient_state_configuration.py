"""Resolve which lightweight patient-state declarations a patient pipeline uses."""
import hashlib
import importlib
import json

from homecare_module_config import module_list, module_list_problem
from patient_state_contract import frozen, validate_modules

# Values only: importing this module never imports the occupation's API, routes, screens or migrations.
# A wired value of None names an occupation that deliberately has no patient-state declaration.
DEFAULT_MODULE = "pharmacy"
_DECLARATIONS = {DEFAULT_MODULE: ("pharmacy_patient_state", "PATIENT_STATE")}

# Frozen at the introduction of owner-aware patient-state declarations.  A later change to the
# bundled pharmacy declaration must not silently become the compatibility baseline.
_legacy_pharmacy_definition = {
    "owner": "pharmacy", "label": "服薬管理の報告", "limit": 100,
    "items": [{"key": key, "label": label} for key, label in (
        ("inquiry_result", "疑義照会結果"),
        ("storage_status", "薬剤保管状況"),
        ("storage_place", "薬剤保管場所"),
        ("medication_manager", "服薬管理者"),
        ("interaction_check", "重複・相互作用確認"),
        ("support_method", "服薬支援"),
        ("residual_quantity", "残薬"),
        ("missed_doses", "飲み忘れ"),
        ("followup", "次回確認事項"),
    )],
}


def configured_module_names(cfg):
    """The enabled home-care module names of cfg, or the historical pharmacy default when omitted."""
    if cfg is None:
        homecare = {}
    elif isinstance(cfg, dict):
        homecare = cfg.get("homecare", {})
    else:
        raise ValueError("homecare_modules_invalid")
    names, problem = module_list(homecare, DEFAULT_MODULE)
    if problem or (problem := module_list_problem(names)):
        raise ValueError("homecare_modules_invalid")
    return list(names)


def modules_from_config(cfg=None, *, modules=None):
    """The validated declaration tuple for this configuration.

    ``modules`` is the composition-time injection point used by tests and by a host that
    already resolved its installation. Without it only bundled lightweight declarations are
    loaded, one module at a time; an unknown or malformed module list fails closed rather
    than falling back to pharmacy."""
    if modules is not None:
        return validate_modules(modules)
    found = []
    for name in configured_module_names(cfg):
        if name not in _DECLARATIONS:
            raise ValueError("unknown_module")
        target = _DECLARATIONS[name]
        if target is None:
            continue
        module = importlib.import_module(target[0])
        declaration = getattr(module, target[1], None)
        if getattr(declaration, "owner", None) != name:
            raise ValueError("patient_state_module_owner_mismatch")
        found.append(declaration)
    return validate_modules(found)


def declaration_source_paths():
    """The files of the bundled lightweight declarations, keyed by their importable module name.

    Extraction's source-identity manifest uses this inventory without learning occupation names.
    The modules are still only declaration values; no API, route, screen or migration is imported.
    """
    found = {}
    for target in _DECLARATIONS.values():
        if target is None:
            continue
        module_name, _attribute = target
        found[module_name] = importlib.import_module(module_name).__file__
    return found



def legacy_pharmacy_module():
    """The frozen historical nine-item pharmacy declaration used by compatibility reads."""
    module = frozen(_legacy_pharmacy_definition)
    if module is None:
        raise ValueError("patient_state_modules_invalid")
    return module


def pharmacy_module():
    """The bundled pharmacy declaration, through the same validation path."""
    return modules_from_config({"homecare": {"modules": [DEFAULT_MODULE]}})[0]


def _aggregation_shape(module):
    return {"owner": module.owner, "limit": module.limit,
            "items": sorted(({"key": item.key, "limit": item.limit} for item in module.items),
                      key=lambda item: item["key"])}


def _hash_payload(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def legacy_pharmacy_only(modules):
    """Whether these declarations keep the historical pharmacy-only stored aggregation behavior."""
    modules = validate_modules(modules)
    return len(modules) == 1 and _aggregation_shape(modules[0]) == {
        "owner": _legacy_pharmacy_definition["owner"], "limit": _legacy_pharmacy_definition["limit"],
        "items": sorted(({"key": item["key"], "limit": item.get("limit")}
                         for item in _legacy_pharmacy_definition["items"]),
                        key=lambda item: item["key"])}


def extraction_signature(modules):
    """Identity of only the declaration parts that can change extraction input.

    Display labels and aggregation caps are live aggregation/notification concerns; they never
    alter the source-grounded reference set. Exactly the legacy pharmacy key set therefore keeps
    the historical keyless frame identity even when its display declaration is customized."""
    modules = validate_modules(modules)
    if len(modules) == 1 and modules[0].owner == DEFAULT_MODULE and sorted(
            item.key for item in modules[0].items) == sorted(
            item["key"] for item in _legacy_pharmacy_definition["items"]):
        return None
    return _hash_payload([{"owner": module.owner, "items": sorted(item.key for item in module.items)}
                          for module in modules])


def configuration_signature(modules):
    """None for legacy pharmacy stored aggregation behavior, otherwise its input identity."""
    modules = validate_modules(modules)
    return None if legacy_pharmacy_only(modules) else _hash_payload(
        [_aggregation_shape(module) for module in modules])
