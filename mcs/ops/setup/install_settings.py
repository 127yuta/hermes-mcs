"""Describe and validate the bounded subset of setup answers editable after installation."""
from __future__ import annotations

from types import SimpleNamespace

import install_monitoring
from install_reminders import PERIODIC_FIELDS, URGENT_FIELDS, reminder_field, reminder_problem
import mcs_config
import notify_batch
import notify_scope
from notify_digest import digest_destination_configured
import settings_ops
import setup_sections
import setup_wizard
import summary_schedule
from semantic_jev import DAILY_REQUEST_LIMIT
from signal_store import DIGEST_INTERVAL_H


# A new wizard question is never an implicit grant to read or change a setting.
# Only closed choices, booleans and bounded numbers cross this boundary.
_FIELDS = {
    "collection": ("self_posts", "clinical_metadata", "deep_history", "discover_archived",
                   "trickle_pages"),
    "team": ("care_team_metadata",),
    "stamps": ("metadata_shadow", "metadata_refresh_publish", "metadata_actors", "stamps.enabled"),
    "notifications": ("notify.card_thread", "notify.reply_cards", "notify.card_thread_archive_min",
                      "notify.preview_privacy", "notify_max_age_h", "notify_all_replies",
                      "notify.batch.enabled", "notify.batch.window_minutes",
                      "notify.batch.night_start_hour", "notify.batch.night_end_hour"),
    "periodic": ("periodic_summary.enabled", "periodic_summary.morning_brief",
                 "periodic_summary.morning_brief_suppress_digest", "daily_digest.enabled",
                 "daily_digest.hour_jst", "daily_digest.include_names",
                 "daily_digest.homecare_notices", "daily_digest.compact_with_periodic",
                 "daily_digest.skip_when_quiet", *PERIODIC_FIELDS),
    "local": (),
    "ocr": ("attachment_ocr.enabled", "attachment_ocr.timeout_seconds"),
    "extract": ("extract.patient_context.enabled", "extract.patient_context.publication",
                "extract.patient_state_context"),
    "signals": ("signals.notify", "signals.digest", "signals.digest_interval_h", "signals.self_reaction_response"),
    "urgent": URGENT_FIELDS,
    "semantic": ("semantic.extract_qc", "semantic.delayed_notice_seconds", "semantic.daily_request_budget",
                 "cloud_llm.usd_jpy"),
    "monitoring": ("health.tick_interval_s", "health.max_missed_runs", "health.attachment_ocr_retained_warn_days",
                   "backup.verify_interval_s", "backup.drill_interval_s"),
    "maintenance": ("update.mode", "update.include_prerelease", "auto_recovery.enabled",
                    "auto_recovery.max_attempts", "auto_recovery.window_s", "drug_info_watch"),
}
_TITLES = {
    **{key: title for key, (title, _) in setup_sections.SECTIONS.items()},
    "signals": "確認が必要な候補の表示と通知",
    "urgent": "緊急の投稿と依頼の再確認",
    "monitoring": "状態監視とバックアップの点検",
    "semantic": "意味解析・通知の遅れ・外部AIの利用",
}
_IMPACT = {
    "collection": "次の収集から使います。取り込む範囲を広げると、今の設定に従って通知や解析の対象も増えます。",
    "team": "次の収集から使います。取得を止めても投稿者の情報は表示します。",
    "stamps": "次の取得や送信から使います。送信のオン・オフは登録済みの全員に適用します。職員の追加と解除は「スタンプ送信者」で行います。",
    "notifications": "次の通知から使います。プレビューに患者名や本文が出たり、既読の返信も届いたりします。送り先と操作できる人は変わりません。",
    "periodic": "次の配信判定から使います。配信回数や患者名の表示が変わる場合があります。まとめ配信をオンにしても、専用の送り先がなければ記録のみです。朝のまとめ通知には患者通知の送り先を使います。",
    "local": "このMacで使うAIはモデルの専用画面で確認してください。",
    "ocr": "次の読取りから使います。あらかじめ配信元のMacでOCRの実行ファイルを設定してください。",
    "extract": "次の解析から使います。外部AIを使う設定では患者情報の送信や費用が発生する場合があります。",
    "signals": "次の判定から使います。候補を外部に通知するには、通知カードの設定が必要です。",
    "urgent": "緊急の投稿と自事業所宛ての依頼を、夜間も同じ条件で再確認します。まちそいと通知カードの上限は別々に数えます。",
    "semantic": "次の解析から使います。外部Jevへの依頼上限の引き上げや対象の変更は配信元のMacで確認してください。",
    "monitoring": "次の点検から警告の基準が変わります。収集やバックアップの実行間隔、原本の保存期間は変わりません。",
    "maintenance": "次の定期確認から使います。新しい版の適用には別途承認が必要です。",
}
_OPTIONS = {
    **install_monitoring.MONITORING,
    "notify_max_age_h": ("number", "通知対象の期間（時間）",
                         "空欄なら期間を制限しません。期間内に新しく取り込んだ投稿は既読でも通知します。",
                         None, 0, 10**9),
    "signals.digest_interval_h": ("number", "候補をまとめる間隔（時間）",
                                  "候補のまとめ通知がオンのときに使います。30分なら0.5と入力します。",
                                  DIGEST_INTERVAL_H, 0, 10**9),
    "daily_digest.homecare_notices": ("bool", "朝のまとめに台帳のお知らせを含める",
                                      "患者や職員などの範囲を絞っていない場合に、種類ごとの件数を載せます。この欄に患者名や薬名は載りません。",
                                      False, None, None),
    "attachment_ocr.timeout_seconds": ("number", "文字読み取りの制限時間（秒）",
                                       "1件の処理を待つ上限です。短くすると、時間のかかる添付ファイルを読み取れない場合があります。",
                                       120, 1, 600),
    "semantic.delayed_notice_seconds": ("int", "新着の通知が遅れたと知らせるまで（秒）",
                                        "意味解析と要約の確認がともに必須のとき、確認待ちで届いていない新着を、要約なしで一度だけ知らせます。",
                                        900, 60, 86400),
    "cloud_llm.usd_jpy": ("number", "費用の見積もりに使う円換算（1ドルあたりの円）",
                          "配信元のMacで見る費用の試算に使います。空欄なら円換算しません。請求やドル建ての上限は変わりません。",
                          None, 0, 10**9),
}
_NUMBERS = {
    "trickle_pages": ("1回にさかのぼるページ数", 1, 40),
    "daily_digest.hour_jst": ("朝のまとめ通知の時刻（日本時間）", 0, 23),
    "notify.card_thread_archive_min": ("スレッドのアーカイブ時間（設定の保存のみ・分）", 1, 10**9),
    "notify.batch.window_minutes": ("まとめる時間（分）", 15, 720),
    "notify.batch.night_start_hour": ("まとめた通知の保留開始（日本時間）", 0, 23),
    "notify.batch.night_end_hour": ("まとめた通知の保留終了（日本時間）", 0, 23),
    "semantic.daily_request_budget": ("外部Jevへの1日の依頼上限", 0, DAILY_REQUEST_LIMIT),
}
_QUESTIONS = {item[0]: item for _, group in setup_wizard.WIZARD for item in group}
_CONTEXT = "extract.patient_context"
_BATCH = "notify.batch"
_BATCH_DEFAULTS = notify_batch.settings({"notify": {"batch": {"enabled": True}}})
_BATCH_HELP = {
    "enabled": "急ぎでない投稿を患者ごとにまとめます。通知レベルが「すべて」の患者は対象外です。オフにすると保留中の投稿も次の送信処理で送ります。",
    "window_minutes": "新しくまとめ始める投稿から適用します。緊急の投稿や判定前の投稿は待たずに送ります。",
    "night_start_hour": "まとめ終わる時刻がこの時間帯に入ると、終了時刻まで送信を待ちます。",
    "night_end_hour": "開始時刻と同じにすると時間帯による保留を止めます。",
}


