"""Server-side staff sessions and single-use enrollment tokens for the resident screen."""
import hashlib
import secrets
import time

import homecare_devices as devices
from homecare_store import audit, transaction
from mcs_util import positive

SESSION_TTL = 14 * 86400          # fixed, documented in LOCAL_CHAT.md
ENROLLMENT_TTL = 1800             # single-use link, 30 minutes
TOKEN_BYTES = 32
LAST_USED_TOUCH_INTERVAL = 60     # seconds between personal-session last_used_at writes
SHARED_TOUCH_INTERVAL = 30        # seconds between shared-PC last_used_at writes when deadline unchanged


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def recording_tag(raw):
    """What ties a visit recording to one sign-in (one device), without the session's hash leaving this module.

    The caller has already resolved the same session; this never says whether it is still valid."""
    if not isinstance(raw, str) or not raw:
        return None
    return hashlib.sha256(f"visit-audio/{_digest(raw)}".encode()).hexdigest()[:32]


def _now(now):
    return time.time() if now is None else now


def issue_enrollment(db, *, staff_id=None, login=None, first_admin=False, peer=None, now=None) -> str:
    """A single-use enrollment link token.  Only its hash is stored.

    Only an empty ledger accepts a first administrator. A personal workspace binds
    that invitation to the device owner's login before it can be redeemed.
    Personal enrollments require the staff member's Tailscale login. A shared
    invitation names both the intended staff member and the already approved PC."""
    now = _now(now)
    if peer is not None:
        # A device-specific invitation is issued by the local operator. On a shared PC
        # it authorizes credential creation only, never a patient session.
        with transaction(db):
            policy = devices.policy(db, peer)
            if (first_admin or not positive(staff_id) or policy.mode == "new"
                    or not policy.shared and staff_id != policy.staff_id
                    or not db.execute("SELECT 1 FROM staff WHERE active=1 AND staff_id=?", (staff_id,)).fetchone()):
                raise ValueError("enrollment_staff_invalid")
            return _issue(db, staff_id, peer.login, False, now, peer.key)
    if first_admin:
        if db.execute("SELECT 1 FROM staff").fetchone() is not None:
            raise ValueError("enrollment_not_first")
    else:
        row = db.execute("SELECT tailscale_login, active FROM staff WHERE staff_id=?",
                         (staff_id,)).fetchone() if positive(staff_id) else None
        if row is None or not row["active"]:
            raise ValueError("enrollment_staff_invalid")
        login = row["tailscale_login"]
        if not login:
            raise ValueError("enrollment_login_unset")
    with transaction(db):
        return _issue(db, staff_id, login, first_admin, now, None)


def _issue(db, staff_id, login, first_admin, now, device_key):
    raw = secrets.token_urlsafe(TOKEN_BYTES)
    db.execute("INSERT INTO staff_enrollments(token_hash,staff_id,tailscale_login,first_admin,"
               "created_at,expires_at,device_key) VALUES(?,?,?,?,?,?,?)",
               (_digest(raw), staff_id, (login or "").strip().lower() or None,
                int(first_admin), now, now + ENROLLMENT_TTL, device_key))
    return raw


def create_session(db, staff_id: int, login: str, now=None, *, peer=None, passkey_hash=None) -> str:
    """A new session for one member. The caller owns the transaction."""
    now = _now(now)
    raw = secrets.token_urlsafe(TOKEN_BYTES)
    deadline, ttl = None, SESSION_TTL
    if peer is not None:
        policy = devices.policy(db, peer)
        if peer.login != login or not policy.shared and policy.staff_id != staff_id:
            raise ValueError("device_not_approved")
        if policy.shared:
            if not passkey_hash:
                raise ValueError("passkey_required")
            # No two browsers or profiles on the same shared PC can retain different active users.
            db.execute("UPDATE staff_sessions SET revoked_at=? WHERE device_key=? AND revoked_at IS NULL",
                       (now, peer.key))
            deadline, ttl = now + devices.SHARED_IDLE, devices.SHARED_LIMIT
    db.execute("INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at,"
               "device_key,passkey_hash,idle_deadline) VALUES(?,?,?,?,?,?,?,?)",
               (_digest(raw), staff_id, login.strip().lower(), now, now + ttl,
                peer.key if peer else None, passkey_hash, deadline))
    return raw


