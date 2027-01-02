"""Staff-session and enrollment lifecycle for the resident screen, fully synthetic."""
import sqlite3
import time
from pathlib import Path

from types import SimpleNamespace

import pytest

import homecare_catalog
import homecare_developers
import homecare_devices
import homecare_records
import homecare_sessions
import homecare_store


@pytest.fixture
def db(tmp_path):
    registry = homecare_catalog.registry(["pharmacy"])
    conn = homecare_store.connect(tmp_path / "hc.db", registry.modules)
    conn.execute("PRAGMA foreign_keys=ON")
    yield conn, registry
    conn.close()


def test_a_sign_in_is_checked_on_a_ledger_without_device_columns():
    old = sqlite3.connect(":memory:")
    old.executescript((Path(homecare_sessions.__file__).parent / "migrations" / "0004_sessions.sql").read_text())
    old.execute("INSERT INTO staff_sessions(session_hash,staff_id,tailscale_login,created_at,expires_at) "
                "VALUES(?,1,'synthetic@example.invalid',1,2000)", ("f" * 64,))
    session_id = old.execute("SELECT rowid FROM staff_sessions").fetchone()[0]
    assert homecare_sessions.live(old, session_id, 1, 1999) is True
    assert homecare_sessions.live(old, session_id, 1, 2000) is False
    old.execute("UPDATE staff_sessions SET revoked_at=1")
    assert homecare_sessions.live(old, session_id, 1, 1999) is False
    old.close()


def test_tables_exist(db):
    conn, _ = db
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"staff_sessions", "staff_enrollments"} <= names


def _first_admin(conn, registry, login="admin@example.invalid", name="管理者"):
    token = homecare_sessions.issue_enrollment(conn, first_admin=True)
    return token, homecare_sessions.redeem(conn, token, login, registry=registry, name=name)


