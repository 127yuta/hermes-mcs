"""Bind public credentials to active staff, independent of browser sessions and network accounts."""
from __future__ import annotations

import secrets
import time

import homecare_devices as devices
import homecare_records as records
import homecare_sessions as sessions
from homecare_store import audit, transaction

MAX_PASSKEYS = 10


def administrator_state(db, rp, *, login=None):
    """Check onboarding evidence without reading names, credential material or session tokens.

    An invitation, expired browser session or a key for another hostname is not a substitute for
    an approved personal device and a verified passkey registration. This grants no permissions.
    """
    row = db.execute("""
        SELECT EXISTS(SELECT 1 FROM staff),
               EXISTS(SELECT 1 FROM staff s WHERE s.active=1 AND s.admin=1
                      AND s.tailscale_login IS NOT NULL AND (? IS NULL OR s.tailscale_login=?)),
               EXISTS(SELECT 1 FROM staff s
                      JOIN staff_passkeys k ON k.staff_id=s.staff_id AND k.rp_id=? AND k.revoked_at IS NULL
                      JOIN staff_devices d ON d.staff_id=s.staff_id AND d.mode='personal'
                      WHERE s.active=1 AND s.admin=1 AND s.tailscale_login IS NOT NULL
                      AND (? IS NULL OR s.tailscale_login=?))
        """, (login, login, rp, login, login)).fetchone()
    if not row[0]:
        return "empty"
    if not row[1]:
        return "unavailable"
    return "ready" if row[2] else "needs_passkey"


def for_member(db, staff_id, rp):
    """Use one opaque identifier for this member's passkeys on this relying party."""
    row = db.execute("SELECT user_handle FROM staff_passkeys WHERE staff_id=? AND rp_id=? LIMIT 1",
                     (staff_id, rp)).fetchone()
    return row[0] if row else secrets.token_urlsafe(32)


def exclusions(db, staff_id, rp):
    """Only the authorized registration ceremony for this member may see these public IDs."""
    return [{"type": "public-key", "id": row[0]} for row in db.execute(
        "SELECT credential_id FROM staff_passkeys WHERE staff_id=? AND rp_id=? "
        "AND revoked_at IS NULL AND credential_id IS NOT NULL", (staff_id, rp))]


def credential(db, digest, rp):
    row = db.execute("SELECT * FROM staff_passkeys WHERE credential_hash=? AND rp_id=? AND revoked_at IS NULL",
                     (digest, rp)).fetchone()
    if not row:
        raise ValueError("passkey_invalid")
    return row


def registration_member(db, peer, policy, cookie, invitation, *, use=False):
    if policy.shared:
        if not invitation:
            raise ValueError("enrollment_invalid")
        return sessions.shared_invitation(db, invitation, peer, use=use)
    member = sessions.resolve(db, cookie, peer.login, peer=peer)
    if not member or not member.get("can_register") or member["staff_id"] != policy.staff_id:
        raise ValueError("passkey_recent_login")
    return member["staff_id"]


def register(db, peer, policy, cookie, invitation, staff_id, rp, handle, key):
    """Recheck the bootstrap authority inside the same transaction as consuming it and storing the key."""
    with transaction(db):
        if (devices.policy(db, peer) != policy
                or registration_member(db, peer, policy, cookie, invitation, use=True) != staff_id):
            raise ValueError("passkey_invalid")
        if db.execute("SELECT 1 FROM staff_passkeys WHERE credential_hash=?", (key.digest,)).fetchone():
            raise ValueError("passkey_invalid")
        prior = db.execute("SELECT user_handle,revoked_at FROM staff_passkeys WHERE staff_id=? AND rp_id=?",
                           (staff_id, rp)).fetchall()
        if any(r[0] != handle for r in prior) or sum(r[1] is None for r in prior) >= MAX_PASSKEYS:
            raise ValueError("passkey_limit")
        db.execute("INSERT INTO staff_passkeys(credential_hash,staff_id,rp_id,user_handle,public_key,sign_count,"
                   "backup_eligible,created_at,credential_id) VALUES(?,?,?,?,?,?,?,?,?)",
                   (key.digest, staff_id, rp, handle, key.point, key.count, int(key.backup_eligible), time.time(),
                    key.credential_id))
        audit(db, staff_id, "passkey.register", staff_id, None, {"shared": policy.shared})