def _still_valid(db):
    """``staff_sessions x`` がまだ有効である条件（``now`` を2回束縛する）。取消し・期限・共用PCの無操作期限・認証に使った
    パスキーの取消しを見る。端末の記録（0036）より前の台帳には後の2つの列が無いので、時刻の束縛だけを残す。"""
    if not any(column[1] == "idle_deadline" for column in db.execute("PRAGMA table_info(staff_sessions)")):
        return "x.revoked_at IS NULL AND x.expires_at>? AND ? IS NOT NULL"
    return ("x.revoked_at IS NULL AND x.expires_at>? AND (x.idle_deadline IS NULL OR x.idle_deadline>?) "
            "AND (x.passkey_hash IS NULL OR EXISTS(SELECT 1 FROM staff_passkeys p WHERE "
            "p.credential_hash=x.passkey_hash AND p.staff_id=x.staff_id AND p.revoked_at IS NULL))")


def _load_session(db, digest: str, login: str, now: float):
    return db.execute(
        "SELECT x.rowid AS session_id, x.*, s.name, s.admin, s.tailscale_login AS staff_login FROM staff_sessions x "
        "JOIN staff s USING(staff_id) WHERE session_hash=? AND s.active=1 AND x.tailscale_login=? "
        f"AND {_still_valid(db)}",
        (digest, login, now, now)).fetchone()


def live(db, session_id, staff_id, now=None):
    """この番号のサインインが、その職員のものとして今も有効か。取引の中で確かめ直すときに使う。"""
    if not positive(session_id) or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='staff_sessions'").fetchone() is None:
        return False
    now = _now(now)
    return db.execute(
        f"SELECT 1 FROM staff_sessions x WHERE x.rowid=? AND x.staff_id=? AND {_still_valid(db)}",
        (session_id, staff_id, now, now)).fetchone() is not None


def resolve(db, raw, login, now=None, *, peer=None, activity=False, delay_ms=0):
    """Verify both the transport and the member. Polls never extend the shared PC idle deadline."""
    if not isinstance(raw, str) or not raw or not isinstance(login, str) or not login.strip():
        return None
    now = _now(now)
    login = login.strip().lower()
    digest = _digest(raw)
    row = _load_session(db, digest, login, now)
    if row is None:
        return None
    shared = row["idle_deadline"] is not None
    if not shared and row["staff_login"] != login:
        return None
    if peer is None:
        if shared or row["device_key"] is not None:
            return None
    else:
        if peer.login != login:
            return None
        if row["device_key"] is None:
            # Preserve live sessions across the migration without extending their lifetime.
            if shared or not peer.personal_owner:
                return None
            with transaction(db):
                row = _load_session(db, digest, login, now)
                if row is None or row["idle_deadline"] is not None or row["staff_login"] != login:
                    return None
                if row["device_key"] is None:
                    try:
                        devices.bind_personal(db, peer, row["staff_id"], now, legacy=True)
                    except ValueError:
                        return None
                    db.execute("UPDATE staff_sessions SET device_key=? WHERE session_hash=?", (peer.key, digest))
                elif row["device_key"] != peer.key:
                    return None
        elif row["device_key"] != peer.key:
            return None
        policy = devices.policy(db, peer)
        if (policy.shared != shared or shared and not row["passkey_hash"]
                or not shared and policy.staff_id != row["staff_id"]):
            return None
    result = {"staff_id": row["staff_id"], "name": row["name"], "admin": bool(row["admin"]),
              "session_id": row["session_id"]}
    last_used = row["last_used_at"]
    if shared:
        deadline = row["idle_deadline"]
        if activity:
            # Batched browser input may report an earlier interaction, never one in the future.
            if type(delay_ms) is not int or not 0 <= delay_ms <= 1000 * devices.SHARED_IDLE:
                raise ValueError("activity_invalid")
            new_deadline = min(row["expires_at"], max(deadline, now + devices.SHARED_IDLE - delay_ms / 1000))
            if new_deadline > deadline or last_used is None or now - last_used >= SHARED_TOUCH_INTERVAL:
                with transaction(db):
                    # Overlapping activity from two tabs must never shorten the deadline:
                    # the comparison belongs to the value stored now, not the row read above.
                    cur = db.execute(
                        "UPDATE staff_sessions SET "
                        "idle_deadline=CASE WHEN idle_deadline IS NULL OR idle_deadline<? THEN ? ELSE idle_deadline END, "
                        "last_used_at=MAX(COALESCE(last_used_at, ?), ?) "
                        "WHERE session_hash=? AND revoked_at IS NULL AND expires_at>? AND idle_deadline>? "
                        "RETURNING idle_deadline",
                        (new_deadline, new_deadline, now, now, digest, now, now))
                    stored = cur.fetchone()
                    if stored is None:
                        return None
                    # A losing race keeps the newer stored deadline: the answer must reflect
                    # what is stored, not this request's own stale computation.
                    if stored["idle_deadline"] is not None:
                        new_deadline = stored["idle_deadline"]
            deadline = new_deadline
        result["idle_seconds"] = min(row["expires_at"], deadline) - now
    else:
        if last_used is None or now - last_used >= LAST_USED_TOUCH_INTERVAL:
            with transaction(db):
                cur = db.execute(
                    "UPDATE staff_sessions SET last_used_at=MAX(COALESCE(last_used_at, ?), ?) "
                    "WHERE session_hash=? AND revoked_at IS NULL AND expires_at>?",
                    (now, now, digest, now))
                if cur.rowcount == 0:
                    return None
        if peer:
            result["can_register"] = now - row["created_at"] < ENROLLMENT_TTL
    return result