def test_first_admin_redemption_creates_staff_and_session(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    assert staff["admin"] is True
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid")["staff_id"] == staff["staff_id"]


def test_first_admin_link_is_issuable_only_while_the_register_is_empty(db):
    conn, registry = db
    _first_admin(conn, registry)
    with pytest.raises(ValueError):
        homecare_sessions.issue_enrollment(conn, first_admin=True)


def test_a_token_is_single_use(db):
    conn, registry = db
    token, _ = _first_admin(conn, registry)
    with pytest.raises(ValueError):
        homecare_sessions.redeem(conn, token, "admin@example.invalid", registry=registry, name="x")


def test_an_expired_token_is_refused(db):
    conn, registry = db
    token = homecare_sessions.issue_enrollment(conn, first_admin=True)
    conn.execute("UPDATE staff_enrollments SET expires_at=?", (time.time() - 1,))
    with pytest.raises(ValueError):
        homecare_sessions.redeem(conn, token, "admin@example.invalid", registry=registry, name="x")


def test_another_logins_token_is_refused(db):
    conn, registry = db
    _, (_, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    token = homecare_sessions.issue_enrollment(conn, staff_id=staff["staff_id"])
    with pytest.raises(ValueError):
        homecare_sessions.redeem(conn, token, "attacker@example.invalid", registry=registry)
    # the refused attempt did not consume the token for the rightful login either way: it is invalid after use only
    session, again = homecare_sessions.redeem(conn, token, "admin@example.invalid", registry=registry)
    assert again["staff_id"] == staff["staff_id"]


def test_staff_enrollment_needs_a_registered_login(db):
    conn, registry = db
    _, (_, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login=NULL WHERE staff_id=?", (staff["staff_id"],))
    with pytest.raises(ValueError):
        homecare_sessions.issue_enrollment(conn, staff_id=staff["staff_id"])


def test_session_expiry_and_wrong_login_refuse(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    assert homecare_sessions.resolve(conn, session, "other@example.invalid") is None
    conn.execute("UPDATE staff_sessions SET expires_at=?", (time.time() - 1,))
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None


def test_disabling_staff_revokes_sessions(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    # a second administrator is needed to disable the first without locking out; do it directly here
    homecare_sessions.revoke_staff(conn, staff["staff_id"])
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None


def test_staff_update_login_change_revokes_through_the_records_path(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    row = homecare_records.get(conn, "staff", staff["staff_id"])
    # another admin performs the change (self login change is locked)
    conn.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at)"
                 " VALUES('管理者2','second@example.invalid',1,1,1,?,?)", (time.time(), time.time()))
    second = conn.execute("SELECT staff_id FROM staff WHERE tailscale_login='second@example.invalid'").fetchone()[0]
    homecare_records.update(conn, "staff", staff["staff_id"],
                            {"tailscale_login": "moved@example.invalid"},
                            expected_version=row["version"], actor=second, registry=registry)
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None
    assert conn.execute("SELECT count(*) FROM staff_qualifications WHERE staff_id=?", (staff["staff_id"],)).fetchone()[0] == 0


def test_first_admin_without_qualifications_can_update_their_staff_record(db):
    conn, registry = db
    _, (_, staff) = _first_admin(conn, registry)
    conn.execute("INSERT INTO staff(name,tailscale_login,admin,active,version,created_at,updated_at)"
                 " VALUES('管理者2','second@example.invalid',1,1,1,?,?)", (time.time(), time.time()))
    second = conn.execute("SELECT staff_id FROM staff WHERE tailscale_login='second@example.invalid'").fetchone()[0]
    row = homecare_records.get(conn, "staff", staff["staff_id"])
    updated = homecare_records.update(conn, "staff", staff["staff_id"], {"kana": "カンリシャ"},
                                      expected_version=row["version"], actor=second, registry=registry)
    assert updated["kana"] == "カンリシャ"
    assert conn.execute("SELECT count(*) FROM staff_qualifications WHERE staff_id=?", (staff["staff_id"],)).fetchone()[0] == 0


def test_revoke_one_session_only(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    other = homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    assert homecare_sessions.revoke_session(conn, session, staff_id=staff["staff_id"]) is True
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None
    assert homecare_sessions.resolve(conn, other, "admin@example.invalid") is not None


def test_mark_current_flags_only_the_requesters_own_session(db):
    conn, registry = db
    import homecare_devices as devices

    _, (session, staff) = _first_admin(conn, registry)
    other = homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    rows = devices.list_active_sessions(conn, staff_id=staff["staff_id"])
    assert len(rows) == 2
    homecare_sessions.mark_current(conn, rows, other)
    assert [row["current"] for row in rows].count(True) == 1
    current = next(row for row in rows if row["current"])
    assert current["session_id"] == conn.execute(
        "SELECT rowid FROM staff_sessions WHERE session_hash=?", (homecare_sessions._digest(other),)).fetchone()[0]
    assert all("hash" not in key for row in rows for key in row)
    for raw in (None, "", "unknown-synthetic-token"):
        assert not any(row["current"] for row in homecare_sessions.mark_current(conn, rows, raw))


def test_individual_revocation_refuses_sessions_past_their_validity(db):
    conn, registry = db
    import homecare_devices as devices

    _, (_session, staff) = _first_admin(conn, registry)
    homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    valid, idle_expired, expired = [row["rowid"] for row in conn.execute(
        "SELECT rowid FROM staff_sessions ORDER BY rowid").fetchall()]
    now = time.time()
    conn.execute("UPDATE staff_sessions SET expires_at=?,idle_deadline=? WHERE rowid=?",
                 (now + 3600, now + 300, valid))
    conn.execute("UPDATE staff_sessions SET expires_at=?,idle_deadline=? WHERE rowid=?",
                 (now + 3600, now - 1, idle_expired))
    conn.execute("UPDATE staff_sessions SET expires_at=?,idle_deadline=NULL WHERE rowid=?",
                 (now - 1, expired))
    for session_id in (idle_expired, expired):
        with pytest.raises(ValueError, match="not_found"):
            with homecare_store.transaction(conn):
                devices.revoke_session_by_id_tx(conn, session_id, actor=staff["staff_id"], reason="期限切れ", now=now)
        assert conn.execute("SELECT revoked_at FROM staff_sessions WHERE rowid=?", (session_id,)).fetchone()[0] is None
    with homecare_store.transaction(conn):
        assert devices.revoke_session_by_id_tx(conn, valid, actor=staff["staff_id"], reason="確認済み", now=now) is True
    assert conn.execute("SELECT count(*) FROM audit_events WHERE kind='session.revoke'").fetchone()[0] == 1


def test_shared_activity_extends_deadline_and_reports_the_stored_value(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)

    import homecare_devices as devices
    peer = SimpleNamespace(key="d" * 64, owner="o" * 64, label="共有PC",
                           login="admin@example.invalid", personal_owner=False)
    devices.approve(conn, peer, shared=True)
    cred = "c" * 64
    conn.execute("INSERT INTO staff_passkeys(credential_hash,staff_id,rp_id,user_handle,public_key,sign_count,"
                 "backup_eligible,created_at) VALUES(?,?,?,?,?,0,0,0)",
                 (cred, staff["staff_id"], "localhost", "h", b"\x04" + b"0" * 64))
    raw = homecare_sessions.create_session(
        conn, staff["staff_id"], "admin@example.invalid", now=1000, peer=peer, passkey_hash=cred)
    deadline0 = 1000 + devices.SHARED_IDLE
    row = conn.execute("SELECT idle_deadline FROM staff_sessions WHERE session_hash=?",
                       (homecare_sessions._digest(raw),)).fetchone()
    assert row["idle_deadline"] == deadline0

    # Activity at t=1100 extends the idle deadline to 1100+SHARED_IDLE and the answer carries it.
    out = homecare_sessions.resolve(conn, raw, "admin@example.invalid", now=1100, peer=peer, activity=True)
    assert out is not None
    expect = 1100 + devices.SHARED_IDLE
    assert out["idle_seconds"] == expect - 1100
    row = conn.execute("SELECT idle_deadline,last_used_at FROM staff_sessions WHERE session_hash=?",
                       (homecare_sessions._digest(raw),)).fetchone()
    assert row["idle_deadline"] == expect
    assert row["last_used_at"] == 1100

    # A poll without activity never moves the deadline.
    out = homecare_sessions.resolve(conn, raw, "admin@example.invalid", now=1150, peer=peer)
    assert out["idle_seconds"] == expect - 1150

    # A batched, slightly older interaction extends from the interaction time, not the arrival time.
    out = homecare_sessions.resolve(conn, raw, "admin@example.invalid", now=1300, peer=peer,
                                    activity=True, delay_ms=2000)
    expect2 = 1300 + devices.SHARED_IDLE - 2
    assert out["idle_seconds"] == expect2 - 1300
    row = conn.execute("SELECT idle_deadline,last_used_at FROM staff_sessions WHERE session_hash=?",
                       (homecare_sessions._digest(raw),)).fetchone()
    assert row["idle_deadline"] == expect2

    # The stored last_used never moves backwards: force-write a newer value, then touch through
    # the activity path with an older clock — the value stays.
    conn.execute("UPDATE staff_sessions SET last_used_at=9999 WHERE session_hash=?",
                 (homecare_sessions._digest(raw),))
    homecare_sessions.resolve(conn, raw, "admin@example.invalid", now=1310, peer=peer,
                              activity=True, delay_ms=0)
    row = conn.execute("SELECT last_used_at FROM staff_sessions WHERE session_hash=?",
                       (homecare_sessions._digest(raw),)).fetchone()
    assert row["last_used_at"] == 9999


def test_signout_revokes_only_the_callers_own_session(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    other = homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    import homecare_api
    out = homecare_api.write(conn, "session.signout", {"actor": staff["staff_id"], "session": session},
                             registry=registry, allowed=None, mcs_patients=list)
    assert out == {"revoked": True}
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None
    assert homecare_sessions.resolve(conn, other, "admin@example.invalid") is not None
    db_sessions = conn.execute("SELECT count(*) FROM audit_events WHERE kind='session.signout'").fetchone()[0]
    assert db_sessions == 1


def test_admin_revokes_all_sessions_of_a_member(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET tailscale_login='admin@example.invalid' WHERE staff_id=?", (staff["staff_id"],))
    import homecare_api
    # a non-admin actor (or in this case the only admin targeting themselves) still needs admin rights
    out = homecare_api.write(conn, "session.revoke_staff", {"actor": staff["staff_id"], "staff_id": staff["staff_id"]},
                             registry=registry, allowed=None, mcs_patients=list)
    assert out["revoked"] >= 1
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None


def test_revoke_staff_requires_admin(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    conn.execute("UPDATE staff SET admin=0 WHERE staff_id=?", (staff["staff_id"],))
    import homecare_api
    import pytest as _pytest
    with _pytest.raises(ValueError):
        homecare_api.write(conn, "session.revoke_staff", {"actor": staff["staff_id"], "staff_id": staff["staff_id"]},
                           registry=registry, allowed=None, mcs_patients=list)


def test_resolve_throttles_last_used_writes_and_skips_write_when_invalid(db):
    conn, registry = db
    _, (session, _staff) = _first_admin(conn, registry)
    t0 = 1_700_000_000.0
    conn.execute("UPDATE staff_sessions SET created_at=?, expires_at=?, last_used_at=NULL",
                 (t0, t0 + homecare_sessions.SESSION_TTL))
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid", now=t0 + 10) is not None
    assert conn.execute("SELECT last_used_at FROM staff_sessions").fetchone()[0] == t0 + 10
    # Within LAST_USED_TOUCH_INTERVAL no write occurs even if another writer holds the lock.
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid", now=t0 + 20) is not None
    assert conn.execute("SELECT last_used_at FROM staff_sessions").fetchone()[0] == t0 + 10
    # After the interval elapses, last_used_at is updated.
    later = t0 + 10 + homecare_sessions.LAST_USED_TOUCH_INTERVAL
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid", now=later) is not None
    assert conn.execute("SELECT last_used_at FROM staff_sessions").fetchone()[0] == later
    # Expired or unknown sessions return None without touching last_used_at.
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid",
                                     now=t0 + homecare_sessions.SESSION_TTL + 1) is None
    assert conn.execute("SELECT last_used_at FROM staff_sessions").fetchone()[0] == later


def test_revoke_on_staff_change_revokes_sessions_when_admin_changes(db):
    conn, registry = db
    _, (session, staff) = _first_admin(conn, registry)
    homecare_sessions.revoke_on_staff_change(
        conn, staff["staff_id"], active=True, login_changed=False, admin_changed=False, actor=staff["staff_id"])
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is not None
    homecare_sessions.revoke_on_staff_change(
        conn, staff["staff_id"], active=True, login_changed=False, admin_changed=True, actor=staff["staff_id"])
    assert homecare_sessions.resolve(conn, session, "admin@example.invalid") is None


@pytest.mark.parametrize("ended_by", ["revoked", "shared", "new owner"])
def test_a_device_approved_again_does_not_bring_a_developer_session_back(db, ended_by):
    conn, registry = db
    login = "admin@example.invalid"
    _first_admin(conn, registry, login)
    peer = SimpleNamespace(key="d" * 64, owner="a" * 64, label="synthetic", login=login, personal_owner=True)
    other = SimpleNamespace(**{**vars(peer), "key": "e" * 64})
    sessions = {}
    for one in (peer, other):
        homecare_devices.approve(conn, one, shared=False)
        sessions[one.key] = homecare_developers.redeem(
            conn, homecare_developers.issue_link(conn, login), login, peer=one)
        assert homecare_developers.active(conn, sessions[one.key], login, peer=one)
    if ended_by == "revoked":
        homecare_devices.revoke(conn, peer.key)
    elif ended_by == "shared":
        homecare_devices.approve(conn, peer, shared=True)
    else:
        homecare_devices.approve(conn, SimpleNamespace(**{**vars(peer), "owner": "b" * 64}), shared=False)
    homecare_devices.approve(conn, peer, shared=False)
    assert not homecare_developers.active(conn, sessions[peer.key], login, peer=peer)
    assert homecare_developers.active(conn, sessions[other.key], login, peer=other)      # only that device's


def test_a_recording_tag_belongs_to_one_sign_in_and_stays_out_of_the_member(db):
    conn, registry = db
    _, (first, staff) = _first_admin(conn, registry)
    second = homecare_sessions.create_session(conn, staff["staff_id"], "admin@example.invalid")
    tag = homecare_sessions.recording_tag(first)
    assert len(tag) == 32 and tag == homecare_sessions.recording_tag(first) != homecare_sessions.recording_tag(second)
    stored = conn.execute("SELECT session_hash FROM staff_sessions").fetchall()
    assert all(tag not in row["session_hash"] for row in stored)
    assert homecare_sessions.recording_tag(None) is None and homecare_sessions.recording_tag("") is None
    # Who is signed in answers as before; the tag is asked for only where a recording needs it.
    # session_id は一覧にも出る行番号で、ハッシュや tag ではない。取引の中の有効性の確かめ直しに使う。
    answer = homecare_sessions.resolve(conn, first, "admin@example.invalid")
    assert set(answer) == {"staff_id", "name", "admin", "session_id"}
    assert homecare_sessions.live(conn, answer["session_id"], staff["staff_id"])
    assert not homecare_sessions.live(conn, answer["session_id"], staff["staff_id"] + 1)
    homecare_sessions.revoke_session(conn, first)
    assert not homecare_sessions.live(conn, answer["session_id"], staff["staff_id"])
