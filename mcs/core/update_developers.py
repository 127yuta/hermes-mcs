"""更新・ロールバック・復元を承認できる開発者の登録一覧（``update.developers``）を読み、承認者を照合する。"""
from __future__ import annotations

import math
import re
import sqlite3
from contextlib import closing

import mcs_util

SETTING = "update.developers"
MAX_DEVELOPERS = 20
GATED_COMMANDS = frozenset({"ops.update_apply", "ops.update_schedule", "ops.update_cancel", "ops.update_undo",
                            "ops.update_rollback", "ops.restore_approve"})
NOT_REGISTERED = "developer_not_registered"
# Who is registered could not be read: a stored approval neither runs nor ends on that.
UNVERIFIED = "developer_unverified"
# A restore approval typed on this Mac. Chat and browser payloads always carry a transport actor.
TERMINAL = "terminal"
DEVELOPER = "developer"  # Receipt only. Never accepted as a request field.
# The exact actors the approval paths record: adapters.common.access.actor and the care board's login.
_ACTOR = re.compile(
    r"slack:[A-Za-z0-9]{1,40}:[A-Za-z0-9]{1,40}"
    r"|discord:[0-9]{1,30}"
    r"|lineworks:[^\s:]{1,60}:[^\s:]{1,60}"
    r"|tailscale:[^\s:A-Z]{1,100}")
_TRANSPORTS = ("slack:", "discord:", "lineworks:", "tailscale:", "staff:")


def valid_actor(actor) -> bool:
    return isinstance(actor, str) and len(actor) <= 120 and _ACTOR.fullmatch(actor) is not None


def problems(value) -> list[str]:
    """Every reason ``update.developers`` cannot be used. A list with any problem registers nobody."""
    if not isinstance(value, list) or len(value) > MAX_DEVELOPERS:
        return [f"{SETTING}: 開発者を{MAX_DEVELOPERS}人以内の一覧で指定してください"]
    seen = set()
    for entry in value:
        if not isinstance(entry, dict) or not {"actor"} <= entry.keys() <= {"actor", "staff_id", "registered_at"} \
                or not valid_actor(entry["actor"]):
            return [f"{SETTING}: 登録の形式が正しくありません。設定に残っている登録の内容を確認してください"]
        if "staff_id" in entry and (type(entry["staff_id"]) is not int or entry["staff_id"] < 1
                                    or not entry["actor"].startswith("tailscale:")):
            return [f"{SETTING}: 職員との結び付けが正しくありません。登録した職員IDとログイン名を確認してください"]
        if "registered_at" in entry and (type(entry["registered_at"]) not in (int, float)
                                         or not 0 <= entry["registered_at"] < math.inf):
            return [f"{SETTING}: 登録日時が正しくありません。登録時の設定と照合してください"]
        if entry["actor"] in seen:
            return [f"{SETTING}: 同じ開発者が重複しています"]
        seen.add(entry["actor"])
    return []


def entries(cfg) -> list[dict]:
    update = cfg.get("update") if isinstance(cfg, dict) else None
    value = update.get("developers", []) if isinstance(update, dict) else []
    return [] if problems(value) else value


def _read_login(staff_id, path=None) -> str | None:
    """The Tailscale login an active staff member has now, or None. Raises when the ledger is unreadable."""
    import homecare_store
    import local_backup
    with closing(homecare_store.connect_readonly(path or local_backup.HOMECARE_DB)) as db:
        row = db.execute("SELECT tailscale_login FROM staff WHERE staff_id=? AND active=1", (staff_id,)).fetchone()
    return row[0] if row else None


def verified_staff_login(staff_id, path=None) -> str | None:
    """Distinguish an unavailable ledger from a removed member or login."""
    try:
        return _read_login(staff_id, path)
    except (OSError, sqlite3.Error, ValueError):
        raise RegistrationUnverified(UNVERIFIED) from None


