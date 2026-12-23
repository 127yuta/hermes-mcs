"""在宅文書の生成の流れ。根拠の固定、値の作成、下書きへの反映の3段に分ける（documents B02, #1104）。

begin が台帳を読んで根拠を固定し、transaction の外で職種の作り手が値を作り、finish が束縛を点検して下書きへ
入れる。台帳の書込みロックを持ったまま、職種の計算や推論を待たない。推論の候補は応答で返すだけで保存しない。
規則の正本は docs/specs/homecare-document-pipeline.md。
"""
import sqlite3
import time
from dataclasses import dataclass

import homecare_document_context as context
import homecare_documents as documents
import homecare_links as links
import homecare_store
from homecare_document_context import ContextError
from homecare_document_contract import ContractError
from homecare_store import Conflict

# 開始から終了までの期限と、終わった生成の束縛を残す期間（秒）。
JOB_TIMEOUT = 15 * 60
SESSION_RETENTION = 30 * 24 * 3600


class CandidateUnavailable(Exception):
    """候補を作る先が止まっているか混んでいる。候補なしで生成を続ける。"""


@dataclass(frozen=True)
class Drafter:
    """職種が宣言する、1つの種別の下書きの作り手。

    sources は固定してよい根拠の読み手。collect(db, reading) は読取りの中で根拠を固定して材料を返す。
    compose(materials, items) は rule の項目の値を、candidates(materials, items) は人が書く項目の候補を返し、
    どちらも transaction の外で呼ばれる。"""
    sources: tuple
    collect: object
    compose: object
    candidates: object = None


class Reading:
    """collect に渡す窓。用途と持てる項目を示し、使った行を pin で固定する。"""

    def __init__(self, db, session, request, items, sources, *, allowed, now):
        self.request = request
        self.patient_id, self.kind, self.version = request.patient_id, request.kind, request.version
        self.visit_id, self.period, self.recipient = request.visit_id, request.period, request.recipient
        self.items = items
        self.session = session
        self.evidence = {}
        self._db, self._sources, self._allowed, self._now = db, sources, allowed, now

    def pin(self, source, row_id, *, items=()):
        """読んだ行を根拠として固定し、items の項目の根拠として残す。"""
        if source not in self._sources:
            raise ContextError("unknown_evidence_source")
        if any(item not in self.items for item in items):
            raise ContextError("item_not_allowed")
        self.session = context.pin_evidence(self._db, self.session, source, row_id, allowed=self._allowed, now=self._now)
        for item in items:
            refs = self.evidence.setdefault(item, [])
            if [source.code, row_id] not in refs:
                refs.append([source.code, row_id])


@dataclass(frozen=True)
class Job:
    """開始した生成1回。materials は作り手の材料で、台帳の接続を持たない。"""
    session_id: str
    document_id: int
    kind: str
    items: tuple
    materials: object


def _outside_transaction(db):
    # 読取りと書込みを分け、拒否の印を必ず commit するため、呼出し側の transaction には加わらない。
    if db.in_transaction:
        raise RuntimeError("document generation inside a transaction")


def _require_idle(db, document_id, now):
    if db.execute("SELECT 1 FROM document_sessions WHERE document_id=? AND state='running' AND expires_at>=?",
                  (document_id, now)).fetchone():
        raise Conflict("generation_running")


