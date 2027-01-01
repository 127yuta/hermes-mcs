"""Resolve which notification-profession declarations the notification surfaces use (#2001)."""
import importlib

from homecare_module_config import module_list, module_list_problem
from notify_profession_contract import validate_modules

# Values only, mirroring unanswered_configuration / patient_state_configuration: the three
# resolution paths must not diverge in which occupations an installation composes.
DEFAULT_MODULE = "pharmacy"
_DECLARATIONS = {DEFAULT_MODULE: ("pharmacy_notify", "NOTIFY_PROFESSION")}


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
    """The validated notification-profession tuple for this configuration.

    ``modules`` is the composition-time injection point used by tests and by a host that
    already resolved its installation. Without it only bundled lightweight declarations are
    loaded; an unknown or malformed module list fails closed rather than falling back to
    pharmacy."""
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
            raise ValueError("notify_profession_owner_mismatch")
        found.append(declaration)
    return validate_modules(found)


def primary(cfg=None, *, modules=None):
    """The first configured occupation's declaration — the office's own profession display."""
    modules = modules_from_config(cfg, modules=modules)
    return modules[0] if modules else None
