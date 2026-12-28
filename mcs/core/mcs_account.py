"""Canonical MCS execution-account binding: one pharmacy-shared account.

``mcs_account_user_id`` (positive int, top-level config) is the single
source of truth for the MCS account that collects and writes. The legacy
``stamps.account_user_id`` is read as a compatibility alias only — never
written by runtime code. A conflict between the two is a configuration
error that stops collection and stamp sending rather than guessing.
"""
from mcs_util import UnreadableConfig, positive


def _positive_id(value) -> int | None:
    return value if positive(value) else None


def resolve_account(cfg) -> tuple:
    """(user_id | None, status) for the configured execution account.

    status is one of:
    - ``bound``           — canonical mcs_account_user_id only
    - ``bound_duplicate`` — both keys set to the same id (guide dedupe)
    - ``legacy_alias``    — only stamps.account_user_id (migrate guide)
    - ``alias_conflict``  — both set but different: configuration error
    - ``unbound``         — neither set
    """
    if not isinstance(cfg, dict):
        return None, "unbound"
    canonical = _positive_id(cfg.get("mcs_account_user_id"))
    stamps = cfg.get("stamps")
    legacy = _positive_id(stamps.get("account_user_id")) if isinstance(stamps, dict) else None
    if canonical is not None and legacy is not None:
        if canonical == legacy:
            return canonical, "bound_duplicate"
        return None, "alias_conflict"
    if canonical is not None:
        return canonical, "bound"
    if legacy is not None:
        return legacy, "legacy_alias"
    return None, "unbound"


def account_user_id(cfg) -> int | None:
    """The resolved execution account id, or None when unbound/conflicted."""
    user_id, status = resolve_account(cfg)
    return user_id if status in ("bound", "bound_duplicate", "legacy_alias") else None


def has_login_identity(cfg) -> bool:
    """Require a configured MCS login or a registered account, without proving the session."""
    if not isinstance(cfg, dict) or isinstance(cfg, UnreadableConfig):
        return False
    user_id, status = resolve_account(cfg)
    login = cfg.get("mcs_login_id")
    return status != "alias_conflict" and (user_id is not None or isinstance(login, str) and bool(login.strip()))


def config_problem(cfg) -> str | None:
    """A fixed configuration error code, or None when the binding is usable."""
    _uid, status = resolve_account(cfg)
    if status == "alias_conflict":
        return "mcs_account_user_id_conflict"
    return None


def binding_warning(cfg) -> str | None:
    """A fixed migration-guide code for setups that work but should be updated."""
    _uid, status = resolve_account(cfg)
    if status == "legacy_alias":
        return "mcs_account_user_id_legacy_alias"
    if status == "bound_duplicate":
        return "mcs_account_user_id_duplicate"
    if status == "unbound":
        return "mcs_account_user_id_unbound"
    return None


def session_account_ok(adapter, cfg, *, required=False, cached_only=False) -> bool | None:
    """Verify the live session against the configured execution account.

    True when the direct /users/self id matches (or an older installation is unbound),
    False on a proven mismatch or a conflicted binding, None when the
    account cannot be proven either way (endpoint failure or no direct
    id — writes fail their own proof in that state). Required live checks
    propagate structured acquisition failures to the run's diagnostics."""
    user_id, status = resolve_account(cfg)
    if status == "alias_conflict":
        return False
    if user_id is None:
        return None if required else True
    from mcs_contract import MCSError, SessionExpired
    from self_identity import normalize_sender_id
    try:
        profile = adapter.self_profile(cached_only=True) if cached_only else adapter.self_profile()
    except SessionExpired:
        if required and not cached_only:
            raise  # the caller owns the bounded relogin
        return None
    except MCSError as error:
        if not required or cached_only:
            return None
        # self_profile wraps transport failures as an optional profile lookup.
        # Here the lookup is mandatory. Keep the cause's code without its request details.
        if error.kind == "self_profile_unavailable" and isinstance(error.__cause__, MCSError):
            error = error.__cause__
        kind = error.kind
        if kind == "self_profile_unavailable":
            if type(error.status) is not int or not 400 <= error.status <= 599:
                return None
            kind = "http_error"
        raise MCSError(kind, status=error.status, retryable=error.retryable) from None
    except Exception:
        return None
    direct = normalize_sender_id(profile.get("sender_id")) if isinstance(profile, dict) else None
    if direct is None:
        return None
    return direct == user_id


def tenant_session_check(adapter, cfg=None, *, root, cached_only=False, was_required=False) -> str:
    """Prove a fixed installation's identity before collection, including after relogin.

    The legacy result leaves the caller's existing checks in force. A broken
    binding or one lost during a run cannot opt out of proof.
    """
    import os
    import mcs_tenant
    import mcs_util
    try:
        if not mcs_tenant.binding_required(root):
            return "unverified" if was_required else "legacy"
        if cfg is None:
            cfg = mcs_util.load_config_checked(os.path.join(root, "config.json"))
        if not isinstance(cfg, dict) or isinstance(cfg, mcs_util.UnreadableConfig):
            return "unverified"
        mcs_tenant.validate_config(root, cfg)
    except (OSError, ValueError):
        return "unverified"
    verdict = session_account_ok(adapter, cfg, required=True, cached_only=cached_only)
    return "unverified" if verdict is None else "matched" if verdict else "mismatch"


def manual_database_ok(path) -> bool:
    """Keep explicit imports under the active installation's authority before taking a writer lock."""
    import mcs_tenant
    import mcs_util
    try:
        mcs_tenant.validate_database_path(mcs_util.HOME, path)
    except (OSError, ValueError):
        return False
    return True
