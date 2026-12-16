"""Persistent approvals for verified Tailscale nodes. Only the serving Mac changes a device's mode."""
from __future__ import annotations

import time
from dataclasses import dataclass

from homecare_store import transaction

SHARED_IDLE = 5 * 60
SHARED_LIMIT = 8 * 3600


@dataclass(frozen=True)
class Policy:
    mode: str
    staff_id: int | None
    revision: int

    @property
    def shared(self):
        return self.mode == "shared"


def policy(db, peer):
    """An unapproved owner node can redeem its own one-time link, nothing else."""
    row = db.execute("SELECT * FROM staff_devices WHERE device_key=?", (peer.key,)).fetchone()
    if not row:
        if peer.personal_owner:
            return Policy("new", None, 0)
        raise ValueError("device_not_approved")
    if row["mode"] == "revoked" or row["owner_key"] != peer.owner:
        raise ValueError("device_not_approved")
    if row["mode"] == "personal" and not db.execute(
            "SELECT 1 FROM staff WHERE staff_id=? AND active=1 AND tailscale_login=?",
            (row["staff_id"], peer.login)).fetchone():
        raise ValueError("device_not_approved")
    return Policy(row["mode"], row["staff_id"], row["revision"])


def _record(db, key, mode, staff_id, source, now):
    # Local administration has no signed-in staff actor. Do not attribute it to a browser.
    db.execute("INSERT INTO staff_device_events(device_key,mode,staff_id,source,at) VALUES(?,?,?,?,?)",
               (key, mode, staff_id, source, now))


def _retire(db, key, now):
    db.execute("UPDATE staff_sessions SET revoked_at=? WHERE device_key=? AND revoked_at IS NULL", (now, key))
    db.execute("UPDATE staff_enrollments SET revoked_at=? WHERE device_key=? AND used_at IS NULL AND revoked_at IS NULL",
               (now, key))


def _set(db, peer, mode, staff_id, source, now):
    row = db.execute("SELECT * FROM staff_devices WHERE device_key=?", (peer.key,)).fetchone()
    if row:
        if (row["mode"], row["owner_key"], row["staff_id"]) == (mode, peer.owner, staff_id):
            # A rename changes the label used by --list / --revoke, never the approved node.
            if row["label"] != peer.label:
                db.execute("UPDATE staff_devices SET label=? WHERE device_key=?", (peer.label, peer.key))
            return
        _retire(db, peer.key, now)
        db.execute("UPDATE staff_devices SET owner_key=?,label=?,mode=?,staff_id=?,revision=revision+1,"
                   "changed_at=? WHERE device_key=?", (peer.owner, peer.label, mode, staff_id, now, peer.key))
    else:
        db.execute("INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at)"
                   " VALUES(?,?,?,?,?,?)", (peer.key, peer.owner, peer.label, mode, staff_id, now))
    _record(db, peer.key, mode, staff_id, source, now)


def approve(db, peer, *, shared):
    """The local operator explicitly pairs a named PC, or restores a staff member's own device."""
    with transaction(db):
        staff_id = None
        if not shared:
            member = db.execute("SELECT staff_id FROM staff WHERE active=1 AND tailscale_login=?",
                                (peer.login,)).fetchone()
            if not member:
                raise ValueError("enrollment_login_mismatch")
            staff_id = member[0]
        _set(db, peer, "shared" if shared else "personal", staff_id, "local", time.time())


def revoke(db, key):
    """Keep a tombstone, including for an offline or missing device."""
    with transaction(db):
        now = time.time()
        if not db.execute("UPDATE staff_devices SET mode='revoked',staff_id=NULL,revision=revision+1,"
                          "changed_at=? WHERE device_key=? AND mode!='revoked'", (now, key)).rowcount:
            raise ValueError("unknown_device")
        _retire(db, key, now)
        _record(db, key, "revoked", None, "local", now)


def bind_personal(db, peer, staff_id, now, *, legacy=False):
    """Auto-approve only an owner presenting the old trusted session or a valid personal code."""
    current = policy(db, peer)
    if current.mode == "new":
        _set(db, peer, "personal", staff_id, "upgrade" if legacy else "enroll", now)
    elif current.staff_id != staff_id or (legacy and (current.revision != 1 or not peer.personal_owner)):
        raise ValueError("device_not_approved")


def list_devices(db):
    return [dict(row) for row in db.execute(
        "SELECT device_key,label,mode,staff_id FROM staff_devices WHERE mode!='revoked' ORDER BY label,device_key")]
