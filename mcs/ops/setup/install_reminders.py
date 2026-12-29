"""Expose reminder intervals without granting a delivery route or inferring operator consent."""
from __future__ import annotations

import notify_scope
import notify_urgent
import setup_wizard
import summary_schedule


_MODE = "urgency_escalation.mode"
_COOLDOWN = "urgency_escalation.room_cooldown_min"
_URGENT = {
    _COOLDOWN: ("同じ送り先への再確認の間隔（分）", None,
                "記録だけの場合も、通知する場合も入力が必要です。同じ患者の再確認をこの時間だけ空けます。"),
    "urgency_escalation.after_min": ("最初の再確認までの時間（分）", 30,
                                     "まちそいの緊急通知は最初の同期時刻から、通知カードは初回の配送確認時刻から数えます。"
                                     "カードの配送後に判定が付くと、この時間を待たずに知らせる場合があります。"),
    "urgency_escalation.repeat_min": ("再確認を繰り返す間隔（分）", 60,
                                      "同じ投稿について、前の再確認から次の再確認まで待つ時間です。"),
    "urgency_escalation.request_after_min": ("自事業所宛ての依頼を再確認するまでの時間（分）", 240,
                                             "緊急でない依頼は、まちそいではMCSの投稿時刻（不明なら同期時刻）、通知カードでは初回の配送確認時刻から48時間以内が対象です。"
                                             "まちそいでは「最初の再確認までの時間」とこの時間の両方が過ぎてから再確認します。"),
    "urgency_escalation.max_repeats": ("投稿ごとの再通知の上限（回）", 2,
                                       "0にすると確認を促す再通知を繰り返しません。"),
    "urgency_escalation.max_per_day": ("1日の再確認の上限（回）", 10,
                                       "まちそいと通知カードで別々に数えます。0にすると再確認を止めます。"),
}
_PERIODIC = {
    "periodic_summary.max_late_min": ("まとめ配信の遅れを許容する時間（分）", summary_schedule.LATE_MAX_MIN,
                                      "予定時刻を過ぎた場合、この時間内なら直近の回を配信します。"),
    "periodic_summary.first_window_h": ("初回のまとめ配信でさかのぼる時間（時間）", summary_schedule.FIRST_WINDOW_H,
                                        "前回の配信範囲が分からない場合に使います。最大24時間です。"),
}
URGENT_FIELDS = (_MODE, *_URGENT)
PERIODIC_FIELDS = tuple(_PERIODIC)
_INT_FIELDS = {"urgency_escalation.max_repeats", "urgency_escalation.max_per_day", "periodic_summary.max_late_min"}
_MAX = {"periodic_summary.max_late_min": 720, "periodic_summary.first_window_h": 24}


def reminder_field(cfg, key):
    """Return an allowlisted scalar, never the full saved policy or an unexpected value."""
    if key not in URGENT_FIELDS and key not in PERIODIC_FIELDS:
        return None
    section, _, leaf = key.partition(".")
    block = cfg.get(section, {})
    if not isinstance(block, dict):
        return None
    field = {"key": key, "specified": leaf in block}
    if key == _MODE:
        mode = block.get(leaf, "off")
        modes = ("off", "shadow", "on")
        if mode not in modes:
            return None
        label, help_text = setup_wizard.FEATURES[key]
        return {**field, "label": label, "help": help_text, "type": "choice", "value": mode,
                "choices": [{"value": m, "label": setup_wizard.choice_label(key, m)} for m in modes]}
    label, default, help_text = _URGENT[key] if key in _URGENT else _PERIODIC[key]
    value = block.get(leaf, default)
    maximum = _MAX.get(key, 10**9)
    field.update(label=label, help=help_text, value=value, max=maximum)
    if key in _INT_FIELDS:
        minimum = 1 if key in PERIODIC_FIELDS else 0
        if type(value) is not int or not minimum <= value <= maximum:
            return None
        return {**field, "type": "int", "min": minimum}
    field.update(type="number", min=0, minExclusive=True)
    if key == _COOLDOWN and leaf not in block:
        return {**field, "nullable": True}
    if type(value) not in (int, float) or not 0 < value <= maximum:
        return None
    return field


def reminder_problem(cfg, result):
    """Check only changed reminder settings. A stop must remain possible without a route."""
    if not any(key in result for key in URGENT_FIELDS):
        return None
    policy = cfg.get("urgency_escalation", {})
    if not isinstance(policy, dict):
        return "settings_invalid"
    updated = {**policy, **{key.partition(".")[2]: result[key] for key in URGENT_FIELDS if key in result}}
    mode = updated.get("mode", "off")
    if mode == "off":
        return None
    if "room_cooldown_min" not in updated:
        return "settings_cooldown_required"
    trial = {"urgency_escalation": updated}
    if notify_urgent.settings(trial) is None or any(reminder_field(trial, key) is None for key in URGENT_FIELDS):
        return "settings_invalid"
    if mode == "on" and (not notify_scope.interactive_enabled(cfg) or notify_scope.delivery_scope(cfg) is None
                         or setup_wizard.item_problem(cfg, _MODE, mode)):
        return "settings_notification_not_configured"
    return None
