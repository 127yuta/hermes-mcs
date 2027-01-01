"""外部で発行済みの指示書の版の管理（#2013）: 原本参照・有効期間・再発行を追記でたどる。

紙で発行済みの指示書を訪問診療側から追う。台帳は発行・確認・取消の出来事を追記するだけで、
版の状態は出来事を畳んで読む。事務の仮登録と医師の確認を分け、確認待ちの版を旧版の自動解決に
使わない。将来の更新版は現在有効な版を消さず、同時に有効な別種の指示は系列が別なので上書きしない。
有効期間の重なりは当人の確認対象として見せ、システムが解決しない。診療録の正本や自動発行・算定は扱わない。
"""
from __future__ import annotations

import datetime
import re
import time

import homecare_orders
import homecare_records as records
from homecare_records import qualifications, require_actor
from homecare_store import Conflict, audit

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
KINDS = {
    "clinic.nursing": "訪問看護指示書",
    "clinic.psychiatric": "精神科訪問看護指示書",
    "clinic.special": "特別訪問看護指示書",
    "clinic.infusion": "点滴注射指示書",
}
EVENT_LABELS = {"issue": "発行の登録", "confirm": "確認", "cancel": "取消"}


def _date(value):
    if type(value) is not str or not DATE.fullmatch(value):
        raise ValueError
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError
    return value


def _optional_date(value):
    if value in (None, ""):
        return ""
    return _date(value)


def _rows(db, series_id):
    return [dict(row) for row in db.execute(
        "SELECT * FROM clinic_instructions WHERE series_id=? ORDER BY row_id", (series_id,))]


def fold(rows, *, today=None):
    """畳んだ系列の状態: 版ごとの状態と、現行版・確認待ち・重なり。

    現行版は確認済みで取消されていない最新の版。確認待ちの版は現行版を押しのけない。
    """
    today = today or datetime.date.today().isoformat()
    versions = {}
    for row in rows:
        if row["event"] == "issue":
            versions[row["version_no"]] = {**row, "confirmed": False, "cancelled": "", "events": 1}
        elif row["event"] == "confirm" and row["version_no"] in versions:
            versions[row["version_no"]]["confirmed"] = True
        elif row["event"] == "cancel" and row["version_no"] in versions:
            versions[row["version_no"]]["cancelled"] = row["cancel_reason"] or "取消"
    out = []
    for version_no in sorted(versions):
        version = versions[version_no]
        out.append({**version, "status": status_of(version, today)})
    current = None
    for version in reversed(out):
        if version["confirmed"] and not version["cancelled"]:
            current = version
            break
    pending = [version for version in out if not version["confirmed"] and not version["cancelled"]]
    overlapping = []
    live = [v for v in out if v["confirmed"] and not v["cancelled"] and v["valid_from"] and v["valid_until"]]
    for first, second in zip(live, live[1:]):
        if first["valid_until"] >= second["valid_from"]:
            overlapping.append((first["version_no"], second["version_no"]))
    return {"versions": out, "current": current, "pending": pending, "overlapping": overlapping}


def status_of(version, today):
    """版の状態: 取消・差替え／未確認／開始前／有効／期限間近／期限切れ。期限不明は未確認。"""
    if version["cancelled"]:
        return "cancelled"
    if not version["confirmed"]:
        return "unconfirmed"
    if not version["valid_from"] or not version["valid_until"]:
        return "unconfirmed"
    if today < version["valid_from"]:
        return "before"
    standing = homecare_orders.standing(version["valid_until"], 14, today)
    if standing == "expired":
        return "expired"
    if standing == "soon":
        return "soon"
    return "valid"


def _clean(values):
    bad = []
    kind = values.get("kind")
    if kind not in KINDS:
        bad.append("kind")
    issuer = values.get("issuer_name") or ""
    if type(issuer) is not str or len(issuer) > 100:
        bad.append("issuer_name")
    source_ref = values.get("source_ref") or ""
    if type(source_ref) is not str or len(source_ref) > 200:
        bad.append("source_ref")
    dates = {}
    for key in ("issued_on", "valid_from", "valid_until"):
        try:
            dates[key] = _optional_date(values.get(key))
        except (ValueError, TypeError):
            bad.append(key)
    if not bad and dates["valid_from"] and dates["valid_until"]:
        problems = homecare_orders.period_problems(dates["valid_from"], dates["valid_until"])
        if problems:
            bad += problems
    if bad:
        raise records.InvalidFields(sorted(set(bad)))
    return {"kind": kind, "issuer_name": issuer.strip(), "source_ref": source_ref,
            "issued_on": dates["issued_on"], "valid_from": dates["valid_from"], "valid_until": dates["valid_until"]}


