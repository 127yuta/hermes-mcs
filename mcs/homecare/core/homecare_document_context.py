"""文書生成の用途別コンテキストと根拠参照の契約（documents B01, #1103）。

文書を生成するときに読む台帳の行（根拠）を、患者・目的・期間・訪問・提供先の検証に通したうえで、
原本ID・版・観測時点・確認状態を持つ根拠ピンとして固定する語彙と仕組み。生成セッションは actor・
対象・目的・入力/出力 digest・期限に束縛し、確定（homecare_document_lifecycle）が「生成時と同じ入力か」を確かめられる
ようにする。MCS の部屋の投稿を根拠にする読み手は homecare_document_rooms が持つ。

このモジュールは A02 の文書契約の上に乗るが、DB・API・画面は持たない。セッションの永続化と生成の
配線は B02（共通文書生成パイプライン）が行う。ここで決めるのは検証と束縛の規則で、規則はコードが
機械的に強制する。標準ライブラリのみ。

根拠ピンの約束: ピンは観測時点の版と確認状態を保持する。再検証は行を読み直し、版か状態が変わって
いれば訂正済み（corrected）、行が無ければ missing と区別する。別患者の行・期間の外の行はピンに
入れられない。これにより、生成に使った入力が確定までに変わったかどうかを、内容を保存せずに確かめられる
（#664 の候補の非永続化と両立する）。
"""
import datetime
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, replace

import homecare_links as links
import homecare_scope as scope
import homecare_visits as visits
from homecare_document_contract import ContractError
from mcs_util import positive