def _batch_field(cfg, key):
    """Only edit per-patient batching. Never change how people are grouped or routed."""
    if not notify_scope.interactive_enabled(cfg):
        return None
    block = cfg["notify"].get("batch", {})
    if (not isinstance(block, dict) or block.keys() - (_BATCH_HELP.keys() | {"grouping"})
            or block.get("grouping", "patient") != "patient" or mcs_config.validate_notify({"batch": block})):
        return None
    leaf = key.rpartition(".")[2]
    field = {"key": key, "specified": leaf in block, "help": _BATCH_HELP[leaf]}
    if leaf == "enabled":
        return {**field, "label": "患者ごとに通知カードをまとめる", "type": "bool",
                "value": block.get(leaf, False)}
    label, low, high = _NUMBERS[key]
    default = _BATCH_DEFAULTS["window_s"] // 60 if leaf == "window_minutes" else _BATCH_DEFAULTS[leaf]
    return {**field, "label": label, "type": "int", "min": low, "max": high, "value": block.get(leaf, default)}


def _default(cfg, key, proposed):
    # Several recommended answers differ from the runtime's absent-key behavior.
    if key == "notify.card_thread":
        return False
    if key == "signals.digest":
        return True
    if key == "periodic_summary.morning_brief_suppress_digest":
        return setup_wizard.get_key(cfg, "periodic_summary.morning_brief") is not False
    if key == "semantic.daily_request_budget":
        return 0 if setup_wizard.has_key(cfg, "semantic.mode") else DAILY_REQUEST_LIMIT
    return proposed


