"""システム設定の保存・検証・監査: スキーマはコード側の宣言、書込みは複数キーを1つの取引で版つきに。"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
import time

import homecare_auth
import homecare_locations as locations
import homecare_records as records
from homecare_store import audit
from mcs_util import strict_json

DEFAULT_MAX_LENGTH = 500
# ``earlier_values`` の間だけ、保存値の代わりに読む値（key -> value_json）。
_EARLIER = ContextVar("homecare_settings_earlier", default=None)

# 設定は各モジュールの宣言（``Module.settings``。core は下の CORE_SCHEMA）で、registry から引く。
# 各 key の宣言: label(日本語名), topic(任意の分類名), description, type(bool/int/number/str/enum), default,
# enum は許容値、min/max は数値の範囲、max_length は文字列の上限、
# format("date"、"visit_kinds"=訪問の種類の符号のコンマ区切り)、
# nullable(None許容)、multiline(改行許容)、implemented(実動作へ接続済みか)、
# admin_only, security_sensitive, resident_required, clinical(薬学的設定), reload(再読込が必要)。
CORE_SCHEMA = {
    "core.office.name": {
        "topic": "事業所情報",
        "label": "事業所名", "type": "str", "default": "", "max_length": 120,
        "description": "新しい様式の訪問報告書の見出しに表示します。作成には事業所名が必要です。"
                       "変更すると、事業所名に連動する交付文書の版が進みます。",
        "admin_only": True, "implemented": True,
    },
    "core.office.address": {
        "topic": "事業所情報",
        "label": "事業所の住所", "type": "str", "default": "", "max_length": 200,
        "description": "新しい様式の訪問報告書の見出しに事業所の住所を表示します。空欄なら表示しません。",
        "admin_only": True, "implemented": True,
    },
    "core.office.phone": {
        "topic": "事業所情報",
        "label": "事業所の電話番号", "type": "str", "default": "", "max_length": 20,
        "description": "新しい様式の訪問報告書の見出しに表示します。空欄なら表示しません。"
                       "変更すると、この番号に連動する交付文書の版が進み、旧版を渡した患者が渡し直しの候補になります。",
        "admin_only": True, "implemented": True,
    },
    "core.office.fax": {
        "topic": "事業所情報",
        "label": "事業所のFAX番号", "type": "str", "default": "", "max_length": 20,
        "description": "新しい様式の訪問報告書の見出しに事業所のFAX番号を表示します。空欄なら表示しません。",
        "admin_only": True, "implemented": True,
    },
    "core.duty.phone": {
        "topic": "事業所情報",
        "label": "当番用の電話番号", "type": "str", "default": "", "max_length": 20,
        "description": "夜間・休日の当番への連絡に使う事業所の番号です。「今日」と「事業所」の当番の表示に出ます。"
                       "職員個人の番号は台帳に持たず、患者・家族へ渡す紙にもこの番号だけを使います。",
        "admin_only": True, "implemented": True,
    },
    "core.duty.consecutive_limit": {
        "topic": "事業所情報",
        "label": "同じ職員の当番が続く上限の日数", "type": "int", "default": 0, "min": 0, "max": 31,
        "description": "この日数を超えて同じ職員の当番が続くと予定チェックに出ます。0 なら確かめません。",
        "admin_only": True, "implemented": True,
    },
    "core.office.lat": {
        "topic": "事業所情報",
        "label": "事業所の緯度", "type": "number", "default": None, "nullable": True,
        "min": -90.0, "max": 90.0,
        "description": "16km距離確認や急な訪問の距離順並べ替えの起点に使う（例: 35.6812）",
        "admin_only": True, "implemented": True,
    },
    "core.office.lon": {
        "topic": "事業所情報",
        "label": "事業所の経度", "type": "number", "default": None, "nullable": True,
        "min": -180.0, "max": 180.0,
        "description": "16km距離確認や急な訪問の距離順並べ替えの起点に使う（例: 139.7671）",
        "admin_only": True, "implemented": True,
    },
    "core.office.open_hour": {
        "topic": "事業所情報",
        "label": "営業開始時刻（時）", "type": "int", "default": 9, "min": 0, "max": 23,
        "description": "通常営業の開始時刻（0〜23時）。ほかの画面や帳票、訪問時刻には反映されません。",
        "admin_only": True, "implemented": True,
    },
    "core.office.close_hour": {
        "topic": "事業所情報",
        "label": "営業終了時刻（時）", "type": "int", "default": 18, "min": 1, "max": 24,
        "description": "通常営業の終了時刻（1〜24時）。ほかの画面や帳票、訪問時刻には反映されません。",
        "admin_only": True, "implemented": True,
    },
    "core.security.normal_mode_write_level": {
        "topic": "操作権限とファイル管理",
        "label": "通常起動で許す操作の範囲", "type": "enum", "default": "nonclinical_write",
        "enum": ("read_only", "nonclinical_write", "clinical_draft"),
        "description": "ログインしない通常起動で保存できる範囲です。「臨床の下書きまで」を選んでも、臨床訪問の実施と薬学的な確定は許しません",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.security.output_retention_days": {
        "topic": "操作権限とファイル管理",
        "label": "取り下げた患者ファイルの保持日数", "type": "int", "default": 30, "min": 1, "max": 3650,
        "description": "患者ファイルを取り下げてから、中身をこの日数だけ残して削除します。取り下げていない同じ中身のファイルがある間は削除しません。登録と取り下げの記録は残ります。印刷とCSVの出力は対象外です。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.security.upload_free_floor_mb": {
        "topic": "操作権限とファイル管理",
        "label": "添付保存後に残す空き容量（MB）", "type": "int", "default": 500, "min": 50, "max": 102400,
        "description": "下限を割る場合は保存しません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.tasks.default_due_days": {
        "topic": "タスクと患者の管理",
        "label": "作業の既定の期限(日)", "type": "int", "default": 7, "min": 1, "max": 90,
        "description": "新規タスクの期限日を作成日の何日後にするかを指定します（1〜90日）。作成時に期限を変更したり、空欄にしたりできます。",
        "admin_only": True, "implemented": True,
    },
    "core.patients.quiet_days": {
        "topic": "タスクと患者の管理",
        "label": "投稿の記録がない部屋を並べる日数", "type": "int", "default": 60, "min": 14, "max": 365,
        "description": "最後の投稿からこの日数を過ぎ、訪問の予定もない部屋を「MCSの対応付け」に並べます。"
                       "通知レベルは自動では変わりません。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.show_staff_names": {
        "topic": "訪問予定",
        "label": "患者・家族向けの予定表に職員の名前を出す", "type": "bool", "default": True,
        "clinical": False, "security_sensitive": False, "resident_required": False, "admin_only": True,
        "implemented": True,
    },
    "core.schedule.lunch_fallback": {
        "topic": "訪問予定",
        "label": "昼休憩に事業所へ戻れないとき", "type": "enum", "default": "shift_return",
        "enum": ("shift_return", "near_stop"),
        "description": "昼をまたぐ訪問ルートでは、原則12時〜13時に事業所で休憩します。"
                       "訪問時刻や帰着期限を守って戻れない場合の対応を選んでください。手入力した休憩があれば優先します。",
        "admin_only": True, "implemented": True,
    },
    "core.visit_contact.due_days": {
        "topic": "訪問前の連絡",
        "label": "訪問前の連絡の期限（日前）", "type": "int", "default": 1, "min": 0, "max": 30,
        "description": "訪問日の何日前までに連絡を確定するかです。1なら前日まで、0なら当日までです。過ぎるとお知らせと予定チェックに出ます。",
        "admin_only": True, "implemented": True,
    },
    "core.visit_contact.confirm_before_done": {
        "topic": "訪問前の連絡",
        "label": "実施の前に連絡の記録を確かめる", "type": "bool", "default": True,
        "description": "連絡の確定がない訪問を実施にするとき、連絡を記録するか理由を選びます。実施は止めません。",
        "admin_only": True, "implemented": True,
    },
    "core.visit_contact.exempt_kinds": {
        "topic": "訪問前の連絡",
        "label": "訪問前の連絡が要らない訪問の種類", "type": "str", "default": "", "max_length": 500,
        "format": "visit_kinds",
        "description": "選んだ種類の訪問は「連絡不要」とし、お知らせと予定チェックに出しません。集金や契約などの用件は、選ばなくても連絡不要です。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.default_visit_minutes": {
        "topic": "訪問予定",
        "label": "訪問の所要時間の既定（分）", "type": "int", "default": None, "nullable": True,
        "min": 1, "max": 600,
        "description": "所要時間が未入力の訪問に使います。空き時間・予定の重なり・ルートに反映します。未設定なら60分が目安です。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.travel_seconds_per_meter": {
        "topic": "訪問予定",
        "label": "直線距離から移動時間を見積もる係数（秒/メートル）", "type": "number", "default": 0.12,
        "min": 0.01, "max": 1.0,
        "description": "空き時間の検索で、保存済みの位置どうしの直線距離に掛けて移動時間の目安にします。"
                       "0.12 は直線距離を時速30kmで進んだ場合の秒数です。道路の経路計算ではありません。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.facility_fixed_minutes": {
        "topic": "訪問予定",
        "label": "施設の訪問の固定時間（分）", "type": "int", "default": None, "nullable": True,
        "min": 1, "max": 600,
        "description": "施設の訪問1回につき一度だけ足す時間です。「施設の1人あたりの時間」と両方を設定すると、所要時間が未入力の訪問に使います。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.facility_person_minutes": {
        "topic": "訪問予定",
        "label": "施設の1人あたりの時間（分）", "type": "int", "default": None, "nullable": True,
        "min": 1, "max": 600,
        "description": "施設の訪問で、所要時間が未入力の患者1人ごとに足す時間です。「施設の訪問の固定時間」と両方を設定すると使います。",
        "admin_only": True, "implemented": True,
    },
    "core.schedule.generation_horizon_days": {
        "topic": "訪問予定",
        "label": "繰り返し予定の生成の先読み(日)", "type": "int", "default": 28, "min": 7, "max": 180,
        "reload": False, "admin_only": True, "implemented": True,
    },
    "core.documents.collect_adaptations": {
        "topic": "記録と帳票",
        "label": "文書の表し方の候補を集める", "type": "bool", "default": False,
        "description": "確定した文書の文体・書式の直し方から、表し方の候補を管理者が集められるようにします。"
                       "対応する文書はまだありません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.documents.apply_adaptations": {
        "topic": "記録と帳票",
        "label": "承認した表し方を文書に使う", "type": "bool", "default": False,
        "description": "管理者が適用した表し方で、文書の下書きを作ります。切ると、次に作る下書きから標準の表し方に戻ります。"
                       "適用した表し方で作った確定前の下書きは、作り直すまで確定できません。確定した文書は変わりません。"
                       "対応する文書はまだありません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.audio.transcription_enabled": {
        "topic": "録音と文字起こし",
        "label": "停止した訪問録音を文字にする", "type": "bool", "default": False,
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.audio.recording_enabled": {
        "topic": "録音と文字起こし",
        "label": "訪問の会話を録音する", "type": "bool", "default": False,
        "description": "録音の同意を記録した患者の訪問で、スマホなどから導入先のMacへ会話を録れるようにします。"
                       "切っても、同意の取消しと音声の削除はこれまでどおり行います。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.audio.diarization_enabled": {
        "label": "訪問録音の話者分離を使う", "type": "bool", "default": False,
        "topic": "録音と文字起こし",
        "description": "話者分離の同意を記録した患者の訪問録音で、導入先のMac内だけで発言ごとの話者区分を補助表示します。"
                       "切っても、同意の取消しと話者区分の削除はこれまでどおり行います。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.audio.benchmark_enabled": {
        "label": "管理画面から音声モデルの比較を実行する", "type": "bool", "default": False,
        "topic": "録音と文字起こし",
        "description": "登録済みのローカル音声モデル候補を完全合成の音声で比較できるようにします。比較だけでは本番構成は変わりません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.audio.switch_enabled": {
        "label": "管理画面から承認済みの音声構成を切り替える", "type": "bool", "default": False,
        "topic": "録音と文字起こし",
        "description": "承認済みのローカル音声構成の切替予約・取消・復帰を管理画面から操作できるようにします。切替だけでは録音や要約を有効にしません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
    "core.inference.meeting_summary": {
        "label": "会議会話の要約を下書きする（ローカル限定）", "type": "bool", "default": False,
        "topic": "録音と文字起こし",
        "description": "同意済みの会議録音から作った文字記録をもとに、導入先のMac内だけで会議の要点・伝えたこと・決まったこと・次にすること・確認が必要な点の下書きを作ります。外部のクラウドへは送信しません。",
        "security_sensitive": True, "resident_required": True, "admin_only": True,
        "implemented": True,
    },
}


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
    for field in ("topic", "min", "max", "max_length", "format"):
        if field in declaration:
            out[field] = declaration[field]
    if declaration.get("nullable") is True:
        out["nullable"] = True
    if declaration.get("multiline") is True:
        out["multiline"] = True
    return out


def schema_for(registry):
    """The declared keys of the enabled modules, each with its metadata; unknown keys are never read or written."""
    return {key: _meta(module.name, declaration)
            for module in registry.modules for key, declaration in module.settings.items()}


def _has_forbidden_control(text, *, multiline=False):
    for ch in text:
        code = ord(ch)
        if code == 127 or (code < 32 and not (multiline and ch == "\n")):
            return True
    return False


def validate(declaration, value):
    """Refuse a value that does not fit a declaration's type, choices and range with ``invalid_fields``."""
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


