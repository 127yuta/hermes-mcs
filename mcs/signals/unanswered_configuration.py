"""Resolve which unanswered-detection declarations a signal evaluation uses (#1974)."""
import importlib

from homecare_module_config import module_list, module_list_problem
from unanswered_contract import by_signal_type, validate_modules

# Values only: importing the target never imports the occupation's API, routes, screens
# or migrations. Mirrors patient_state_configuration; the two resolution paths must not
# diverge in which occupations an installation composes.
DEFAULT_MODULE = "pharmacy"
_DECLARATIONS = {DEFAULT_MODULE: ("pharmacy_unanswered", "UNANSWERED")}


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
    """The validated unanswered-declaration tuple for this configuration.

    ``modules`` is the composition-time injection point used by tests and by a host that
    already resolved its installation. Without it only bundled lightweight declarations
    are loaded; an unknown or malformed module list fails closed rather than falling back
    to pharmacy."""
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
            raise ValueError("unanswered_module_owner_mismatch")
        found.append(declaration)
    return validate_modules(found)


def request_signal_types(cfg=None, *, modules=None):
    """Signal types of open unanswered requests of every declared occupation.

    Callers outside the signals area use this to prioritize their own work without the
    shared core depending on how this area interprets the declarations (#1201)."""
    return sorted(spec.signal_type
                  for _mod, spec, kind in by_signal_type(modules_from_config(cfg, modules=modules)).values()
                  if kind == "request")
