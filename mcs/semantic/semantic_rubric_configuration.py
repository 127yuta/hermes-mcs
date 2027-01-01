"""Resolve which semantic-rubric declarations the semantic pipeline uses (#2002)."""
import importlib

from homecare_module_config import module_list, module_list_problem
from semantic_rubric_contract import validate_modules

# Values only, mirroring unanswered_configuration / patient_state_configuration: the
# resolution paths must not diverge in which occupations an installation composes.
DEFAULT_MODULE = "pharmacy"
_DECLARATIONS = {DEFAULT_MODULE: ("pharmacy_semantic_rubric", "SEMANTIC_RUBRIC")}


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
    """The validated semantic-rubric tuple for this configuration.

    ``modules`` is the composition-time injection point used by tests and by a host that
    already resolved its installation. Without it only bundled lightweight declarations
    are loaded; an unknown or malformed module list fails closed rather than falling back
    to pharmacy — an undeclared occupation is never estimated into the rubric."""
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
            raise ValueError("semantic_rubric_owner_mismatch")
        found.append(declaration)
    return validate_modules(found)


def merged(cfg=None, *, modules=None):
    """The composed rubric view: category/kind/section maps and propositions of all modules.

    Single-occupation installations (every production composition today) get exactly that
    occupation's values. Categories, fact kinds and section keys are the shared clinical
    taxonomy, so a module never redefines another's key with a different meaning; the
    occupation-directed propositions key by id and a duplicate id across modules is refused
    at validation."""
    merged_propositions = {}
    out = {"mandatory_categories": (), "kind_category": {}, "claim_sections": (),
           "section_labels": {}, "category_labels": {}, "jev_propositions": merged_propositions}
    for module in modules_from_config(cfg, modules=modules):
        for category in module.mandatory_categories:
            if category not in out["mandatory_categories"]:
                out["mandatory_categories"] += (category,)
        out["kind_category"].update(module.kind_category)
        for section in module.claim_sections:
            if section not in out["claim_sections"]:
                out["claim_sections"] += (section,)
        out["section_labels"].update(module.section_labels)
        out["category_labels"].update(module.category_labels)
        merged_propositions.update(module.jev_propositions)
    return out
