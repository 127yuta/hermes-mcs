"""まちそいの運用設定を扱える事業所の管理者と、現在のログインを照合する。"""
from pathlib import Path

import homecare_devices
import homecare_sessions
import homecare_store
import local_chat_homecare as hc
import mcs_util


def allowed(handler):
    server = handler.server
    return (server.tailnet_host and server.homecare is not None and server.allowed is None
            and not server.read_only and handler.user and handler.user.get("admin"))


def site_db(server):
    return Path(server.homecare).resolve() == homecare_store.default_path(mcs_util.HOME).resolve()


def current(handler, db):
    """Recheck the active member and device inside the staff transaction after reading the body."""
    header = handler._cookie_header()
    cookie = hc.session_cookie(header)
    peer = handler.verified_peer
    if not cookie:
        return False
    if peer and homecare_devices.policy(db, peer).shared and not hc._shared_unlocked(header, cookie):
        return False
    user = homecare_sessions.resolve(db, cookie, peer.login if peer else handler.login, peer=peer)
    return bool(user and user.get("admin") and user["staff_id"] == handler.user["staff_id"])
