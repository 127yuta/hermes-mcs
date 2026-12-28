"""The fixed list of home-care modules this code ships.

The core meets the modules' code only here and in ``homecare_backup_tables`` (their table declarations alone).
"""
from __future__ import annotations

import homecare_audio_approval
from homecare_modules import Registry
import mcs_config
import pharmacy_module

homecare_audio_approval.register_v2_contract(visit_script=False)

AVAILABLE = {module.name: module for module in (pharmacy_module.MODULE,)}


def listed(cfg):
    """The ``homecare.modules`` value of ``config.json`` as written; absent means the historical pharmacy-only default."""
    return mcs_config.homecare_module_list((cfg or {}).get("homecare", {}))[0]


def _check(names):
    """(error code, Japanese message) when ``names`` cannot be the enabled module list, or None."""
    if isinstance(names, list) and all(isinstance(name, str) and name for name in names):
        unknown = [name for name in names if name not in AVAILABLE]
        if unknown:
            return "unknown_module", f"modules: この版にないモジュールです: {'、'.join(unknown)}"
    if error := mcs_config.homecare_module_list_problem(names):
        return "homecare_modules_invalid", error
    return None


def problem(names):
    """Why ``names`` cannot be the enabled module list, in Japanese for the configuration check, or None."""
    found = _check(names)
    return found and found[1]


def refusal(cfg):
    """The Japanese message that stops a command whose ``config.json`` names a module list ``configured`` refuses."""
    names, error = mcs_config.homecare_module_list((cfg or {}).get("homecare", {}))
    if error:
        return f"config.json の homecare: {error}。"
    return f"config.json の homecare.{problem(names)}。"


def configured(cfg):
    """The enabled module names from ``config.json``; a list the configuration check refuses raises its code."""
    names = listed(cfg)
    found = _check(names)
    if found:
        raise ValueError(found[0])
    return tuple(names)


def registry(names):
    """The core plus the named modules, knowing every shipped module's declarations; an unknown name is refused
    rather than ignored."""
    unknown = [name for name in names if name not in AVAILABLE]
    if unknown or not names:
        raise ValueError("unknown_module")
    return Registry([AVAILABLE[name] for name in dict.fromkeys(names)], bundled=AVAILABLE.values())


mcs_config.register_homecare_module_validator(problem)