def begin(db, registry, document_id, *, actor, allowed=None, now=None, today=None, timeout=JOB_TIMEOUT):
    """生成を始める。根拠を固定し、束縛を running として保存する。"""
    _outside_transaction(db)
    now = time.time() if now is None else now
    with homecare_store.read_snapshot(db):
        row = documents.row(db, document_id)
        links.require_patient_scope(db, row["patient_id"], allowed)
        if row["status"] not in documents.EDITABLE:
            raise Conflict("document_not_editable")
        # 作り手の有無を先に見る。モジュールが無効な文書も、終了のときと同じ drafter_unavailable で拒む。
        drafter = registry.document_drafters.get(row["kind"])
        if drafter is None:
            raise ContextError("drafter_unavailable")
        schema = registry.document_schema(row["kind"], row["schema_version"])
        _require_idle(db, document_id, now)
        request = documents.request_of(row)
        session = context.open_session(db, registry.document_contract, request, actor=actor, allowed=allowed, now=now,
                                       ttl=timeout, today=today)
        items = documents.allowed_items(schema, request.recipient)
        reading = Reading(db, session, request, items, drafter.sources, allowed=allowed, now=now)
        materials = drafter.collect(db, reading)
    session = reading.session
    with homecare_store.transaction(db):
        # 後始末はどの文書の束縛にも行う。放置された生成を failed にしてから、保持期間を過ぎた束縛を消す。
        db.execute("UPDATE document_sessions SET state='failed',ended_at=? WHERE state='running' AND expires_at<?",
                   (now, now))
        db.execute("DELETE FROM document_sessions WHERE state<>'running' AND opened_at<?", (now - SESSION_RETENTION,))
        _require_idle(db, document_id, now)
        db.execute("INSERT INTO document_sessions(session_id,document_id,actor_staff_id,state,binding_json,opened_at,"
                   "expires_at) VALUES(?,?,?,'running',?,?,?)",
                   (session.session_id, document_id, actor, documents.dump_binding(session, reading.evidence),
                    session.opened_at, session.expires_at))
    return Job(session.session_id, document_id, row["kind"], items, materials)


def _own_session(db, session_id, actor):
    found = db.execute("SELECT * FROM document_sessions WHERE session_id=?",
                       (session_id,)).fetchone() if isinstance(session_id, str) else None
    if found is None:
        raise ContextError("unknown_session")
    if type(actor) is not int or found["actor_staff_id"] != actor:
        raise ContextError("session_other_actor")
    return found


def _end(db, session_id, state, now):
    db.execute("UPDATE document_sessions SET state=?,ended_at=? WHERE session_id=? AND state='running'",
               (state, now, session_id))


def _rule_values(registry, row, schema, items, values):
    """作り手の値。rule の項目だけで、契約の型に合うこと。合わなければ invalid_generation。"""
    try:
        if not isinstance(values, dict) or any(schema.method(item) != "rule" or item not in items for item in values):
            raise ContextError("invalid_generation")
        return documents.clean_values(registry, row, values)
    except ContractError:
        raise ContextError("invalid_generation") from None


def _accept(db, registry, held, values, *, actor, allowed, now, today):
    """終了の点検と反映。(文書の行, 項目ごとの根拠, 拒否の例外, 束縛の状態) を返し、拒んだときは下書きに触れない。

    拒否の例外は開始・保存と同じ型で、符号だけを持つ（元の例外の詳細は連ねない）。"""
    row = documents.row(db, held["document_id"])
    drafter = registry.document_drafters.get(row["kind"])
    if drafter is None:
        return row, {}, ContextError("drafter_unavailable"), "stale"
    if row["status"] not in documents.EDITABLE:
        return row, {}, Conflict("document_not_editable"), "stale"
    try:
        schema = registry.document_schema(row["kind"], row["schema_version"])
        items = documents.allowed_items(schema, documents.request_of(row).recipient)
        values = _rule_values(registry, row, schema, items, values)
        session, evidence = documents.load_binding(held["binding_json"])
        closed = context.close_session(db, session, drafter.sources, values, now=now, allowed=allowed, today=today)
        binding = documents.apply_generation_tx(db, registry, row, values, closed, evidence, actor=actor, now=now)
    except ContractError as problem:  # B01 の符号と、書く前に分かる document_too_large
        failed = problem.code in ("invalid_generation", "session_expired", "document_too_large")
        return row, {}, type(problem)(problem.code), "failed" if failed else "stale"
    db.execute("UPDATE document_sessions SET state='closed',ended_at=?,binding_json=? WHERE session_id=?",
               (now, binding, held["session_id"]))
    return row, evidence, None, "closed"


def _candidate_problem(registry, row, schema, items, evidence, item, value):
    try:
        method = schema.method(item)
    except ContractError:
        return "unknown_item"
    if method == "rule":
        return "not_candidate_item"
    if item not in items:
        return "item_not_allowed"
    if documents.is_blank(value):
        return "empty"
    try:
        documents.clean_values(registry, row, {item: value})
    except ContractError:
        return "invalid_value"
    return "no_evidence" if method == "llm_candidate" and not evidence.get(item) else None


