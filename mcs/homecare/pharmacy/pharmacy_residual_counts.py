"""残薬の実測区間・確認範囲・現物移動を患者単位で照合する。登録順は計数順に使わない。"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
import math
import sys
from typing import NamedTuple

from homecare_records import InvalidFields, clock_time
from homecare_store import Conflict
from mcs_values import payload_hash
from pharmacy_read_draft import drug_name_key
from pharmacy_receipts import local_minute


def _window(row):
    """実測時刻がなければ訪問中のどの時点もあり得る。予定時刻・報告の提供日時は使わない。"""
    day = row["visit_date"]
    if not day:
        return None, None
    done = row["visit_status"] == "done"
    start, end = row["actual_start_time"], row["actual_end_time"]
    last = day
    if done and row["actual_end_next_day"]:
        if day == "9999-12-31":
            return None, None
        last = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    return (day + "T" + (start if done and clock_time(start) else "00:00"),
            last + "T" + (end if done and clock_time(end) else "23:59"))


def _times(row):
    first, last = _window(row)
    stamp = row["counted_at"]
    if stamp is None:
        return first, last, False
    if not local_minute(stamp) or row["visit_id"] and not (first and first <= stamp <= last):
        return None, None, True
    return stamp, stamp, False


def validate_time(db, visit, stamp):
    if stamp is None:
        return
    if not local_minute(stamp):
        raise InvalidFields(["counted_at"])
    if visit:
        row = db.execute("""SELECT visit_date,status AS visit_status,actual_start_time,actual_end_time,
                            actual_end_next_day FROM visits WHERE visit_id=?""", (visit,)).fetchone()
        first, last = _window(row)
        if not first or not first <= stamp <= last:
            raise InvalidFields(["counted_at"])


def _comparable_codes(left, right):
    return bool(left["drug_code"] and right["drug_code"] and left["code_system"] == right["code_system"])


def _same_product(left, right):
    """同じ体系の別コードは別製品。名称一致は重複の可能性を示すだけで数量の換算には使わない。"""
    if _comparable_codes(left, right):
        return left["drug_code"] == right["drug_code"]
    return drug_name_key(left["drug_name"]) == drug_name_key(right["drug_name"])


def check_duplicate(db, row, key):
    if row["visit_id"] is None:
        return
    peers = db.execute("""SELECT item_key,version,drug_name,code_system,drug_code FROM pharmacy_residual_items
                          WHERE patient_id=? AND visit_id=? AND stock_ref=? AND removed=0 AND item_key<>?
                          ORDER BY item_key""",
                       (row["patient_id"], row["visit_id"], row["stock_ref"], key))
    candidates = [(other["item_key"], other["version"]) for other in peers if _same_product(row, other)]
    if candidates:
        # Only ledger references leave the transaction. The reader must check scope and edition again.
        conflict = Conflict("residual_duplicate")
        conflict.residual_candidates = candidates
        raise conflict


def visits(db, patient):
    """全体の回答。下書きと確定報告を区別し、自由文を薬ごとの数量に変換しない。"""
    return [dict(r) for r in db.execute("""
        WITH evidence AS (SELECT v.visit_id, v.visit_date, v.status, v.version AS visit_version, 'unknown' AS scope,
               v.actual_start_time,v.actual_end_time,v.actual_end_next_day,
               c.state, c.version AS check_version, c.actor_staff_id, c.updated_at AS checked_at,
               r.record_id, r.version AS record_version, r.confirmed_by, r.confirmed_at, r.status AS record_status,
               r.leftover_none, r.leftover<>'' AS has_report, r.updated_at AS recorded_at,
               CASE WHEN r.status='confirmed' THEN (
                   SELECT max(old.revision_id) FROM pharmacy_visit_record_revisions old
                   WHERE old.record_id=r.record_id AND CASE WHEN json_valid(old.snapshot_json) THEN
                       json_extract(old.snapshot_json,'$.leftover_none') IS NOT r.leftover_none
                       OR (json_extract(old.snapshot_json,'$.leftover')<>'') IS NOT (r.leftover<>'') END
               ) END AS last_changed_report
        FROM visits v LEFT JOIN pharmacy_residual_checks c USING(patient_id,visit_id)
        LEFT JOIN pharmacy_visit_records r USING(patient_id,visit_id)
        WHERE v.patient_id=?)
        SELECT * FROM evidence WHERE state IS NOT NULL OR leftover_none OR has_report OR last_changed_report IS NOT NULL
        ORDER BY visit_id""", (patient,))]


class _Declaration(NamedTuple):
    visit_id: int
    start: str | None
    end: str | None
    status: str
    state: str | None
    version: int | None
    none: bool
    reported: bool
    corrected: int | None
    reason: str | None


def _declarations(db, patient):
    for visit in visits(db, patient):
        confirmed = visit["record_status"] == "confirmed"
        none = confirmed and visit["leftover_none"]
        reported = confirmed and visit["has_report"]
        state = visit["state"]
        if not (state or none or reported or visit["last_changed_report"]):
            continue
        start, end = _window(dict(visit, visit_status=visit["status"]))
        if none and (state == "unchecked" or reported) or reported and state == "none":
            reason = "declaration_conflict"
        elif state == "none" or none:
            reason = "declared_none"
        elif state == "unchecked":
            reason = "unchecked"
        else:
            reason = None
        yield _Declaration(visit["visit_id"], start, end, visit["status"], state, visit["check_version"],
                           bool(none), bool(reported), visit["last_changed_report"], reason)


def _before(end, start):
    return bool(end and start and end < start)


def _precise(value):
    return (type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 9999
            and len(Decimal(str(value)).as_tuple().digits) <= sys.float_info.dig)


def balance(quantity, amounts):
    """REAL に戻すと端数の消える差引・負数・旧記録の精度不足は使用不可。"""
    if not all(_precise(n) for n in (quantity, *amounts)):
        return None
    value = Fraction(str(quantity)) - sum(Fraction(str(n)) for n in amounts)
    result = float(value)
    return result if _precise(result) and Fraction(str(result)) == value else None


def remaining(row, uses):
    active = [u["used_quantity"] for u in uses if u["cancelled_at"] is None]
    result = balance(row["quantity"], [row["taken_quantity"] or 0, *active])
    return None if result is None else Decimal(str(result))


def _movements(row):
    if row["taken_at"]:
        yield "taken", row["taken_at"], row["taken_quantity"]
    for use in row["uses"]:
        if use["cancelled_at"] is None:
            yield "used", use["used_at"], use["used_quantity"]


def _movement_effect(row, other, reasons):
    """別の実測に紐付いた移動のみ。実測前の移動は実測に含まれ、同時・不明は要確認。"""
    for kind, stamp, amount in _movements(other):
        if local_minute(stamp) and _before(stamp, row["first"]):
            continue
        if not local_minute(stamp) or not _before(row["last"], stamp):
            reasons.add("movement_order")
        elif row["unit"] != other["unit"]:
            reasons.add("movement_unit")
        elif not row["drug_code"] or (row["code_system"], row["drug_code"]) != (
                other["code_system"], other["drug_code"]):
            reasons.add("stock_unknown")
        else:
            yield kind, amount


def _compare(row, other, reasons):
    """確定した後続記録を返す。取消後も実際に動いた数量は別に照合する。"""
    if other["visit_status"] == "cancelled" and not any(_movements(other)):
        return None
    if row["visit_id"] and row["visit_id"] == other["visit_id"]:
        reasons.add("stock_unknown")
        return None
    if (not row["stock_ref"] and row["storage"] and other["storage"] and row["storage"] != other["storage"]):
        reasons.add("stock_unknown")
    if _before(other["last"], row["first"]):
        return None
    if _before(row["last"], other["first"]):
        if other["quantity"] is None and row["quantity"] is not None:
            reasons.add("count_missing")
            return None
        reasons.add("recounted")
        return other
    reasons.add("count_order")
    return None


def _stock_groups(rows):
    """名称だけの記録→コード補完→改名もたどる。連結は照合対象を示し、同一製品の確定には使わない。"""
    by_code = defaultdict(list)
    by_name = defaultdict(list)
    for key, row in rows.items():
        if row["drug_code"]:
            by_code[row["stock_ref"], row["code_system"], row["drug_code"]].append(key)
        by_name[row["stock_ref"], drug_name_key(row["drug_name"])].append(key)

    # 同じ体系で全件にコードがあれば名称では結ばない。未入力か他体系があればそれが共通の候補になる。
    links = defaultdict(list)

    def connect(keys):
        for left, right in pairwise(keys):
            links[left].append(right)
            links[right].append(left)

    for keys in by_name.values():
        systems = {rows[k]["code_system"] for k in keys}
        if "" in systems or len(systems) > 1:
            connect(keys)
    for keys in by_code.values():
        connect(keys)

    groups = {}
    for key in rows:
        if key in groups:
            continue
        pending = [key]
        found = set()
        while pending:
            current = pending.pop()
            if current in found:
                continue
            found.add(current)
            pending.extend(links[current])
        group = sorted(found)
        for member in group:
            groups[member] = group
    return groups


class Counts:
    """ページの外も含めた比較用の最小項目を一括取得。個別の処方・備考・監査履歴は展開しない。"""

    def __init__(self, db, patient):
        self.rows = {}
        self.checks = list(_declarations(db, patient))
        for entry in db.execute("""
                SELECT i.item_key,i.patient_id,i.visit_id,i.stock_ref,i.counted_at,i.storage,
                       i.drug_name,i.code_system,i.drug_code,i.unit,i.quantity,i.reuse,i.removed,
                       i.taken_at,i.taken_quantity,i.disposition,i.version,
                       v.visit_date,v.status AS visit_status,v.actual_start_time,v.actual_end_time,v.actual_end_next_day
                FROM pharmacy_residual_items i LEFT JOIN visits v USING(patient_id,visit_id)
                WHERE i.patient_id=? ORDER BY i.item_key""", (patient,)):
            row = dict(entry)
            key = row["item_key"]
            row["first"], row["last"], row["invalid_time"] = _times(row)
            row["uses"] = []
            self.rows[key] = row
        self.groups = _stock_groups(self.rows)
        for use in db.execute("""SELECT item_key,use_id,version,used_at,used_quantity,cancelled_at
                                 FROM pharmacy_residual_uses WHERE patient_id=? ORDER BY use_id""", (patient,)):
            if use["item_key"] in self.rows:
                self.rows[use["item_key"]]["uses"].append(dict(use))

    def related(self, row):
        key = row["item_key"]
        # 同名のコード未入力行が両製品の候補でも、確定した別製品同士を再計数として扱わない。
        candidates = (self.rows[k] for k in self.groups[key] if k != key)
        return [r for r in candidates if not _comparable_codes(row, r) or row["drug_code"] == r["drug_code"]]

    def review(self, key):
        row = self.rows[key]
        reasons = set()
        if row["invalid_time"]:
            reasons.add("count_time")
        related = self.related(row)
        current = [other for other in related if not other["removed"]]
        later = [next_row for other in current if (next_row := _compare(row, other, reasons))]
        later.sort(key=lambda r: r["first"], reverse=True)
        recounted = later[0]["first"][:10] if later else None
        later_counts = [{k: r[k] for k in ("item_key", "visit_id", "visit_date", "counted_at")}
                        for r in later if r["visit_status"] != "cancelled"]
        checks = [c for c in self.checks if not _before(c.end, row["first"])]
        review_visits = []
        for check in checks:
            if check.status == "cancelled" or not check.reason:
                continue
            if check.visit_id != row["visit_id"] or check.reason != "unchecked":
                reasons.add(check.reason)
                review_visits.append(dict(visit_id=check.visit_id, visit_date=check.start and check.start[:10],
                                          reason=check.reason))
        used = [u["used_quantity"] for u in row["uses"] if u["cancelled_at"] is None]
        own = [row["taken_quantity"] or 0, *used]
        moved = [movement for other in current for movement in _movement_effect(row, other, reasons)]
        taken_elsewhere = [v for kind, v in moved if kind == "taken"]
        used_elsewhere = [v for kind, v in moved if kind == "used"]
        remaining = balance(row["quantity"], own)
        available = balance(row["quantity"], own + taken_elsewhere + used_elsewhere)
        if row["quantity"] is not None and available is None:
            reasons.add("check_balance")
        if reasons or row["removed"] or row["visit_status"] == "cancelled" or row["taken_at"] or not row["reuse"]:
            available = None
        # A note edit is not a recount. Include cancellations even when they restore the same arithmetic balance.
        basis = [{k: v for k, v in r.items() if k != "version"} for r in (row, *related)]
        return dict(recounted_on=recounted, later_counts=later_counts, remaining=remaining, available_quantity=available,
                    counted_from=row["first"], counted_until=row["last"], count_reasons=sorted(reasons),
                    used_quantity=float(sum(Decimal(str(v)) for v in used)),
                    related_taken_quantity=float(sum(Decimal(str(v)) for v in taken_elsewhere)),
                    related_used_quantity=float(sum(Decimal(str(v)) for v in used_elsewhere)),
                    related_item_keys=[r["item_key"] for r in current], review_visits=review_visits,
                    related_visit_ids=sorted({c.visit_id for c in checks} | {r["visit_id"] for r in current if r["visit_id"]}),
                    count_revision=payload_hash([basis, checks]))

    def attach(self, rows):
        for row in rows:
            row.update(self.review(row["item_key"]))

    def check_take(self, key, fields):
        """過去の明細への持帰りも、その時点より前の各実測から一度だけ引けることを確かめる。"""
        source = self.rows[key]
        stamp = fields["taken_at"]
        if _before(stamp, source["first"]):
            raise InvalidFields(["taken_at"])
        # 持帰り後の再計数とそこからの使用には、過去の持帰りが既に反映されている。
        peers = [r for r in self.related(source) if not r["removed"] and not _before(stamp, r["first"])]
        for row in [source, *peers]:
            if row is not source and row["visit_status"] == "cancelled":
                continue
            if row is not source and not _before(row["last"], stamp):
                raise Conflict("residual_recounted")
            if any(r["visit_status"] != "cancelled" and _before(row["last"], r["first"])
                   and _before(r["last"], stamp) for r in (source, *peers)):
                continue
            if row["unit"] != source["unit"] or row["quantity"] is None:
                raise Conflict("residual_recounted")
            reasons = set()
            amounts = [amount for _, _, amount in _movements(row)]
            for other in (source, *peers):
                if row is not other:
                    amounts.extend(v for _, v in _movement_effect(row, other, reasons))
            if reasons or balance(row["quantity"], [*amounts, fields["taken_quantity"]]) is None:
                raise Conflict("residual_recounted")
