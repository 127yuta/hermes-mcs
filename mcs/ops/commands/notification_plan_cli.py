"""通知の取消とOCR警報の受付で、計画・本人確認・再開に使う操作案内をそろえる。"""
from pathlib import Path

from cli_args import operator_hint


def add_plan_arguments(command) -> None:
    """Share the inputs for applying a private notification or OCR review plan."""
    command.add_argument("--plan", type=Path, required=True, help="確認した計画のJSONファイル（非公開）")
    command.add_argument("--command-id", required=True, help="操作ID（小文字のUUID）。中断後は同じIDと同じ内容で確認")
    command.add_argument("--actor", required=True, help="操作者の識別名（120文字以内）")
    command.add_argument("--reason", required=True, help="確認した理由（2000文字以内）。患者情報・本文・秘密を含めない")
    command.add_argument("--confirm-human", action="store_true", help="必須。対象と理由を人が確認した後に指定")
    command.add_argument("--wait-seconds", type=int, default=0,
                         help="実行ロックの待機上限（0〜600秒、既定0）。更新ロックは待機しない")


def rejection_hint(code):
    """Show instructions for known conditions without copying arguments or exception details."""
    if code == "command_id_conflict":
        text = "この操作IDには別の内容が記録されています。最初の計画・操作者・理由と照合してください。"
    elif code in ("bad_plan", "ocr_ack_plan_invalid"):
        text = "計画のJSONファイルを読み取れません。指定したファイルが計画の出力か確認してください。"
    elif code in ("stale_plan", "ocr_ack_target_changed", "initial_history_source_changed", "ocr_ack_state_changed"):
        text = "計画を作成したときから状態が変わりました。前の計画を保管し、最新の状態を確かめてください。"
    elif code == "operation_lock_held":
        text = "ほかの処理が実行中です。処理が終わるのを待ってください。"
    elif code in ("lifecycle_operation_pending", "restore_delivery_held"):
        text = "更新や復元に伴い操作が止まっています。更新・復元の状況と配送保留の有無を確認してください。"
    elif code == "backup_disk_low":
        text = "変更前の記録を退避する容量が足りません。保存先の空き容量を確認してください。"
    elif code in ("human_confirmation_reason_and_identity_required", "ocr_ack_confirmation_required"):
        text = "操作ID・操作者・理由を確認し、対象を人が確認した場合だけ --confirm-human を指定してください。"
    elif code == "bad_wait_seconds":
        text = "--wait-seconds は0〜600秒で指定してください。"
    elif code in ("worker_not_stopped", "worker_stop_unverified"):
        text = "配送処理の停止を確認できません。対象の送信先でワーカーやアダプターが停止しているか確認してください。"
    elif code in ("notification_already_issued", "notice_delivery_not_proven_unsent", "text_delivery_progress_present"):
        text = "この状態の通知は取り消せません。送信先と配送記録を照合してください。"
    elif code == "ocr_ack_already_acknowledged":
        text = "すでに受付記録があります。新しい操作IDで繰り返さず、元の記録を確認してください。"
    else:
        text = "操作を受け付けませんでした。対象と実行条件を確認してください。"
    operator_hint(text)


def unverified_hint():
    """Warn against a fresh submission. A replay with no saved receipt could act."""
    operator_hint("結果を確認できません。別のIDで繰り返さず、初回の操作IDと計画で受領記録を確認してください。"
                  "記録がなければ同じIDでも操作が実行される可能性があります。")
