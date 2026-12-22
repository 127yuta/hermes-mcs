"""Persistent approvals for verified Tailscale nodes. Only the serving Mac changes a device's mode."""
from __future__ import annotations

import time
from dataclasses import dataclass

import homecare_records as records
from homecare_store import audit, transaction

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
    """End every sign-in and invitation on this device: approving it again must not bring one back."""
    db.execute("UPDATE staff_sessions SET revoked_at=? WHERE device_key=? AND revoked_at IS NULL", (now, key))
    db.execute("UPDATE staff_enrollments SET revoked_at=? WHERE device_key=? AND used_at IS NULL AND revoked_at IS NULL",
               (now, key))
    db.execute("UPDATE developer_sessions SET revoked_at=? WHERE device_key=? AND revoked_at IS NULL", (now, key))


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


def carry_changes(db, newer):
    """Give an older copy of this ledger the approval each device had in ``newer``. The caller owns the transaction
    and has already carried the staff.

    A device revoked since stays revoked, also one the copy never knew. One paired since with a staff member
    who is not active in the copy is revoked: its earlier approval no longer holds."""
    query = "SELECT device_key,owner_key,label,mode,staff_id,changed_at FROM staff_devices"
    earlier = {row[0]: (row[1], row[3], row[4]) for row in db.execute(query)}
    staff = {row[0] for row in db.execute("SELECT staff_id FROM staff WHERE active=1")}
    for key, owner, label, mode, staff_id, changed_at in newer.execute(query).fetchall():
        if earlier.get(key) == (owner, mode, staff_id) or key not in earlier and mode != "revoked":
            continue
        if staff_id is not None and staff_id not in staff:
            mode, staff_id = "revoked", None
        db.execute("INSERT INTO staff_devices(device_key,owner_key,label,mode,staff_id,changed_at) VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(device_key) DO UPDATE SET owner_key=excluded.owner_key,label=excluded.label,"
                   "mode=excluded.mode,staff_id=excluded.staff_id,revision=revision+1,changed_at=excluded.changed_at",
                   (key, owner, label, mode, staff_id, changed_at))
        _record(db, key, mode, staff_id, "local", changed_at)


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


def list_devices_detail(db, *, staff_id=None):
    """Approved devices with owner name and last recorded session activity."""
    where = "d.mode!='revoked'"
    params = ()
    if staff_id is not None:
        where += " AND (d.staff_id=? OR d.mode='shared')"
        params = (staff_id,)
    rows = db.execute(
        "SELECT substr(d.device_key, 1, 16) AS device_key, d.label, d.mode, d.staff_id, s.name AS staff_name, d.changed_at, "
        "u.last_used_at FROM staff_devices d "
        "LEFT JOIN staff s ON s.staff_id=d.staff_id "
        "LEFT JOIN (SELECT device_key, MAX(COALESCE(last_used_at, created_at)) AS last_used_at "
        "FROM staff_sessions GROUP BY device_key) u ON u.device_key=d.device_key "
        f"WHERE {where} ORDER BY d.mode='shared', d.label, d.device_key",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def list_active_sessions(db, *, staff_id=None, now=None):
    """Currently valid sessions without exposing raw hashes or tokens."""
    now = time.time() if now is None else now
    where = "x.revoked_at IS NULL AND x.expires_at>? AND (x.idle_deadline IS NULL OR x.idle_deadline>?)"
    params = [now, now]
    if staff_id is not None:
        where += " AND x.staff_id=?"
        params.append(staff_id)
    rows = db.execute(
        "SELECT x.rowid AS session_id, x.staff_id, s.name AS staff_name, x.tailscale_login, "
        "x.created_at, x.expires_at, x.last_used_at, d.label AS device_label, d.mode AS device_mode, "
        "x.idle_deadline IS NOT NULL AS shared, x.passkey_hash IS NOT NULL AS has_passkey "
        "FROM staff_sessions x JOIN staff s ON s.staff_id=x.staff_id "
        "LEFT JOIN staff_devices d ON d.device_key=x.device_key "
        f"WHERE {where} ORDER BY COALESCE(x.last_used_at, x.created_at) DESC, x.rowid DESC",
        tuple(params),
    ).fetchall()
    return [{**dict(row), "shared": bool(row["shared"]), "has_passkey": bool(row["has_passkey"])} for row in rows]


def revoke_session_by_id_tx(db, session_id, *, actor, reason, now=None):
    """Revoke one active session by its rowid with an audit reason; self or administrator only."""
    if not db.in_transaction:
        raise RuntimeError("session revoke outside transaction")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason_required")
    clean_reason = reason.strip()
    if len(clean_reason) > 200:
        raise records.InvalidFields(["reason"])
    now = time.time() if now is None else now
    row = db.execute(
        "SELECT rowid AS session_id, staff_id FROM staff_sessions "
        "WHERE rowid=? AND revoked_at IS NULL AND expires_at>? AND (idle_deadline IS NULL OR idle_deadline>?)",
        (session_id, now, now),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_actor(db, actor, admin=(row["staff_id"] != actor))
    db.execute("UPDATE staff_sessions SET revoked_at=? WHERE rowid=? AND revoked_at IS NULL", (now, session_id))
    audit(db, actor, "session.revoke", row["staff_id"], None, {"session_id": session_id, "reason": clean_reason})
    return True