def _screen_candidates(registry, row, evidence, candidates, state):
    """候補の検査。(返す候補, 落とした項目と理由, 候補の状態)。保存はしない。"""
    if candidates is None:
        return {}, {}, state or "none"
    if not isinstance(candidates, dict) or any(not isinstance(item, str) for item in candidates):
        return {}, {}, "invalid"
    schema = registry.document_schema(row["kind"], row["schema_version"])
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    problems = {item: _candidate_problem(registry, row, schema, items, evidence, item, value)
                for item, value in candidates.items()}
    accepted = {item: value for item, value in candidates.items() if problems[item] is None}
    return accepted, {item: code for item, code in problems.items() if code}, state or ("ok" if accepted else "none")


def finish(db, registry, session_id, values, *, candidates=None, candidate_state=None, actor, allowed=None, now=None,
           today=None):
    """生成を終える。束縛が保たれていれば rule の値を下書きへ入れ、候補は検査して応答で返す。

    拒むときは束縛に failed か stale の印を付け、commit してから例外にする。下書きは変わらない。"""
    _outside_transaction(db)
    now = time.time() if now is None else now
    result = None
    with homecare_store.transaction(db):
        held = _own_session(db, session_id, actor)
        if held["state"] != "running":
            raise ContextError("generation_cancelled" if held["state"] == "cancelled" else "session_closed")
        row, evidence, refusal, state = _accept(db, registry, held, values, actor=actor, allowed=allowed, now=now,
                                                today=today)
        if refusal is not None:
            _end(db, session_id, state, now)
        else:
            accepted, dropped, candidate_state = _screen_candidates(registry, row, evidence, candidates, candidate_state)
            result = {"document": documents.get(db, registry, row["document_id"], allowed=allowed, today=today),
                      "candidates": accepted, "dropped": dropped, "candidate_state": candidate_state}
    if refusal is not None:
        raise refusal
    return result


def cancel(db, session_id, *, actor, now=None):
    """動いている生成を取り消して状態を返す。終わった生成は変えずに今の状態を返す。"""
    now = time.time() if now is None else now
    with homecare_store.transaction(db):
        held = _own_session(db, session_id, actor)
        if held["state"] != "running":
            return held["state"]
        _end(db, session_id, "cancelled", now)
    return "cancelled"


def _candidates(drafter, job):
    """(候補, 状態)。作る先が止まっている・壊れた値を返したときは、候補なしと理由にする。"""
    suggest = getattr(drafter, "candidates", None)
    if suggest is None:
        return None, None
    try:
        return suggest(job.materials, job.items), None
    except (CandidateUnavailable, OSError):
        return None, "unavailable"
    except ValueError:
        return None, "invalid"


def _abandon(db, session_id, now):
    """まだ動いている束縛を failed にする。印を付けられなくても元の例外を隠さない（期限が過ぎれば failed になる）。"""
    try:
        with homecare_store.transaction(db):
            _end(db, session_id, "failed", now)
    except sqlite3.Error:
        pass


def generate(db, registry, document_id, *, actor, allowed=None, now=None, today=None, timeout=JOB_TIMEOUT):
    """開始から終了までを続けて行う。例外で終わるときは、束縛を動いたまま残さず、その例外をそのまま返す。

    終了が拒んだときは、終了が印を付けている。作り手の例外や台帳の待ち切れで終わったときは failed にする。"""
    job = begin(db, registry, document_id, actor=actor, allowed=allowed, now=now, today=today, timeout=timeout)
    drafter = registry.document_drafters[job.kind]
    try:
        values = drafter.compose(job.materials, job.items)
        candidates, candidate_state = _candidates(drafter, job)
        return finish(db, registry, job.session_id, values, candidates=candidates, candidate_state=candidate_state,
                      actor=actor, allowed=allowed, now=now, today=today)
    except BaseException:
        _abandon(db, job.session_id, time.time() if now is None else now)
        raise