def _valid(field, value):
    if value is None:
        return field.get("nullable") is True
    if field["type"] == "bool":
        return type(value) is bool
    if field["type"] == "int":
        return type(value) is int and field["min"] <= value <= field["max"]
    if field["type"] == "number":
        return (type(value) in (int, float) and field["min"] <= value <= field["max"]
                and (not field.get("minExclusive") or value > field["min"]))
    return isinstance(value, str) and any(value == choice["value"] for choice in field["choices"])


def _option_field(cfg, key):
    if key in install_monitoring.MONITORING and not install_monitoring.available(cfg, key):
        return None
    block, _, leaf = key.rpartition(".")
    parent = cfg.get(block, {}) if block else cfg
    if not isinstance(parent, dict):
        return None
    kind, label, help_text, default, low, high = _OPTIONS[key]
    value = parent.get(leaf, default)
    field = {"key": key, "type": kind, "label": label, "help": help_text, "specified": leaf in parent}
    if low is not None:
        field.update(min=low, max=high)
    if kind == "number" and low == 0:
        field["minExclusive"] = True
    if key in ("notify_max_age_h", "cloud_llm.usd_jpy"):
        field["nullable"] = True
    if key == "semantic.delayed_notice_seconds" and not (
            parent.get("mode") == parent.get("summary_mode") == "enforce"):
        field["help"] = "現在は値を保存するだけです。" + help_text
    return {**field, "value": value} if _valid(field, value) else None


def _field(cfg, key):
    if key in _OPTIONS:
        return _option_field(cfg, key)
    if key in URGENT_FIELDS or key in PERIODIC_FIELDS:
        return reminder_field(cfg, key)
    if key.startswith(_BATCH + "."):
        return _batch_field(cfg, key)
    semantic = cfg.get("semantic", {})
    if key in ("semantic.extract_qc", "extract.patient_state_context"):
        # Both values enter semantic_candidate.evaluation_fingerprint. A change
        # to an evaluated candidate belongs with its separate evidence review.
        if (not isinstance(semantic, dict) or semantic.get("fact_source", "legacy") != "legacy"
                or any(semantic.get("fact_source_" + name) is not None for name in ("gate", "evidence", "approval"))):
            return None
    if key == "semantic.extract_qc":
        # A local judge alone does not exclude a later paid cloud re-extraction.
        if (semantic.get("judge") != "local"
                or semantic.get("mode", "assist") not in ("shadow", "assist", "enforce")
                or setup_wizard.get_key(cfg, "cloud_llm.mode") != "off"):
            return None
    _, kind, proposed, description, _ = _QUESTIONS[key]
    stored = setup_wizard.stored_key(cfg, key)
    block = stored.rpartition(".")[0]
    if block and setup_wizard.has_key(cfg, block) and not isinstance(setup_wizard.get_key(cfg, block), dict):
        return None
    if key == "stamps.enabled":
        # Use the sender's actual account and operator checks, including an
        # enabled trial so an administrator can lift an explicit stop.
        import stamp_write
        if not stamp_write.configured({**cfg, "stamps": {**cfg.get("stamps", {}), "enabled": True}}):
            return None
    specified = setup_wizard.has_key(cfg, stored)
    value = setup_wizard.get_key(cfg, stored) if specified else _default(cfg, key, proposed)
    if key == "update.mode" and value == "auto":
        value = "notify"
    field = {"key": key, "type": kind, "specified": specified, "help": description}
    if key in _NUMBERS:
        label, low, high = _NUMBERS[key]
        if key == "semantic.daily_request_budget" and type(value) is int:
            # Older configurations can name a higher limit than the runtime uses.
            high = value = min(value, high)
        field.update(type="int", label=label, min=low, max=high)
    elif key == "notify.preview_privacy":
        field["label"] = "通知プレビュー"
    elif key == "semantic.extract_qc":
        field.update(label="抽出結果の監査注記", help="このMacのAIで投稿と抽出結果を照合します。指摘がある場合は再び抽出するため、処理時間が延びることがあります。")
    else:
        field["label"], field["help"] = setup_wizard.FEATURES[key]
    if key == "daily_digest.enabled" and not digest_destination_configured(cfg):
        field["help"] = "朝のまとめ通知を始めるには、配信元のMacで患者情報の通知カードか文字通知の送り先を設定してください。"
    if kind.startswith("choice:"):
        choices = [{"value": option, "label": setup_wizard.choice_label(key, option)}
                   for option in kind.partition(":")[2].split(",")]
        field.update(type="choice", choices=choices)
    if not _valid(field, value):
        # Never serialize unexpected values, even under a familiar name.
        return None
    return {**field, "value": value}


