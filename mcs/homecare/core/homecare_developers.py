"""更新だけできる開発者の登録リンクとセッション。職員のセッションとは別に持ち、患者の画面には使えない。"""
import hashlib
import secrets
import time

from homecare_store import transaction

LINK_TTL = 1800            # single-use, 30 minutes, as a staff enrollment link
SESSION_TTL = 14 * 86400   # as a staff session
TOKEN_BYTES = 32


def _digest(raw) -> str:
    return hashlib.sha256(raw.encode()).hexdigest() if isinstance(raw, str) and raw else ""


def _login(value) -> str:
    login = value.strip().lower() if isinstance(value, str) else ""
    if not login:
        raise ValueError("developer_login_invalid")
    return login


def issue_link(db, login, *, now=None) -> str:
    """A link token for one login. Only its hash is stored, and an earlier unused link stops working."""
    now = time.time() if now is None else now
    login, raw = _login(login), secrets.token_urlsafe(TOKEN_BYTES)
    with transaction(db):
        db.execute("UPDATE developer_links SET revoked_at=? WHERE tailscale_login=? "
                   "AND used_at IS NULL AND revoked_at IS NULL", (now, login))
        db.execute("INSERT INTO developer_links(token_hash,tailscale_login,created_at,expires_at) VALUES(?,?,?,?)",
                   (_digest(raw), login, now, now + LINK_TTL))
    return raw


def _device_refused(db, peer) -> bool:
    """A shared PC proves only the device, and a revoked device proves nothing."""
    if peer is None:
        return False
    row = db.execute("SELECT mode FROM staff_devices WHERE device_key=?", (peer.key,)).fetchone()
    return row is not None and row["mode"] in ("shared", "revoked")


def redeem(db, raw, login, *, peer=None, registered_at=0, now=None) -> str:
    """Exchange a link for a session on this device, atomically. Every refusal leaves the link as it was."""
    now = time.time() if now is None else now
    login = _login(login)
    with transaction(db):
        row = db.execute("SELECT * FROM developer_links WHERE token_hash=?", (_digest(raw),)).fetchone()
        if row is None or row["used_at"] is not None or row["revoked_at"] is not None or row["created_at"] < registered_at:
            raise ValueError("enrollment_invalid")
        if row["expires_at"] <= now:
            raise ValueError("enrollment_expired")
        if row["tailscale_login"] != login or peer is not None and peer.login != login:
            raise ValueError("enrollment_login_mismatch")
        if _device_refused(db, peer):
            raise ValueError("device_not_approved")
        session = secrets.token_urlsafe(TOKEN_BYTES)
        db.execute("UPDATE developer_links SET used_at=? WHERE token_hash=?", (now, row["token_hash"]))
        db.execute("INSERT INTO developer_sessions(session_hash,tailscale_login,device_key,created_at,expires_at)"
                   " VALUES(?,?,?,?,?)", (_digest(session), login, peer.key if peer else None, now, now + SESSION_TTL))
    return session


def active(db, raw, login, *, peer=None, registered_at=0, now=None) -> bool:
    """Whether this browser session belongs to ``login`` on this exact device."""
    now = time.time() if now is None else now
    row = db.execute("SELECT * FROM developer_sessions WHERE session_hash=? AND revoked_at IS NULL AND expires_at>?",
                     (_digest(raw), now)).fetchone()
    return (row is not None and row["created_at"] >= registered_at
            and isinstance(login, str) and row["tailscale_login"] == login.strip().lower()
            and row["device_key"] == (peer.key if peer else None)
            and (peer is None or peer.login == row["tailscale_login"])
            and not _device_refused(db, peer))


def sign_out(db, raw, *, now=None) -> None:
    with transaction(db):
        db.execute("UPDATE developer_sessions SET revoked_at=? WHERE session_hash=? AND revoked_at IS NULL",
                   (time.time() if now is None else now, _digest(raw)))


def revoke(db, login, *, now=None) -> None:
    """End every session and unused link of one login (the registration was removed)."""
    now, login = time.time() if now is None else now, _login(login)
    with transaction(db):
        db.execute("UPDATE developer_sessions SET revoked_at=? WHERE tailscale_login=? AND revoked_at IS NULL",
                   (now, login))
        db.execute("UPDATE developer_links SET revoked_at=? WHERE tailscale_login=? AND used_at IS NULL "
                   "AND revoked_at IS NULL", (now, login))