def _stored_state(row, declaration):
    """Return the original value for audit, and whether it must be withheld from consumers."""
    if row is None:
        return declaration["default"], False
    try:
        saved = strict_json(row["value_json"])
    except (ValueError, RecursionError, TypeError):
        return None, True
    try:
        validate(declaration, saved)
    except ValueError:
        return saved, True
    return saved, False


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
        saved, invalid = _stored_state(row, meta)
        values[key] = {"value": None if invalid else saved, "version": row["version"] if row else 0, **meta}
        if invalid:
            values[key]["invalid"] = True
    return {"settings": values}


def write_rights(db, actor, actor_context):
    """The ``admin`` and ``resident`` rights of a write, from the server's own context; the body can never spoof them
    (#455 design 8). A signed-in session acts only as its own member."""
    context = actor_context or {}
    member = context.get("staff_id")
    if context.get("resident") and member is not None and member != actor:
        raise ValueError("actor_required")
    return {"admin": records.actor_is_admin(db, actor), "resident": context.get("resident") is True}


def _check_template_version(db, registry, key, row, previous, default, value):
    """Reject reuse after a legacy rollback or repair, including versions on reversed deliveries."""
    # 壊れた保存値は版の下限に使わず、既定値・実際に設定した版・交付した版をすべて超える値だけで直す。
    current = default if previous.get("invalid") else previous["value"]
    if type(value) is not int or not max(default, current) < value < 2**63:
        raise ValueError("invalid_fields")
    if row and db.execute(
        "SELECT 1 FROM audit_events WHERE kind='settings.update' AND entity_id=? "
        "AND json_extract(after_json,'$.key')=? AND json_type(after_json,'$.value')='integer' "
        "AND json_extract(after_json,'$.value')>=? LIMIT 1", (row["setting_id"], key, value),
    ).fetchone():
        raise ValueError("invalid_fields")
    kinds = [name for name, kind in registry.delivered_kinds.items() if kind.version_setting == key]
    if db.execute(
        "SELECT 1 FROM delivered_documents WHERE doc_kind IN (SELECT value FROM json_each(?)) "
        "AND template_version>=? LIMIT 1", (json.dumps(kinds), value),
    ).fetchone():
        raise ValueError("invalid_fields")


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
    declarations = {key: declaration for module in registry.modules for key, declaration in module.settings.items()}
    version_triggers = {}
    for kind in registry.delivered_kinds.values():
        if kind.version_setting:
            version_triggers.setdefault(kind.version_setting, set()).update(kind.version_triggers)
    now = time.time()
    results = []
    actually_changed = set()

    def save(key, row, previous, value, why):
        if key in version_triggers:
            _check_template_version(db, registry, key, row, previous, declarations[key]["default"], value)
        if row:
            setting_id = row["setting_id"]
            db.execute("UPDATE homecare_settings SET value_json=?,version=version+1,updated_by=?,updated_at=? "
                       "WHERE setting_id=?", (json.dumps(value), actor, now, setting_id))
        else:
            setting_id = db.execute(
                "INSERT INTO homecare_settings(key,module,value_json,updated_by,updated_at,created_at) "
                "VALUES(?,?,?,?,?,?)", (key, declared[key]["module"], json.dumps(value), actor, now, now)
            ).lastrowid
        audit(db, actor, "settings.update", setting_id, {"key": key, **previous},
              {"key": key, "value": value, "reason": why})

    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("key"), str):
            raise ValueError("bad_request")
        key = change["key"]
        meta = declared.get(key)
        if meta is None:
            bundled = {k for module in registry.bundled for k in module.settings}
            raise ValueError("module_disabled" if key in bundled else "unknown_setting")
        if meta["module"] not in enabled:
            raise ValueError("module_disabled")
        if meta["admin_only"] and not admin:
            raise ValueError("admin_required")
        if meta["resident_required"] and not resident:
            raise ValueError("resident_required")
        declaration = declarations[key]
        if "value" not in change:
            raise ValueError("invalid_fields")
        value = change["value"]
        validate(declaration, value)
        if (declaration.get("format") == "visit_kinds" and value
                and not set(value.split(",")) <= set(registry.visit_kinds)):
            raise ValueError("invalid_fields")
        row = db.execute("SELECT setting_id,version,value_json FROM homecare_settings WHERE key=?", (key,)).fetchone()
        current = row if row else {"version": 0}
        records.require_same_version(current, change.get("expected_version"))
        before, invalid = _stored_state(row, declaration)
        previous = {"value": before}
        if invalid:
            previous["invalid"] = True
        if key == "core.tasks.default_due_days":
            # 最初の保存前はスキーマ上の値が7でも、作成画面は当日を使う。
            previous["version"] = current["version"]
        save(key, row, previous, value, reason)
        results.append({"key": key, "version": current["version"] + 1})
        if invalid or before != value:
            actually_changed.add(key)
    # 明示的に進めた版を除き、同じ版を共有する文書はまとめて1回だけ進める（#1344）。
    # 自動更新も監査に残し、応答は設定画面が送ったキーだけにする。
    for key, triggers in version_triggers.items():
        if key in actually_changed or triggers.isdisjoint(actually_changed):
            continue
        row = db.execute("SELECT setting_id,version,value_json FROM homecare_settings WHERE key=?", (key,)).fetchone()
        before, invalid = _stored_state(row, declarations[key])
        if invalid or type(before) is not int:
            raise ValueError("invalid_fields")
        validate(declarations[key], before + 1)
        save(key, row, {"value": before}, before + 1, "連絡先・様式設定の変更に伴う自動更新")
    return {"updated": results}


