"""単一建物の人数の見える化（#577）。

建物（施設）ごとに、その月に対象の種類の訪問を予定・実施した入居者の数を出す。予定と実施を分け、
患者の重複を除く。対象の訪問の種類はモジュールが宣言し、配薬のみの訪問は数えない。
区分（1人・2〜9人・10人以上）と境目までの人数を示すが、算定できるかどうかは断定しない——
点数の算定はレセコンと人の判断。数え方の特例は原文の確認できたものだけが設定に入る。"""
from __future__ import annotations

TIERS = ((1, "1人"), (2, "2〜9人"), (10, "10人以上"))


def counted_kinds(registry):
    """対象の訪問の種類。モジュールが宣言するものだけ。宣言がなければ何も数えない。"""
    kinds = []
    for module in getattr(registry, "modules", []):
        declare = getattr(module.api, "building_count_kinds", None)
        if declare is not None:
            kinds.extend(declare())
    return tuple(dict.fromkeys(kinds))


def tier_of(count):
    if count >= 10:
        return "10人以上", 0
    if count >= 2:
        return "2〜9人", 10 - count
    if count == 1:
        return "1人", 1
    return "0人", 1


def _month_bounds(month):
    year, mon = (int(part) for part in month.split("-"))
    first = f"{year:04d}-{mon:02d}-01"
    if mon == 12:
        nxt = f"{year + 1:04d}-01-01"
    else:
        nxt = f"{year:04d}-{mon + 1:02d}-01"
    return first, nxt


def _prev_month(month):
    year, mon = (int(part) for part in month.split("-"))
    if mon == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{mon - 1:02d}"


def building_counts(db, registry, month):
    """施設ごとの、その月に訪問を予定・実施した入居者の数。

    入居は台帳の入居の期間（patient_residencies）が月と重なる患者。対象はモジュールが宣言した
    種類の訪問で、取消は除く。予定（まだ終わっていない）と実施を分ける。"""
    kinds = counted_kinds(registry)
    first, nxt = _month_bounds(month)
    marks = ",".join("?" for _ in kinds) or "NULL"
    rows = db.execute(
        "SELECT v.visit_id, v.patient_id, v.visit_date, v.kind, v.status FROM visits v"
        " WHERE v.visit_date >= ? AND v.visit_date < ? AND v.status != 'cancelled'"
        + (f" AND v.kind IN ({marks})" if kinds else " AND 0"),
        (first, nxt, *kinds)).fetchall() if kinds else []
    residencies = db.execute(
        "SELECT patient_id, facility_id, unit_id, started_on, ended_on FROM patient_residencies"
        " WHERE started_on < ? AND (ended_on IS NULL OR ended_on >= ?)", (nxt, first)).fetchall()
    home = {}
    for row in residencies:
        home[row["patient_id"]] = {"facility_id": row["facility_id"], "unit_id": row["unit_id"],
                                   "started_on": row["started_on"], "ended_on": row["ended_on"]}
    per_facility = {}
    for row in rows:
        place = home.get(row["patient_id"])
        if place is None:
            continue  # 個人宅はこの画面の対象外（同居の扱いは未決定——断定しない）
        entry = per_facility.setdefault(place["facility_id"], {"planned": set(), "done": set()})
        if row["status"] in ("done",):
            entry["done"].add(row["patient_id"])
        else:
            entry["planned"].add(row["patient_id"])
    names = {row["facility_id"]: row["name"] for row in db.execute("SELECT facility_id, name FROM facilities")}
    items = []
    for facility_id, entry in sorted(per_facility.items()):
        patients = entry["planned"] | entry["done"]
        count = len(patients)
        tier, to_next = tier_of(count)
        items.append({"facility_id": facility_id, "name": names.get(facility_id, ""),
                      "residents": count, "planned": len(entry["planned"] - entry["done"]),
                      "done": len(entry["done"]), "tier": tier, "to_next_tier": to_next,
                      "patient_ids": sorted(patients)})
    changes = []
    for row in residencies:
        if first <= row["started_on"] < nxt:
            changes.append({"patient_id": row["patient_id"], "facility_id": row["facility_id"],
                            "kind": "入居", "on": row["started_on"]})
        if row["ended_on"] and first <= row["ended_on"] < nxt:
            changes.append({"patient_id": row["patient_id"], "facility_id": row["facility_id"],
                            "kind": "退去", "on": row["ended_on"]})
    return {"month": month, "items": items, "mid_month_changes": sorted(changes, key=lambda c: c["on"]),
            "kinds": list(kinds),
            "note": "区分の人数は参考の表示です。算定の可否はレセコンと人が確かめます。この画面は断定しません。",
            "previous": _compare(db, registry, month)}


def _compare(db, registry, month):
    """前月との違い（施設ごとの人数だけ）。"""
    prev = _prev_month(month)
    first, nxt = _month_bounds(prev)
    kinds = counted_kinds(registry)
    if not kinds:
        return {}
    marks = ",".join("?" for _ in kinds)
    rows = db.execute(
        f"SELECT DISTINCT v.patient_id FROM visits v WHERE v.visit_date >= ? AND v.visit_date < ?"
        f" AND v.status != 'cancelled' AND v.kind IN ({marks})", (first, nxt, *kinds)).fetchall()
    residencies = db.execute(
        "SELECT patient_id, facility_id FROM patient_residencies WHERE started_on < ?"
        " AND (ended_on IS NULL OR ended_on >= ?)", (nxt, first)).fetchall()
    home = {row["patient_id"]: row["facility_id"] for row in residencies}
    counts = {}
    for row in rows:
        facility = home.get(row["patient_id"])
        if facility is not None:
            counts[facility] = counts.get(facility, 0) + 1
    return counts
