"""Describe and validate the bounded subset of setup answers editable after installation."""
from __future__ import annotations

from types import SimpleNamespace

import mcs_config
import notify_batch
import notify_scope
from notify_digest import digest_destination_configured
import settings_ops
import setup_sections
import setup_wizard
from semantic_jev import DAILY_REQUEST_LIMIT
from signal_store import DIGEST_INTERVAL_H


# A new wizard question is never an implicit grant to read or change a setting.
# Only closed choices, booleans and bounded integers cross this boundary.
_FIELDS = {
    "collection": ("self_posts", "clinical_metadata", "deep_history", "discover_archived",
                   "trickle_pages"),
    "team": ("care_team_metadata",),
    "stamps": ("metadata_shadow", "metadata_refresh_publish", "metadata_actors"),
    "notifications": ("notify.card_thread", "notify.reply_cards", "notify.card_thread_archive_min",
                      "notify.preview_privacy", "notify_max_age_h", "notify_all_replies",
                      "notify.batch.enabled", "notify.batch.window_minutes",
                      "notify.batch.night_start_hour", "notify.batch.night_end_hour"),
    "periodic": ("periodic_summary.enabled", "periodic_summary.morning_brief",
                 "periodic_summary.morning_brief_suppress_digest", "daily_digest.enabled",
                 "daily_digest.hour_jst", "daily_digest.include_names",
                 "daily_digest.compact_with_periodic", "daily_digest.skip_when_quiet"),
    "local": (),
    "ocr": ("attachment_ocr.enabled",),
    "extract": ("extract.patient_context.enabled", "extract.patient_context.publication",
                "extract.patient_state_context"),
    "signals": ("signals.notify", "signals.digest", "signals.digest_interval_h",
                "signals.self_reaction_response", "urgency_escalation.mode",
                "urgency_escalation.room_cooldown_min"),
    "semantic": ("semantic.extract_qc", "semantic.daily_request_budget"),
    "maintenance": ("update.mode", "auto_recovery.enabled", "drug_info_watch"),
}
_IMPACT = {
    "collection": "次の収集から使います。取り込む範囲を広げると、今の設定に従って通知や解析の対象も増えます。",
    "team": "次の収集から使います。取得を止めても投稿者の情報は表示します。",
    "stamps": "次のスタンプ取得から使います。送信できる職員は別に設定します。",
    "notifications": "次の通知から使います。プレビューに患者名や本文が出たり、既読の返信も届いたりします。送り先と操作できる人は変わりません。",
    "periodic": "次の配信判定から使います。設定に応じて配信回数や患者名の表示が変わります。朝のまとめ通知は患者通知の送り先に、まとめ配信は設定済みの専用の送り先に届きます。",
    "local": "このMacで使うAIはモデルの専用画面で確認してください。",
    "ocr": "次の読取りから使います。あらかじめ配信元のMacでOCRの実行ファイルを設定してください。",
    "extract": "次の解析から使います。外部AIを使う設定では患者情報の送信や費用が発生する場合があります。",
    "signals": "次の判定から使います。候補の表示には通知カード、緊急投稿の再確認には配信元のMacで通知間隔の設定が必要です。",
    "semantic": "次の解析から使います。外部Jevへの依頼上限の引き上げや対象の変更は配信元のMacで確認してください。",
    "maintenance": "次の定期確認から使います。新しい版の適用には別途承認が必要です。",
}
_NUMBERS = {
    "trickle_pages": ("1回にさかのぼるページ数", 1, 40),
    "daily_digest.hour_jst": ("朝のまとめ通知の時刻（日本時間）", 0, 23),
    "notify.card_thread_archive_min": ("スレッドのアーカイブ時間（設定の保存のみ・分）", 1, 10**9),
    "notify.batch.window_minutes": ("まとめる時間（分）", 15, 720),
    "notify.batch.night_start_hour": ("まとめた通知の保留開始（日本時間）", 0, 23),
    "notify.batch.night_end_hour": ("まとめた通知の保留終了（日本時間）", 0, 23),
    "notify_max_age_h": ("通知対象の期間（時間）", 1, 10**9),
    "signals.digest_interval_h": ("候補をまとめる間隔（時間）", 1, 10**9),
    "urgency_escalation.room_cooldown_min": ("同じ送り先への再確認の間隔（分）", 1, 10**9),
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
    if key == "signals.digest_interval_h":
        return DIGEST_INTERVAL_H
    if key == "periodic_summary.morning_brief_suppress_digest":
        return setup_wizard.get_key(cfg, "periodic_summary.morning_brief") is not False
    if key == "semantic.daily_request_budget":
        return 0 if setup_wizard.has_key(cfg, "semantic.mode") else DAILY_REQUEST_LIMIT
    return proposed


def _valid(field, value):
    if field["type"] == "bool":
        return type(value) is bool
    if field["type"] == "int":
        return type(value) is int and field["min"] <= value <= field["max"]
    return isinstance(value, str) and any(value == choice["value"] for choice in field["choices"])


def _field(cfg, key):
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
    if key == "urgency_escalation.mode" and not setup_wizard.has_key(cfg, "urgency_escalation.room_cooldown_min"):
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


def sections(cfg: dict) -> list[dict]:
    """Return only named fields, never a config block, a credential or a patient scope."""
    if not isinstance(cfg, dict):
        raise ValueError("settings_invalid")
    return [{"id": name, "title": title, "impact": _IMPACT[name],
             "fields": [field for key in _FIELDS[name] if (field := _field(cfg, key)) is not None]}
            for name, (title, _) in setup_sections.SECTIONS.items() if name in _FIELDS]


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
