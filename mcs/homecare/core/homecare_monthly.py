"""月の訪問の実績を確かめる読取り: 予定と実施の突合・個人宅と施設の別・一覧と集計（#661）。

個人宅と施設の区分は一次資料の確かめが決まるまで台帳の施設の結びつき（#562）による「台帳の区分」。
点数の計算と算定の可否の判定はしない。確かめ終えた月に印を付け、あとから変わった訪問を出す。"""
import datetime
import hashlib
import re
import time

import homecare_contacts as contacts
import homecare_records as records
import homecare_store as store
import homecare_visits as visits
from mcs_util import payload_hash

_FINGERPRINT = re.compile(r"[0-9a-f]{24}")
# What a confirmation of the month covers. Not the version: recording a payment or a claim also raises it.
_CONFIRMED = ("visit_id", "patient_id", "visit_date", "kind", "status", "staff_id", "start_time",
              *visits.ACTUAL_FIELDS, "note")


def _fingerprint(care):
    return payload_hash([[row[field] for field in _CONFIRMED]
                         for row in sorted(care, key=lambda row: row["visit_id"])])[:24]


def _legacy_fingerprint(rows):
    """The form marks were saved in up to v1.5.1: every row, errands included, by version."""
    return hashlib.sha256(
        ";;".join(f"{row['visit_id']}|{row['status']}|{row['version']}" for row in rows).encode()).hexdigest()[:24]


