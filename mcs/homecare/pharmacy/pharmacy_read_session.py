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

from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
import hashlib
import itertools
import re
import secrets
import threading
import time

from homecare_document_contract import ContractError
import homecare_links
from homecare_records import InvalidFields, get, require_actor
import homecare_settings
from homecare_store import Conflict, read_snapshot
import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper
import pharmacy_read_draft as read_draft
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
                    "read_rows", "read_registered"})
SETTING_ENABLED = "pharmacy.read.enabled"
SETTING_CODE = "pharmacy.read.institution_code"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{22,64}")
_READ_KEYS = frozenset({"id", "row_ids", "excluded"})


@dataclass(frozen=True)
class Read:
    """初期値 1 件を登録の時に確かめ直す条件。読んだ薬の名前・患者の氏名などは持たない。"""
    staff_id: int
    patient_id: int
    patient_version: int
    allowed: frozenset | None
    scan_id: str
    read_key: str
    dispensed_on: str | None  # 処方箋のコードには調剤した日が無い
    edition: str
    institution_code: str
    line_rps: tuple          # 下書きの明細ごとの RP 番号（1 から）
    usages: tuple            # RP ごとの、対応表に覚える鍵にする用法の文字（覚えない文字は空。_memorable）
    mapping_versions: dict   # その文字 → 撮った時の対応表の行の版
    expires: float


_ORDER = itertools.count()


class _Scan:
    __slots__ = ("staff_id", "patient_id", "allowed", "pieces", "reads", "busy", "expires", "order")

    def __init__(self, staff_id, patient_id, allowed, now):
        self.staff_id, self.patient_id, self.allowed = staff_id, patient_id, allowed
        # 911 の内側が連接でも元の片の数で上限を守る。全組がそろうか、撮影を中止した時点で捨てる。
        self.pieces, self.reads, self.busy, self.expires = [], [], False, now + SCAN_SECONDS
        self.order = next(_ORDER)

    def clear(self):
        self.pieces.clear()

    def holding(self):
        return bool(self.pieces)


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
        for key in [key for key, scan in self._scans.items() if scan.expires <= now and not scan.busy]:
            self._drop_scan(key)
        for key in [key for key, read in self._reads.items() if read.expires <= now]:
            del self._reads[key]

    def _drop_scan(self, scan_id):
        scan = self._scans.pop(scan_id, None)
        if scan is not None:
            scan.clear()
            for read_id in scan.reads:
                self._reads.pop(read_id, None)

    @contextmanager
    def reserve(self, requested, *, staff_id, patient_id, allowed):
        """復号の前に枠を取り、通常の書込み経路に渡す。受け渡し前の失敗では続きの片を残す。"""
        scope = None if allowed is None else frozenset(allowed)
        scan_id, scan = self.begin(requested, staff_id=staff_id, patient_id=patient_id, allowed=scope)
        reservation = scan.busy
        try:
            yield scan_id, reservation
        finally:
            with self._lock:
                if self._scans.get(scan_id) is scan and scan.busy is reservation:
                    scan.busy = False
                    if requested is None:
                        self._drop_scan(scan_id)

    def begin(self, scan_id, *, staff_id, patient_id, allowed, reservation=None):
        """続きの撮影は同じ職員・患者・範囲のものだけを開く。新しい撮影は職員ごと・全体の数に上限がある。"""
        with self._lock:
            now = self._clock()
            self._purge(now)
            if scan_id is not None:
                scan = self._scans.get(scan_id)
                if (scan is None or scan.reads
                        or (scan.staff_id, scan.patient_id, scan.allowed) != (staff_id, patient_id, allowed)):
                    raise ContractError("scan_expired")
                if reservation is not None and scan.busy is not reservation:
                    raise ContractError("scan_expired")
                if scan.busy and reservation is None:
                    raise ContractError("scan_limit")
                scan.busy = object()
                return scan_id, scan
            own = sorted(((scan.expires, scan.order, key) for key, scan in self._scans.items()
                          if scan.staff_id == staff_id and not scan.busy))
            # 画面を閉じて残った撮影は、同じ職員の古いものから捨てる。
            while own and sum(scan.staff_id == staff_id for scan in self._scans.values()) >= MAX_SCANS_PER_STAFF:
                self._drop_scan(own.pop(0)[2])
            if (len(self._scans) >= MAX_SCANS
                    or sum(scan.staff_id == staff_id for scan in self._scans.values()) >= MAX_SCANS_PER_STAFF):
                raise ContractError("scan_limit")
            scan_id = secrets.token_urlsafe(24)
            scan = _Scan(staff_id, patient_id, allowed, now)
            scan.busy = object()
            self._scans[scan_id] = scan
            self._arm()
            return scan_id, scan

    def finish(self, scan_id, scan, reads=()):
        """撮影 1 枚の処理の終わり。初期値ができたら片を捨て、確かめ直す条件だけを残す。"""
        with self._lock:
            now = self._clock()
            scan.busy = False
            scan.expires = now + SCAN_SECONDS
            if self._scans.get(scan_id) is not scan:
                raise ContractError("scan_expired")
            if reads:
                scan.clear()
            ids = []
            for read in reads:
                if len(self._reads) >= MAX_READS:
                    self._purge(now)
                if len(self._reads) >= MAX_READS:
                    # 確かめ直す条件を持てなければ初期値も出さない。
                    self._drop_scan(scan_id)
                    raise ContractError("scan_limit")
                read_id = secrets.token_urlsafe(24)
                self._reads[read_id] = read
                scan.reads.append(read_id)
                ids.append(read_id)
            if reads:
                scan.expires = now + READ_SECONDS
            elif not scan.holding():
                self._drop_scan(scan_id)
            self._arm()
            return ids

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

    def read(self, read_id, *, staff_id, patient_id, allowed):
        """登録・確認で使う条件。ほかの職員・患者・範囲や期限切れは ``scan_expired``。"""
        with self._lock:
            self._purge(self._clock())
            found = self._reads.get(read_id) if isinstance(read_id, str) else None
            if found is None or (found.staff_id, found.patient_id, found.allowed) != (staff_id, patient_id, allowed):
                raise ContractError("scan_expired")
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