def revoke_staff(db, staff_id: int, now=None) -> int:
    """Revoke every live session of one staff member (disable, login change, explicit sign-out-all)."""
    now = _now(now)
    with transaction(db):
        # A lost authenticator and outstanding invitations must not re-create the sessions just ended.
        db.execute("UPDATE staff_passkeys SET revoked_at=? WHERE staff_id=? AND revoked_at IS NULL", (now, staff_id))
        db.execute("UPDATE staff_enrollments SET revoked_at=? WHERE staff_id=? AND revoked_at IS NULL AND used_at IS NULL",
                   (now, staff_id))
        cur = db.execute("UPDATE staff_sessions SET revoked_at=? WHERE staff_id=? AND revoked_at IS NULL",
                         (now, staff_id))
        return cur.rowcount


def revoke_session(db, raw, *, staff_id=None, now=None) -> bool:
    """Revoke one session.  ``staff_id`` scopes the revocation to the owner's own session."""
    now = _now(now)
    clause = "session_hash=? AND revoked_at IS NULL"
    params = [_digest(raw) if isinstance(raw, str) else ""]
    if staff_id is not None:
        clause += " AND staff_id=?"
        params.append(staff_id)
    cur = db.execute(f"UPDATE staff_sessions SET revoked_at=? WHERE {clause}", (now, *params))
    return cur.rowcount > 0


def mark_current(db, sessions, raw):
    """Flag the requester's own row in a session list. Only a boolean leaves the server, never the hash."""
    row = None
    if isinstance(raw, str) and raw:
        row = db.execute("SELECT rowid FROM staff_sessions WHERE session_hash=?", (_digest(raw),)).fetchone()
    for item in sessions:
        item["current"] = row is not None and item.get("session_id") == row[0]
    return sessions


def _invitation(db, digest, login, now, peer):
    row = db.execute("SELECT * FROM staff_enrollments WHERE token_hash=?", (digest,)).fetchone()
    if row is None or row["used_at"] is not None or row["revoked_at"] is not None:
        raise ValueError("enrollment_invalid")
    if row["expires_at"] <= now:
        raise ValueError("enrollment_expired")
    if row["tailscale_login"] is not None and row["tailscale_login"] != login:
        raise ValueError("enrollment_login_mismatch")
    if row["device_key"] is not None:
        if not peer or peer.key != row["device_key"]:
            raise ValueError("enrollment_login_mismatch")
    elif peer and not peer.personal_owner:
        raise ValueError("enrollment_login_mismatch")
    return row


