"""The fixed list of home-care modules this code ships, and how an installation enables them.

The core meets the modules' code only here and in ``homecare_backup_tables`` (their table declarations alone).
Three sets are deliberately separate: the modules bundled with this code, the modules this installation may use,
and the modules the saved configuration enables at startup. Production installations still permit only pharmacy;
tests inject another permission through the Python seam, never through config.json, CLI flags or environment variables.
"""
from __future__ import annotations

import importlib

import homecare_audio_approval
from homecare_modules import Registry
import homecare_shipped
import mcs_config
import tenant_record

homecare_audio_approval.register_v2_contract(visit_script=False)

AVAILABLE = {name: importlib.import_module(f"{name}_module").MODULE for name in homecare_shipped.SHIPPED}


def shipped():
    """The occupation modules bundled with this code, in declaration order."""
    return tuple(AVAILABLE)


def permitted_modules():
    """The occupation modules this installation permits; the current product installation is pharmacy-only."""
    return frozenset((mcs_config.INSTALLATION_MODULE,))


def profession_permitted(name):
    """Whether ``name`` is this installation's shipped tenant occupation; extra enabled modules are not identities."""
    return name in AVAILABLE and name == mcs_config.INSTALLATION_MODULE


def installation_module():
    """The bundled module describing this installation's own occupation, when it is present."""
    return AVAILABLE.get(mcs_config.INSTALLATION_MODULE)


def installation_label():
    """The installation occupation's display label, or a non-occupational placeholder when its module is absent."""
    module = installation_module()
    return module.label if module is not None else "不明"


def _homecare_block(cfg):
    if cfg is None:
        return {}
    if isinstance(cfg, dict):
        return cfg.get("homecare", {})
    return None


def listed(cfg):
    """The ``homecare.modules`` value of ``config.json`` as written; absent means the historical pharmacy-only default."""
    return mcs_config.homecare_module_list(_homecare_block(cfg))[0]


def _permission_problem(names, permitted):
    permitted = permitted_modules() if permitted is None else frozenset(permitted)
    denied = [name for name in names if name not in permitted]
    if not denied:
        return None
    if permitted == {mcs_config.INSTALLATION_MODULE}:
        module = installation_module()
        label = f"{module.label}（{module.name}）" if module is not None else mcs_config.INSTALLATION_MODULE
        return f"modules: この版で使えるのは{label}だけです。別の職種に切り替えることはできません"
    return f"modules: この導入で利用を許可されていないモジュールです: {'、'.join(denied)}"


def _check(names, permitted=None):
    """(error code, Japanese message) when ``names`` cannot be the enabled module list, or None."""
    if error := mcs_config.homecare_module_list_problem(names):
        return "homecare_modules_invalid", error
    unknown = [name for name in names if name not in AVAILABLE]
    if unknown:
        return "unknown_module", f"modules: この版にないモジュールです: {'、'.join(unknown)}"
    if error := _permission_problem(names, permitted):
        return "homecare_modules_invalid", error
    return None


def resolve(cfg, *, permitted=None):
    """The enabled module tuple for ``cfg``, or the refusal, as a side-effect-free resolution."""
    names = listed(cfg)
    found = _check(names, permitted)
    if found:
        return None, found
    return tuple(names), None


def problem(names):
    """Why ``names`` cannot be the enabled module list, in Japanese for the configuration check, or None."""
    found = _check(names)
    return found and found[1]


def refusal(cfg):
    """The Japanese message that stops a command whose ``config.json`` names a module list ``configured`` refuses."""
    names, error = mcs_config.homecare_module_list(_homecare_block(cfg))
    if error:
        return f"config.json の homecare: {error}。"
    return f"config.json の homecare.{problem(names)}。"


def configured(cfg, *, permitted=None):
    """The enabled module names from ``config.json``; a refused list raises its fixed error code."""
    names, found = resolve(cfg, permitted=permitted)
    if found:
        raise ValueError(found[0])
    return names


def configured_lenient(cfg):
    """The enabled modules as a frozenset for read-only selection surfaces, or None when the settings
    cannot prove the installation. Unlike ``configured`` this never raises: the surface that uses it
    must not lose its other output over a configuration it cannot change, and None means "unknown",
    never "no module"."""
    if cfg is None:
        return None
    try:
        return frozenset(configured(cfg))
    except ValueError:
        return None


def stat_modules():
    """The office's enabled occupation set for snapshot stat selection, or None when the settings
    cannot prove the installation. This is the single resolution every stat surface (CLI, periodic
    export, reference capture) shares so the same selection applies everywhere."""
    import mcs_util
    return configured_lenient(mcs_util.load_config_checked(missing_ok=True))


def registry(names):
    """The core plus the named modules, knowing every shipped module's declarations; an unknown name is refused
    rather than ignored."""
    unknown = [name for name in names if name not in AVAILABLE]
    if unknown or not names:
        raise ValueError("unknown_module")
    return Registry([AVAILABLE[name] for name in dict.fromkeys(names)], bundled=AVAILABLE.values())


mcs_config.register_homecare_module_validator(problem)
tenant_record.register_profession_validator(profession_permitted)
