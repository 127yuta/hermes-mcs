"""Describe the monitoring and maintenance settings an administrator can edit."""
from backup_config import validate_backup_config
from health_policy import DEFAULT_MAX_MISSED, DEFAULT_OCR_RETAINED_WARN_DAYS, DEFAULT_TICK_S
from health_recovery import DEFAULT_MAX_ATTEMPTS, DEFAULT_WINDOW_S

# The backup policy has no upper bound. Edit only exact browser integers.
_MAX_SAFE_INTEGER = 2**53 - 1

MONITORING: dict[str, tuple] = {
    "health.tick_interval_s": (
        "number", "状態監視の基準間隔（秒）",
        "収集や文字読み取りの記録が古くなったかを判断する基準です。処理の実行間隔は変わりません。",
        DEFAULT_TICK_S, 0, 86400),
    "health.max_missed_runs": (
        "int", "動作記録の遅れを許す回数（回）",
        "基準間隔にこの回数分の猶予を加えます。判定時間は小数点以下を切り捨て、最短で1秒です。",
        DEFAULT_MAX_MISSED, 0, 100),
    "health.attachment_ocr_retained_warn_days": (
        "int", "文字読み取り用の原本の警告基準（日）",
        "添付ファイルの取得からこの日数を過ぎた原本を、警告の対象にします。保存期間は変わりません。",
        DEFAULT_OCR_RETAINED_WARN_DAYS, 1, 3650),
    "backup.verify_interval_s": (
        "int", "バックアップの検証期限（秒）",
        "前回の検証からこの時間を過ぎると警告します。バックアップの実行時刻は変わりません。",
        None, 1, _MAX_SAFE_INTEGER),
    "backup.drill_interval_s": (
        "int", "バックアップの復元訓練の期限（秒）",
        "前回の復元訓練からこの時間を過ぎると警告します。定期訓練に別の期限があれば、その期限も適用します。",
        None, 1, _MAX_SAFE_INTEGER),
    "auto_recovery.max_attempts": (
        "int", "自動再起動の上限（回）",
        "自動復旧がオンのとき、常駐処理の再起動を試す回数を制限します。",
        DEFAULT_MAX_ATTEMPTS, 1, 10),
    "auto_recovery.window_s": (
        "int", "自動再起動の回数を数える期間（秒）",
        "この期間が過ぎると、再起動を試した回数をゼロから数え直します。",
        DEFAULT_WINDOW_S, 3600, 7 * 86400),
    "update.include_prerelease": (
        "bool", "更新候補に試験版を含める",
        "更新の確認がオンのとき、試験版も通知と承認の対象にします。適用には引き続き承認が必要です。",
        False, None, None),
}


def available(cfg: dict, key: str) -> bool:
    """Expose backup deadlines only for an explicitly enabled, complete configuration."""
    if key not in MONITORING:
        return False
    if not key.startswith("backup."):
        return True
    backup = cfg.get("backup")
    return (isinstance(backup, dict) and backup.get("enabled") is True
            and validate_backup_config(backup) is None)