def shared_invitation(db, digest, peer, *, use=False, now=None):
    """Only a device-bound invitation may start a shared passkey registration."""
    now = _now(now)
    row = _invitation(db, digest, peer.login, now, peer)
    if (not devices.policy(db, peer).shared or row["device_key"] != peer.key or row["first_admin"]
            or not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (row["staff_id"],)).fetchone()):
        raise ValueError("enrollment_invalid")
    if use:
        db.execute("UPDATE staff_enrollments SET used_at=? WHERE token_hash=?", (now, digest))
    return row["staff_id"]


def redeem(db, raw, login, *, registry, name=None, now=None, peer=None):
    """Redeem a single-use enrollment token for a session, atomically.

    Returns ``(session_token, staff_row)``.  A first-admin enrollment creates the
    first staff member (admin, active, login fixed to the redeeming login, no
    qualifications) in the same transaction.  Every failure — used, expired,
    revoked, unknown, or a login that is not the enrollment's target — refuses
    without side effects."""
    now = _now(now)
    login = (login or "").strip().lower()
    if not isinstance(raw, str) or not raw or not login:
        raise ValueError("enrollment_invalid")
    digest = _digest(raw)
    with transaction(db):
        row = _invitation(db, digest, login, now, peer)
        if peer and devices.policy(db, peer).shared:
            raise ValueError("passkey_required")
        db.execute("UPDATE staff_enrollments SET used_at=? WHERE token_hash=?", (now, digest))
        if row["first_admin"]:
            if db.execute("SELECT 1 FROM staff").fetchone() is not None:
                raise ValueError("enrollment_not_first")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
                raise ValueError("enrollment_invalid")
            cur = db.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at)"
                             " VALUES(?,?,1,1,1,?,?)", (name.strip(), login, now, now))
            staff_id = cur.lastrowid
            audit(db, staff_id, "staff.create", staff_id, None,
                  {"name": name.strip(), "tailscale_login": login, "first_admin": True})
        else:
            staff_id = row["staff_id"]
            staff = db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1 AND tailscale_login=?",
                               (staff_id, login)).fetchone()
            if staff is None:
                raise ValueError("enrollment_staff_invalid")
        if peer:
            devices.bind_personal(db, peer, staff_id, now)
        raw_session = create_session(db, staff_id, login, now, peer=peer)
        audit(db, staff_id, "session.enroll", staff_id, None, {"login": login})
    staff = db.execute("SELECT staff_id, name, admin FROM staff WHERE staff_id=?", (staff_id,)).fetchone()
    return raw_session, {"staff_id": staff["staff_id"], "name": staff["name"], "admin": bool(staff["admin"])}


def revoke_on_staff_change(db, staff_id: int, *, active: bool, login_changed: bool,
                           admin_changed: bool = False, actor, now=None) -> None:
    """Sessions die with the identity they prove: disablement, a login change or an admin change revokes them all."""
    if active and not login_changed and not admin_changed:
        return
    now = _now(now)
    count = revoke_staff(db, staff_id, now)
    if count:
        audit(db, actor, "session.revoke_staff", staff_id, None, {"revoked": count})


_ENDED = (("staff_sessions", "session_hash", False), ("staff_passkeys", "credential_hash", False),
          ("staff_enrollments", "token_hash", True), ("developer_sessions", "session_hash", False),
          ("developer_links", "token_hash", True))


