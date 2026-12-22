"""在宅台帳から、在籍中の職員の今のTailscaleログインを読む。更新・復元の承認者の照合（update_developers）へ渡す。"""
from __future__ import annotations

import sqlite3
from contextlib import closing

import homecare_store
import local_backup
from update_developers import RegistrationUnverified, UNVERIFIED


def _read_login(staff_id, path=None) -> str | None:
    """The Tailscale login an active staff member has now, or None. Raises when the ledger is unreadable."""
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
