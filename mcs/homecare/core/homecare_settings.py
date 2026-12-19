"""システム設定の保存・検証・監査: スキーマはコード側の宣言、書込みは複数キーを1つの取引で版つきに。"""
import json
import math
import time

import homecare_records as records
from homecare_store import Conflict, audit

DEFAULT_MAX_LENGTH = 500

# 各 key の宣言: label(日本語名), description, type(bool/int/number/str/enum), default,
# enum は許容値、min/max は数値の範囲、max_length は文字列の上限、format("date"等)、
# nullable(None許容)、multiline(改行許容)、implemented(実動作へ接続済みか)、
# admin_only, security_sensitive, resident_required, clinical(薬学的設定), reload(再読込が必要)。
CORE_SCHEMA = {
    "core.office.name": {
        "label": "事業所名", "type": "str", "default": "", "max_length": 120,
        "description": "帳票や案内に表示する事業所の名称",
        "admin_only": True, "implemented": True,
    },
    "core.office.lat": {
        "label": "事業所の緯度", "type": "number", "default": None, "nullable": True,
        "min": -90.0, "max": 90.0,
        "description": "16km距離確認や急な訪問の距離順並べ替えの起点に使う（例: 35.6812）",
        "admin_only": True, "implemented": True,
    },
    "core.office.lon": {
        "label": "事業所の経度", "type": "number", "default": None, "nullable": True,
        "min": -180.0, "max": 180.0,
        "description": "16km距離確認や急な訪問の距離順並べ替えの起点に使う（例: 139.7671）",
        "admin_only": True, "implemented": True,
    },
    "core.office.open_hour": {
        "label": "営業開始時刻（時）", "type": "int", "default": 9, "min": 0, "max": 23,
        "description": "事業所の通常営業の開始時刻（0〜23時）",
        "admin_only": True, "implemented": True,
    },
    "core.office.close_hour": {
        "label": "営業終了時刻（時）", "type": "int", "default": 18, "min": 1, "max": 24,
        "description": "事業所の通常営業の終了時刻（1〜24時）",
        "admin_only": True, "implemented": True,
    },
    "core.security.normal_mode_write_level": {
        "label": "通常起動で許す操作の範囲", "type": "enum", "default": "nonclinical_write",
        "enum": ("read_only", "nonclinical_write", "clinical_draft"),
        "description": "「臨床の下書きまで」を選んでも、薬学的な確定は許しません",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "core.security.output_retention_days": {
        "label": "出力ファイルの保持日数", "type": "int", "default": 30, "min": 1, "max": 3650,
        "description": "取り下げた患者ファイルの中身を残す日数に使います（暫定）。出力ファイルをこの日数で削除する処理はまだありません",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.security.upload_free_floor_mb": {
        "label": "保存を止める空き容量の下限(MB)", "type": "int", "default": 500, "min": 50, "max": 102400,
        "description": "ファイルを上げる操作は、保存後にこの空きを残せないとき保存の前に止まる",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.tasks.default_due_days": {
        "label": "作業の既定の期限(日)", "type": "int", "default": 7, "min": 1, "max": 90,
        "description": "タスク作成画面で期限日の初期値に使う日数（作成日から数える）。期限なしのタスクは引き続き作れ、"
                       "サーバー側で期限を自動補完しない（期限なしは有効な状態のため）",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.show_staff_names": {
        "label": "患者・家族向けの予定表に職員の名前を出す", "type": "bool", "default": True,
        "clinical": False, "security_sensitive": False, "resident_required": False, "admin_only": True,
        "implemented": True,
    },
    "core.schedule.generation_horizon_days": {
        "label": "繰り返し予定の生成の先読み(日)", "type": "int", "default": 28, "min": 7, "max": 180,
        "reload": False, "admin_only": True, "implemented": True,
    },
}
PHARMACY_SCHEMA = {
    "pharmacy.spacing.six_days_for_all": {
        "label": "全員に「6日以上あける」規則を当てる", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": False, "resident_required": False, "admin_only": True,
        "implemented": True,
    },
    "pharmacy.audit.allow_same_person_exception": {
        "label": "同一者監査の例外運用を許す", "type": "bool", "default": False, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.audit.exception_reason_required": {
        "label": "同一者例外で理由を必須にする", "type": "bool", "default": True, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.plan.require_before_first_visit": {
        "label": "初回訪問の確定に計画・指示・同意を必須にする", "type": "bool", "default": True, "clinical": True,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.plan.block_review_overdue": {
        "label": "見直し期限切れで継続訪問の確定を止める", "type": "bool", "default": False, "clinical": True,
        "description": "確定を止めるのは初回訪問の前だけのため、既定は警告のみです",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": False,
    },
    "pharmacy.report.footer_note": {
        "label": "報告書に出す事業所の固定文言", "type": "str", "default": "", "max_length": 500,
        "multiline": True,
        "description": "医師・ケアマネジャー向け報告書の末尾に出す固定文言（空欄なら非表示）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed": {
        "label": "訪問薬剤管理の届出済み", "type": "bool", "default": False,
        "description": "届出の書類そのものは保存しない。事実だけを記録する",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.filed_on": {
        "label": "届出の年月日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.destination": {
        "label": "届出先", "type": "str", "default": "", "max_length": 120,
        "admin_only": True, "implemented": True,
    },
    "pharmacy.filing.reviewed_on": {
        "label": "届出の変更・更新を確かめた日", "type": "str", "default": "", "max_length": 10, "format": "date",
        "description": "YYYY-MM-DD 形式で入力（未登録は空欄）",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.cooperation.default_backup_pharmacy_name": {
        "label": "既定の協力薬局名", "type": "str", "default": "", "max_length": 100,
        "description": "在宅薬学総合体制の協力薬局として既定で用いる薬局名",
        "admin_only": True, "implemented": True,
    },
    "pharmacy.delivery.default_confirmation_required": {
        "label": "配達の受領確認を必須にする", "type": "bool", "default": True, "clinical": True,
        "admin_only": True, "implemented": False,
    },
}
SCHEMAS = {"core": CORE_SCHEMA, "pharmacy": PHARMACY_SCHEMA}


def _meta(module_name, declaration):
    out = {
        "module": module_name,
        "admin_only": declaration.get("admin_only") is True,
        "security_sensitive": declaration.get("security_sensitive") is True,
        "resident_required": declaration.get("resident_required") is True,
        "clinical": declaration.get("clinical") is True,
        "reload": declaration.get("reload") is True,
        "implemented": declaration.get("implemented", True) is True,
        "label": declaration["label"],
        "description": declaration.get("description", ""),
        "type": declaration["type"],
        "default": declaration["default"],
    }
    if "enum" in declaration:
        out["enum"] = list(declaration["enum"])
    for field in ("min", "max", "max_length", "format"):
        if field in declaration:
            out[field] = declaration[field]
    if declaration.get("nullable") is True:
        out["nullable"] = True
    if declaration.get("multiline") is True:
        out["multiline"] = True
    return out


def schema_for(registry):
    """The declared keys of the enabled modules, each with its metadata; unknown keys are never read or written."""
    out = {}
    for module in registry.modules:
        for key, declaration in SCHEMAS.get(module.name, {}).items():
            out[key] = _meta(module.name, declaration)
    return out


def _has_forbidden_control(text, *, multiline=False):
    for ch in text:
        code = ord(ch)
        if code == 127 or (code < 32 and not (multiline and ch == "\n")):
            return True
    return False


def _validate(declaration, value):
    kind = declaration["type"]
    if value is None:
        if declaration.get("nullable") is True:
            return
        raise ValueError("invalid_fields")
    if kind == "bool" and type(value) is not bool:
        raise ValueError("invalid_fields")
    if kind == "int" and (type(value) is not int or isinstance(value, bool)):
        raise ValueError("invalid_fields")
    if kind == "number" and (type(value) not in (int, float) or isinstance(value, bool)
                             or type(value) is float and not math.isfinite(value)):
        raise ValueError("invalid_fields")
    if kind == "str":
        if type(value) is not str:
            raise ValueError("invalid_fields")
        limit = declaration.get("max_length", DEFAULT_MAX_LENGTH)
        if len(value) > limit or _has_forbidden_control(value, multiline=declaration.get("multiline") is True):
            raise ValueError("invalid_fields")
        if declaration.get("format") == "date" and value != "" and not records.calendar_date(value):
            raise ValueError("invalid_fields")
    if kind == "enum" and value not in declaration["enum"]:
        raise ValueError("invalid_fields")
    if kind in ("int", "number"):
        if "min" in declaration and value < declaration["min"]:
            raise ValueError("invalid_fields")
        if "max" in declaration and value > declaration["max"]:
            raise ValueError("invalid_fields")


def read(db, registry, *, module=None):
    """Default-merged snapshot of every declared key, with stored versions; never carries secrets (none are stored)."""
    declared = schema_for(registry)
    if module:
        declared = {k: v for k, v in declared.items() if v["module"] == module}
    rows = {row["key"]: row for row in db.execute(
        "SELECT key,value_json,version FROM homecare_settings WHERE key IN (%s)" % ",".join("?" * len(declared)),
        tuple(declared)).fetchall()} if declared else {}
    values = {}
    for key, meta in declared.items():
        row = rows.get(key)
        values[key] = {"value": json.loads(row["value_json"]) if row else meta["default"],
                       "version": row["version"] if row else 0, **meta}
    return {"settings": values}


def update_tx(db, registry, actor, changes, *, reason, admin, resident):
    """Atomically apply every ``{key, value, expected_version}``; one failure rolls back all. Audit per key.

    ``admin``/``resident`` come from the server-side actor context, never from the request body.
    """
    if not db.in_transaction:
        raise RuntimeError("settings write outside transaction")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason_required")
    if not isinstance(changes, list) or not changes or len(changes) > 50:
        raise ValueError("bad_request")
    declared = schema_for(registry)
    enabled = {m.name for m in registry.modules}
    now = time.time()
    results = []
    for change in changes:
        if not isinstance(change, dict) or "key" not in change:
            raise ValueError("bad_request")
        key = change["key"]
        meta = declared.get(key)
        if meta is None:
            all_keys = {k for schema in SCHEMAS.values() for k in schema}
            raise ValueError("module_disabled" if key in all_keys else "unknown_setting")
        if meta["module"] not in enabled:
            raise ValueError("module_disabled")
        if meta["admin_only"] and not admin:
            raise ValueError("admin_required")
        if meta["resident_required"] and not resident:
            raise ValueError("resident_required")
        declaration = SCHEMAS[meta["module"]][key]
        if "value" not in change:
            raise ValueError("invalid_fields")
        value = change["value"]
        _validate(declaration, value)
        row = db.execute("SELECT setting_id,version,value_json FROM homecare_settings WHERE key=?", (key,)).fetchone()
        stored_version = row["version"] if row else 0
        if change.get("expected_version") != stored_version:
            raise Conflict("version_conflict")
        before = json.loads(row["value_json"]) if row else declaration["default"]
        if row:
            db.execute("UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? "
                       "WHERE setting_id=?", (json.dumps(value), actor, now, row["setting_id"]))
            setting_id = row["setting_id"]
        else:
            cur = db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                             "VALUES(?,?,?,?,?,?)", (key, meta["module"], json.dumps(value), actor, now, now))
            setting_id = cur.lastrowid
        audit(db, actor, "settings.update", setting_id, {"key": key, "value": before},
              {"key": key, "value": value, "reason": reason})
        results.append({"key": key, "version": stored_version + 1})
    return {"updated": results}


def value(db, registry, key):
    """One key's effective value (default-merged) for server-side consumers."""
    meta = schema_for(registry).get(key)
    if meta is None:
        return None
    row = db.execute("SELECT value_json FROM homecare_settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value_json"]) if row else meta["default"]


def stored_value(db, key):
    """Read one declared key's stored or default value directly when a registry is unavailable."""
    declaration = next((schema[key] for schema in SCHEMAS.values() if key in schema), None)
    if declaration is None:
        return None
    row = db.execute("SELECT value_json FROM homecare_settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value_json"]) if row else declaration["default"]