def _carry_staff(db, newer) -> None:
    """Give every staff member of ``db`` the activity, administration and login ``newer`` has for them.

    One registered since stays as somebody who left, without role or login: SQLite would give the number to the
    next person, and with it what is allowed to that number outside the ledger. A copy without any staff stays
    empty, because only an empty register accepts its first administrator: there the numbers start over, and
    what config.json allows to them has to be taken back by hand.
    These staff changes do not add a new action to the restored ledger's audit trail."""
    fields = "active,admin,tailscale_login"
    earlier = {row[0]: tuple(row)[1:] for row in db.execute(f"SELECT staff_id,{fields} FROM staff")}
    changed = [tuple(row) for row in newer.execute(f"SELECT staff_id,{fields} FROM staff")
               if row[0] in earlier and tuple(row)[1:] != earlier[row[0]]]
    # Logins are unique, and two people may have swapped theirs.
    db.executemany("UPDATE staff SET tailscale_login=NULL WHERE staff_id=?", [(row[0],) for row in changed])
    db.executemany("UPDATE staff SET active=?,admin=?,tailscale_login=?,version=version+1 WHERE staff_id=?",
                   [(*row[1:], row[0]) for row in changed])
    if earlier:
        db.executemany("INSERT INTO staff(staff_id,name,active,admin,created_at,updated_at) VALUES(?,?,0,0,?,?)",
                       [tuple(row) for row in newer.execute("SELECT staff_id,name,created_at,updated_at FROM staff")
                        if row[0] not in earlier])
    if any(active and admin for active, admin, _login in earlier.values()) \
            and not db.execute("SELECT 1 FROM staff WHERE active=1 AND admin=1").fetchone():
        raise RuntimeError("homecare_no_administrator_left")    # only somebody registered since is one


def _carry_qualification_ends(db, newer, present) -> None:
    """Keep only qualifications held by the same staff member in both ledgers."""
    query = "SELECT staff_id,code FROM staff_qualifications"
    previous = {tuple(row) for row in db.execute(query)}
    removed = previous.difference(tuple(row) for row in newer.execute(query))
    if not removed:
        return
    db.executemany("DELETE FROM staff_qualifications WHERE staff_id=? AND code=?", removed)
    # A staff editor opened at any point before the rollback must reload before it can save qualifications.
    affected = {staff_id for staff_id, _ in removed}
    db.executemany("UPDATE staff SET version=MAX(version,?)+1 WHERE staff_id=?",
                   [(version, staff_id) for staff_id, version in newer.execute("SELECT staff_id,version FROM staff")
                    if staff_id in affected])
    if "care_team" in present:
        # The person who ended an assignment may have joined since the copy.
        _carry_disqualified_assignments(db, newer, removed, previous - removed)


def _carry_disqualified_assignments(db, newer, removed, retained):
    """A required handover stays ended. Never assign a successor or change a still-qualified role."""
    import homecare_catalog
    from homecare_modules import CORE

    roles = {code: spec for module in (CORE, *homecare_catalog.AVAILABLE.values()) for code, spec in module.roles.items()}
    assignments = db.execute("SELECT assignment_id,patient_id,staff_id,role,started_at,started_by "
                             "FROM care_team WHERE ended_at IS NULL").fetchall()
    for assignment in assignments:
        assignment_id, _, staff_id, role, _, _ = assignment
        if role not in roles:
            continue
        required = {(staff_id, code) for code in roles[role].requires}
        if required.isdisjoint(removed) or not required.isdisjoint(retained):
            continue
        ended = newer.execute("SELECT ended_at,ended_by FROM care_team WHERE assignment_id=? AND patient_id=? "
                              "AND staff_id=? AND role=? AND started_at=? AND started_by=? AND ended_at IS NOT NULL",
                              tuple(assignment)).fetchone()
        if ended is None:
            raise RuntimeError("homecare_assignment_end_unverified")
        db.execute("UPDATE care_team SET ended_at=?,ended_by=? WHERE assignment_id=?", (*ended, assignment_id))


def carry_access_ends(db, newer) -> None:
    """End in ``db``, an older copy of this ledger, every access that ``newer`` had ended since.

    Going back to a copy must never hand a removed device, a revoked passkey or session, a spent link or a
    staff member who left or lost a role the access back, nor a number in use since to somebody else. Entries are
    not carried, and ``db`` may be of an older form without some of the tables."""
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    with transaction(db):
        for table, key, single_use in _ENDED:
            if table not in present:
                continue
            for column in ("revoked_at", "used_at") if single_use else ("revoked_at",):
                db.executemany(f"UPDATE {table} SET {column}=? WHERE {key}=? AND {column} IS NULL", newer.execute(
                    f"SELECT {column},{key} FROM {table} WHERE {column} IS NOT NULL").fetchall())
        _carry_staff(db, newer)
        if "staff_qualifications" in present:
            _carry_qualification_ends(db, newer, present)
        if "staff_devices" in present:
            devices.carry_changes(db, newer)