def staff_login(staff_id, path=None) -> str | None:
    """A new approval needs a known active member, including when the ledger is unreadable."""
    try:
        return verified_staff_login(staff_id, path)
    except RegistrationUnverified:
        return None


def registration(cfg, actor, *, login_of=staff_login) -> dict | None:
    """The entry that authorizes ``actor`` now.

    An entry tied to a staff member holds only while that member is active and still has the
    registered login, so an edited staff record can neither keep nor move the permission."""
    for entry in entries(cfg):
        if entry["actor"] == actor:
            linked = entry.get("staff_id")
            return entry if linked is None or f"tailscale:{login_of(linked)}" == actor else None
    return None


def terminal_restore(req) -> bool:
    """Only the local restore command can act without a developer registration."""
    return req.get("origin") == TERMINAL and restore_receipt_origin(req) == TERMINAL


def restore_receipt_origin(receipt) -> str | None:
    """Older receipts have no origin, but all transport actors already had a prefix.

    Only stored approvals get that fallback. A new terminal request must say so explicitly.
    """
    actor = receipt.get("actor")
    if receipt.get("cmd") != "ops.restore_approve" or not mcs_util.valid_text(actor, 120):
        return None
    expected = DEVELOPER if actor.startswith(_TRANSPORTS) else TERMINAL
    return expected if receipt.get("origin", expected) == expected else None


def approval_config() -> dict:
    """A consistent registration list or an explicit hold, including during a provider settings change."""
    try:
        return mcs_util.load_config_marked()
    except mcs_util.ProviderSettingsUnreadable:
        return mcs_util.UnreadableConfig()


class RegistrationUnverified(Exception):
    """A registration lookup could not finish. No approval or rejection may be committed."""


def require_approval_config() -> dict:
    """One snapshot for the gate and update policy, or a retry without a receipt."""
    cfg = approval_config()
    if isinstance(cfg, mcs_util.UnreadableConfig):
        raise RegistrationUnverified(UNVERIFIED)
    return cfg


def approval_refusal(receipt, cfg, approved_at) -> str | None:
    """Why this stored approval may not run any more, or None.

    Registering somebody again never revives receipts committed before the removal.
    ``UNVERIFIED`` is no removal: the settings or the staff ledger could not be read."""
    if receipt.get("cmd") == "ops.restore_approve":
        origin = restore_receipt_origin(receipt)
        if origin == TERMINAL:
            return None
        if origin != DEVELOPER or type(approved_at) not in (int, float) or not 0 <= approved_at < 1e12:
            return NOT_REGISTERED
    try:
        refused = refusal(receipt, cfg, login_of=verified_staff_login)
    except RegistrationUnverified:
        return UNVERIFIED
    if refused or receipt.get("cmd") not in GATED_COMMANDS:
        return refused
    since = next((entry.get("registered_at") for entry in entries(cfg) if entry["actor"] == receipt.get("actor")), None)
    if since is None:
        return None
    return None if type(approved_at) in (int, float) and approved_at >= since else NOT_REGISTERED


def refusal(req, cfg, **reading) -> str | None:
    """Why this lifecycle command may not be approved now, or None.

    The terminal stays usable with nobody registered: it is the recovery entry of the install."""
    if req.get("cmd") not in GATED_COMMANDS:
        return None
    actor = req.get("actor")
    if terminal_restore(req):
        return None
    if isinstance(cfg, mcs_util.UnreadableConfig):
        return UNVERIFIED
    return None if registration(cfg, actor, **reading) else NOT_REGISTERED


__all__ = ["DEVELOPER", "GATED_COMMANDS", "NOT_REGISTERED", "RegistrationUnverified", "SETTING", "TERMINAL", "UNVERIFIED",
           "approval_config", "approval_refusal", "require_approval_config",
           "entries", "problems", "refusal", "registration", "restore_receipt_origin", "staff_login", "terminal_restore",
           "valid_actor", "verified_staff_login"]