def authenticate(db, peer, policy, verified, count, credential_id):
    """Complete a verified assertion once. Never hold a database write lock while checking crypto."""
    with transaction(db):
        if devices.policy(db, peer) != policy:
            raise ValueError("passkey_invalid")
        key = credential(db, verified["credential_hash"], verified["rp_id"])
        if (key["staff_id"] != verified["staff_id"] or key["sign_count"] != verified["sign_count"]
                or key["public_key"] != verified["public_key"] or key["user_handle"] != verified["user_handle"]):
            raise ValueError("passkey_invalid")
        member = db.execute("SELECT staff_id,name,admin FROM staff WHERE staff_id=? AND active=1",
                            (key["staff_id"],)).fetchone()
        if not member or not (policy.shared or policy.staff_id == member["staff_id"]):
            raise ValueError("passkey_invalid")
        now = time.time()
        db.execute("UPDATE staff_passkeys SET last_used_at=?,sign_count=?,credential_id=COALESCE(credential_id,?) "
                   "WHERE credential_hash=?", (now, count, credential_id, key["credential_hash"]))
        session = sessions.create_session(db, member["staff_id"], peer.login, now,
                                          peer=peer, passkey_hash=key["credential_hash"])
        audit(db, member["staff_id"], "passkey.login", member["staff_id"], None, {"shared": policy.shared})
        return session, member["staff_id"]


def list_passkeys(db, *, staff_id=None):
    """Active registered passkeys without exposing public key material or user handles."""
    where = "p.revoked_at IS NULL"
    params = ()
    if staff_id is not None:
        where += " AND p.staff_id=?"
        params = (staff_id,)
    rows = db.execute(
        "SELECT p.rowid AS passkey_id, p.staff_id, s.name AS staff_name, p.rp_id, "
        "p.backup_eligible, p.created_at, p.last_used_at "
        "FROM staff_passkeys p JOIN staff s ON s.staff_id=p.staff_id "
        f"WHERE {where} ORDER BY p.created_at ASC, p.rowid ASC",
        params,
    ).fetchall()
    counts = {}
    items = []
    for row in rows:
        sid = row["staff_id"]
        counts[sid] = counts.get(sid, 0) + 1
        kind = "同期パスキー" if row["backup_eligible"] else "端末キー"
        items.append({
            "passkey_id": row["passkey_id"],
            "staff_id": sid,
            "staff_name": row["staff_name"],
            "rp_id": row["rp_id"],
            "label": f"{kind} #{counts[sid]}",
            "backup_eligible": bool(row["backup_eligible"]),
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
        })
    return items


def revoke_passkey_tx(db, passkey_id, *, actor, reason, now=None):
    """Revoke a single passkey and any live sessions derived from it; self or administrator only."""
    if not db.in_transaction:
        raise RuntimeError("passkey revoke outside transaction")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason_required")
    clean_reason = reason.strip()
    if len(clean_reason) > 200:
        raise records.InvalidFields(["reason"])
    row = db.execute(
        "SELECT rowid AS passkey_id, credential_hash, staff_id, rp_id FROM staff_passkeys "
        "WHERE rowid=? AND revoked_at IS NULL",
        (passkey_id,),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    records.require_actor(db, actor, admin=(row["staff_id"] != actor))
    now = time.time() if now is None else now
    db.execute("UPDATE staff_passkeys SET revoked_at=? WHERE rowid=? AND revoked_at IS NULL", (now, passkey_id))
    cur = db.execute(
        "UPDATE staff_sessions SET revoked_at=? WHERE passkey_hash=? AND revoked_at IS NULL",
        (now, row["credential_hash"]),
    )
    audit(db, actor, "passkey.revoke", row["staff_id"], None, {
        "passkey_id": passkey_id,
        "rp_id": row["rp_id"],
        "sessions_revoked": cur.rowcount,
        "reason": clean_reason,
    })
    return {"revoked": True, "sessions_revoked": cur.rowcount}