# 目的（文書種別）・根拠の符号は `<module>.<name>`。SQL の表・列の名は識別子の形だけを許し、
# 記述子はモジュールのコードが宣言するもので、要求の入力は混ぜない。
_NAMESPACED = re.compile(r"[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}")
_SQL_IDENT = re.compile(r"[a-z][a-z0-9_]{0,62}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# 生成の開始から終了までの期限の上限。8時間を超える束縛は作らない。下書きに写した束縛は期限を見ない（B02）。
SESSION_TTL = 8 * 3600

# 再検証の結果の語彙。unchanged は観測時と同じ版・同じ状態、corrected は版か状態の変わった
# 訂正済み、missing は行が消えたか最初から無いもの。
PIN_UNCHANGED = "unchanged"
PIN_CORRECTED = "corrected"
PIN_MISSING = "missing"


class ContextError(ContractError):
    """コンテキストの検証とセッションの束縛の拒否。code は固定の符号で、文書契約の符号と重ならない。"""


@dataclass(frozen=True)
class Recipient:
    """提供先。organization_id は関係事業所、contact_id はその担当者（任意）。
    relation を挙げたときは、患者と事業所の結びつきがその関係でなければ拒む。"""
    organization_id: int
    contact_id: int = None
    relation: str = ""


@dataclass(frozen=True)
class ContextRequest:
    """生成しようとする文書の用途。kind・version は文書契約（A02）の種別と版。
    visit_id は訪問1回の文書、period は期間の文書（ISO 日付の inclusive な両端）。
    どちらも schema の subjects が許すときだけ指定できる。"""
    patient_id: int
    kind: str
    version: int
    visit_id: int = None
    period: tuple = None
    recipient: Recipient = None


@dataclass(frozen=True)
class Observation:
    """根拠1件の現在の姿。patient_id は持ち主の患者、day は期間の検査に使う ISO 日付で、
    日付が分からなければ空、日付を持たない種類の根拠なら None（期間の検査を受けない）。"""
    patient_id: int
    version: int
    status: str = ""
    day: str | None = None


class EvidenceReader:
    """根拠の読み手。code の符号で区別し、observe が現在の姿を返す（無ければ None）。

    allowed は起動の範囲。患者より細かい範囲（部屋）を持つ読み手は、ここで自分の範囲も確かめる。
    covers_visit は、この読み手で文書の訪問を固定すれば、訪問の書面に関わる変化をその内容の違いとして引き受ける印。
    そのときは訪問の版が進んだだけ（集金の記録など）では visit_changed にしない。既定は引き受けない。"""
    covers_visit = False
    # 元の版が今も利用できることを、確認で代替できない出力・提供の条件とする。
    requires_current_permission = False

    def observe(self, db, row_id, *, allowed=None):
        raise NotImplementedError


@dataclass(frozen=True)
class EvidenceSource(EvidenceReader):
    """根拠の表の記述子。職種モジュールのパイプラインが自分の表について渡し、core は core の表だけを持つ。

    code は `<module>.<name>` の符号。table・key・patient・version・status・date は列の名で、
    patient は行の患者を直接持つ列（間接の患者解決は後の課題）。status は確認状態の列で、
    無い表は空にする（版だけで変化を見る）。date は ISO 日付の列で、期間の文書に期間外の行を
    混ぜない検査に使う。記述子どうしの区別は code で行い、表の形はコードが保証する。"""
    code: str
    table: str
    key: str
    patient: str
    version: str = "version"
    status: str = ""
    date: str = ""

    def observe(self, db, row_id, *, allowed=None):
        columns = ",".join(filter(None, (self.patient, self.version, self.status, self.date)))
        row = db.execute(f"SELECT {columns} FROM {self.table} WHERE {self.key}=?", (row_id,)).fetchone()
        if row is None:
            return None
        return Observation(row[self.patient], row[self.version], str(row[self.status]) if self.status else "",
                           (row[self.date] or "") if self.date else None)


# core が保証できる根拠: この事業所の訪問。他の事業所の訪問（external_visits）は患者を持たない
# 行があるため初期の記述子の形に乗らず、施設の行を患者へ解決する設計は後の課題とする。
CORE_VISIT = EvidenceSource("core.visit", "visits", "visit_id", "patient_id", status="status", date="visit_date")


@dataclass(frozen=True)
class EvidencePin:
    """根拠1行の固定。原本ID（row_id）・版・観測時点（observed_at と台帳の版 ledger_version）・
    確認状態（status）を保持する。再検証はこの写しと現在の行を見比べる。"""
    source: str
    row_id: int
    version: int
    status: str
    observed_at: float
    ledger_version: int


@dataclass(frozen=True)
class GenerationSession:
    """生成セッションの束縛。actor・対象（patient）・目的（kind/version）・入力 digest・期限に束縛し、
    出力 digest は生成の終了のときに加えて閉じる。pins は生成が実際に読んだ根拠だけを持つ（必要最小限は、
    読んだものを明示しなければ束縛できない形にすることで強制する）。

    link_generation は開始時点の患者の結びつき履歴の先頭（links.history_heads、初期の自動登録を
    含む最大 link_id）。履歴は追記だけなので、点検のときに先頭が変わっていればリンク変更と分かる。
    visit_version は開始時点の対象の訪問の版で、訪問の文書でなければ None。"""
    session_id: str
    actor_staff_id: int
    patient_id: int
    kind: str
    version: int
    visit_id: int
    period: tuple
    recipient: Recipient
    pins: tuple
    input_digest: str
    link_generation: int
    opened_at: float
    expires_at: float
    output_digest: str = ""
    closed_at: float = 0.0
    visit_version: int = None


def _check_source(source):
    if not isinstance(source, EvidenceReader):
        raise ContextError("invalid_evidence_source", type(source).__name__)
    code = getattr(source, "code", None)
    if not isinstance(code, str) or not _NAMESPACED.fullmatch(code):
        raise ContextError("invalid_evidence_source", repr(code))
    if not isinstance(source, EvidenceSource):
        return
    for column in (source.table, source.key, source.patient, source.version, source.status, source.date):
        if column and (not isinstance(column, str) or not _SQL_IDENT.fullmatch(column)):
            raise ContextError("invalid_evidence_source", f"{source.code}: {column!r}")


def _check_date(text):
    if not isinstance(text, str) or not _DATE.fullmatch(text):
        return False
    try:
        return datetime.date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def validate_request(db, contract, request, *, actor, allowed=None, today=None):
    """用途の検証: 患者・事業所（提供先）・目的・期間・訪問を台帳と権限に照らし、解決したスキーマを返す。

    actor は active な職員に限る。患者は存在し、起動の範囲（allowed は MCS 部屋の集合、None は
    事業所全体）に届くこと。訪問は患者のものに限り、期間は実在する日付で終了が開始以降に限る。
    提供先は active な関係事業所で、患者との現在の結びつきがあり、relation を挙げたときはその関係に限る。
    """
    if not isinstance(request, ContextRequest):
        raise ContextError("invalid_context", type(request).__name__)
    if type(request.patient_id) is not int or request.patient_id < 1:
        raise ContextError("invalid_context", "patient_id")
    schema = contract.schema(request.kind, request.version)
    if request.visit_id is not None and "encounter" not in schema.subjects:
        raise ContextError("unsupported_context", f"{request.kind}: 訪問の文書でない")
    if request.period is not None and "period" not in schema.subjects:
        raise ContextError("unsupported_context", f"{request.kind}: 期間の文書でない")
    if not db.execute("SELECT 1 FROM patients WHERE patient_id=?", (request.patient_id,)).fetchone():
        raise ContextError("unknown_patient")
    if not links.patient_in_scope(db, request.patient_id, allowed):
        raise ContextError("project_not_allowed")
    if not positive(actor) or not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (actor,)).fetchone():
        raise ContextError("unknown_actor")
    if request.period is not None:
        if (not isinstance(request.period, tuple) or len(request.period) != 2
                or not all(_check_date(day) for day in request.period)):
            raise ContextError("invalid_period")
        if request.period[0] > request.period[1]:
            raise ContextError("invalid_period", "終了が開始より前")
    if request.visit_id is not None:
        if type(request.visit_id) is not int or request.visit_id < 1:
            raise ContextError("invalid_context", "visit_id")
        row = db.execute("SELECT patient_id,visit_date FROM visits WHERE visit_id=?", (request.visit_id,)).fetchone()
        if row is None:
            raise ContextError("unknown_visit")
        if row["patient_id"] != request.patient_id:
            raise ContextError("visit_other_patient")
        if request.period is not None and not request.period[0] <= row["visit_date"] <= request.period[1]:
            raise ContextError("visit_outside_period")
    if request.recipient is not None:
        recipient_state(db, request.patient_id, request.recipient, today or visits.site_today())
    return schema