def token(value):
    """画面から来た番号の形だけを確かめる。形が違えば無い番号と同じ。"""
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def enabled(db, registry):
    return homecare_settings.value(db, registry, SETTING_ENABLED) is True


def gate(db, registry, *, actor, patient_id):
    """写真を処理する前と後の両方で通す検査: 有効な職員・患者の台帳・事業所の設定。範囲は呼び出す側が見る。"""
    require_actor(db, actor)
    if type(patient_id) is not int or patient_id <= 0:
        raise InvalidFields(["patient_id"])
    if not enabled(db, registry):
        raise ContractError("scan_unavailable")
    return get(db, "patient", patient_id)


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


def _read_of(scan_id, scan, parsed, index, draft, patient, code, versions, now):
    """初期値 1 件を確かめ直す条件。読んだ用法の文字は対応表に覚える時の鍵としてだけ持つ。"""
    usages = tuple(_memorable((block["usage"] or {}).get("name")) for block in parsed["prescriptions"][index]["rps"])
    return Read(staff_id=scan.staff_id, patient_id=scan.patient_id, patient_version=patient["version"],
                allowed=scan.allowed, scan_id=scan_id, read_key=read_key(parsed["digest"], index),
                dispensed_on=draft["dispensed_on"], edition=master.EDITION, institution_code=code,
                line_rps=tuple(line["rp_no"] for line in draft["record"]["lines"]), usages=usages,
                mapping_versions={text: versions.get(text) for text in usages if text},
                expires=now + READ_SECONDS)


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
                elif (not raw or raw.startswith(b"JAHIS")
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
    held.update((piece, replace(piece, photo=photo)) for piece in captured)
    result["logical_count"] = len(held)
    if len(held) > MAX_PARTS:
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


def _documents(scan, result, failures, captured):
    """連接を生バイトで復元してから手帳の 911 を行ごとに組む。全組がそろうまで処方は解析しない。"""
    collected = jahis.collect(scan.pieces)
    failures["split"] += collected["rejected"]
    parts, papers = [], []
    for members in collected["documents"]:
        try:
            raw = jahis.assemble(members)
            photos = frozenset(p.photo for p in members)
            if techo.is_techo(raw):
                part = techo.read_part(raw, limit=techo.MAX_TEXT_BYTES)
                parts.append(replace(part, photos=photos))
            elif raw.startswith((b"https://", b"http://")):
                # 連接の末尾だけでは対象外と分からなかった URL。開かず、保持もしない。
                result["ignored"] += sum(captured[p] for p in members)
                scan.pieces[:] = [p for p in scan.pieces if p not in members]
                result["logical_count"] = len(scan.pieces)
            else:
                papers.append((paper.read_lines(raw), len(photos)))
        except jahis.JahisError as error:
            failures[error.reason] += 1
    assembled = techo.assemble(parts)
    failures["split"] += len(assembled["rejected_ids"])
    failures["too_large"] += assembled["rejected_too_large"] + len(assembled["rejected_digests"])
    missing = [*assembled["missing"].values(), *collected["missing"].values()]
    needs_head = collected["needs_head"]
    if (missing or needs_head) and len(scan.pieces) >= MAX_PARTS:
        failures["too_large"] += 1
    if failures.total():
        result["unreadable"] = failures.total()
        result["reason"] = _failure_reason(failures, missing or needs_head or assembled["documents"] or papers)
        return []
    if missing or needs_head:
        result.update(missing=missing, needs_head=needs_head, reason="needs_head" if needs_head else "missing")
        return []
    if not (assembled["documents"] or papers):
        result["reason"] = "unrelated" if result["ignored"] else "no_codes"
        return []
    return _parse_documents(assembled["documents"], papers, result)


def _parse_documents(books, papers, result):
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
            parsed.setdefault(item["digest"], {**item, "photo_count": count})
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


def _combined(built):
    """複数のデータを 1 回で撮ったとき: 1 つでも患者が合わなければ全部を止める。"""
    order = {"mismatch": 0, "unknown": 1, "match": 2}
    patient = min((item["patient"] for item in built), key=order.__getitem__, default=None)
    mismatch = [key for key in ("name", "birth_date") if any(key in item["mismatch"] for item in built)]
    if patient == "mismatch":
        return patient, mismatch, "patient_mismatch"
    blocked = next((item["blocked"] for item in built if item["blocked"]), None)
    if any(item["drafts"] for item in built):
        blocked = None
    return patient, mismatch, blocked


def scan(db, registry, body, *, actor, staff_id, allowed, store=None):
    """写真 1 枚から読んだコードを足し、片がそろえば初期値を返す（``prescription.scan``）。

    ``body`` は {``patient_id``, ``scan_id``（続きのとき）, ``symbols``: [(バイト列, 構造的連接)], ``unreadable``}。
    ``symbols`` は写真の読み取り器の結果で、JSON の要求からは作れない。片がそろうまで ``drafts`` は空。"""
    store = STORE if store is None else store
    if type(staff_id) is not int or staff_id != actor:
        raise ValueError("actor_required")
    symbols = _symbols(body.get("symbols"))
    unreadable = body.get("unreadable", 0)
    if type(unreadable) is not int or not 0 <= unreadable <= MAX_PARTS:
        raise InvalidFields(["unreadable"])
    requested = body.get("scan_id")
    if requested is not None and token(requested) is None:
        raise ContractError("scan_expired")
    patient_id = body.get("patient_id")
    with _snapshot(db):
        gate(db, registry, actor=actor, patient_id=patient_id)
    scope = None if allowed is None else frozenset(allowed)
    scan_id, held = store.begin(requested, staff_id=staff_id, patient_id=patient_id, allowed=scope,
                                reservation=body.get("_reservation"))
    try:
        result = {"scan_id": scan_id, "missing": [], "needs_head": False, "ignored": 0, "unreadable": 0,
                  "detected": len(symbols) + unreadable, "logical_count": 0, "prescription_count": 0,
                  "rp_count": 0, "line_count": 0, "blocked": None, "patient": None, "mismatch": [], "drafts": []}
        failures = Counter(unreadable=unreadable)
        captured = _parts(held, symbols, result, failures)
        parsed = _documents(held, result, failures, captured)
        if not parsed:
            if not (result["missing"] or result["needs_head"]):
                held.clear()
            store.finish(scan_id, held)
            return result
        known = products._lookup(set().union(*(read_draft.receipt_codes(item) for item in parsed)))
        queries = [read_draft.candidate_queries(item) for item in parsed]
        candidates = _candidate_lookup(set().union(*(codes for codes, _ in queries)),
                                       set().union(*(names for _, names in queries)))
        excluded = products.excluded_medicines()
        texts = {(block["usage"] or {}).get("name") or "" for item in parsed for rx in item["prescriptions"]
                 for block in rx["rps"]} - {""}
        with _snapshot(db):
            # 写真を処理している間に変わった設定・患者・対応表で作り直す（処理の間は DB を開いていない）。
            # 起動の範囲も同じ一続きの中で確かめ直す（処理の間に患者の結び付けが外れたら何も返さない）。
            patient = gate(db, registry, actor=actor, patient_id=patient_id)
            homecare_links.require_patient_scope(db, patient_id, scope)
            code = homecare_settings.value(db, registry, SETTING_CODE)
            mappings, versions = read_mappings.for_scan(db, texts)
            built = [paper.build(item, patient, known, mappings, excluded, candidates) if item.get("format") == "rx"
                     else read_draft.build(item, patient, code, known, mappings, excluded, candidates)
                     for item in parsed]
            registered, voided = _registered(db, [read_key(item["digest"], index) for item in parsed
                                                  for index in range(len(item["prescriptions"]))])
            duplicates = {}
            for item, outcome in zip(parsed, built):
                for index, draft in enumerate(outcome["drafts"]):
                    key = read_key(item["digest"], index)
                    if draft["record"] is not None and key not in registered:
                        record = draft["record"]
                        duplicates[key] = prescriptions.duplicate(db, patient_id, record["institution"],
                                                                  record["department"], record["issued_on"],
                                                                  record["lines"])
        result["patient"], result["mismatch"], result["blocked"] = _combined(built)
        reads, drafts = [], []
        if result["blocked"]:
            result["reason"] = result["blocked"]
            if result["blocked"] == "patient_mismatch":
                result.update(prescription_count=0, rp_count=0, line_count=0)
        else:
            now = store.now()
            for item, outcome in zip(parsed, built):
                if outcome["blocked"]:
                    # 資料そのものの破損とは別に、自局の処方として扱えない区切りを示す。
                    outcome["drafts"] = [{"record": None, "blocked": outcome["blocked"]} for _ in item["prescriptions"]]
                for index, draft in enumerate(outcome["drafts"]):
                    key = read_key(item["digest"], index)
                    if draft["record"] is None or key in registered:
                        # 同じコードの同じ処方は 1 度だけ登録できる。別の患者の登録の番号は見せない。
                        done = registered.get(key)
                        drafts.append({"read_id": None, "record": None, "dispensed_on": None, "checks": [],
                                       "blocked": draft["blocked"] or "already_registered",
                                       "duplicate": done["shown"] if done and done["patient_id"] == patient_id
                                       else None, "voided_before": False})
                        continue
                    # パリティが合っても、別の紙の片が混じっていないとは限らない。
                    if item["photo_count"] > 1:
                        draft["checks"].append({"kind": "same_paper", "count": item["photo_count"]})
                    reads.append(_read_of(scan_id, held, item, index, draft, patient, code, versions, now))
                    drafts.append({"read_id": None, "record": draft["record"], "dispensed_on": draft["dispensed_on"],
                                   "checks": draft["checks"], "blocked": None, "duplicate": duplicates[key],
                                   "voided_before": key in voided})
        # そろったデータは初期値にしたので、片はここで捨てる（止めたときも撮り直しから）。
        held.clear()
        ids = store.finish(scan_id, held, reads)
        ids = iter(ids)
        for draft in drafts:
            if draft["record"] is not None:
                draft["read_id"] = next(ids)
        result["drafts"] = drafts
        return result
    except BaseException:
        # 途中で止まった撮影は片ごと捨てる。理由の符号は呼び出す側へそのまま返す。
        store.abort(scan_id, held)
        raise


def _registered(db, keys):
    """（読み取りの鍵 → 取り消していない登録済みの処方, 取り消した処方だけがある鍵）。

    取り消した処方（誤った登録）は、同じコードで登録し直せる。画面はその旨を知らせる。"""
    if not keys:
        return {}, set()
    rows = db.execute("SELECT read_key, patient_id, prescription_id, issued_on, voided_at FROM pharmacy_prescriptions "
                      f"WHERE read_key IN ({','.join('?' * len(keys))})", keys).fetchall()
    effective = {row["read_key"]: {"patient_id": row["patient_id"],
                                   "shown": {"prescription_id": row["prescription_id"], "issued_on": row["issued_on"]}}
                 for row in rows if row["voided_at"] is None}
    return effective, {row["read_key"] for row in rows if row["voided_at"] is not None} - set(effective)


def _int_list(value, limit):
    return isinstance(value, list) and len(value) <= limit and all(type(item) is int for item in value)


def _require_rows(held, lines, row_ids, excluded):
    """明細と下書きの対応: 下書きの明細はどれも 1 度ずつ、いまの明細に使うか、意図して外す。"""
    count = len(held.line_rps)
    if (not isinstance(lines, list) or not isinstance(row_ids, list) or len(row_ids) != len(lines)
            or not all(item is None or type(item) is int for item in row_ids) or not _int_list(excluded, count)):
        raise InvalidFields(["read"])
    used = [item for item in row_ids if item is not None]
    if Counter(used + excluded) != Counter(range(1, count + 1)):
        raise ContractError("read_rows")


def _remembered(held, lines, row_ids):
    """この登録で覚える用法:（読んだ用法の文字, 選んだ正式なコード, 撮った時の対応の版）。読んだ文字ごとに 1 件。

    同じ文字に違う用法を選んだときと、原文指定を選んだときは覚えない。用法の形はこの後の登録の検査が確かめる。"""
    chosen = {}
    for line, source in zip(lines, row_ids):
        text = "" if source is None else held.usages[held.line_rps[source - 1] - 1]
        if text:
            direction = line.get("direction") if isinstance(line, dict) else None
            code = direction.get("code") if isinstance(direction, dict) else None
            chosen.setdefault(text, set()).add(code if isinstance(code, str) else "")
    return [(text, *codes, held.mapping_versions.get(text)) for text, codes in chosen.items()
            if len(codes) == 1 and codes.isdisjoint({"", master.DUMMY_CODE})]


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
    held = store.read(token(read.get("id")), staff_id=staff_id, patient_id=values.get("patient_id"), allowed=scope)
    patient = gate(db, registry, actor=staff_id, patient_id=held.patient_id)
    if (patient["version"] != held.patient_version or master.EDITION != held.edition
            or homecare_settings.value(db, registry, SETTING_CODE) != held.institution_code):
        raise Conflict("version_conflict")
    lines, row_ids = values.get("lines"), read.get("row_ids")
    excluded = read.get("excluded", [])
    _require_rows(held, lines, row_ids, excluded)
    for index, (line, source) in enumerate(zip(lines, row_ids), 1):
        # 下書きから来た薬は、選んだ時の証跡（selection_digest）で登録の時の品目と照らす。
        if (source is not None and isinstance(line, dict) and line.get("code_system") == "mhlw_medicine"
                and "selection_digest" not in line):
            raise InvalidFields([f"lines.{index}.selection_digest"])
    remember = (_remembered(held, lines, row_ids)
                if scope is None and pharmacy_staff.can_edit_master(db, staff_id) else [])
    terms = {"row_ids": row_ids, "excluded": sorted(excluded), "dispensed_on": held.dispensed_on,
             # 同じ確認の内容でも、別の初期値（別のコード・処方）の確認として使い回させない。
             "read_key": held.read_key}
    return {"id": read["id"], "terms": terms, "dispensed_on": held.dispensed_on, "read_key": held.read_key,
            "remember": remember}


def consume(read_id, *, store=None):
    """登録が確定した後に、その初期値の条件を捨てる。"""
    (STORE if store is None else store).consume(read_id)


def discard(body, *, staff_id, store=None):
    """``prescription.scan-discard``: 片と、その撮影から出した初期値の条件を捨てる。何度呼んでもよい。"""
    if staff_id is not None:
        (STORE if store is None else store).discard(token(body.get("scan_id")), staff_id=staff_id)
    return {"ok": True}
