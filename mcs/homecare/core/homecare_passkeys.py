"""Bind public credentials to active staff, independent of browser sessions and network accounts."""
from __future__ import annotations

import secrets
import time

import homecare_devices as devices
import homecare_sessions as sessions
from homecare_store import audit, transaction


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
        if any(r[0] != handle for r in prior) or sum(r[1] is None for r in prior) >= 10:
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