def recipient_state(db, patient_id, recipient, today):
    """現在の提供先を検証し、見出しと確認時点を特定する版の組を返す。"""
    if (not isinstance(recipient, Recipient) or not positive(recipient.organization_id)
            or (recipient.contact_id is not None and not positive(recipient.contact_id))
            or not isinstance(recipient.relation, str)):
        raise ContextError("invalid_context", "recipient")
    org = db.execute("SELECT active,name,version FROM organizations WHERE organization_id=?",
                     (recipient.organization_id,)).fetchone()
    if org is None:
        raise ContextError("unknown_recipient")
    if not org["active"]:
        raise ContextError("inactive_recipient")
    contact = None
    if recipient.contact_id is not None:
        contact = db.execute("SELECT name,role,version FROM organization_contacts WHERE contact_id=? AND organization_id=?",
                             (recipient.contact_id, recipient.organization_id)).fetchone()
        if contact is None:
            raise ContextError("unknown_recipient", "担当者")
    clause = ("SELECT link_id,version FROM patient_organizations WHERE patient_id=? AND organization_id=? AND started_on<=? "
              "AND (ended_on IS NULL OR ended_on>=?)")
    params = [patient_id, recipient.organization_id, today, today]
    if recipient.contact_id is not None:
        # 同じ事業所の中の担当交代: 今の結びつきの担当者が別の人なら、前の担当あては今の提供先でない。
        clause += " AND (contact_id IS NULL OR contact_id=?)"
        params.append(recipient.contact_id)
    if recipient.relation:
        clause += " AND relation=?"
        params.append(recipient.relation)
    links_now = tuple(map(tuple, db.execute(clause + " ORDER BY link_id", params)))
    if not links_now:
        raise ContextError("unlinked_recipient")
    header = {"organization": org["name"], "contact": contact["name"] if contact else "",
              "contact_role": contact["role"] if contact else ""}
    return header, (org["version"], contact["version"] if contact else None, links_now)


def _inputs(session):
    return {"patient": session.patient_id, "kind": session.kind, "version": session.version,
            "visit": session.visit_id, "period": list(session.period) if session.period else None,
            "recipient": dict(organization=session.recipient.organization_id, contact=session.recipient.contact_id,
                              relation=session.recipient.relation) if session.recipient else None,
            "pins": sorted((pin.source, pin.row_id, pin.version, pin.status) for pin in session.pins)}