def register_tx(db, registry, values, *, actor):
    """発行の登録。系列が既存なら後継版で、入力のない項目は直前の版から引き継ぐ（再発行は変更分だけ）。

    ``expected_version`` は改訂の元にした版で、2端末の同時改訂では一方だけが進む。
    登録は常に未確認で、医師の確認は別の操作。再送は書込み要求の冪等で同じ結果に戻す。
    """
    if not db.in_transaction:
        raise RuntimeError("order write outside transaction")
    require_actor(db, actor)
    values = dict(values or {})
    patient_id = values.get("patient_id")
    if type(patient_id) is not int or not db.execute(
            "SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone():
        raise ValueError("not_found")
    series_id = values.get("series_id")
    now = time.time()
    if series_id is None:
        cleaned = _clean(values)
        series_id = (db.execute("SELECT COALESCE(MAX(series_id),0) FROM clinic_instructions").fetchone()[0] or 0) + 1
        version_no = 1
        supersedes = 0
    else:
        if type(series_id) is not int:
            raise records.InvalidFields(["series_id"])
        rows = _rows(db, series_id)
        if not rows:
            raise ValueError("not_found")
        state = fold(rows)
        issues = state["versions"]
        latest = issues[-1]
        expected = values.get("expected_version")
        if expected is not None and expected != latest["version_no"]:
            raise Conflict("version_conflict")
        inherited = {key: latest[key] for key in ("kind", "issuer_name", "source_ref", "issued_on",
                                                  "valid_from", "valid_until")}
        given = {key: values[key] for key in inherited if key in values}
        merged = {**inherited, **given}
        cleaned = _clean({**merged, "kind": merged["kind"] or given.get("kind")})
        version_no = latest["version_no"] + 1
        supersedes = latest["version_no"]
    row_id = db.execute(
        "INSERT INTO clinic_instructions(series_id,version_no,event,patient_id,kind,issuer_name,source_ref,"
        "issued_on,valid_from,valid_until,supersedes_version,entered_by,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (series_id, version_no, "issue", patient_id, cleaned["kind"], cleaned["issuer_name"],
         cleaned["source_ref"], cleaned["issued_on"], cleaned["valid_from"], cleaned["valid_until"],
         supersedes, actor, now)).lastrowid
    row = dict(db.execute("SELECT * FROM clinic_instructions WHERE row_id=?", (row_id,)).fetchone())
    audit(db, actor, "clinic.order.register", row_id, None, row)
    return row


def _require_physician(db, actor, registry):
    require_actor(db, actor)
    needed = registry.done_requires.get("clinic.house_call") or ("core.physician",)
    if not set(qualifications(db, actor)) & set(needed):
        raise ValueError("not_qualified")