def launch_level(db, registry, actor_context):
    """A signed-in session, and a caller that is no browser launch, may go as far as its qualification allows.
    Any other launch stops at the office's setting and never reaches a confirmation (#452)."""
    if actor_context is None or actor_context.get("auth_method") == "session":
        return "clinical_confirm"
    level = value(db, registry, "core.security.normal_mode_write_level")
    return level if level in homecare_auth.LEVELS[:-1] else "nonclinical_write"


def value(db, registry, key):
    """One key's effective value (default-merged) for server-side consumers."""
    return stored_value(db, schema_for(registry), key)


def stored_value(db, settings, key):
    """One key's stored or default value from ``settings`` (key -> declaration) when no registry is at hand;
    a module passes its own declaration."""
    declaration = settings.get(key)
    if declaration is None:
        return None
    earlier = _EARLIER.get() or {}
    row = ({"value_json": earlier[key]} if key in earlier else
           db.execute("SELECT value_json FROM homecare_settings WHERE key=?", (key,)).fetchone())
    saved, invalid = _stored_state(row, declaration)
    return None if invalid else saved


def changed_since(db, events):
    """What the settings were right after each audit event of ``events``: ``{event_id: {key: value_json}}``, holding
    only the keys whose value is another one now. The audit rows are never changed or deleted."""
    if not events:
        return {}
    rows = [(row["event_id"], json.loads(row["before_json"]), json.loads(row["after_json"])) for row in db.execute(
        "SELECT event_id,before_json,after_json FROM audit_events WHERE kind='settings.update' AND event_id>? "
        "ORDER BY event_id DESC", (min(events),))]
    out = {}
    for event in events:
        now, then = {}, {}
        for event_id, before, after in rows:
            if event_id > event:
                now.setdefault(after["key"], json.dumps(after["value"]))
                then[before["key"]] = json.dumps(before["value"])
        out[event] = {key: value for key, value in then.items() if value != now[key]}
    return out


