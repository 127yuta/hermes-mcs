"""Build settings changes for one local stamp operator without touching account bindings."""

import mcs_account
from mcs_util import positive
from stamp_contract import OPERATORS_MAX, config_error


def changes_for(cfg: dict, staff_id: int, allowed: bool) -> dict:
    """Return dotted settings edits for one exact homecare identity."""
    if not positive(staff_id) or type(allowed) is not bool:
        raise ValueError("stamp_operator_invalid")
    stamps = cfg.get("stamps", {}) if isinstance(cfg, dict) else None
    if config_error(stamps) or ("mcs_account_user_id" in cfg and not positive(cfg["mcs_account_user_id"])):
        raise ValueError("stamp_config_invalid")
    if mcs_account.account_user_id(cfg) is None:
        raise ValueError("stamp_account_required")

    legacy = stamps.get("operator")
    actors = [legacy] if legacy is not None else list(stamps.get("operators") or [])
    actor = f"homecare:{staff_id}"
    if (actor in actors) == allowed:
        raise ValueError("stamp_operator_unchanged")
    if allowed:
        if len(actors) >= OPERATORS_MAX:
            raise ValueError("stamp_operator_limit")
        actors.append(actor)
    else:
        actors.remove(actor)

    changes = {"stamps.operators": actors}
    if "operator" in stamps:
        changes["stamps.operator"] = None
    # Explicit true requires an identity. Preserve an explicit stop on every edit.
    if not actors and stamps.get("enabled") is True:
        changes["stamps.enabled"] = None
    return changes
