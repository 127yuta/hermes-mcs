"""撮ったお薬手帳と院外処方箋のコードを、処方の入力の初期値に出して登録で確かめ直すまで、プロセスの中だけに持つ
（#1429・#1424）。手帳か処方箋かは中身の形式で見分け、どちらも同じ初期値と確かめる所の形にする。

写真と読んだ文字は DB・ファイル・ログ・監査・再送の台帳に置かない。分割したデータの片は全部そろうまでの短い時間だけ
ここに持ち、そろって初期値を作った時点で捨てる。その後に残すのは、登録の時に確かめ直すための最小の条件（だれが・
どの患者の版で・どの設定と用法マスタの版で・人が確かめるべき項目・明細の数・読んだ用法の文字・対応表の版・
重複を止める鍵）だけで、これも有効期限・取消・ログアウト・登録で捨てる。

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
import pharmacy_rx_products as products
import pharmacy_staff
import pharmacy_techo as techo
import pharmacy_usage_master as master

# 撮っている間（片がそろうまで）は、最後に撮ってからこの時間で消える。
SCAN_SECONDS = 10 * 60
# 初期値を出してから登録するまで。人が全部を確かめる時間を見込む。
READ_SECONDS = 30 * 60
# 期限の切れた撮影・初期値を、操作がなくても捨てる間隔。
PURGE_SECONDS = 60
MAX_SCANS = 32
MAX_SCANS_PER_STAFF = 3
MAX_READS = 64
# 1 回の撮影で持つ片の数の上限（データの分割数の上限と同じ）。
MAX_PARTS = techo.MAX_PARTS
ERRORS = frozenset({"scan_unavailable", "scan_image_invalid", "scan_expired", "scan_limit",
                    "read_unconfirmed", "read_rows", "read_registered", "read_remember_conflict"})
SETTING_ENABLED = "pharmacy.read.enabled"
SETTING_CODE = "pharmacy.read.institution_code"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{22,64}")
_READ_KEYS = frozenset({"id", "checks", "row_ids", "excluded", "remember"})
_MAX_CHECKS = 1000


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
    checks: frozenset        # 人が確かめる項目の（kind, 範囲, 番号）（_check_key）
    line_rps: tuple          # 下書きの明細ごとの RP 番号（1 から）
    usages: tuple            # RP ごとの読んだ用法の文字（対応表に覚える時の鍵）
    sources: tuple           # RP ごとに初期値の用法をどこから当てたか（name・mapping・None）
    mapping_versions: dict   # 読んだ用法の文字 → 確かめた時の対応表の行の版
    expires: float


_ORDER = itertools.count()


class _Scan:
    __slots__ = ("staff_id", "patient_id", "allowed", "parts", "pieces", "reads", "busy", "expires", "order")

    def __init__(self, staff_id, patient_id, allowed, now):
        self.staff_id, self.patient_id, self.allowed = staff_id, patient_id, allowed
        # 手帳の片と QR の構造的連接の片（処方箋は保険の欄を含む元のバイト列）は、そろって読み終えた時点で両方とも捨てる。
        self.parts, self.pieces, self.reads, self.busy, self.expires = [], [], [], False, now + SCAN_SECONDS
        self.order = next(_ORDER)

    def clear(self):
        self.parts.clear()
        self.pieces.clear()

    def holding(self):
        return bool(self.parts or self.pieces)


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
                if scan is None or (scan.staff_id, scan.patient_id, scan.allowed) != (staff_id, patient_id, allowed):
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


def _check_key(check):
    """確かめる所 1 つの鍵:（種類, 範囲, 番号）。処方箋の指示は処方全体・RP・明細のどれにも付くので、範囲で分ける。"""
    for scope in ("line", "rp"):
        if scope in check:
            return check["kind"], scope, check[scope]
    return check["kind"], "", 0


def _read_of(scan_id, scan, parsed, index, draft, patient, code, versions, now):
    """初期値 1 件を確かめ直す条件。読んだ用法の文字は対応表に覚える時の鍵としてだけ持つ。"""
    rx = parsed["prescriptions"][index]
    usages = tuple((block["usage"] or {}).get("name") or "" for block in rx["rps"])
    sources = tuple(next((check["source"] for check in draft["checks"]
                          if check["kind"] == "usage" and check.get("rp") == number), None)
                    for number in range(1, len(usages) + 1))
    return Read(staff_id=scan.staff_id, patient_id=scan.patient_id, patient_version=patient["version"],
                allowed=scan.allowed, scan_id=scan_id, read_key=read_key(parsed["digest"], index),
                dispensed_on=draft["dispensed_on"], edition=master.EDITION, institution_code=code,
                checks=frozenset(_check_key(check) for check in draft["checks"]),
                line_rps=tuple(line["rp_no"] for line in draft["record"]["lines"]), usages=usages, sources=sources,
                mapping_versions={text: versions.get(text) for text in usages if text},
                expires=now + READ_SECONDS)


def _parts(scan, symbols, unreadable):
    """この 1 枚のコードを片にする。手帳か処方箋かは中身の形式で見分け、どちらでもないコードは中身を見ずに数える。

    QR の構造的連接の片は形式に関わらず組がそろうまで持ち、一部だけを 1 つのデータとして読まない。同じ片の撮り直しは
    持ち直さない。読めない手帳の片は数えて捨てる。"""
    ignored = 0
    photo = next(_ORDER)
    captured = {}
    for raw, append in symbols:
        try:
            piece = jahis.piece(raw, append)
        except jahis.JahisError:
            unreadable += 1
            continue
        if piece is None and not techo.is_techo(raw):
            ignored += 1
            continue
        if piece is not None:
            if piece.total > 1:
                captured.setdefault(("qr", piece.parity, piece.total), set()).add(piece)
            if piece not in scan.pieces:
                _hold(scan, scan.pieces, replace(piece, photo=photo))
            continue
        try:
            part = techo.read_part(raw)
        except techo.TechoError:
            unreadable += 1
            continue
        if part.split:
            captured.setdefault(("techo", *part.split[:2]), set()).add(part)
        if all(held.digest != part.digest for held in scan.parts):
            _hold(scan, scan.parts, replace(part, photos=frozenset({photo})))
    # 先に一部を撮っていても、撮り直した写真だけで組がそろえば別撮影の片には頼らない。
    complete = {p for (_, _, total), group in captured.items() if len(group) == total for p in group}
    if complete:
        scan.pieces[:] = [replace(p, photo=photo) if p in complete else p for p in scan.pieces]
        scan.parts[:] = [replace(p, photos=frozenset({photo})) if p in complete else p for p in scan.parts]
    return ignored, unreadable


def _hold(scan, held, item):
    if len(scan.parts) + len(scan.pieces) >= MAX_PARTS:
        raise ContractError("scan_limit")
    held.append(item)


def _documents(scan, unreadable):
    """（読み終えたデータ, 足りない片の数の並び, 読めなかった数）。

    QR の構造的連接でそろった組は ``pharmacy_jahis.assemble`` で順につなぎ、手帳なら手帳の片として、処方箋なら
    処方箋として読む。食い違った組の片は捨てて撮り直せるようにする。すべてそろったら、読めたかどうかに関わらず
    そろった組の片を捨てる（読めなかった片を次の撮影で数え直さない）。先頭をまだ撮っていない連接の片は残す。"""
    collected = jahis.collect(scan.pieces)
    rx_groups = []
    for members in collected["documents"]:
        if jahis.identify(next(part for part in members if part.index == 0).raw) != "techo":
            rx_groups.append(members)
            continue
        scan.pieces[:] = [part for part in scan.pieces if part not in members]
        try:
            part = techo.read_part(jahis.assemble(members), limit=techo.MAX_TEXT_BYTES)
        except jahis.JahisError:
            unreadable += 1
            continue
        if all(held.digest != part.digest for held in scan.parts):
            scan.parts.append(replace(part, photos=frozenset(p.photo for p in members)))
    assembled = techo.assemble(scan.parts)
    if assembled["rejected"]:
        rejected, too_large = set(assembled["rejected_ids"]), set(assembled["rejected_digests"])
        scan.parts[:] = [part for part in scan.parts
                         if not ((part.split and part.split[0] in rejected) or part.digest in too_large)]
        unreadable += assembled["rejected"]
    missing = [*assembled["missing"].values(), *collected["missing"].values()]
    if missing:
        return [], missing, unreadable
    parsed = []
    for document in assembled["documents"]:
        try:
            parsed.append({**techo.parse(document), "photo_count": len(document.photos)})
        except techo.TechoError:
            unreadable += 1
    for members in rx_groups:
        try:
            item = paper.parse_rx(members)
        except jahis.JahisError:
            # 食い違った組（同じ番号で中身が違う・パリティが合わない）は数えて捨てる。
            unreadable += 1
            continue
        if all(other["digest"] != item["digest"] for other in parsed):
            parsed.append({**item, "photo_count": len({p.photo for p in members})})
    scan.parts.clear()
    done = [part for members in rx_groups for part in members]
    scan.pieces[:] = [part for part in scan.pieces if part not in done]
    return parsed, [], unreadable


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
    blocked = next((item["blocked"] for item in built if item["blocked"]), None)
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
        ignored, unreadable = _parts(held, symbols, unreadable)
        parsed, missing, unreadable = _documents(held, unreadable)
        result = {"scan_id": scan_id, "missing": missing, "ignored": ignored, "unreadable": unreadable,
                  "blocked": None, "patient": None, "mismatch": [], "drafts": []}
        if missing or not parsed:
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
            can_remember = scope is None and pharmacy_staff.can_edit_master(db, actor)
            code = homecare_settings.value(db, registry, SETTING_CODE)
            mappings = read_mappings.applicable(db, texts)
            versions = read_mappings.versions(db, texts)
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
        if result["blocked"] is None:
            now = store.now()
            for item, outcome in zip(parsed, built):
                for index, draft in enumerate(outcome["drafts"]):
                    key = read_key(item["digest"], index)
                    if draft["record"] is None or key in registered:
                        # 同じコードの同じ処方は 1 度だけ登録できる。別の患者の登録の番号は見せない。
                        done = registered.get(key)
                        drafts.append({"read_id": None, "record": None, "dispensed_on": None, "checks": [],
                                       "blocked": draft["blocked"] or "already_registered",
                                       "duplicate": done["shown"] if done and done["patient_id"] == patient_id
                                       else None, "voided_before": False, "can_remember": False})
                        continue
                    # パリティが合っても、別の紙の片が混じっていないとは限らない。
                    if item["photo_count"] > 1:
                        draft["checks"].append({"kind": "same_paper", "count": item["photo_count"]})
                    reads.append(_read_of(scan_id, held, item, index, draft, patient, code, versions, now))
                    # 用法の対応は事業所全体の表なので、患者を絞った起動では覚えさせない（一覧・解除と同じ）。
                    drafts.append({"read_id": None, "record": draft["record"], "dispensed_on": draft["dispensed_on"],
                                   "checks": draft["checks"], "blocked": None, "duplicate": duplicates[key],
                                   "voided_before": key in voided, "can_remember": can_remember})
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


def _confirmed(checks):
    if not isinstance(checks, list) or len(checks) > _MAX_CHECKS:
        raise InvalidFields(["read"])
    keys = set()
    for check in checks:
        if not isinstance(check, dict) or not isinstance(check.get("kind"), str) or len(check["kind"]) > 40:
            raise InvalidFields(["read"])
        if ("line" in check and "rp" in check) or any(
                type(check[scope]) is not int for scope in ("line", "rp") if scope in check):
            raise InvalidFields(["read"])
        keys.add(_check_key(check))
    return keys


def _rows(held, lines, row_ids, excluded):
    """明細と下書きの対応: 下書きの明細はどれも 1 度ずつ、いまの明細に使うか、意図して外す。"""
    count = len(held.line_rps)
    if (not isinstance(lines, list) or not isinstance(row_ids, list) or len(row_ids) != len(lines)
            or not all(item is None or type(item) is int for item in row_ids) or not _int_list(excluded, count)):
        raise InvalidFields(["read"])
    used = [item for item in row_ids if item is not None]
    if Counter(used + excluded) != Counter(range(1, count + 1)):
        raise ContractError("read_rows")
    return used


def _remembered(held, lines, row_ids, remember):
    """覚える用法:（読んだ用法の文字, 選んだ正式なコード, 確かめた時の対応の版）。読んだ文字ごとに 1 件。

    原文指定・用法の文字が無い RP・明細を全部外した RP は覚えない。同じ RP の明細で選んだ用法が違えば止める。
    同じ文字の RP を複数覚えるとき、選んだ用法が同じなら 1 件にまとめ、違えば ``read_remember_conflict``。"""
    if not _int_list(remember, len(held.usages)) or len(set(remember)) != len(remember):
        raise InvalidFields(["read"])
    chosen = {}
    for rp_no in sorted(remember):
        if not 1 <= rp_no <= len(held.usages):
            raise InvalidFields(["read"])
        text = held.usages[rp_no - 1]
        codes = set()
        for index, (line, source) in enumerate(zip(lines, row_ids), 1):
            if source is None or held.line_rps[source - 1] != rp_no:
                continue
            direction = line.get("direction") if isinstance(line, dict) else None
            code = direction.get("code", "") if isinstance(direction, dict) else None
            if not isinstance(code, str):
                raise InvalidFields([f"lines.{index}.direction"])
            codes.add(code)
        if len(codes) > 1:
            raise InvalidFields(["read"])
        code = next(iter(codes), "")
        if not codes or not code or code == master.DUMMY_CODE or not read_mappings.valid_source(text):
            continue
        if chosen.setdefault(text, code) != code:
            raise ContractError("read_remember_conflict")
    return [(text, code, held.mapping_versions.get(text)) for text, code in chosen.items()]


def verify(db, registry, read, values, *, staff_id, allowed, store=None):
    """登録・確認の ``read`` を、撮った時の条件と照らす。何も消さない（直して送り直せる）。

    戻り値は {``id``, ``terms``（確認の digest に入れる値）, ``dispensed_on``, ``read_key``, ``remember``,
    ``edition``}。撮った職員・患者・起動の範囲でなければ、または期限が切れていれば ``scan_expired``。
    人が確かめていない項目があれば ``read_unconfirmed``、下書きの明細の使い方が合わなければ ``read_rows``。
    撮った後に患者の台帳・設定・用法マスタの版が変われば ``version_conflict``。"""
    store = STORE if store is None else store
    if not isinstance(read, dict) or set(read) - _READ_KEYS or not isinstance(values, dict):
        raise InvalidFields(["read"])
    scope = None if allowed is None else frozenset(allowed)
    if scope is not None and read.get("remember"):
        raise ValueError("project_not_allowed")  # 事業所全体の用法の対応は、患者を絞った起動では書かない
    held = store.read(token(read.get("id")), staff_id=staff_id, patient_id=values.get("patient_id"), allowed=scope)
    patient = gate(db, registry, actor=staff_id, patient_id=held.patient_id)
    if read.get("remember"):
        pharmacy_staff.require_master_editor(db, staff_id)
    if (patient["version"] != held.patient_version or master.EDITION != held.edition
            or homecare_settings.value(db, registry, SETTING_CODE) != held.institution_code):
        raise Conflict("version_conflict")
    lines, row_ids = values.get("lines"), read.get("row_ids")
    excluded = read.get("excluded", [])
    used = _rows(held, lines, row_ids, excluded)
    # 外した行と、全行を外した剤の確認は求めない。処方全体の指示は常に残す。
    active = {"line": set(used), "rp": {held.line_rps[n - 1] for n in used}, "": {0}}
    required = {key for key in held.checks if key[2] in active[key[1]]}
    if required - _confirmed(read.get("checks", [])):
        raise ContractError("read_unconfirmed")
    for index, (line, source) in enumerate(zip(lines, row_ids), 1):
        # 下書きから来た薬は、選んだ時の証跡（selection_digest）で登録の時の品目と照らす。
        if (source is not None and isinstance(line, dict) and line.get("code_system") == "mhlw_medicine"
                and "selection_digest" not in line):
            raise InvalidFields([f"lines.{index}.selection_digest"])
    remember = _remembered(held, lines, row_ids, read.get("remember", []))
    terms = {"checks": sorted(list(key) for key in required), "row_ids": row_ids,
             "excluded": sorted(excluded), "remember": [[text, code] for text, code, _ in remember],
             "dispensed_on": held.dispensed_on,
             # 同じ確認の内容でも、別の初期値（別のコード・処方）の確認として使い回させない。
             "read_key": held.read_key}
    return {"id": read["id"], "terms": terms, "dispensed_on": held.dispensed_on, "read_key": held.read_key,
            "remember": remember, "edition": held.edition}


def consume(read_id, *, store=None):
    """登録が確定した後に、その初期値の条件を捨てる。"""
    (STORE if store is None else store).consume(read_id)


def discard(body, *, staff_id, store=None):
    """``prescription.scan-discard``: 片と、その撮影から出した初期値の条件を捨てる。何度呼んでもよい。"""
    if staff_id is not None:
        (STORE if store is None else store).discard(token(body.get("scan_id")), staff_id=staff_id)
    return {"ok": True}
