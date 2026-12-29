"""在宅文書の生成の流れ。根拠の固定、値の作成、下書きへの反映の3段に分ける（documents B02, #1104）。

begin が台帳を読んで根拠を固定し、transaction の外で職種の作り手が値を作り、finish が束縛を点検して下書きへ
入れる。台帳の書込みロックを持ったまま、職種の計算や推論や検査を待たない。推論の候補は応答で返すだけで保存せず、
終わった束縛に digest だけを残す（homecare_document_feedback）。
規則の正本は docs/specs/homecare-document-pipeline.md（候補の検査は homecare-document-checks.md）。
"""
import sqlite3
import time
from dataclasses import dataclass, field
from types import MappingProxyType

import homecare_adaptation_rules as adaptation_rules
import homecare_document_checks as checks
import homecare_document_context as context
import homecare_document_feedback as feedback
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
    compose(materials, items) は rule の項目の値を、candidates(materials, items) は llm_candidate の項目の候補を返し、
    保存を伴う生成ではどちらも transaction の外で呼ぶ。作成前の表示は同じ読取りの中で compose だけを呼ぶ。
    header(db, request) は種別だけが見出しに足す表示名（JSON にできる値）を返し、確定のとき見出しと一緒に
    固定される。同じ台帳からは同じ値を返す（今日の日付や操作者に依らない）。"""
    sources: tuple
    collect: object
    compose: object
    candidates: object = None
    header: object = None
    candidate_purpose: str = None
    can_share: object = None  # 元の版を変えずに後から共有の範囲を制限できる文書。


class Reading:
    """collect に渡す窓。用途と持てる項目を示し、使った行を pin で固定し、人の選択を choice で読む。

    style は承認して適用した表し方（許可リストの key → 型付きの値。書込み不可）で、標準のままの key は無い。
    作り手が変えてよいのは rule の値の言い回しと書式だけで、必須・検査・提供先・資格・確定の条件はここから変えられない。"""

    def __init__(self, db, session, request, items, sources, *, allowed, now, values=None, binding=None,
                 style=None):
        self.request = request
        self.patient_id, self.kind, self.version = request.patient_id, request.kind, request.version
        self.visit_id, self.period, self.recipient = request.visit_id, request.period, request.recipient
        self.items = items
        self.session = session
        self.evidence = {}
        self.texts = {}
        self.choices = {}
        self.unused = set()
        self.style = MappingProxyType(dict(style or {}))
        self._values, self._binding = values or {}, binding
        self._db, self._sources, self._allowed, self._now = db, sources, allowed, now

    def choice(self, item):
        """人が下書きに保存した項目の値（未記入と既定の偽・空の並びは None）。読んだ値は束縛に残り、生成の後に人がその値を
        変えると、読取りと確定の点検が selection_changed を返す（作り直すまで確定できない）。"""
        if item not in self.items:
            raise ContextError("item_not_allowed")
        value = documents.chosen_value(self._values.get(item))
        self.choices[item] = documents.choice_digest(value)
        return value

    def chosen_against(self, item, source, row_id, *, applied_to):
        """人が item を選んだときに見ていた行の版が、今も同じか。choice と pin の後に呼ぶ。

        前の生成が固定した版と比べる（documents.compared）。前の生成の後に人が item を保存していなければ、その選択が applied_to の値に
        使われていたことも要る。行の訂正で使わなくした選択を、次の生成が人の操作なしに使い始めないためである。
        偽を返した項目は「使わなかった選択」として束縛に残り、人が同じ値を保存し直しても採り直しと分かる。"""
        if documents.compared(self._binding, self.session, item, [(source.code, row_id)]) and (
                documents.binding_choices(self._binding).get(item) != self.choices[item]
                or self._values.get(applied_to) == self._values[item]):
            return True
        self.unused.add(item)
        return False

    def pin(self, source, row_id, *, items=(), text=None):
        """読んだ行を根拠として固定し、items の項目の根拠として残す。

        text はその行の文面で、items の項目の候補を検査する原文になる。台帳には保存しない。"""
        if text is not None and not isinstance(text, str):
            raise TypeError("the source text must be a string")
        if source not in self._sources:
            raise ContextError("unknown_evidence_source")
        if any(item not in self.items for item in items):
            raise ContextError("item_not_allowed")
        self.session = context.pin_evidence(self._db, self.session, source, row_id, allowed=self._allowed, now=self._now)
        for item in items:
            refs = self.evidence.setdefault(item, [])
            if [source.code, row_id] not in refs:
                refs.append([source.code, row_id])
            if text is not None and text.strip():
                held = self.texts.setdefault(item, [])
                if text not in held:
                    held.append(text)


@dataclass(frozen=True)
class Job:
    """開始した生成1回。materials は作り手の材料で、台帳の接続を持たない。texts は項目ごとの原文。"""
    session_id: str
    document_id: int
    kind: str
    items: tuple
    materials: object
    texts: dict = field(default_factory=dict, repr=False)
    version: int = 0


def _outside_transaction(db):
    # 読取りと書込みを分け、拒否の印を必ず commit するため、呼出し側の transaction には加わらない。
    if db.in_transaction:
        raise RuntimeError("document generation inside a transaction")


def _require_idle(db, document_id, now):
    if db.execute("SELECT 1 FROM document_sessions WHERE document_id=? AND state='running' AND expires_at>=?",
                  (document_id, now)).fetchone():
        raise Conflict("generation_running")


def _require_unchanged(db, row):
    # 読取りの後に確定と訂正の開始が挟まると、その前に読んだ材料の生成が、訂正の下書きへ届いてしまう。
    if documents.row(db, row["document_id"])["version"] != row["version"]:
        raise Conflict("version_conflict")


def _collect(db, registry, drafter, schema, request, *, actor, allowed, now, today, timeout=JOB_TIMEOUT,
             values=None, binding=None):
    session = context.open_session(db, registry.document_contract, request, actor=actor, allowed=allowed, now=now,
                                   ttl=timeout, today=today)
    items = documents.allowed_items(schema, request.recipient)
    style = adaptation_rules.resolve(db, registry, request.kind, actor, now=now)
    reading = Reading(db, session, request, items, drafter.sources, allowed=allowed, now=now,
                      values=values, binding=binding, style=style.values)
    return reading, drafter.collect(db, reading), style


def begin(db, registry, document_id, *, actor, allowed=None, now=None, today=None, timeout=JOB_TIMEOUT,
          on_start=None, check=None):
    """生成を始める。根拠を固定し、束縛を running として保存する。読取りの後に文書が変わっていれば拒む。"""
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
        reading, materials, style = _collect(
            db, registry, drafter, schema, documents.request_of(row), actor=actor, allowed=allowed, now=now, today=today,
            timeout=timeout, values=documents.draft_values(row), binding=row["binding_json"])
        if check is not None:
            check(materials)
    session = reading.session
    with homecare_store.transaction(db):
        # 後始末はどの文書の束縛にも行う。放置された生成を failed にしてから、保持期間を過ぎた束縛を消す。
        db.execute("UPDATE document_sessions SET state='failed',ended_at=? WHERE state='running' AND expires_at<?",
                   (now, now))
        db.execute("DELETE FROM document_sessions WHERE state<>'running' AND opened_at<?", (now - SESSION_RETENTION,))
        _require_idle(db, document_id, now)
        _require_unchanged(db, row)
        links.require_patient_scope(db, row["patient_id"], allowed)
        if links.history_heads(db, patient_id=row["patient_id"]).get(row["patient_id"], 0) != session.link_generation:
            raise ContextError("link_changed")
        db.execute("INSERT INTO document_sessions(session_id,document_id,actor_staff_id,state,binding_json,opened_at,"
                   "expires_at) VALUES(?,?,?,'running',?,?,?)",
                   (session.session_id, document_id, actor,
                    documents.dump_binding(session, reading.evidence, reading.choices, reading.unused,
                                           style=style.stored()),
                    session.opened_at, session.expires_at))
        if on_start is not None:
            on_start(session.session_id)
    return Job(session.session_id, document_id, row["kind"], reading.items, materials,
               {item: tuple(held) for item, held in reading.texts.items()}, row["version"])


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


def retire_running_tx(db, document_id, now):
    """訂正の開始が呼ぶ。その文書で動いている生成を stale にして、確定の前や、やめた訂正の中で始めた生成の
    結果を、新しい訂正の下書きへ入れさせない。呼出し側の transaction の中で動く。"""
    db.execute("UPDATE document_sessions SET state='stale',ended_at=? WHERE document_id=? AND state='running'",
               (now, document_id))


def _rule_values(registry, row, schema, items, values):
    """作り手の値。rule の項目だけで、契約の型に合うこと。合わなければ invalid_generation。"""
    try:
        if not isinstance(values, dict) or any(schema.method(item) != "rule" or item not in items for item in values):
            raise ContextError("invalid_generation")
        return documents.clean_values(registry, row, values)
    except ContractError:
        raise ContextError("invalid_generation") from None


def _close_checked(db, session, drafter, values, *, now, allowed, today):
    closed = context.close_session(db, session, drafter.sources, values, now=now, allowed=allowed, today=today)
    if (check := getattr(drafter, "can_share", None)) and not check(db, session, values, generating=True):
        raise ContextError("evidence_missing")
    return closed


def preview(db, registry, request, *, actor, allowed, today):
    """同じ読取りの中で新規の初稿を点検する。保存済みの選択、手書きの引用、推論の候補は使わない。"""
    if not db.in_transaction:
        raise RuntimeError("document preview outside read snapshot")
    drafter = registry.document_drafters.get(request.kind)
    if drafter is None:
        raise ContextError("drafter_unavailable")
    schema = documents.draft_schema(registry, request)
    now = time.time()
    reading, materials, _ = _collect(db, registry, drafter, schema, request, actor=actor, allowed=allowed,
                                     now=now, today=today)
    identity = {"kind": request.kind, "schema_version": request.version}
    values = _rule_values(registry, identity, schema, reading.items, drafter.compose(materials, reading.items))
    _close_checked(db, reading.session, drafter, values, now=time.time(), allowed=allowed, today=today)
    return documents.preview_paper(db, registry, request, schema, reading.items, values)


def _accept(db, registry, held, values, *, actor, allowed, now, today, expected_version):
    """終了の点検と反映。(文書の行, 項目ごとの根拠, 拒否の例外, 束縛の状態) を返し、拒んだときは下書きに触れない。

    拒否の例外は開始・保存と同じ型で、符号だけを持つ（元の例外の詳細は連ねない）。"""
    row = documents.row(db, held["document_id"])
    drafter = registry.document_drafters.get(row["kind"])
    if drafter is None:
        return row, {}, ContextError("drafter_unavailable"), "stale"
    if row["status"] not in documents.EDITABLE:
        return row, {}, Conflict("document_not_editable"), "stale"
    if expected_version is not None and row["version"] != expected_version:
        return row, {}, Conflict("version_conflict"), "stale"
    try:
        schema = registry.document_schema(row["kind"], row["schema_version"])
        items = documents.allowed_items(schema, documents.request_of(row).recipient)
        values = _rule_values(registry, row, schema, items, values)
        session, evidence = documents.load_binding(held["binding_json"])
        choices = documents.binding_choices(held["binding_json"])
        closed = _close_checked(db, session, drafter, values, now=now, allowed=allowed, today=today)
        binding = documents.apply_generation_tx(db, registry, row, values, closed, evidence, actor=actor, now=now,
                                                choices=choices, unused=documents.binding_unused(held["binding_json"]),
                                                style=documents.binding_style(held["binding_json"]))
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
    if method != "llm_candidate":
        return "not_candidate_item"
    if item not in items:
        return "item_not_allowed"
    if documents.is_blank(value):
        return "empty"
    try:
        documents.clean_values(registry, row, {item: value})
    except ContractError:
        return "invalid_value"
    return "no_evidence" if not evidence.get(item) else None


def _sift_candidates(registry, row, evidence, candidates, state):
    """候補の項目・型・根拠を確かめる。(残った候補, 落とした項目と理由, 候補の状態) を返す。

    残った候補は (項目, 値, その項目が挙げた検査の名前) の並び。"""
    if candidates is None:
        return [], {}, state
    if not isinstance(candidates, dict) or any(not isinstance(item, str) for item in candidates):
        return [], {}, "invalid"
    schema = registry.document_schema(row["kind"], row["schema_version"])
    items = documents.allowed_items(schema, documents.request_of(row).recipient)
    named = {f.item: f.checks for f in schema.fields}
    kept, dropped = [], {}
    for item, value in candidates.items():
        problem = _candidate_problem(registry, row, schema, items, evidence, item, value)
        if problem is None:
            kept.append((item, value, named[item]))
        else:
            dropped[item] = problem
    return kept, dropped, state


def _screen_candidates(document_checks, kept, dropped, state, texts):
    """残った候補に項目の検査を掛け、返すもの・保留・落としたものに分ける。保存はしない。

    下書きを commit した後に呼ぶ。checks.screen は例外を出さないので、入った下書きが失敗に見えることはない。"""
    result = {"candidates": {}, "held": {}, "dropped": dict(dropped)}
    for item, value, names in kept:
        finding = checks.screen(document_checks, names, value, texts.get(item, ()))
        if finding is None:
            result["candidates"][item] = value
        elif finding.held:
            result["held"][item] = {"value": value, "reason": finding.code}
        else:
            result["dropped"][item] = finding.code
    result["candidate_state"] = state or ("ok" if result["candidates"] or result["held"] else "none")
    return result


def _require_texts(texts):
    """項目 → 原文の並び。形の違いは、台帳を変える前に呼出し側の誤りとして拒む。"""
    if texts is None:
        return {}
    if not isinstance(texts, dict) or any(
            not isinstance(item, str) or not isinstance(held, (list, tuple)) or any(not isinstance(text, str) for text in held)
            for item, held in texts.items()):
        raise TypeError("source texts must map an item to a sequence of strings")
    return texts


def finish(db, registry, session_id, values, *, candidates=None, candidate_state=None, texts=None, actor, allowed=None,
           now=None, today=None, expected_version=None):
    """生成を終える。束縛が保たれていれば rule の値を下書きへ入れ、候補は検査して応答で返す。

    texts は項目ごとの原文（Job.texts）。候補の項目・型・根拠は transaction の中で確かめ、項目が挙げた検査は
    職種のコードを呼び得るので、下書きを commit した後に掛ける。
    拒むときは束縛に failed か stale の印を付け、commit してから例外にする。下書きは変わらない。"""
    _outside_transaction(db)
    texts = _require_texts(texts)
    now = time.time() if now is None else now
    document, kept, dropped = None, [], {}
    with homecare_store.transaction(db):
        held = _own_session(db, session_id, actor)
        if held["state"] != "running":
            raise ContextError("generation_cancelled" if held["state"] == "cancelled" else "session_closed")
        row, evidence, refusal, state = _accept(db, registry, held, values, actor=actor, allowed=allowed, now=now,
                                                today=today, expected_version=expected_version)
        if refusal is not None:
            _end(db, session_id, state, now)
        else:
            kept, dropped, candidate_state = _sift_candidates(registry, row, evidence, candidates, candidate_state)
            document = documents.get(db, registry, row["document_id"], allowed=allowed, today=today)
    if refusal is not None:
        raise refusal
    screened = _screen_candidates(registry.document_checks, kept, dropped, candidate_state, texts)
    schema = registry.document_schema(row["kind"], row["schema_version"])
    feedback.bind_candidates(db, registry, schema, session_id, screened["candidates"], screened["held"])
    # 選択欄の原文は、採用済みの抜粋や手編集した下書きと異なり得る。照合に使った1件だけを
    # 保留の応答に添える。応答には版・担当・患者の再検査があり、原文は保存しない。
    if screened["held"]:
        originals = {f.item: texts[f.item][0] for f in schema.fields
                     if f.item in screened["held"] and f.paper == "none" and "core.excerpt" in f.checks
                     and len(texts.get(f.item, ())) == 1 and len(texts[f.item][0]) <= checks.MAX_SOURCE_CHARS}
        if originals:
            screened["held_sources"] = originals
    return {"document": document, **screened}


def cancel(db, session_id, *, actor, now=None):
    """動いている生成を取り消して状態を返す。終わった生成は変えずに今の状態を返す。"""
    now = time.time() if now is None else now
    with homecare_store.transaction(db):
        held = _own_session(db, session_id, actor)
        if held["state"] != "running":
            return held["state"]
        _end(db, session_id, "cancelled", now)
    return "cancelled"


def _candidates(drafter, job, ask):
    """(候補, 状態)。作る先が止まっている・壊れた値を返したときは、候補なしと理由にする。"""
    suggest = getattr(drafter, "candidates", None)
    if suggest is None:
        return None, None
    try:
        if getattr(drafter, "candidate_purpose", None):
            if ask is None:
                raise CandidateUnavailable
            return suggest(job.materials, job.items, ask=ask), None
        return suggest(job.materials, job.items), None
    except (CandidateUnavailable, OSError):
        return None, "unavailable"
    except Conflict:
        raise
    except ValueError:
        return None, "invalid"


def abandon(db, session_id, now):
    """まだ動いている束縛を failed にする。印を付けられなくても元の例外を隠さない（期限が過ぎれば failed になる）。"""
    try:
        with homecare_store.transaction(db):
            _end(db, session_id, "failed", now)
    except sqlite3.Error:
        pass


def generate(db, registry, document_id, *, actor, allowed=None, now=None, today=None, timeout=JOB_TIMEOUT,
             suggest=False):
    """開始から終了までを続けて行う。例外で終わるときは、束縛を動いたまま残さず、その例外をそのまま返す。

    終了が拒んだときは、終了が印を付けている。作り手の例外や台帳の待ち切れで終わったときは failed にする。"""
    job = begin(db, registry, document_id, actor=actor, allowed=allowed, now=now, today=today, timeout=timeout)
    return complete(db, registry, job, actor=actor, allowed=allowed, now=now, today=today, suggest=suggest)


def complete(db, registry, job, *, actor, allowed, suggest, ask=None, now=None, today=None):
    """開始済みの生成を終える。候補は開始時の下書きにだけ返せる。"""
    try:
        drafter = registry.document_drafters[job.kind]
        values = drafter.compose(job.materials, job.items)
        candidates, candidate_state = _candidates(drafter, job, ask) if suggest else (None, None)
        return finish(db, registry, job.session_id, values, candidates=candidates, candidate_state=candidate_state,
                      expected_version=job.version if suggest else None,
                      texts=job.texts, actor=actor, allowed=allowed, now=now, today=today)
    except BaseException:
        abandon(db, job.session_id, time.time() if now is None else now)
        raise