def input_digest(session):
    """入力の digest: 患者・目的・訪問/期間・提供先と、根拠ピンの原本ID・版・確認状態の正準な写し。
    ピンの順序は結果に影響しない（集合として束縛する）。"""
    canonical = json.dumps(_inputs(session), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def digest_output(output):
    """生成された内容の digest。確定（homecare_document_lifecycle）が同じ計算をできるよう、文字列は utf-8 のまま、
    辞書・リストは正準な JSON にしてから求める。"""
    if isinstance(output, (dict, list)):
        output = json.dumps(output, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if isinstance(output, str):
        output = output.encode("utf-8")
    if not isinstance(output, (bytes, bytearray)):
        raise ContextError("invalid_output", type(output).__name__)
    return hashlib.sha256(bytes(output)).hexdigest()


def _link_generation(db, patient_id):
    # 結びつきの世代は履歴の先頭（history_heads）。初期の自動登録を含めた行動履歴の最大 link_id で、
    # 結びつきの確認が古さの検出に使うものと同じ正本に乗せる。
    return links.history_heads(db, patient_id=patient_id).get(patient_id, 0)


def _visit_version(db, visit_id):
    row = db.execute("SELECT version FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    return None if row is None else row["version"]


def open_session(db, contract, request, *, actor, allowed=None, now=None, ttl=SESSION_TTL, session_id=None,
                 today=None):
    """生成セッションを開く。用途の検証をすべて通したうえで、actor・対象・目的・期限と
    結びつきの世代に束縛する。根拠は空から始め、読んだ行を pin_evidence で足していく。"""
    now = time.time() if now is None else now
    validate_request(db, contract, request, actor=actor, allowed=allowed, today=today)
    if type(ttl) not in (int, float) or not 0 < ttl <= SESSION_TTL:
        raise ContextError("invalid_context", "ttl")
    if session_id is None:
        session_id = secrets.token_hex(16)
    session = GenerationSession(
        session_id=session_id, actor_staff_id=actor, patient_id=request.patient_id,
        kind=request.kind, version=request.version, visit_id=request.visit_id,
        period=tuple(request.period) if request.period else None, recipient=request.recipient,
        pins=(), input_digest="", link_generation=_link_generation(db, request.patient_id),
        opened_at=now, expires_at=now + ttl, visit_version=_visit_version(db, request.visit_id))
    return replace(session, input_digest=input_digest(session))


def pin_evidence(db, session, source, row_id, *, allowed=None, now=None):
    """読んだ根拠1行をセッションに固定する。別患者の行・期間の外の行・範囲外の患者の行は入らない。
    同じ行の重複は1つに丸める。"""
    if session.closed_at:
        raise ContextError("session_closed")
    _check_source(source)
    if type(row_id) is not int or row_id < 1:
        raise ContextError("invalid_context", "row_id")
    now = time.time() if now is None else now
    seen = source.observe(db, row_id, allowed=allowed)
    if seen is None:
        raise ContextError("evidence_missing")
    if seen.patient_id != session.patient_id:
        raise ContextError("evidence_other_patient")
    if not links.patient_in_scope(db, seen.patient_id, allowed):
        raise ContextError("project_not_allowed")
    if session.period is not None and seen.day is not None:
        if not isinstance(seen.day, str) or not session.period[0] <= seen.day <= session.period[1]:
            raise ContextError("evidence_outside_period")
    pin = EvidencePin(source=source.code, row_id=row_id, version=seen.version, status=seen.status,
                      observed_at=now, ledger_version=scope.ledger_version(db))
    pins = tuple(old for old in session.pins if not (old.source == pin.source and old.row_id == pin.row_id))
    session = replace(session, pins=pins + (pin,))
    return replace(session, input_digest=input_digest(session))


def revalidate_pin(db, source, pin, *, allowed=None):
    """根拠ピンの再検証: 現在の行と見比べ、unchanged・corrected（訂正済み）・missing を返す。
    部屋の結びつきや範囲が変わって読めなくなった根拠は、読み手の符号のまま拒む。"""
    _check_source(source)
    if not isinstance(pin, EvidencePin) or pin.source != source.code:
        raise ContextError("invalid_context", "pin")
    return _pin_state(source.observe(db, pin.row_id, allowed=allowed), pin)


def _pin_state(seen, pin):
    if seen is None:
        return PIN_MISSING
    return PIN_UNCHANGED if (seen.version, seen.status) == (pin.version, pin.status) else PIN_CORRECTED


def observe_pins(db, session, sources, *, allowed=None):
    """根拠を固定した順に1回ずつ読み、変更行と確認用の版を同じ観測から求める。"""
    known = {source.code: source for source in sources}
    for pin in session.pins:
        source = known.get(pin.source)
        if source is None:
            yield pin, None, PIN_CORRECTED, "unknown_evidence_source"
            continue
        _check_source(source)
        try:
            seen = source.observe(db, pin.row_id, allowed=allowed)
        except ContextError as problem:
            yield pin, None, PIN_CORRECTED, problem.code
        else:
            yield pin, seen, _pin_state(seen, pin), None


def _visit_covered(session, sources):
    """文書の訪問を、訪問の変化を引き受ける読み手（covers_visit）で固定してあるか。"""
    covering = {source.code for source in sources if source.covers_visit}
    return session.visit_id is not None and any(
        pin.source in covering and pin.row_id == session.visit_id for pin in session.pins)


def inspect_session(db, session, sources, *, now=None, allowed=None, today=None, observations=None, changed=None):
    """束縛の点検: 問題の符号の並びを返す（空なら束縛は保たれている）。生成の終了・下書きの読取り・確定の前に使う。

    期限切れ・閉じ済み・リンク変更・対象の訪問の変更（中止や日付の変更）・範囲外・根拠の訂正と消失を区別し、actor の失効と提供先の
    結びつきの変化も拾う。sources は根拠の符号から記述子への写像で、ピンに現れた未知の符号は
    unknown_evidence_source として明示する。
    """
    now = time.time() if now is None else now
    problems = []
    if session.closed_at:
        problems.append("session_closed")
    if now > session.expires_at:
        problems.append("session_expired")
    generation = _link_generation(db, session.patient_id)
    visit_version = _visit_version(db, session.visit_id)
    if observations is not None:
        observations.extend((generation, visit_version))
    if generation != session.link_generation:
        problems.append("link_changed")
    if visit_version != session.visit_version and not _visit_covered(session, sources):
        problems.append("visit_changed")
    if not links.patient_in_scope(db, session.patient_id, allowed):
        problems.append("project_not_allowed")
    if not db.execute("SELECT 1 FROM staff WHERE staff_id=? AND active=1", (session.actor_staff_id,)).fetchone():
        problems.append("unknown_actor")
    if session.recipient is not None:
        try:
            recipient_state(db, session.patient_id, session.recipient, today or visits.site_today())
        except ContextError as problem:
            problems.append(problem.code)
    for pin, seen, state, error in observe_pins(db, session, sources, allowed=allowed):
        other = seen is not None and seen.patient_id != session.patient_id
        if changed is not None and (state != PIN_UNCHANGED or other):
            changed.append([pin.source, pin.row_id])
        if error:
            problems.append(error)
            continue
        if other:
            problems.append("evidence_other_patient")
            continue
        if observations is not None:
            observations.append((pin.source, pin.row_id, None if seen is None else (seen.version, seen.status)))
        if state == PIN_MISSING:
            problems.append("evidence_missing")
        elif state == PIN_CORRECTED:
            problems.append("evidence_corrected")
    return tuple(dict.fromkeys(problems))


def verify_session(db, session, sources, *, now=None, allowed=None, today=None):
    """束縛が保たれていることの確認。問題があれば最初の符号で拒む。"""
    problems = inspect_session(db, session, sources, now=now, allowed=allowed, today=today)
    if problems:
        raise ContextError(problems[0])


def close_session(db, session, sources, output, *, now=None, allowed=None, today=None):
    """生成セッションを閉じ、出力の digest を束縛に加える。束縛の保たれないセッションは閉じられない。
    確定（homecare_document_lifecycle.confirm_tx）は、閉じたセッションの出力 digest と確かめてから確定する。"""
    now = time.time() if now is None else now
    verify_session(db, session, sources, now=now, allowed=allowed, today=today)
    return replace(session, output_digest=digest_output(output), closed_at=now)