def review(db, registry, year_month):
    """One month's visits: per-patient rows, anomalies first, the tallies, and home/facility split.

    All fact, no billing judgment. Counts cover care visits; the checks and each patient's list keep errands too."""
    start, end = records.month_bounds(year_month)
    rows = [visits.visit_row(row) for row in db.execute(
        "SELECT v.*,p.name AS patient_name,s.name AS staff_name FROM visits v "
        "JOIN patients p USING(patient_id) LEFT JOIN staff s ON s.staff_id=v.staff_id "
        "WHERE v.visit_date>=? AND v.visit_date<=? ORDER BY v.visit_date,v.start_time IS NULL,v.start_time",
        (start, end))]
    care = [row for row in rows if not visits.is_errand(row["kind"])]
    done = [row for row in care if row["status"] == "done"]
    today = visits.site_today()

    anomalies = []
    for row in rows:
        if row["status"] == "planned" and row["visit_date"] < today:
            anomalies.append({"code": "still_planned", "visit_id": row["visit_id"], "date": row["visit_date"],
                              "patient_id": row["patient_id"]})
        if row["status"] == "planned" and row["staff_id"] is None:
            anomalies.append({"code": "unassigned", "visit_id": row["visit_id"], "date": row["visit_date"],
                              "patient_id": row["patient_id"]})
    seen = {}
    flagged_first = set()
    for row in rows:
        if row["status"] == "cancelled":
            continue
        key = (row["patient_id"], row["visit_date"], row["kind"])
        if key in seen:
            if key not in flagged_first:
                first = seen[key]
                anomalies.append({"code": "same_day_overlap", "visit_id": first["visit_id"],
                                  "date": first["visit_date"], "patient_id": first["patient_id"]})
                flagged_first.add(key)
            anomalies.append({"code": "same_day_overlap", "visit_id": row["visit_id"], "date": row["visit_date"],
                              "patient_id": row["patient_id"]})
        else:
            seen[key] = row

    told = contacts.visit_contacts(db, [row["visit_id"] for row in rows])
    patients = {}
    tasks = dict.fromkeys(visits.STATUSES, 0)
    for row in rows:
        entry = patients.setdefault(row["patient_id"], {"patient_id": row["patient_id"], "name": row["patient_name"],
                                                        "planned": 0, "done": 0, "cancelled": 0, "visits": []})
        if visits.is_errand(row["kind"]):
            tasks[row["status"]] += 1
        entry["visits"].append({"visit_id": row["visit_id"], "date": row["visit_date"], "status": row["status"],
                                "kind": registry.visit_kind_label(row["kind"]),
                                "staff": row["staff_name"] or "未定", "staff_id": row["staff_id"],
                                "start_time": row["start_time"], "purposes": row["purposes"],
                                "contact_recorded": told[row["visit_id"]]["recorded"],
                                "contact_required": told[row["visit_id"]]["state"] != "not_required",
                                **{field: row[field] for field in visits.ACTUAL_FIELDS}})
    for row in care:
        patients[row["patient_id"]][row["status"]] += 1

    staff_counts, staff_names = {}, {}
    by_week, by_kind = {}, {}
    for row in done:
        staff_key = row["staff_id"]
        staff_counts[staff_key] = staff_counts.get(staff_key, 0) + 1
        staff_names[staff_key] = row["staff_name"] or "未定"
        day = datetime.date.fromisoformat(row["visit_date"])
        week = records.week_start(day)
        by_week[week] = by_week.get(week, 0) + 1
        kind_label = registry.visit_kind_label(row["kind"])
        by_kind[kind_label] = by_kind.get(kind_label, 0) + 1
    name_freq = {}
    for sid, name in staff_names.items():
        if sid is not None:
            name_freq[name] = name_freq.get(name, 0) + 1
    unassigned_name = staff_names.get(None)
    by_staff = {}
    by_staff_detail = []
    for sid, count in sorted(staff_counts.items(), key=lambda item: (item[0] is None, staff_names[item[0]], item[0] or 0)):
        name = staff_names[sid]
        duplicated = name_freq.get(name, 0) > 1 or (sid is not None and name == unassigned_name)
        label = f"{name}（職員ID {sid}）" if sid is not None and duplicated else name
        if label in by_staff:
            label = f"{name}（職員ID {sid}）" if sid is not None else f"{name}（未割当）"
            base = label
            suffix = 2
            while label in by_staff:
                label = f"{base}（{suffix}）"
                suffix += 1
        by_staff[label] = count
        by_staff_detail.append({"staff_id": sid, "name": name, "count": count})

    # 個人宅と施設の別は台帳の施設の結びつきによる「台帳の区分」(#559 の確かめまで)
    stays = {}
    for stay in db.execute("SELECT patient_id,started_on,coalesce(ended_on,'9999-12-31') AS ended_on "
                           "FROM patient_residencies WHERE started_on<=? AND coalesce(ended_on,'9999-12-31')>=?",
                           (end, start)):
        stays.setdefault(stay["patient_id"], []).append((stay["started_on"], stay["ended_on"]))
    home, facility = 0, 0
    for row in done:
        if any(first <= row["visit_date"] <= last for first, last in stays.get(row["patient_id"], ())):
            facility += 1
        else:
            home += 1

    fingerprint = _fingerprint(care)
    mark = db.execute("SELECT hash,created_at FROM monthly_review_marks WHERE month=?", (year_month,)).fetchone()
    reviewed = bool(mark and mark["hash"] in (fingerprint, _legacy_fingerprint(rows)))
    report = {"month": year_month, "patients": sorted(patients.values(), key=lambda entry: (entry["name"], entry["patient_id"])),
            "anomalies": anomalies,
            "tallies": {"by_staff": by_staff, "by_staff_detail": by_staff_detail, "by_week": by_week, "by_kind": by_kind,
                        "tasks": tasks},
            "ledger_split": {"home": home, "facility": facility, "note": "台帳の区分"},
            "hash": fingerprint,
            "reviewed": reviewed,
            "changed_since_review": bool(mark and not reviewed),
            "last_review_at": mark["created_at"] if mark else None}
    report["revision"] = payload_hash(report)
    return report


def mark_reviewed(db, year_month, fingerprint, *, actor):
    """Mark the month as reviewed at the fingerprint the reviewer saw."""
    records.require_actor(db, actor)
    bad = [field for field, ok in (("month", records.calendar_month(year_month)),
                                   ("hash", isinstance(fingerprint, str) and _FINGERPRINT.fullmatch(fingerprint)))
           if not ok]
    if bad:
        raise records.InvalidFields(bad)
    db.execute(
        "INSERT INTO monthly_review_marks(month,hash,actor,created_at) VALUES(?,?,?,?) "
        "ON CONFLICT(month) DO UPDATE SET hash=excluded.hash,actor=excluded.actor,created_at=excluded.created_at",
        (year_month, fingerprint, actor, time.time()))
    store.audit(db, actor, "monthly.review", 0, None, {"month": year_month})
