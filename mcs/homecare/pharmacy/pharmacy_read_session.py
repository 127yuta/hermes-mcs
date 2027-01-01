"""撮ったお薬手帳と院外処方箋のコードを、処方の入力の初期値に出して登録で確かめ直すまで、プロセスの中だけに持つ
（#1429・#1424）。手帳か処方箋かは中身の形式で見分け、どちらも同じ初期値と読み取りの注意の形にする。

写真と読んだ文字は DB・ファイル・ログ・監査・再送の台帳に置かない。分割したデータの片は全部そろうまでの短い時間だけ
ここに持ち、そろって初期値を作った時点で捨てる。その後に残すのは、登録の時に確かめ直すための最小の条件（だれが・
どの患者の版で・どの設定と用法マスタの版で・明細の数・覚える用法の文字・対応表の版・重複を止める鍵）だけで、
これも有効期限・取消・ログアウト・登録で捨てる。

番号（``scan_id``・``read_id``）は推測できない乱数で、職員と患者と起動の範囲に結び付く。ほかの職員・患者・範囲からは
「無い」と同じに答える。拒否の符号は ``ContractError`` で返し、入力の一部を含めない。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from dataclasses import replace
import hashlib
import itertools
import json
import re
import secrets
import threading
import time
from types import MappingProxyType
import unicodedata

from homecare_document_contract import ContractError
import homecare_links
from homecare_records import InvalidFields, get, require_actor
import homecare_settings
from homecare_store import Conflict, read_snapshot
import pharmacy_directions as directions
import pharmacy_dosage as dosage
import pharmacy_fill_basis as fill_basis
import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper
import pharmacy_paper_lifecycle as paper_lifecycle
import pharmacy_read_context as context
from pharmacy_read_context import Read
import pharmacy_read_draft as read_draft
import pharmacy_read_matches as read_matches
from pharmacy_read_sources import paper_conflicts as _paper_conflicts, registered as _registered
import pharmacy_prescriptions as prescriptions
import pharmacy_read_mappings as read_mappings
import pharmacy_rp as rp
import pharmacy_rx_products as products
import pharmacy_staff
import pharmacy_techo as techo
import pharmacy_usage_master as master

# 撮っている間（片がそろうまで）は、最後に撮ってからこの時間で消える。
SCAN_SECONDS = 10 * 60
# 初期値を出してから登録するまで。人が原本と見比べて直す時間を見込む。
READ_SECONDS = 30 * 60
# 期限の切れた撮影・初期値を、操作がなくても捨てる間隔。
PURGE_SECONDS = 60
MAX_SCANS = 32
MAX_SCANS_PER_STAFF = 3
MAX_READS = 64
# 1 回の撮影で持つ片の数の上限（データの分割数の上限と同じ）。
MAX_PARTS = techo.MAX_PARTS
ERRORS = frozenset({"scan_unavailable", "scan_image_invalid", "scan_expired", "scan_limit",
                    "scan_timeout", "scan_too_many", "scan_too_large",
                    "read_rows", "read_registered"})
SETTING_ENABLED = "pharmacy.read.enabled"
SETTING_CODE = "pharmacy.read.institution_code"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{22,64}")
_READ_KEYS = frozenset({"id", "row_ids", "excluded", "selected_usage_rows"})
_RECORD = re.compile(rb"(?:\A|[\r\n])[ \t]*(?:JAHIS|[0-9]{1,3},)")


_ORDER = itertools.count()


class _Reservation:
    """復号を始めた処理だけが同じ撮影を引き継げる。"""

    submitted = False


class _Scan:
    __slots__ = ("staff_id", "patient_id", "allowed", "generation", "pieces", "reads", "busy", "expires",
                 "order", "completed", "fingerprints", "assembled", "book_parts", "paper_sources", "started")

    def __init__(self, staff_id, patient_id, allowed, generation, now):
        self.staff_id, self.patient_id, self.allowed, self.generation = staff_id, patient_id, allowed, generation
        self.pieces, self.reads, self.busy, self.expires = [], [], False, now + SCAN_SECONDS
        self.completed, self.fingerprints, self.started = (), frozenset(), False
        self.assembled, self.book_parts, self.paper_sources = set(), {}, {}
        self.order = next(_ORDER)

    def clear(self):
        self.pieces.clear()
        self.completed, self.fingerprints = (), frozenset()
        self.assembled.clear()
        self.book_parts.clear()
        self.paper_sources.clear()

    def retained(self):
        """入力開始前は、登録済みで ID がない分も、追加撮影で ID を止めた分も資料の中にある。"""
        if not self.completed:
            return len(self.reads)
        return sum(d.read is not None for doc in self.completed for d in doc.drafts)

    def holding(self):
        return bool(self.pieces) or any(doc.information_only_421 for doc in self.completed)

    def start(self):
        self.started = True
        self.clear()

    def owns(self, staff_id, patient_id, allowed):
        return (type(staff_id) is int and type(patient_id) is int
                and (self.staff_id, self.patient_id, self.allowed) == (staff_id, patient_id, allowed))


class Store:
    """プロセスの中の読み取り。どの操作も最初に期限の切れたものを捨てる。

    撮影と初期値は、撮った職員・患者・起動の範囲に結び付け、番号は推測できない乱数にする。サインインの 1 回ごとには
    結び付けず、ログアウトではその職員の分を全部捨てる（``discard_staff``）。録音と違って端末に残るものが無いため
    （独立レビュー Q2 の 8 は直さず、この扱いを仕様にした）。"""

    def __init__(self, clock=time.monotonic):
        self._lock = threading.Lock()
        self._scans: dict[str, _Scan] = {}
        self._reads: dict[str, Read] = {}
        self._clock = clock
        self._timer = None

    def _arm(self):
        """持っているものがある間だけ、操作がなくても期限切れを捨てる小さなタイマーを回す。ロックの中で呼ぶ。"""
        if self._timer is None and (self._scans or self._reads):
            self._timer = threading.Timer(PURGE_SECONDS, self._tick)
            self._timer.daemon = True
            self._timer.start()

    def _tick(self):
        with self._lock:
            self._timer = None
            self._purge(self._clock())
            self._arm()

    def _purge(self, now):
        for key, scan in list(self._scans.items()):
            for read_id in list(scan.reads):
                if self._reads[read_id].expires <= now:
                    scan.reads.remove(read_id)
                    del self._reads[read_id]
                    scan.start()  # 先に発行した分を、後から撮った分で復活させない。
            if (scan.started or now >= scan.expires
                    or any(d.read and d.read.expires <= now for doc in scan.completed for d in doc.drafts)):
                if scan.reads:
                    scan.start()  # 10分後も発行済みの ID は元の登録期限まで照合できる。
                else:
                    self._drop_scan(key)

    def _revoke(self, scan):
        for read_id in scan.reads:
            self._reads.pop(read_id, None)
        scan.reads.clear()

    def _drop_scan(self, scan_id):
        scan = self._scans.pop(scan_id, None)
        if scan is not None:
            scan.clear()
            self._revoke(scan)

    def require_owner(self, scan_id, *, staff_id, patient_id, allowed):
        """続きの患者を台帳で探す前に、撮影を始めた職員・患者・範囲と照合する。"""
        with self._lock:
            self._purge(self._clock())
            scan = self._scans.get(token(scan_id))
            scope = None if allowed is None else frozenset(allowed)
            if scan is None or not scan.owns(staff_id, patient_id, scope):
                raise ContractError("scan_expired")

    @contextmanager
    def reserve(self, requested, *, staff_id, patient_id, allowed, generation):
        """復号エラーなら、前の撮影の残り時間を延長せずに戻す。権限失効等で引き渡せなければ破棄する。"""
        scope = None if allowed is None else frozenset(allowed)
        scan_id, scan = self.begin(requested, staff_id=staff_id, patient_id=patient_id, allowed=scope,
                                   generation=generation, reserve=True)
        reservation = scan.busy
        try:
            yield scan_id, reservation
        finally:
            with self._lock:
                if self._scans.get(scan_id) is scan and scan.busy is reservation:
                    scan.busy = False
                    if requested is None or reservation.submitted:
                        self._drop_scan(scan_id)

    def begin(self, scan_id, *, staff_id, patient_id, allowed, generation, reservation=None, reserve=False):
        """復号の予約、または復号後の引き継ぎ。追加できるのは同一の撮影で入力を始めていない間だけ。"""
        with self._lock:
            now = self._clock()
            self._purge(now)
            if scan_id is not None:
                scan = self._scans.get(scan_id)
                if scan is None or scan.started or not scan.owns(staff_id, patient_id, allowed):
                    raise ContractError("scan_expired")
                if reservation is not None and scan.busy is not reservation:
                    raise ContractError("scan_expired")
                if scan.busy and reservation is None:
                    raise ContractError("scan_limit")
                if scan.generation != generation:
                    self._drop_scan(scan_id)
                    raise Conflict("version_conflict")
                if not reserve:
                    self._revoke(scan)
            else:
                own = [(scan.expires, scan.order, key) for key, scan in self._scans.items()
                       if scan.staff_id == staff_id and not scan.busy]
                if sum(scan.staff_id == staff_id for scan in self._scans.values()) >= MAX_SCANS_PER_STAFF:
                    if not own:
                        raise ContractError("scan_limit")
                    self._drop_scan(min(own)[2])
                if len(self._scans) >= MAX_SCANS:
                    raise ContractError("scan_limit")
                scan_id = secrets.token_urlsafe(24)
                scan = _Scan(staff_id, patient_id, allowed, generation, now)
                self._scans[scan_id] = scan
            scan.busy = _Reservation() if reserve else object()
            self._arm()
            return scan_id, scan

    def finish(self, scan_id, scan, reads=(), *, completed=()):
        """撮影からの復帰。上限・取消・期限を一括確認してから、全処方の ID をまとめて発行する。"""
        with self._lock:
            now = self._clock()
            self._purge(now)
            if self._scans.get(scan_id) is not scan or scan.started or any(r.expires <= now for r in reads):
                self._drop_scan(scan_id)
                raise ContractError("scan_expired")
            scan.busy = False
            scan.expires = now + SCAN_SECONDS
            if completed:
                scan.completed = tuple(completed)
                scan.fingerprints |= _fingerprints(scan.pieces)
                scan.pieces.clear()
            # 完成資料の Read と発行する ID が指す Read は同じもの。二重に数えない。
            other = sum(s.retained() for s in self._scans.values() if s is not scan)
            if other + max(scan.retained(), len(reads)) > MAX_READS:
                self._drop_scan(scan_id)
                raise ContractError("scan_limit")
            for read in reads:
                read_id = secrets.token_urlsafe(24)
                self._reads[read_id] = read
                scan.reads.append(read_id)
            if not scan.reads and not scan.holding():
                self._drop_scan(scan_id)
            self._arm()
            return list(scan.reads)

    def start(self, scan_id, read_ids, *, staff_id, patient_id, allowed, generation):
        """画面で入力開始。全件の同じ要求は再送でき、古い撮影や一部の ID だけでは始められない。"""
        with self._lock:
            self._purge(self._clock())
            scan = self._scans.get(scan_id)
            if (scan is None or not scan.owns(staff_id, patient_id, allowed)
                    or not scan.reads or Counter(scan.reads) != Counter(read_ids)):
                raise ContractError("scan_expired")
            if scan.busy:
                raise ContractError("scan_limit")
            if scan.generation != generation:
                self._drop_scan(scan_id)
                raise Conflict("version_conflict")
            scan.start()

    def abort(self, scan_id, scan):
        """処理の途中で止まった撮影を捨てる。"""
        with self._lock:
            scan.busy = False
            if self._scans.get(scan_id) is scan:
                self._drop_scan(scan_id)

    def discard(self, scan_id, *, staff_id):
        """取消。ほかの職員の番号や無い番号でも同じに答える。"""
        with self._lock:
            scan = self._scans.get(scan_id) if isinstance(scan_id, str) else None
            if scan is not None and scan.staff_id == staff_id:
                self._drop_scan(scan_id)

    def discard_staff(self, staff_id):
        """ログアウトでその職員の読み取りを全部捨てる。"""
        with self._lock:
            for key in [key for key, scan in self._scans.items() if scan.staff_id == staff_id]:
                self._drop_scan(key)
            for key in [key for key, read in self._reads.items() if read.staff_id == staff_id]:
                del self._reads[key]

    def read(self, read_id, *, staff_id, patient_id, allowed, start=False):
        """登録・確認の入り口でも撮影を締め切る。旧画面からの単票にも同じ制限を適用する。"""
        with self._lock:
            self._purge(self._clock())
            found = self._reads.get(read_id) if isinstance(read_id, str) else None
            scan = self._scans.get(found.scan_id) if found else None
            if scan is None or not scan.owns(staff_id, patient_id, allowed):
                raise ContractError("scan_expired")
            if scan.busy:
                raise ContractError("scan_limit")
            if start:
                scan.start()
            return found

    def consume(self, read_id):
        """登録が確定した後。同じ撮影のほかの初期値は残す。"""
        with self._lock:
            read = self._reads.pop(read_id, None)
            scan = self._scans.get(read.scan_id) if read else None
            if scan is not None and read_id in scan.reads:
                scan.reads.remove(read_id)
                if not scan.reads and not scan.holding():
                    self._scans.pop(read.scan_id, None)

    def now(self):
        return self._clock()


STORE = Store()


def discard_staff(staff_id):
    """ログアウト時は同じ職員の読取結果と再照合の根拠をともに破棄する。"""
    # 再照合の読取りは調剤の根拠を経由してこのモジュールを使う。
    import pharmacy_evidence_resume

    if type(staff_id) is int:
        STORE.discard_staff(staff_id)
        pharmacy_evidence_resume.STORE.discard_staff(staff_id)


def token(value):
    """画面から来た番号の形だけを確かめる。形が違えば無い番号と同じ。"""
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def enabled(db, registry):
    return homecare_settings.value(db, registry, SETTING_ENABLED) is True


def gate(db, registry, *, actor, patient_id, allowed, scan_id=None, store=None):
    """復号前・復号後・入力開始・登録で同じ範囲と保存版を照合する。患者情報は呼び出し中だけ使う。"""
    registry.module("pharmacy")
    require_actor(db, actor)
    if scan_id is not None:
        (STORE if store is None else store).require_owner(scan_id, staff_id=actor, patient_id=patient_id,
                                                         allowed=allowed)
    if type(patient_id) is not int or patient_id <= 0:
        raise InvalidFields(["patient_id"])
    homecare_links.require_patient_scope(db, patient_id, allowed)
    settings = homecare_settings.read(db, registry, module="pharmacy")["settings"]
    enabled, code = settings[SETTING_ENABLED], settings[SETTING_CODE]
    if enabled["value"] is not True:
        raise ContractError("scan_unavailable")
    patient = get(db, "patient", patient_id)
    return patient, context.Generation(patient["version"], enabled["version"], code["version"],
                                       code["value"], master.EDITION)


def _fingerprint(piece):
    return piece.index, piece.total, piece.parity, hashlib.sha256(piece.raw).digest()


def _fingerprints(pieces):
    """確定済みの片を撮り直しても重複計上しない。元のバイト列は持たない。"""
    return frozenset(map(_fingerprint, pieces))


def _book_fingerprint(part):
    """手帳の照合は連接の分け方や EOF によらず、techo.assemble と同じ版・区分・総数・連番・行で行う。"""
    data_id, total, seq = part.split
    body = "\r\n".join((part.version, part.output_class, str(total), *part.lines))
    return hashlib.sha256(data_id.encode("ascii")).digest(), seq, hashlib.sha256(body.encode("utf-8")).digest()


def read_key(document_digest, index):
    """同じデータの同じ処方ブロックなら、撮り方・分け方・患者に関わらず同じ値（一意の鍵に使う）。"""
    return hashlib.sha256(f"{document_digest}:{index}".encode("ascii")).hexdigest()


def _symbols(value):
    """読み取り器の結果（バイト列, 構造的連接）の並び。JSON の要求からは作れない形だけを受ける。"""
    if not isinstance(value, list) or len(value) > MAX_PARTS:
        raise InvalidFields(["symbols"])
    if not all(isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], bytes) for item in value):
        raise InvalidFields(["symbols"])
    return value


def _memorable(text):
    """対応表に覚える鍵にする用法の文字。正式名と同じ文字は読めばそのまま当たるので、覚えられない文字と同じ空にする。"""
    return text if read_mappings.valid_source(text) and master.official_name(text) is None else ""


def _read_of(scan_id, scan, parsed, index, draft, match, versions, key, expires,
             *, read_key_version=None, legacy_read_key=None, paper_origin=None):
    """照合に必要な元行と番号だけを保持し、保険・患者欄と備考本文は受け継がない。"""
    rx = parsed["prescriptions"][index]
    usages = tuple(_memorable((block["usage"] or {}).get("name")) for block in rx["rps"])
    sources = parsed.get("source", {}).get("rps")
    rules = tuple(read_draft.usage_rules(block["usage"] or {}, sources[i] if sources else None)
                  for i, block in enumerate(rx["rps"]))
    pending_prep = tuple(check["prep_kind"] for check in draft["checks"]
                         if check["kind"] == "prep" and check.get("scope") == "rx")
    origin_json = (json.dumps(paper_origin, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                   if paper_origin is not None else None)
    lines = draft["record"]["lines"]
    source_lines = context.source_lines(parsed, rx, draft)
    paper_rows = ()
    price_links = ()
    if paper_origin is not None:
        # 薬名のないレセプトコードは、単位などの不一致で選択を保留しても辞書名を照合できる。
        names = {check["line"]: check["master"] for check in draft["checks"]
                 if check["kind"] == "drug_conflict" and check.get("master") and not check.get("read")}
        paper_rows = tuple(paper_lifecycle.paper_row(row, source=src, master_name=names.get(src.position))
                           for row, src in zip(lines, source_lines, strict=True))
        # 211 の換算を含む製品照合の後、手入力や製品の選び直しが入る前に固定する。
        price_links = tuple(sorted({
            (src.code_type, src.drug_code, row.product[1], line["drug_name"])
            for src, row, line in zip(source_lines, paper_rows, lines, strict=True)
            if src.code_type in read_draft.PRICE_CODE_TYPES and src.drug_code
            and row.product and row.product[0] == "mhlw_medicine"
        }))
    return Read(staff_id=scan.staff_id, patient_id=scan.patient_id, allowed=scan.allowed, generation=scan.generation,
                scan_id=scan_id, read_key=key, source_kind=parsed.get("format", "techo"), source_version=parsed["version"],
                source_position=index + 1, dispensing_no=rx.get("dispensing_no"), source_issued_on=rx.get("issued_on"),
                dispensed_on=draft["dispensed_on"], patient_match=match,
                source_institution=(rx["institution"] or {}).get("name") or None, source_department=rx["department"] or None,
                source_institution_code=context.institution_code(parsed, rx), source_lines=source_lines,
                line_rps=tuple(line["rp_no"] for line in lines), usages=usages, usage_rules=rules,
                mapping_versions=MappingProxyType({text: versions.get(text) for text in usages if text}), expires=expires,
                read_key_version=read_key_version, legacy_read_key=legacy_read_key, paper_origin_json=origin_json,
                pending_prep=pending_prep, paper_rows=paper_rows, price_links=price_links,
                carryover_guards=read_draft.carryover_guards(rx, sources, pending_prep))


def _parts(scan, symbols, result, failures):
    """同じ内容・連接位置の片は一度だけ持つ。写った物理個数は重複も含めて別に返す。"""
    photo = next(_ORDER)
    captured = Counter()
    for raw, append in symbols:
        try:
            piece = jahis.piece(raw, append)
            if piece is None:
                if techo.is_techo(raw):
                    piece = jahis.Part(raw)
                elif (not raw or _RECORD.search(raw)
                      or (append == "unknown" and not raw.startswith((b"https://", b"http://")))):
                    raise jahis.JahisError("malformed")
                else:
                    result["ignored"] += 1
                    continue
        except jahis.JahisError as error:
            failures[error.reason] += 1
            continue
        captured[piece] += 1
    # 一緒に撮り直せた片は、以前の写真に頼らず今回の写真だけで照合できる。
    held = {piece: piece for piece in scan.pieces}
    completed = {parity for _, _, parity, _ in scan.fingerprints if parity is not None}
    conflicts = set()
    for piece in captured:
        if _fingerprint(piece) in scan.fingerprints:
            continue
        # 完成済みの連接では全ての番号が埋まっている。総数や同じ位置の内容が違えば混在。
        if piece.parity in completed:
            conflicts.add(piece.parity)
            continue
        held[piece] = replace(piece, photo=photo)
    failures["split"] += len(conflicts)
    result["logical_count"] = len(scan.fingerprints) + len(held)
    if result["logical_count"] > MAX_PARTS:
        failures["too_large"] += 1
    else:
        scan.pieces[:] = held.values()
    return captured


def _failure_reason(failures, has_other):
    """値の断片や内部の検査名は返さない。続き待ちよりも撮影全体を止める理由を優先する。"""
    for reason in ("too_large", "too_many_lines", "unsupported_version"):
        if failures[reason]:
            return reason
    if has_other or failures["split"]:
        return "mixed"
    return "unreadable" if failures["unreadable"] or failures["encoding"] else "malformed"


def _tail_control(members, total):
    """最後の欠落より後にある 911 の照合だけを行う。連接途中の文字列は復号しない。"""
    gap = next(i for i in reversed(range(total)) if i not in members)
    tail = b"".join(members[i] for i in range(gap + 1, total))
    line = tail.removesuffix(b"\x1a").rstrip(b"\r\n").rsplit(b"\r\n", 1)[-1]
    if line.startswith(b"911,"):
        fields = line[4:].replace("\u3000".encode("cp932"), b" ").split(b",", 3)
        return tuple(value.strip(b" ") for value in fields)
    return None


def _pending(pieces, parts, missing):
    """未完の連接が、版・出力区分と判明した 911 の条件に合う不足片を一つ兼ねられる場合だけ差し引く。"""
    remaining = sum(missing.values())
    if remaining > MAX_PARTS:
        return remaining, False
    groups = {part.split[0]: part for part in parts if part.split and part.split[0] in missing}
    present = {part.split for part in parts if part.split}
    slots = {}
    for data_id, part in groups.items():
        total = part.split[1]
        header = f"JAHISTC{part.version},{part.output_class}\r\n".encode("ascii")
        for seq in range(1, total + 1):
            if (data_id, total, seq) not in present:
                slots[data_id.encode("ascii"), str(total).encode(), str(seq).encode()] = header
    linked = {}
    for piece in pieces:
        if piece.total > 1:
            linked.setdefault((piece.parity, piece.total), {})[piece.index] = piece.raw
    needed, prefixes, overlap = 0, [], False
    for (_, total), members in linked.items():
        if len(members) < total:
            needed += total - len(members)
            if slots:
                gap = next(i for i in range(total) if i not in members)
                prefix = b"".join(members[i] for i in range(gap))
                control = _tail_control(members, total)
                if control is None:
                    prefixes.append(prefix)
                elif (header := slots.get(control)) and (prefix.startswith(header) or header.startswith(prefix)):
                    del slots[control]
                    overlap = True
    # 長い接頭辞ほど行き先が限られる。先頭待ち（空の接頭辞）は最後に、まだ埋まらない枠だけに当てる。
    for prefix in sorted(prefixes, key=len, reverse=True):
        for control, header in slots.items():
            if prefix.startswith(header) or header.startswith(prefix):
                del slots[control]
                overlap = True
                break
    return needed + len(slots), overlap


def _repeated_books(scan, books):
    """分割や EOF が変わった再撮影も、完成済みの手帳と全行が一致した組だけ元の片を捨てる。"""
    completed = {document.digest for document in scan.completed}
    groups = {}
    for part, members in books:
        group = part.split[0] if part.split else part.digest
        groups.setdefault(group, []).append((part, members))
    for group in groups.values():
        assembled = techo.assemble(part for part, _ in group)
        if not any(document.digest in completed for document in assembled["documents"]):
            continue
        for part, members in group:
            scan.assembled.add(bytes.fromhex(part.digest))
            if part.split:
                key, seq, stamp = _book_fingerprint(part)
                scan.book_parts.setdefault(key, {})[seq] = stamp
            yield from members


def _documents(scan, result, failures, captured):
    """連接を生バイトで復元してから手帳の 911 を行ごとに組む。全組がそろうまで処方は解析しない。"""
    collected = jahis.collect(scan.pieces)
    failures["split"] += collected["rejected"]
    books, papers = [], []
    assembled_keys, book_parts, repeated, conflicts = set(), {}, set(), set()
    for members in collected["documents"]:
        try:
            raw = jahis.assemble(members)
            digest = hashlib.sha256(raw).digest()
            if digest in scan.assembled:
                repeated.update(members)
                continue
            photos = frozenset(p.photo for p in members)
            if techo.is_techo(raw):
                part = techo.read_part(raw, limit=techo.MAX_TEXT_BYTES)
                if part.split:
                    key, seq, stamp = _book_fingerprint(part)
                    previous = scan.book_parts.get(key)
                    if previous is not None:
                        if previous.get(seq) != stamp:
                            conflicts.add(key)
                        else:
                            repeated.update(members)
                        continue
                    book_parts.setdefault(key, {})[seq] = stamp
                books.append((replace(part, photos=photos), members))
            elif raw.startswith((b"https://", b"http://")) and not _RECORD.search(raw):
                # 連接の末尾だけでは対象外と分からなかった URL。開かず、保持もしない。
                result["ignored"] += sum(captured[p] for p in members)
                scan.pieces[:] = [p for p in scan.pieces if p not in members]
                result["logical_count"] = len(scan.fingerprints | _fingerprints(scan.pieces))
                continue
            else:
                papers.append((paper.read_lines(raw), len(photos)))
            assembled_keys.add(digest)
        except jahis.JahisError as error:
            failures[error.reason] += 1
    parts = [part for part, _ in books]
    assembled = techo.assemble(parts)
    failures["split"] += len(assembled["rejected_ids"]) + len(conflicts)
    failures["too_large"] += assembled["rejected_too_large"] + len(assembled["rejected_digests"])
    missing = [*assembled["missing"].values(), *collected["missing"].values()]
    needs_head = collected["needs_head"]
    needed, unknown = _pending(scan.pieces, parts, assembled["missing"])
    if not failures.total() and result["logical_count"] + needed > MAX_PARTS:
        failures["too_large"] += 1
    if failures.total():
        result["unreadable"] = failures.total()
        result["reason"] = _failure_reason(failures, scan.completed or missing or needs_head
                                           or assembled["documents"] or papers)
        return []
    if (missing or needs_head) and scan.completed and assembled["documents"]:
        repeated.update(_repeated_books(scan, books))
    if repeated:
        # 同じ原本を別の連接で撮った場合も、ほかの組を待つ間に完成済みのバイト列を持ち直さない。
        scan.fingerprints |= _fingerprints(repeated)
        scan.pieces[:] = [p for p in scan.pieces if p not in repeated]
    if missing or needs_head:
        result.update(missing=[] if unknown else missing, missing_unknown=unknown, needs_head=needs_head,
                      reason="needs_head" if needs_head else "missing")
        return []
    if not (assembled["documents"] or papers):
        result["reason"] = "unrelated" if result["ignored"] else "no_codes"
        return []
    scan.assembled.update(assembled_keys)
    scan.book_parts.update(book_parts)
    return _parse_documents(assembled["documents"], papers, scan.paper_sources, result)


def _parse_documents(books, papers, paper_sources, result):
    """同じ資料は分け方を変えて撮っても一度だけ扱う。上限は処方ごとに調べる。"""
    parsed, failures = {}, Counter()
    for document in books:
        try:
            item = techo.parse(document)
            parsed[item["digest"]] = {**item, "photo_count": len(document.photos)}
        except jahis.JahisError as error:
            failures[error.reason] += 1
    for lines, count in papers:
        try:
            item = paper.parse_lines(lines)
            # R01/R07: 52期限・62残薬・63分割・64リフィル等を含む新方式キー単位で文書を区別する。
            # 同じ新方式キーなのにキー外の原本情報（111用法コード等）が食い違う場合だけ混在として拒否する。
            keys = paper_lifecycle.paper_read_keys(item, index=0)
            v2_key = keys["read_key"]
            source = hashlib.sha256(json.dumps(item["source"], sort_keys=True).encode()).digest()
            if paper_sources.setdefault(v2_key, source) != source:
                failures["split"] += 1
                continue
            parsed.setdefault(v2_key, {**item, "doc_key": v2_key, "paper_keys": keys, "photo_count": count})
        except jahis.JahisError as error:
            failures[error.reason] += 1
    orders = [rx for item in parsed.values() for rx in item["prescriptions"]]
    rp_count = line_count = 0
    for rx in orders:
        lines = sum(len(block["drugs"]) for block in rx["rps"])
        if len(rx["rps"]) > rp.MAX_RP or lines > prescriptions.MAX_LINES:
            failures["too_many_lines"] += 1
        rp_count += len(rx["rps"])
        line_count += lines
    if failures:
        result.update(reason=_failure_reason(failures, parsed), unreadable=failures.total())
        return []
    result.update(reason="complete", prescription_count=len(orders), rp_count=rp_count, line_count=line_count)
    return list(parsed.values())


def _candidate_lookup(codes, names):
    """厚労省・YJ・HOT・コードなしの薬の候補。1 件に決まったものだけ（``pharmacy_read_draft.build`` の ``candidates``）。

    コードは検索用ファイルの薬価基準コードと文字どおり同じもの、名前は承認済みの辞書の品目名と完全に同じもの
    （幅・空白はそろえる）。検索用ファイルが辞書と別の版なら、コードでは探さない。DB は開かない。"""
    if not codes and not names:
        return {}
    import drug_catalog
    import drug_search_file
    import pharmacy_drug_search
    cfg = pharmacy_drug_search.config()
    by_code, by_name = {}, {}
    hints = drug_search_file.load() if codes else None
    if hints is not None:
        for receipt, row in hints.rows.items():
            if row[0] in codes:
                by_code.setdefault(row[0], []).append(receipt)
    grouped = drug_catalog.lookup_names(cfg, names) if names else {}
    for name in names:
        by_name[name] = [item["code"] for item in grouped.get(drug_catalog.exact_name_key(name), [])]
    known = drug_catalog.lookup_many(cfg, {code for found in (*by_code.values(), *by_name.values()) for code in found})
    if hints is not None:
        by_code = {price: [code for code in found if code in known
                           and known[code]["source_edition"]["dict_id"] == hints.dict_id]
                   for price, found in by_code.items()}
    return {kind: {key: (found[0], known[found[0]]) for key, found in table.items()
                   if len(found) == 1 and found[0] in known}
            for kind, table in (("code", by_code), ("name", by_name))}


def _snapshot(db):
    """読むだけの一続き。呼び出す側の取引の中ならそれに加わる。"""
    return nullcontext() if db.in_transaction else read_snapshot(db)


def _prepare(scan_id, held, item, outcome, versions, expires, prescribers):
    """1 資料の照合済みの区切り。撮影を追加しても、前の資料の判断や発行期限は変更しない。"""
    entries = []
    is_rx = item.get("format") == "rx"
    dispensing_refs = defaultdict(lambda: secrets.token_urlsafe(24))
    for index, rx in enumerate(item["prescriptions"]):
        if is_rx:
            keys = item["paper_keys"] if index == 0 and "paper_keys" in item else paper_lifecycle.paper_read_keys(item, index=index)
            key = keys["read_key"]
            key_version, legacy_key = keys["read_key_version"], keys["legacy_read_key"]
            origin_snap = paper_lifecycle.extract_paper_origin(item, index=index)
        else:
            key = read_key(item["digest"], index)
            key_version = legacy_key = origin_snap = None
        draft = ({"record": None, "blocked": outcome["blocked"]} if outcome["blocked"]
                 else outcome["drafts"][index])
        read = None
        if draft["record"] is not None:
            prescribers[key] = draft["record"]["prescriber"]
            if not is_rx:
                # 421 は同じ調剤の全医師に載る。資料の指紋を渡さず、この資料の同一調剤だけで共有する。
                for check in draft["checks"]:
                    if check["kind"] == "not_transcribed" and check["record"] == "421":
                        check["dispensing_ref"] = dispensing_refs[draft["dispensing_no"]]
            if item["photo_count"] > 1:
                draft["checks"].append({"kind": "same_paper", "count": item["photo_count"]})
            read = _read_of(scan_id, held, item, index, draft, outcome["patient"], versions, key, expires,
                            read_key_version=key_version, legacy_read_key=legacy_key, paper_origin=origin_snap)
        entries.append(context.Draft.prepare(key, read, draft, item.get("format", "techo"), item["version"],
                                             outcome["patient"], rx))
    return context.Document(item.get("doc_key", item["digest"]), outcome["patient"], outcome["blocked"], tuple(entries),
                            information_only_421=outcome.get("information_only_421", 0))


def _combine(held, built, result):
    """患者の明示的な不一致を優先。未照合の資料は他の資料があれば一括採用しない。"""
    matches = [doc.patient for doc in held.completed] + [outcome["patient"] for outcome in built]
    blocked = None
    if "mismatch" in matches:
        result["patient"] = "mismatch"
        result["mismatch"] = [key for key in ("name", "birth_date") if any(key in it["mismatch"] for it in built)]
        blocked = "patient_mismatch"
    elif "unknown" in matches:
        result["patient"] = "unknown"
        if len(matches) > 1:
            blocked = "patient_unverified"
    else:
        result["patient"] = "match"
    # 薬品行のない自局の残薬確認も、同時に撮った別資料の拒否で失わない。
    if not blocked and not held.completed and not any(it["drafts"] or it.get("information_only_421") for it in built):
        blocked = next((it["blocked"] for it in built if it["blocked"]), None)
    if blocked:
        result.update(reason=blocked, blocked=blocked, prescription_count=0, rp_count=0, line_count=0)
        return False
    return True


def _responses(db, patient_id, completed, result, prescribers):
    """既存の登録と候補の重なりは追加撮影のたびに引き直す。別患者の有効な登録の存在は開示しない。"""
    if count := sum(doc.information_only_421 for doc in completed):
        result["information_only_421"] = count
    entries = [entry for doc in completed for entry in doc.drafts]
    # 薬品行のない資料の拒否理由は、別資料の処方があっても下書きには載らない。
    if reason := next((doc.blocked for doc in completed if doc.blocked and not doc.drafts), None):
        result["document_blocked"] = reason
    legacy_keys = {entry.key: entry.read.legacy_read_key for entry in entries
                   if entry.read is not None and entry.read.legacy_read_key is not None}
    if legacy_keys:
        registered, voided = _registered(db, [entry.key for entry in entries],
                                         patient_id=patient_id, legacy_keys=legacy_keys)
        conflicts = _paper_conflicts(db, legacy_keys, patient_id=patient_id)
    else:
        registered, voided = _registered(db, [entry.key for entry in entries], patient_id=patient_id)
        conflicts = {}
    # Only an unambiguous, active registration for this patient can identify a saved edition on a rescan.
    own_ids = {entry["shown"]["prescription_id"] for entry in registered.values()
               if entry["patient_id"] == patient_id and entry["shown"]}
    papers = fill_basis.registered_terms(db, sorted(own_ids))
    same_scan_legacy = Counter(legacy_keys.values())
    reads, drafts, eligible = [], [], []
    for entry in entries:
        draft = entry.display(prescribers)
        record, done = draft["record"], registered.get(entry.key)
        draft.update(read_id=None, duplicate=None, voided_before=False)
        if record is not None and done is not None:
            own = done["patient_id"] == patient_id
            reason = "legacy_review" if done.get("legacy_only") else "already_registered"
            draft.update(record=None, checks=[], dispensed_on=None, restore_prescriber=False,
                         blocked=reason if own else "check_original",
                         duplicate=done["shown"] if own else None)
            if own and done["shown"]:
                draft["registered_version"] = done["registered_version"]
                if terms := papers.get(done["shown"]["prescription_id"]):
                    draft["fill"] = terms
                if entry.read is not None and (original := entry.read.paper_origin()):
                    draft["scanned_fill"] = fill_basis.paper_terms(original)
        elif record is not None:
            reads.append(entry.read)
            draft["voided_before"] = entry.key in voided
            hit = conflicts.get(entry.key)
            if hit is not None and hit["requires_selection"]:
                shown = hit["shown"] if hit["own"] else None
                draft["checks"].append({"kind": "paper_conflict", "reason": "legacy_projection_only",
                                        "own": hit["own"], **({"shown": shown} if shown else {})})
                draft["paper_conflict"] = {"status": hit["kind"], "requires_selection": True,
                                           "own": hit["own"], "shown": shown}
            leg = legacy_keys.get(entry.key)
            if leg is not None and same_scan_legacy[leg] > 1:
                draft["checks"].append({"kind": "paper_conflict", "reason": "same_scan_legacy_projection",
                                        "count": same_scan_legacy[leg]})
                draft.setdefault("paper_conflict", {"status": "same_scan_legacy_projection",
                                                    "requires_selection": True, "count": same_scan_legacy[leg]})
            eligible.append(draft)
        drafts.append(draft)
    if eligible:
        records = [read_matches.from_read(draft["record"], {**read.origin(), "paper_origin": read.paper_origin()},
                                          checks=draft["checks"])
                   for draft, read in zip(eligible, reads, strict=True)]
        owner = reads[0]
        documents = read_matches.documents_for(db, patient_id, records, actor=owner.staff_id, allowed=owner.allowed)
        results = read_matches.compare_many(db, patient_id, records, documents=documents)
        for draft, found in zip(eligible, results, strict=True):
            draft.update(duplicate=found["duplicate"], **read_matches.display(found))
    result.update(reason="complete", prescription_count=len(drafts), rp_count=sum(d["rp_count"] for d in drafts),
                  line_count=sum(d["line_count"] for d in drafts), drafts=drafts)
    return reads


def _complete(db, registry, scan_id, held, parsed, result, store):
    # 完了済みの同じ紙を撮り直した場合も、初回の発行時刻と元行を保つ。
    existing = {doc.digest for doc in held.completed}
    parsed = [item for item in parsed if item.get("doc_key", item["digest"]) not in existing]
    eligible = [read_draft.for_lookup(item, held.generation.institution_code) for item in parsed]
    known = products._lookup(set().union(*(read_draft.receipt_codes(item) for item in eligible)))
    queries = [read_draft.candidate_queries(item) for item in eligible]
    candidates = _candidate_lookup(set().union(*(codes for codes, _ in queries)),
                                   set().union(*(names for _, names in queries)))
    excluded = products.excluded_medicines()
    texts = {(block["usage"] or {}).get("name") or "" for item in eligible for rx in item["prescriptions"]
             for block in rx["rps"]} - {""}
    with _snapshot(db):
        patient, generation = gate(db, registry, actor=held.staff_id, patient_id=held.patient_id, allowed=held.allowed)
        if generation != held.generation:
            raise Conflict("version_conflict")
        mappings, versions = read_mappings.for_scan(db, texts)
        built = [paper.build(item, patient, known, mappings, excluded, candidates) if item.get("format") == "rx"
                 else read_draft.build(item, patient, generation.institution_code, known, mappings, excluded, candidates)
                 for item in parsed]
        if not _combine(held, built, result):
            held.clear()
            store.finish(scan_id, held)
            return result
        expires = store.now() + READ_SECONDS
        prescribers = {}
        completed = (*held.completed, *(_prepare(scan_id, held, item, outcome, versions, expires, prescribers)
                                        for item, outcome in zip(parsed, built)))
        reads = _responses(db, held.patient_id, completed, result, prescribers)
        ids = iter(store.finish(scan_id, held, reads, completed=completed))
        for draft in result["drafts"]:
            if draft["record"] is not None:
                draft["read_id"] = next(ids)
        return result


def scan(db, registry, body, *, actor, staff_id, allowed, store=None):
    """写真 1 枚から読んだコードを足し、片がそろえば初期値を返す（``prescription.scan``）。

    ``body`` は {``patient_id``, ``scan_id``（続きのとき）, ``symbols``: [(バイト列, 構造的連接)], ``unreadable``}。
    ``symbols`` は写真の読み取り器の結果で、JSON の要求からは作れない。片がそろうまで ``drafts`` は空。"""
    store = STORE if store is None else store
    if type(staff_id) is not int or type(actor) is not int or staff_id != actor:
        raise ValueError("actor_required")
    symbols = _symbols(body.get("symbols"))
    unreadable = body.get("unreadable", 0)
    if type(unreadable) is not int or not 0 <= unreadable <= MAX_PARTS:
        raise InvalidFields(["unreadable"])
    requested = body.get("scan_id")
    if requested is not None and token(requested) is None:
        raise ContractError("scan_expired")
    patient_id = body.get("patient_id")
    scope = None if allowed is None else frozenset(allowed)
    with _snapshot(db):
        _, generation = gate(db, registry, actor=actor, patient_id=patient_id, allowed=scope,
                             scan_id=requested, store=store)
    scan_id, held = store.begin(requested, staff_id=staff_id, patient_id=patient_id, allowed=scope,
                                generation=generation, reservation=body.get("_reservation"))
    try:
        result = {"scan_id": scan_id, "missing": [], "missing_unknown": False, "needs_head": False,
                  "ignored": 0, "unreadable": 0,
                  "detected": len(symbols) + unreadable, "logical_count": 0, "prescription_count": 0,
                  "rp_count": 0, "line_count": 0, "blocked": None, "patient": None, "mismatch": [], "drafts": []}
        failures = Counter(unreadable=unreadable)
        captured = _parts(held, symbols, result, failures)
        parsed = _documents(held, result, failures, captured)
        if parsed or (held.completed and result["reason"] in ("no_codes", "unrelated")):
            return _complete(db, registry, scan_id, held, parsed, result, store)
        if not (result["missing"] or result["missing_unknown"] or result["needs_head"]):
            held.clear()
        store.finish(scan_id, held)
        return result
    except BaseException:
        # 途中で止まった撮影は片ごと捨てる。理由の符号は呼び出す側へそのまま返す。
        store.abort(scan_id, held)
        raise


def start(db, registry, body, *, staff_id, allowed, store=None):
    """入力に渡す撮影全体を固定する。登録確認の操作は増やさず、結果は何度でも照会できる。"""
    store = STORE if store is None else store
    actor = body.get("actor", staff_id)
    if type(staff_id) is not int or type(actor) is not int or actor != staff_id:
        raise ValueError("actor_required")
    if set(body) - {"actor", "patient_id", "scan_id", "read_ids"}:
        raise InvalidFields(["read"])
    patient_id, scan_id, ids = body.get("patient_id"), token(body.get("scan_id")), body.get("read_ids")
    if not scan_id or not isinstance(ids, list) or not 1 <= len(ids) <= MAX_READS or not all(map(token, ids)):
        raise ContractError("scan_expired")
    scope = None if allowed is None else frozenset(allowed)
    with _snapshot(db):
        _, generation = gate(db, registry, actor=staff_id, patient_id=patient_id, allowed=scope,
                             scan_id=scan_id, store=store)
        store.start(scan_id, ids, staff_id=staff_id, patient_id=patient_id, allowed=scope, generation=generation)
    return {"ok": True}


def _int_list(value, limit):
    return isinstance(value, list) and len(value) <= limit and all(type(item) is int for item in value)


def _require_rows(held, lines, row_ids, excluded, selected):
    """下書きの明細をそれぞれ一度だけ採用または除外する。全て外す場合は手入力から始める。"""
    count = len(held.line_rps)
    if (not isinstance(lines, list) or not isinstance(row_ids, list) or len(row_ids) != len(lines)
            or not all(item is None or type(item) is int for item in row_ids)
            or not _int_list(excluded, count) or not _int_list(selected, count)):
        raise InvalidFields(["read"])
    used = [item for item in row_ids if item is not None]
    if not used or Counter(used + excluded) != Counter(range(1, count + 1)) or not Counter(selected) <= Counter(used):
        raise ContractError("read_rows")


def _remembered(held, lines, row_ids, selected):
    """元のRPに対する正式な選択が同一文字の全行で一致した時だけ、撮影時の版とともに渡す。

    画面が伝えるのは人が選んだ元行の番号だけ。自動入力、未選択、原文指定、原本と矛盾した選択は覚えない。"""
    chosen, entries = {}, {}
    for line, source in zip(lines, row_ids):
        if source is None:
            continue
        index = held.line_rps[source - 1] - 1
        text = held.usages[index]
        if not text:
            continue
        direction = line.get("direction") if source in selected and isinstance(line, dict) else None
        code = direction.get("code") if isinstance(direction, dict) else None
        if not isinstance(code, str) or code == master.DUMMY_CODE:
            code = None
        if code and code not in entries:
            entries[code] = master.get(code)
        entry = entries.get(code)
        if (not entry or entry["name"] != line.get("usage") or direction.get("edition") != master.EDITION
                or read_draft.usage_conflict(entry, *held.usage_rules[index])):
            code = None
        chosen.setdefault(text, set()).add(code)
    return [(text, *codes, held.mapping_versions.get(text)) for text, codes in chosen.items()
            if len(codes) == 1 and None not in codes]


def _paper_dose_errors(src, scanned, line, direction, dose):
    """221・241 があった明細だけ、通常の用量検査に加え、元の各回との対応も確かめる。"""
    if direction.get("form") != "1":
        return ["direction.form"]
    errors = []
    entry = master.get(direction.get("code"))
    count = line.get("per_day")
    if count is None and entry:
        count = entry["per_day"]
    expected = src.single_count or len(src.original_portions)
    # 同じ剤の複数の薬にまたがる用法補足も、明記された回数だけを各薬で照合する。保存値は補わない。
    supplements = directions._supplements(direction.get("supplements", []), entry, errors)
    directions._daily_count(entry, supplements, expected, errors)
    if ((count is not None and (type(count) is not int or count != expected))
            or (src.single_count is not None and count is None)):
        errors.append("per_day")
    cleaned = dosage.clean(dose, form="1", daily_count=count, errors=errors)
    if src.single_count is not None:
        # Rechecking only the edited product would allow replacing both amounts
        # at once. Compare fractions exactly against the original 201 and 241.
        if not cleaned["single"] or (src.amount and not dosage._single_matches(
                src.amount, cleaned["single"], src.single_count)):
            errors.append("dosage.single")
        return errors

    # 時点名を推定しない。元の合計が合わなかった場合は、同じ枠数で各量を直せる。
    portions = tuple(cleaned["portions"])
    if len(portions) != expected or (not src.portions_unresolved and portions != src.original_portions):
        errors.append("dosage.portions")
    if any(src.original_portion_codes) and len(scanned.timings or ()) == expected:
        timings = rp.clean_timings(line.get("timings", []), errors)
        if not timings and entry:
            timings = entry["timings"]
        if set(timings) != set(scanned.timings):
            errors.append("timings")
    return errors


def _carryover_records(held, row_ids):
    """採用した元行だけを現在位置に写す。職員が振り直した剤番号から原本の範囲を推定しない。"""
    positions = {source: pos for pos, source in enumerate(row_ids, 1) if source is not None}
    source = "paper" if held.source_kind == "rx" else "techo"
    return [{"source": source, "record": code, "kind": kind,
             "scope": "prescription" if original is None else "line", "position": positions.get(original)}
            for code, original, kind in held.carryover_guards if original is None or original in positions]


def verify_carryover(read, groups, exclusions=()):
    """今回の明示入力とは別に、採用する前回案の全対象を照合する。交差した群は丸ごと断る。"""
    if read is None:
        return
    terms = read["terms"]
    blocked = {item["position"] for item in terms["unresolved_records"]}
    count = len(terms["row_ids"])

    def check(positions):
        if (not isinstance(positions, list) or not positions or None in blocked
                or any(type(pos) is not int or not 1 <= pos <= count or pos in blocked for pos in positions)):
            raise InvalidFields(["carryover"])

    for group in groups:
        check(group.get("positions") if isinstance(group, dict) else None)
    for line in exclusions:
        check([line.get("position")] if isinstance(line, dict) else None)


def _verify_paper_unresolved(held, lines, row_ids, prep_groups):
    """元行の未解決項目や備考の対象を、入力欄の消去だけで解除させない。"""
    if held.source_kind != "rx" or not held.source_lines:
        return
    need_lookup = {
        line.get("drug_code")
        for line, source in zip(lines, row_ids)
        if source is not None and isinstance(line, dict)
        and (held.source_lines[source - 1].conversion_unresolved or held.source_lines[source - 1].has_conversion)
        and line.get("code_system") == "mhlw_medicine" and isinstance(line.get("drug_code"), str) and line.get("drug_code")
    }
    known = products._lookup(need_lookup) if need_lookup else {}
    bad = []
    oral = set()
    for index, (line, source) in enumerate(zip(lines, row_ids), 1):
        if source is None or not isinstance(line, dict) or not 1 <= source <= len(held.source_lines):
            continue
        src = held.source_lines[source - 1]
        direction = line.get("direction") if isinstance(line.get("direction"), dict) else {}
        dose = line.get("dosage") if isinstance(line.get("dosage"), dict) else {}
        form = direction.get("form") or ""
        if form == "1":
            oral.add(index)

        if src.form_unresolved:
            if form not in ("1", "2", "3", "4", "5", "6", "9"):
                bad.append(f"lines.{index}.direction.form")
            elif form == "9" and not (direction.get("form_name") or "").strip():
                bad.append(f"lines.{index}.direction.form_name")
            if not dosage._number(dose.get("amount")):
                bad.append(f"lines.{index}.dosage.amount")
            if form == "1" and not (type(line.get("days")) is int and line["days"] > 0):
                bad.append(f"lines.{index}.days")
            if form == "2" and not (type(line.get("times")) is int and line["times"] > 0):
                bad.append(f"lines.{index}.times")

        if src.conversion_unresolved or src.has_conversion:
            unit = dose.get("unit") or ""
            std_unit = dose.get("standard_unit") or ""
            conv = dose.get("conversion") or ""
            potency = dose.get("potency") or ""
            code_sys, drug_code = line.get("code_system"), line.get("drug_code")
            item = known.get(drug_code) if code_sys == "mhlw_medicine" and drug_code else None
            if unicodedata.normalize("NFKC", unit) in read_draft._COUNTED_UNITS and potency == "2":
                bad.append(f"lines.{index}.dosage.conversion")
            elif item is not None:
                master_unit = products.prescription_unit(drug_code, item.get("unit"))
                same_unit = bool(master_unit and unicodedata.normalize("NFKC", unit) == unicodedata.normalize("NFKC", master_unit))
                if not same_unit and (not std_unit or not conv):
                    bad.append(f"lines.{index}.dosage.conversion")
                elif products._unit_error(line, item) is not None:
                    bad.append(f"lines.{index}.dosage.conversion")
            elif src.conversion_unresolved or not std_unit or not conv:
                bad.append(f"lines.{index}.dosage.conversion")

        if src.has_portions or src.portions_unresolved or src.single_count is not None:
            errors = _paper_dose_errors(src, held.paper_rows[source - 1], line, direction, dose)
            bad.extend(f"lines.{index}.{field}" for field in errors)
    if held.pending_prep:
        # 81 の種別ごとに、並べ替え・除外後も残る原本の内服薬を対象として指定する。
        group_errors = []
        groups = rp._clean_groups(prep_groups, len(lines), group_errors)
        if group_errors:
            bad.extend(group_errors)
        else:
            resolved = {g["kind"] for g in groups if oral.intersection(g["positions"])}
            if set(held.pending_prep) - resolved:
                bad.append(f"prep_groups.{len(groups) + 1}.positions")
    if bad:
        raise InvalidFields(bad)


def verify(db, registry, read, values, *, staff_id, allowed, store=None):
    """登録・確認の ``read`` を、撮った時の条件と照らす。何も消さない（直して送り直せる）。

    戻り値は {``id``, ``terms``（確認の digest に入れる値）, ``dispensed_on``, ``read_key``, ``remember``}。
    撮った職員・患者・起動の範囲でなければ、または期限が切れていれば ``scan_expired``。下書きの明細の使い方が
    合わなければ ``read_rows``。撮った後に患者の台帳・設定・用法マスタの版が変われば ``version_conflict``。

    空欄のまま残した薬・用法・力価などは、手入力の処方と同じ登録の検査が断る。用法の対応は事業所全体の表なので、
    患者を絞った起動と、共有の一覧を直せない職員の登録では覚えない（登録はできる）。"""
    store = STORE if store is None else store
    if not isinstance(read, dict) or set(read) - _READ_KEYS or not isinstance(values, dict):
        raise InvalidFields(["read"])
    scope = None if allowed is None else frozenset(allowed)
    held = store.read(token(read.get("id")), staff_id=staff_id, patient_id=values.get("patient_id"),
                      allowed=scope, start=True)
    try:
        _, generation = gate(db, registry, actor=staff_id, patient_id=held.patient_id, allowed=scope)
        if generation != held.generation:
            raise Conflict("version_conflict")
    except ValueError:
        store.discard(held.scan_id, staff_id=staff_id)
        raise
    lines, row_ids = values.get("lines"), read.get("row_ids")
    excluded = read.get("excluded", [])
    selected = read.get("selected_usage_rows", [])
    _require_rows(held, lines, row_ids, excluded, selected)
    for index, (line, source) in enumerate(zip(lines, row_ids), 1):
        # 下書きから来た薬は、選んだ時の証跡（selection_digest）で登録の時の品目と照らす。
        if (source is not None and isinstance(line, dict) and line.get("code_system") == "mhlw_medicine"
                and "selection_digest" not in line):
            raise InvalidFields([f"lines.{index}.selection_digest"])
    _verify_paper_unresolved(held, lines, row_ids, values.get("prep_groups", []))
    remember = (_remembered(held, lines, row_ids, set(selected))
                if selected and scope is None and pharmacy_staff.can_edit_master(db, staff_id) else [])
    terms = {"row_ids": row_ids, "excluded": sorted(excluded), "dispensed_on": held.dispensed_on,
             # 同じ確認の内容でも、別の初期値（別のコード・処方）の確認として使い回させない。
             "read_key": held.read_key, "unresolved_records": _carryover_records(held, row_ids)}
    if held.source_kind == "rx":
        # 別撮影で旧キーだけが一致しても、原本の異なる処方には確認結果を使い回さない。
        terms.update(institution_code=held.source_institution_code,
                     read_key_version=held.read_key_version,
                     legacy_read_key=held.legacy_read_key,
                     paper_rows=held.paper_rows, price_links=held.price_links,
                     source_lines=[(row.form, row.quantity, row.usage_code_type, row.usage_code,
                                    row.form_unresolved, row.conversion_unresolved, row.portions_unresolved)
                                   for row in held.source_lines])
    if selected:
        # 撮影時の版を照合する。同じ撮影の確認後に他の職員が先に覚えても登録は止めない。
        terms.update(selected_usage_rows=sorted(selected), can_remember=bool(remember),
                     mapping_versions=[version for _, _, version in remember])
    verified = {"id": read["id"], "terms": terms, **held.origin(), "read_key": held.read_key, "remember": remember}
    if held.source_kind == "rx":
        paper_origin = held.paper_origin()
        if paper_origin is not None:
            verified["paper_origin"] = paper_origin
    return verified


def consume(read_id, *, store=None):
    """登録が確定した後に、その初期値の条件を捨てる。"""
    (STORE if store is None else store).consume(read_id)


def discard(body, *, staff_id, store=None):
    """``prescription.scan-discard``: 片と、その撮影から出した初期値の条件を捨てる。何度呼んでもよい。"""
    if staff_id is not None:
        (STORE if store is None else store).discard(token(body.get("scan_id")), staff_id=staff_id)
    return {"ok": True}
