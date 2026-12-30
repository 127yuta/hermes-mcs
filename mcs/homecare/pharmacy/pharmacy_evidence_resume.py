"""再開時に、同じ担当者が採用した保存済み処方の根拠だけを照合する。"""
from contextlib import contextmanager
from dataclasses import dataclass
import secrets
import threading
import time

from homecare_records import InvalidFields
from mcs_util import payload_hash, positive
import pharmacy_evidence_recheck as recheck
import pharmacy_evidence_snapshot as snapshot

_LIFETIME = 30 * 60
_CAPACITY = 64
_PER_STAFF = 4


@dataclass(frozen=True)
class _Owner:
    staff: int
    session: str
    allowed: frozenset | None
    patient: int
    prescription: int
    version: int


class Store:
    """採用時の比較用データを短時間だけ保持する。台帳や再送記録には書かない。"""

    def __init__(self, clock=time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self._entries = {}
        self._pending = {}
        self._timer = None

    def _purge(self):
        now = self._clock()
        for key, (_, until, _) in list(self._entries.items()):
            if now < until:
                break
            del self._entries[key]

    def _arm(self):
        if self._entries and self._timer is None:
            _, until, _ = next(iter(self._entries.values()))
            self._timer = threading.Timer(max(0, until - self._clock()), self._expire)
            self._timer.daemon = True
            self._timer.start()

    def _expire(self):
        with self._lock:
            self._timer = None
            self._purge()
            self._arm()

    @contextmanager
    def collecting(self, owner):
        """ログアウトより前に始まった読取は、遅れて完了しても保存しない。"""
        ticket = object()
        with self._lock:
            self._pending[ticket] = owner
        try:
            yield ticket
        finally:
            with self._lock:
                self._pending.pop(ticket, None)

    def put(self, ticket, evidence):
        with self._lock:
            owner = self._pending.pop(ticket, None)
            if owner is None:
                return None
            self._purge()
            own = [key for key, (other, _, _) in self._entries.items() if other.staff == owner.staff]
            if len(own) >= _PER_STAFF:
                del self._entries[own[0]]
            if len(self._entries) >= _CAPACITY:
                del self._entries[next(iter(self._entries))]
            key = secrets.token_urlsafe(24)
            self._entries[key] = (owner, self._clock() + _LIFETIME, evidence)
            self._arm()
            return key

    def get(self, owner, key, *, discard=False):
        with self._lock:
            self._purge()
            entry = self._entries.get(key)
            if not entry or entry[0] != owner:
                return None
            if discard:
                del self._entries[key]
            return entry[2]

    def discard_staff(self, staff_id):
        with self._lock:
            for ticket, owner in list(self._pending.items()):
                if owner.staff == staff_id:
                    del self._pending[ticket]
            for key, (owner, _, _) in list(self._entries.items()):
                if owner.staff == staff_id:
                    del self._entries[key]


STORE = Store()


def _selection(items):
    selected = {}
    if not isinstance(items, list) or not items:
        raise InvalidFields(["targets"])
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"position", "sources"}:
            raise InvalidFields(["targets"])
        key, kinds = item["position"], item["sources"]
        if (not positive(key) or key in selected or not isinstance(kinds, list) or not kinds
                or not all(isinstance(s, str) and s in recheck._SCOPES for s in kinds)
                or len(kinds) != len(set(kinds))):
            raise InvalidFields(["targets"])
        selected[key] = tuple(kinds)
    return selected


def _targets(rows, selected):
    # 未選択の共有先には直接の比較を行わず、同じ剤・包装からの失効だけを伝える。
    links = {t["position"]: {(key, value) for key in recheck._GROUPS for value in t[key]} for t in rows}
    if not selected.keys() <= links.keys():
        return []
    include = set(selected)
    while True:
        shared = set().union(*(links[k] for k in include))
        peers = {k for k, groups in links.items() if groups & shared}
        if peers <= include:
            break
        include.update(peers)
    return [dict(t, adopted_sources=selected.get(t["position"], ())) for t in rows if t["position"] in include]


def _basis(db, ctx, owner, body):
    selected = _selection(body["targets"]) if body["action"] == "capture" else None
    with STORE.collecting(owner) as ticket:
        data = snapshot.read(db, owner.patient, owner.prescription, ctx=ctx)
        if not data or data["version"] != owner.version:
            return snapshot.compare(None, None)
        revision = payload_hash([owner.session, None if owner.allowed is None else sorted(owner.allowed), data])
        if selected is None:
            return dict(status="prepared", revision=revision, positions=[t["position"] for t in data["targets"]])
        if body["expected_revision"] != revision:
            return snapshot.compare(None, None)
        data["targets"] = _targets(data["targets"], selected)
        if data["targets"] and (key := STORE.put(ticket, data)):
            return dict(status="captured", recheck_id=key)
    return snapshot.compare(None, None)


def review(db, body, op, ctx):
    """公開するのは選択された行の判定と共有先。採用時の内容と資料番号は返さない。"""
    action = body.get("action")
    fields = {"patient_id", "id", "expected_version", "action"}
    if action == "capture":
        fields.update(("targets", "expected_revision"))
    elif action in ("compare", "discard"):
        fields.add("recheck_id")
    elif action != "prepare":
        raise InvalidFields(["action"])
    if (body.keys() - {"actor"} != fields
            or not all(positive(body[k]) for k in ("patient_id", "id", "expected_version"))):
        raise InvalidFields(["evidence_recheck"])
    session = ctx.actor_context or {}
    staff, tag = session.get("staff_id"), session.get("session_tag")
    if (session.get("auth_method") != "session" or not positive(staff) or not isinstance(tag, str) or not tag
            or "actor" in body and (not positive(body["actor"]) or body["actor"] != staff)):
        return snapshot.compare(None, None)
    owner = _Owner(staff, tag, None if ctx.allowed is None else frozenset(ctx.allowed),
                   body["patient_id"], body["id"], body["expected_version"])
    if action in ("prepare", "capture"):
        return _basis(db, ctx, owner, body)
    key = body["recheck_id"]
    if not isinstance(key, str) or len(key) != 32:
        raise InvalidFields(["recheck_id"])
    adopted = STORE.get(owner, key, discard=action == "discard")
    if action == "discard":
        return {"status": "discarded"}
    if adopted is None:
        return snapshot.compare(None, None)
    current = snapshot.read(db, owner.patient, owner.prescription, ctx=ctx)
    result = snapshot.compare(adopted, current)
    # Do not return a comparison that was dropped while the database was being read.
    if STORE.get(owner, key) is not adopted:
        return snapshot.compare(None, None)
    for target in result["targets"].values():
        for cell in target["axes"].values():
            cell.pop("evidence_refs", None)
    return result