def confirm_tx(db, registry, series_id, version_no, *, actor):
    """医師の確認。確認待ちの版が現行版を押しのけるのはこの確定のあとだけ。"""
    if not db.in_transaction:
        raise RuntimeError("order write outside transaction")
    _require_physician(db, actor, registry)
    state = fold(_rows(db, series_id))
    version = next((v for v in state["versions"] if v["version_no"] == version_no), None)
    if version is None:
        raise ValueError("not_found")
    if version["cancelled"] or version["confirmed"]:
        raise Conflict("state_conflict")
    row_id = db.execute(
        "INSERT INTO clinic_instructions(series_id,version_no,event,patient_id,entered_by,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (series_id, version_no, "confirm", version["patient_id"], actor, time.time())).lastrowid
    row = dict(db.execute("SELECT * FROM clinic_instructions WHERE row_id=?", (row_id,)).fetchone())
    audit(db, actor, "clinic.order.confirm", row_id, None, row)
    return row


def cancel_tx(db, registry, series_id, version_no, reason, *, actor):
    """版の取消。確定済みの版は医師だけが取り消し、未確定の仮登録は記録した職種が取り消せる。"""
    if not db.in_transaction:
        raise RuntimeError("order write outside transaction")
    require_actor(db, actor)
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= 200:
        raise records.InvalidFields(["cancel_reason"])
    state = fold(_rows(db, series_id))
    version = next((v for v in state["versions"] if v["version_no"] == version_no), None)
    if version is None:
        raise ValueError("not_found")
    if version["cancelled"]:
        raise Conflict("state_conflict")
    if version["confirmed"]:
        _require_physician(db, actor, registry)
    row_id = db.execute(
        "INSERT INTO clinic_instructions(series_id,version_no,event,patient_id,cancel_reason,entered_by,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (series_id, version_no, "cancel", version["patient_id"], reason, actor, time.time())).lastrowid
    row = dict(db.execute("SELECT * FROM clinic_instructions WHERE row_id=?", (row_id,)).fetchone())
    audit(db, actor, "clinic.order.cancel", row_id, None, row)
    return row


def _series(db, series_id, *, today=None):
    rows = _rows(db, series_id)
    if not rows:
        raise ValueError("not_found")
    state = fold(rows, today=today)
    return {"series_id": series_id, "patient_id": rows[0]["patient_id"], **state,
            "kind": rows[0]["kind"], "kind_label": KINDS.get(rows[0]["kind"], rows[0]["kind"])}


def detail(db, series_id, *, today=None):
    return _series(db, series_id, today=today)


def list_orders(db, *, patient_id=None, today=None):
    sql = "SELECT DISTINCT series_id FROM clinic_instructions"
    params = []
    if patient_id is not None:
        sql += " WHERE patient_id=?"
        params.append(patient_id)
    return [_series(db, row[0], today=today) for row in db.execute(sql + " ORDER BY series_id", params)]


def expiry_rows(db, *, today=None):
    """系列ごとの現行版で、期限間近・期限切れのもの。確認待ちの後継は期限の解決に使わない。"""
    today = today or datetime.date.today().isoformat()
    rows = []
    for series in list_orders(db, today=today):
        current = series["current"]
        if current is None or not current["valid_until"]:
            continue
        standing = homecare_orders.standing(current["valid_until"], 14, today)
        if standing:
            rows.append({"series_id": series["series_id"], "patient_id": series["patient_id"],
                         "version_no": current["version_no"], "valid_until": current["valid_until"],
                         "standing": standing, "kind": series["kind"]})
    return rows


def outlook(db, patient_ids, today):
    """患者ごとの指示書の期限（現行版の有効末日）。確認済みの現行版だけが対象。"""
    rows = []
    for series in list_orders(db, today=today):
        if series["patient_id"] not in patient_ids:
            continue
        current = series["current"]
        if current is not None and current["valid_until"]:
            rows.append({"patient_id": series["patient_id"], "kind": "clinic.order_expiry",
                         "date": current["valid_until"], "more": 0, "adjusted": ""})
    return rows


def communication_subjects(db, kind, patient_ids):
    """#1185 の対象: 系列ごとの現行版。版の番号と内容の要約だけを返し、本文は渡さない。"""
    import hashlib
    import json
    out = {}
    for row in db.execute("SELECT DISTINCT series_id,patient_id FROM clinic_instructions"):
        series = _series(db, row["series_id"])
        if series["patient_id"] not in patient_ids or series["current"] is None:
            continue
        current = series["current"]
        digest = hashlib.sha256(json.dumps(
            [current["version_no"], current["kind"], current["issued_on"], current["valid_from"],
             current["valid_until"], current["issuer_name"]], ensure_ascii=False).encode()).hexdigest()[:32]
        out[row["series_id"]] = {"patient_id": series["patient_id"],
                                 "label": f"{KINDS.get(series['kind'], series['kind'])} 第{current['version_no']}版",
                                 "version": current["version_no"], "digest": digest}
    return out


def deviations(db, start, end, *, today=None):
    """予定チェックへの寄与: 期限の近い・切れた指示書。系列と期限の組ごとに一度だけ出す。"""
    findings = []
    today = today or datetime.date.today().isoformat()
    for row in expiry_rows(db, today=today):
        if start <= row["valid_until"] <= end or row["standing"] == "expired":
            findings.append({
                "rule": "clinic_order_expiring", "patient_id": row["patient_id"],
                "target_key": f"patient:{row['patient_id']}:series:{row['series_id']}:{row['valid_until']}",
                "date": row["valid_until"],
                "detail": {"series_id": row["series_id"], "version_no": row["version_no"],
                           "valid_until": row["valid_until"], "standing": row["standing"],
                           "kind": row["kind"], "kind_label": KINDS.get(row["kind"], row["kind"])},
            })
    return findings