def office_coordinates(db, registry):
    """Return ``(lat, lon)`` when both office coordinates are stored as finite numbers, else ``None``."""
    lat = value(db, registry, "core.office.lat")
    lon = value(db, registry, "core.office.lon")
    for v in (lat, lon):
        if type(v) not in (int, float) or isinstance(v, bool):
            return None
    try:
        lat, lon = float(lat), float(lon)
    except OverflowError:
        # A hand-edited ledger can hold an integer beyond float range; no coordinates then.
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    return (lat, lon)


def history(db, *, limit=50, offset=0):
    """Settings change audit rows, newest first, with staff names and before/after values."""
    labels = {key: decl["label"] for schema in SCHEMAS.values() for key, decl in schema.items()}
    rows = db.execute(
        "SELECT a.event_id,a.at,a.before_json,a.after_json,s.name AS actor_name "
        "FROM audit_events a LEFT JOIN staff s ON s.staff_id=a.actor_staff_id "
        "WHERE a.kind='settings.update' ORDER BY a.at DESC, a.event_id DESC LIMIT ? OFFSET ?",
        (limit + 1, offset)).fetchall()
    items = []
    for row in rows[:limit]:
        before = json.loads(row["before_json"]) if row["before_json"] else {}
        after = json.loads(row["after_json"]) if row["after_json"] else {}
        key = after.get("key") or before.get("key") or ""
        items.append({
            "event_id": row["event_id"],
            "at": row["at"],
            "actor": row["actor_name"] or "仕組み",
            "key": key,
            "label": labels.get(key, key),
            "before": before.get("value"),
            "after": after.get("value"),
            "reason": after.get("reason", ""),
        })
    return {"items": items, "more": len(rows) > limit, "offset": offset + limit}