@contextmanager
def earlier_values(values):
    """Let ``value`` and ``stored_value`` answer with ``values`` (from ``changed_since``) instead of what is stored."""
    token = _EARLIER.set(values)
    try:
        yield
    finally:
        _EARLIER.reset(token)


def office_coordinates(db, registry):
    """Return ``(lat, lon)`` when both office coordinates are stored within geographic bounds, else ``None``."""
    lat = value(db, registry, "core.office.lat")
    lon = value(db, registry, "core.office.lon")
    return (float(lat), float(lon)) if locations.valid_coordinates(lat, lon) else None


def lunch_fallback(db, registry):
    """Use only the current office's saved choice or its declared default."""
    return value(db, registry, "core.schedule.lunch_fallback")


def history(db, registry, *, limit=50, offset=0):
    """Settings change audit rows, newest first, with staff names and before/after values; a disabled bundled
    module's keys keep their labels."""
    labels = {key: decl["label"] for module in registry.bundled for key, decl in module.settings.items()}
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
            **({"before_invalid": True} if before.get("invalid") is True else {}),
            **({"before_version": before["version"]} if "version" in before else {}),
            "after": after.get("value"),
            "reason": after.get("reason", ""),
        })
    return {"items": items, "more": len(rows) > limit, "offset": offset + limit}