def _summary_help(cfg: dict) -> dict:
    """Describe what enabling the summary would do, including with a dormant destination."""
    block = cfg.get("periodic_summary", {})
    if not isinstance(block, dict):
        return {}
    enabled = {**cfg, "periodic_summary": {**block, "enabled": True}}
    if summary_schedule.settings(enabled) is None:
        return {"periodic_summary.enabled": "配信元のMacでまとめ配信の設定を確認してください。"}
    if summary_schedule.target(enabled) is not None:
        return {}
    status = "現在は記録のみです。" if block.get("enabled") is True else "今の設定でオンにすると記録のみです。"
    return {
        "periodic_summary.enabled": status + "患者名や要約を含むまとめを配信元のMacに保存します。"
                                             "外部に送る場合は「配信元のMacで行う設定」の手順で専用の送り先を設定してください。",
        "periodic_summary.morning_brief": "午前の最初のまとめに、要対応と本日訪問の注意点も記録します。",
        "periodic_summary.morning_brief_suppress_digest": "まとめ配信が記録のみの間は、この設定で朝のまとめ通知を止めることはありません。",
        "periodic_summary.max_late_min": "予定時刻を過ぎても、この時間内なら直近の回を記録します。",
    }


def sections(cfg: dict) -> list[dict]:
    """Return only named fields, never a config block, a credential or a patient scope."""
    if not isinstance(cfg, dict):
        raise ValueError("settings_invalid")
    result = []
    for name, keys in _FIELDS.items():
        fields = [field for key in keys if (field := _field(cfg, key)) is not None]
        if name == "periodic":
            summary_help = _summary_help(cfg)
            for field in fields:
                field["help"] = summary_help.get(field["key"], field["help"])
        result.append({"id": name, "title": _TITLES[name], "impact": _IMPACT[name], "fields": fields})
    return result


def changes_for(cfg: dict, section: str, changes: dict) -> dict:
    """Build an ops.settings_apply patch; approval and publication remain with the caller."""
    if (not isinstance(cfg, dict) or not isinstance(section, str) or section not in _FIELDS
            or not isinstance(changes, dict) or not changes.keys() <= set(_FIELDS[section])):
        raise ValueError("settings_key_forbidden")
    result = {}
    for key, value in changes.items():
        field = _field(cfg, key)
        if field is None or not _valid(field, value):
            raise ValueError("settings_invalid")
        if value == field["value"]:
            continue
        if key.startswith((_CONTEXT + ".", _BATCH + ".")):
            # Receipts accept SECTION.KEY. Batch siblings were checked in _batch_field.
            block, _, leaf = setup_wizard.stored_key(cfg, key).rpartition(".")
            current = setup_wizard.get_key(cfg, block) if setup_wizard.has_key(cfg, block) else {}
            if block != _BATCH and (not isinstance(current, dict) or current.keys() - {"enabled", "publication"}
                    or any(type(flag) is not bool for flag in current.values())):
                raise ValueError("settings_invalid")
            result.setdefault(block, dict(current))[leaf] = value
        else:
            result[key] = value
    if problem := reminder_problem(cfg, result):
        raise ValueError(problem)
    if result.get("attachment_ocr.enabled"):
        from attachment_ocr import config_error
        if config_error(settings_ops.edit_copy(cfg, result)):
            raise ValueError("settings_ocr_not_configured")
    if result.get("periodic_summary.morning_brief"):
        # The implicit suppression default follows morning_brief. Preserve the
        # previously displayed False unless the operator also selected True.
        suppress = "periodic_summary.morning_brief_suppress_digest"
        if not setup_wizard.has_key(cfg, suppress):
            result.setdefault(suppress, False)
    if result.get("daily_digest.enabled") and not digest_destination_configured(cfg):
        raise ValueError("settings_notification_not_configured")
    if result.get("periodic_summary.enabled"):
        # Re-enabling a dormant external destination needs the same connector as setup.
        args = SimpleNamespace(notify_target=None, set=[], runtime_mode=None, recovery_python=None,
                               login_id=None, semantic_mode=None, project_ids=None,
                               signals_notify=None, self_orgs=None, self_professions=None)
        selected = setup_sections.Selection(1, frozenset({"periodic"}))
        if setup_sections.selection_problem(args, selected, settings_ops.edit_copy(cfg, result), cfg):
            raise ValueError("settings_notification_not_configured")
    if settings_ops.validate_changes(result):
        raise ValueError("settings_invalid")
    return result
