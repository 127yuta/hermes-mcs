"""Guide setup answers and dictionary consent before the caller saves configuration."""
from __future__ import annotations

import copy
from functools import cache
import re

from chat_destination import patient_delivery_off
from cli_args import print_guidance as _tell, terminal_text, terminal_value
from mcs_config import positive_number_problem, transport_enabled
import member_epoch
from setup_sections import SECTIONS, Selection, parse_sections, selected_entries
from summary_schedule import configured_target as _summary_target

# Item = (dotted key, kind, default, description, gate).
#   kind: req | opt | bool | int | num | reqnum | csv | intlist | choice:a,b,...
#   req* kinds loop until a value is given; everything else accepts an
#   empty answer meaning "keep current, else the shown default".
#   gate(cfg) hides keys whose feature is off — discord.* only exists
#   when interactive delivery is on, digest knobs only when signals
#   notify, semantic details only when a mode is enabled.
# Every on/off item also has a FEATURES entry: the one-line explanation
# shown above its question.
UNSET = object()
BACK = object()
_USE_LOGIN_ID = object()

def _discord_on(cfg):
    return transport_enabled(cfg, "discord")


def _slack_on(cfg):
    return transport_enabled(cfg, "slack")


def _slack_connect_on(cfg):
    """Slack connection identity is also needed for text-only targets:
    channel provisioning binds team/application/profile even when cards
    stay off. Card-only fields keep the narrower _slack_on gate."""
    targets = (cfg.get("notify_target"), _summary_target(cfg))
    return _slack_on(cfg) or any(isinstance(t, str) and t.startswith("slack:") for t in targets)


def _system_channel_target(cfg, transport):
    """A secondary connection can use its system channel, never as a patient or card channel."""
    patient = cfg.get("notify_target")
    system = cfg.get("notify_system_target")
    if (get_key(cfg, "notify.interactive") != transport and patient not in (None, "", "slack:new")
            and not str(patient).startswith(transport + ":")
            and isinstance(system, str) and system.startswith(transport + ":")):
        return system
    return None


def _lineworks_on(cfg):
    # LINE WORKS text delivery uses the independent adapter in both runtimes,
    # so a text-only target needs the same connection scope as cards.
    return transport_enabled(cfg, "lineworks") or any(
        isinstance(t, str) and t.strip().startswith("lineworks:")
        for t in (cfg.get("notify_target"), cfg.get("notify_system_target"), _summary_target(cfg)))


def lineworks_setup_mode(cfg):
    """Return only the kind of LINE WORKS guidance needed after the wizard saves."""
    if not _lineworks_on(cfg):
        return "off"
    return "cards" if get_key(cfg, "notify.interactive") == "lineworks" else "text"


def _cards_on(cfg):
    return (cfg.get("notify") or {}).get("interactive") \
        in ("discord", "slack", "lineworks")


def workspace_default(cfg):
    """Offer a local-first choice without resetting an existing channel, card or summary route."""
    notify = cfg.get("notify", {})
    return (isinstance(notify, dict) and notify.get("interactive", "off") == "off"
            and cfg.get("notify_target", "off") == "off"
            and cfg.get("notify_system_target", "off") == "off" and not _summary_target(cfg))


def workspace_only(cfg):
    """No regular, system or summary destination. Private previsit delivery is independent."""
    return cfg.get("notify_target") == "off" and workspace_default(cfg)


def private_previsit_notice(cfg):
    """Describe the existing approval without assuming a visit or recipient is eligible."""
    if "private_previsit" in cfg:
        from private_previsit import rollout_enabled
        if rollout_enabled(cfg):
            return ("訪問前の個別通知は有効です。訪問予定などの条件がそろうと、"
                    "承認済みの担当職員にLINE WORKSで患者情報を送ります。")
    return ""


def show_notification_scope(cfg):
    """Use the same delivery explanation before saving and in local diagnostics."""
    if workspace_only(cfg):
        _tell("  新着はまちそいで確認します。通常の患者通知と運用通知はオフです。")
    if notice := private_previsit_notice(cfg):
        _tell(f"  {notice}")


def _ask_destination(cfg):
    return not workspace_only(cfg)


def _signals_on(cfg):
    return (cfg.get("signals") or {}).get("notify") is True


def _digest_on(cfg):
    return not patient_delivery_off(cfg) and (cfg.get("daily_digest") or {}).get("enabled") is True


def _summary_on(cfg):
    return (cfg.get("periodic_summary") or {}).get("enabled") is True


def _semantic_on(cfg):
    m = (cfg.get("semantic") or {}).get("mode", "auto")
    return m != "off"


def _reply_cards_apply(cfg):
    # Slack always uses reply cards and LINE WORKS has no thread to hold one.
    return _discord_on(cfg) and get_key(cfg, "notify.card_thread") is True


def _stamp_operators_set(cfg):
    """Offer the switch even when sending is off, so a registered operator can be enabled again."""
    import stamp_contract
    from mcs_config import board_writable

    stamps = cfg.get("stamps")
    operators = stamp_contract.operator_set(stamps)
    if _cards_on(cfg):
        return bool(operators)
    return (board_writable(cfg) and not stamp_contract.config_error(stamps)
            and any(actor.startswith("homecare:") for actor in operators))


def _ocr_on(cfg):
    return get_key(cfg, "attachment_ocr.enabled") is True


def _patient_context_on(cfg):
    return get_key(cfg, stored_key(cfg, "extract.patient_context.enabled")) is not False


def _installed_ocr():
    """The OCR command the installer's --with-yomitoku puts in the MCS folder, when it is there."""
    import os
    from mcs_util import HOME
    path = os.path.join(HOME, "ocr-venv", "bin", "yomitoku")
    return path if os.path.isfile(path) else None


OCR_EXECUTABLE = _installed_ocr()


def _urgency_on(cfg):
    return get_key(cfg, "urgency_escalation.mode") in ("on", "shadow")


WIZARD = [
    ("使い方とMCSのアカウント", [
        ("runtime_mode", "choice:hermes,standalone", "hermes",
         "MCSの実行方法を選んでください", None),
        ("mcs_login_id", "req", None,
         "事業所で共有するMCSのログインID（入力は非表示です。パスワードはここに入力しません）"
         "\n  保存後は別の共有MCSアカウントに変更できません。", None),
    ]),
    ("外部チャットへの通知（任意）", [
        ("notify.interactive", "choice:off,slack,discord,lineworks", "off",
         "まちそいに加えて、外部チャットにも通知しますか？", None),
    ]),
    ("通知の送り先", [
        ("notify_target", "opt", None,
         "患者情報の送り先（患者ごとの文字通知を止めるには off。Slack新規作成は slack:new。カード利用時の新規作成は空欄。"
         "例: slack:<チャンネルID>、discord:<チャンネルID>、lineworks:<トークルームID>）", None),
        ("notify_system_target", "opt", None,
         "エラーや動作状況の通知先（Slackカード利用時は空欄で専用チャンネルを作成）", None),
    ]),
    ("まとめ配信（決めた時刻ごとの新着まとめ）", [
        ("periodic_summary.enabled", "bool", False,
         "新着を決めた時刻ごとに1通にまとめる「まとめ配信」を使いますか？"
         "（患者ごとの通知とは別に、薬局に関係する内容・入院・ご逝去の連絡を患者名と要約つきで並べ、"
         "それ以外は件数だけ伝えます。時刻は毎日8〜20時に60分おきで、設定の periodic_summary.schedule で変えられます）", None),
        ("periodic_summary.target", "opt", None,
         "まとめ配信の専用の送り先（Slack は slack:new で専用チャンネル #mcs-matome を自動で作成。"
         "Discord・LINE WORKS はチャンネル「MCSまとめ配信」を作り、"
         "discord:<チャンネルID>・lineworks:<トークルームID> の形で指定。作成済みなら slack:<チャンネルID>。"
         "空欄=チャットへは送らず記録だけ残す）", _summary_on),
        ("periodic_summary.morning_brief", "bool", True,
         "朝の最初のまとめ配信に、要対応と本日訪問の注意点を同梱しますか？（いいえ=朝も新着だけ）", _summary_on),
        ("periodic_summary.morning_brief_suppress_digest", "bool", True,
         "朝のまとめ配信に同梱できた日は、単独の朝のまとめ通知を控えますか？（いいえ=両方を送信）", _summary_on),
    ]),
    ("LINE WORKSの接続先と操作できる人", [
        ("notify.lineworks.profile", "req", "default",
         "このLINE WORKS接続を区別する名前（通常はdefault）", _lineworks_on),
        ("notify.lineworks.application_id", "req", None,
         "LINE WORKS Bot ID", _lineworks_on),
        ("notify.lineworks.team_id", "req", None,
         "LINE WORKS ドメインID", _lineworks_on),
        ("notify.lineworks.channel_id", "req", None,
         "配信先トークルームのチャンネルID", _lineworks_on),
        ("notify.lineworks.allowed_user_ids", "reqcsv", None,
         "操作を許可するユーザーID・カンマ区切り（必須）", _lineworks_on),
        ("notify.lineworks.project_ids", "reqintlist", None,
         "配信・操作を許可するMCSプロジェクトID・カンマ区切り（必須）", _lineworks_on),
        ("notify.lineworks.project_ids_auto", "bool", False,
         "公開済みscope snapshotからプロジェクトを解決（通常はオフ）", _lineworks_on),
    ]),
    ("Slackの接続先と操作できる人", [
        ("notify.slack.profile", "req", "default",
         "この接続先を区別する名前（プロファイル名。通常はdefault）", _slack_connect_on),
        ("notify.slack.application_id", "req", None,
         "Slack アプリID（Aで始まるID）", _slack_connect_on),
        ("notify.slack.team_id", "req", None,
         "Slack ワークスペース（team）ID（Tで始まるID）", _slack_connect_on),
        ("notify.slack.channel_id", "opt", None,
         "カードの投稿先チャンネルID（CまたはGで始まるID。カードを使わないときは、患者情報かまとめ配信の送り先のチャンネルID。"
         "新規作成は空欄）", _slack_connect_on),
        ("notify.slack.allowed_user_ids", "reqcsv", None,
         "操作を許可するSlackユーザーID・カンマ区切り（Uで始まるID。作成したチャンネルへ招待）", _slack_connect_on),
        ("notify.slack.project_ids_auto", "bool", True,
         "公開済みscope snapshotからプロジェクトを自動解決（初回導入時は推奨）", lambda cfg: cfg.get("runtime_mode") == "standalone" and _slack_on(cfg)),
        ("notify.slack.project_ids", "intlist", [],
         "閲覧・操作を許可するMCSプロジェクトID・カンマ区切り（自動解決がオンなら空欄可）", lambda cfg: cfg.get("runtime_mode") == "standalone" and _slack_on(cfg)),
    ]),
    ("Discordの接続先と操作できる人", [
        ("notify.discord.profile", "req", "default",
         "この接続先を区別する名前（プロファイル名。通常はdefault）", _discord_on),
        ("notify.discord.application_id", "req", None,
         "Discord アプリケーションID", _discord_on),
        ("notify.discord.guild_id", "req", None,
         "Discord サーバーID", _discord_on),
        ("notify.discord.channel_id", "req", None,
         "カードの投稿先チャンネルID", _discord_on),
        ("notify.discord.allowed_user_ids", "reqcsv", None,
         "操作を許可するDiscordユーザーID・カンマ区切り", lambda cfg: cfg.get("runtime_mode") == "standalone" and _discord_on(cfg)),
        ("notify.discord.allowed_role_ids", "csv", None,
         "操作を許可するDiscordロールID（@everyone不可・空欄可）", lambda cfg: cfg.get("runtime_mode") == "standalone" and _discord_on(cfg)),
        ("notify.discord.project_ids_auto", "bool", True,
         "公開済みscope snapshotからプロジェクトを自動解決（初回導入時は推奨）", lambda cfg: cfg.get("runtime_mode") == "standalone" and _discord_on(cfg)),
        ("notify.discord.project_ids", "intlist", [],
         "閲覧・操作を許可するMCSプロジェクトID・カンマ区切り（自動解決がオンなら空欄可）", lambda cfg: cfg.get("runtime_mode") == "standalone" and _discord_on(cfg)),
        ("notify.operator", "opt", None,
         "運用者の Discord ユーザーID（空欄可）", _discord_on),
    ]),
    ("通知のまとめ方と対象期間", [
        ("notify.card_thread", "bool", True,
         "カードの詳細をスレッドに表示しますか？", lambda cfg: _slack_on(cfg) or _discord_on(cfg)),
        ("notify.reply_cards", "bool", True,
         "後から届いた返信を1件ずつ別のカードで表示しますか？", _reply_cards_apply),
        ("notify.card_thread_archive_min", "int", 10080,
         "アーカイブ時間（分・保存のみ）。10080分は7日です。自動ではアーカイブしません", lambda cfg: _slack_on(cfg) or _discord_on(cfg)),
        ("notify.preview_privacy", "choice:full,initial,minimal", "full",
         "ロック画面などに出る通知プレビューを選んでください。カードの本文は変わりません", _cards_on),
        ("notify.route_epoch", "int", 1,
         "通知先の変更を区別する番号（通常はそのまま。通知先を変更する場合のみ1増やす）", _cards_on),
        ("notify_bot_profile", "opt", None,
         "通知に使うHermesの設定名（複数の接続設定がある場合のみ入力）",
         lambda cfg: _ask_destination(cfg) and cfg.get("runtime_mode") != "standalone"),
        ("notify_max_age_h", "num", None,
         "何時間前までの投稿を通知しますか？（空欄=制限なし。期間内に新しく取り込んだ投稿は既読でも通知）", _ask_destination),
        ("notify_all_replies", "bool", False,
         "新着の返信を既読でも通知しますか？（上の通知期間を適用。初回の履歴は対象外）", _ask_destination),
        ("hermes_bin", "opt", None,
         "hermes コマンドのパス（空欄=自動検出）", lambda cfg: cfg.get("runtime_mode") != "standalone"),
    ]),
    ("朝のまとめ通知", [
        ("daily_digest.enabled", "bool", False,
         "朝に1日分のまとめを患者通知の送り先に送りますか？", lambda cfg: not patient_delivery_off(cfg)),
        ("daily_digest.hour_jst", "int", 8,
         "日次ダイジェストを送る時刻（JST・0-23時）", _digest_on),
        ("daily_digest.include_names", "bool", False,
         "朝のまとめ通知の一覧に患者名を添えますか？",
         _digest_on),
        ("daily_digest.scope", "opt", None,
         "日次ダイジェストの対象患者（例: station:○○ / project:1,2 / days:3。空欄=全患者）",
         _digest_on),
        ("daily_digest.compact_with_periodic", "bool", True,
         "まとめ配信を使う日は、日次サマリーから新着の重複を省いて1行でつなぎますか？（いいえ=従来どおり両方を表示）",
         _digest_on),
        ("daily_digest.skip_when_quiet", "bool", True,
         "要対応も新着もない静かな朝は、日次サマリーを送らず省略しますか？（いいえ=毎朝送信）",
         _digest_on),
    ]),
    ("MCSの操作（まちそい・通知カード共通）", [
        ("stamps.enabled", "bool", True,
         "登録した操作者がMCSへスタンプを送れるようにしますか？",
         _stamp_operators_set),
    ]),
    ("取り込む投稿と履歴", [
        ("self_posts", "bool", False,
         "自分がMCSに投稿した内容も取り込んで通知しますか？（未読一覧には自分の投稿が含まれない"
         "ため、最新の投稿を別途確認します）", None),
        ("metadata_shadow", "bool", False,
         "未読のまま取得できることを確かめ、運用に合意したうえで、スタンプを定期的に取り直しますか？",
         None),
        ("metadata_refresh_publish", "bool", False,
         "未読のまま取得できることと照合結果を確認したうえで、取り直したスタンプを表示しますか？",
         None),
        ("metadata_actors", "bool", False,
         "スタンプを押した人の氏名・所属・職種を取得し、期限を設けずに保存しますか？",
         None),
        ("care_team_metadata", "bool", member_epoch.DEFAULT_ENABLED,
         "他職種一覧に、投稿していない参加メンバーの職種も表示しますか？",
         None),
        ("clinical_metadata", "bool", False,
         "詳しい情報を収集するときに、登録薬剤・検査項目・観測値も取り込みますか？",
         None),
        ("deep_history", "bool", True,
         "初回に過去の投稿もすべて取り込みますか？（件数によって時間がかかります）", None),
        ("discover_archived", "bool", False,
         "MCSでアーカイブ済みの患者も取り込みますか？", None),
        ("trickle_pages", "int", 3,
         "1回の実行で履歴を遡るページ数（1-40）", None),
        ("job_budget_seconds", "num", None,
         "内部処理の秒数（保存のみ、空欄可）。収集や意味解析の制限時間は変わりません", None),
    ]),
    ("このMacで動くAI（通常はEnterで進めます）", [
        ("local_llm.url", "opt", None,
         "AIの接続先URL（通常は空欄。既定は http://127.0.0.1:8080/v1/chat/completions。指定する場合は /v1/chat/completions まで入力してください。外部URLは指定できません）",
         None),
        ("local_llm.model", "opt", None,
         "AIモデル名（通常は空欄。導入時はMacの性能に合わせたQwenが選ばれます。別のモデルを導入した場合のみ指定）", None),
    ]),
    ("添付資料と患者のまとめ", [
        ("attachment_ocr.enabled", "bool", False,
         "添付の画像・PDFから文字を読み取りますか？（追加OCRの導入が必要）", None),
        ("attachment_ocr.executable", "req", OCR_EXECUTABLE,
         "OCRの実行ファイルの絶対パス（標準の導入先は MCS のフォルダーの ocr-venv/bin/yomitoku）", _ocr_on),
        ("extract.patient_context.enabled", "bool", True,
         "患者ごとのまとめ（患者コンテキスト）を作りますか？", None),
        ("extract.patient_context.publication", "bool", True,
         "作成した患者コンテキストを閲覧できるようにしますか？", _patient_context_on),
        ("extract.patient_state_context", "bool", False,
         "以前の報告を新しい投稿の読み取りの参考に使いますか？（効果は確認中）", None),
    ]),
    ("確認が必要な内容の通知", [
        ("signals.notify", "bool", False,
         "確認が必要な内容の候補を通知カードに表示しますか？",
         lambda cfg: _cards_on(cfg) or _signals_on(cfg)),
        ("signals.digest", "bool", False,
         "複数候補をダイジェストにまとめて送る", _signals_on),
        ("signals.digest_interval_h", "num", None,
         "ダイジェストの間隔・時間（空欄=既定）", _signals_on),
        ("signals.self_reaction_response", "bool", False,
         "自分の承知・完了スタンプが付いた依頼を未応答の候補から外しますか？", None),
        ("urgency_escalation.mode", "choice:off,shadow,on", "off",
         "緊急度が高い投稿の再確認通知を使いますか？", None),
        ("urgency_escalation.room_cooldown_min", "reqnum", None,
         "同じ送り先へ再確認通知を続けて送らない時間（分）", _urgency_on),
        ("signals.self_organizations", "csv", None,
         "自施設名・カンマ区切り（空欄=MCSプロフィールから自動検出）",
         None),
        ("signals.self_professions", "csv", None,
         "自職種・カンマ区切り（同上）", None),
        ("signals.request_targets", "csv", None,
         "依頼先として数える宛名（空欄可）", None),
        ("signals.med_exclude_names", "csv", None,
         "薬剤判定から除外する語・カンマ区切り（空欄可）", None),
    ]),
    ("更新と保守", [
        ("update.mode", "choice:off,notify", "notify",
         "新しい版が出たときの扱いを選んでください", None),
        ("auto_recovery.enabled", "bool", True,
         "止まった処理や通知の自動復旧を使いますか？", None),
        ("drug_info_watch", "bool", True,
         "公開されている薬情報の更新を定期的に確認しますか？", None),
    ]),
    ("外部サービスによる追加解析", [
        ("semantic.mode", "choice:auto,off,shadow,assist,enforce", "auto",
         "auto=意味解析をこのMacのAIで実行し、Jevのキーがあれば外部Jevでも確認します。"
         "off=使わない / shadow=比較用 / assist=解析結果を使用 / enforce=承認済みの通知判断に使用", None),
        ("semantic.project_ids", "intlist", None,
         "対象プロジェクトID・カンマ区切り（autoで未指定なら全対象、手動有効化時は必須）",
         _semantic_on),
        ("semantic.extract_qc", "choice:off,annotate", "off",
         "抽出結果への監査注記（ローカルAI基本・Jevキー時は外部Jev確認）", _semantic_on),
        ("semantic.daily_request_budget", "int", None,
         "外部Jev要求の1日上限（Jev利用時・再試行込み、空欄=auto時10000・手動mode時0、最大10000、0=送信停止）", _semantic_on),
    ]),
]


# on/off item -> (short name, what the feature does): the explanation is shown above
# the question, and the name in the per-section list before saving.
FEATURES = {
    "notify.lineworks.project_ids_auto": ("LINE WORKSの対象の自動解決",
        "配信・操作を許可する患者グループを、公開済みの対象範囲の記録から自動で決めます。オフでは上で入力したIDだけを使います。"),
    "notify.slack.project_ids_auto": ("Slackの対象の自動解決",
        "閲覧・操作を許可する患者グループを、公開済みの対象範囲の記録から自動で決めます。オフでは次の項目でIDを指定します。"),
    "notify.discord.project_ids_auto": ("Discordの対象の自動解決",
        "閲覧・操作を許可する患者グループを、公開済みの対象範囲の記録から自動で決めます。オフでは次の項目でIDを指定します。"),
    "notify.card_thread": ("カードのスレッド",
        "Discordなどで詳細をスレッドにまとめます。Slackの投稿にはオフでも投稿ごとにスレッドが付きます。"),
    "notify.reply_cards": ("返信ごとのカード（Discord）",
        "Discordで、後から届いた返信を1件ずつ別のカードにして元の投稿のスレッドに表示します。オフでは1枚のカードにまとめます。"),
    "notify_all_replies": ("既読の返信も通知",
        "MCSですでに既読の返信も、新しく取り込んだときに通知します。"
        "オフでも、通知する期間（何時間前まで）を設定している場合は、期間内に新しく取り込んだ投稿を既読でも通知します。"),
    "periodic_summary.enabled": ("まとめ配信",
        "決めた時刻ごとに新着を1通にまとめ、専用の送り先へ配信します。薬局に関係する内容・入院・ご逝去の連絡は患者名と要約を含みます。"),
    "periodic_summary.morning_brief": ("朝のまとめ配信への同梱",
        "朝の最初のまとめ配信に、要対応と本日訪問の注意点を同梱します。オフでは朝も新着だけを配信します。"),
    "periodic_summary.morning_brief_suppress_digest": ("単独の朝のまとめ通知を控える",
        "朝のまとめ配信に同梱できた日は、単独の朝のまとめ通知を送りません。オフでは両方を送ります。"),
    "daily_digest.enabled": ("朝のまとめ通知",
        "毎朝1回、1日分の動きをまとめて、カードまたは患者ごとの文字通知と同じ送り先に送ります。"),
    "daily_digest.include_names": ("朝のまとめに患者名",
        "朝のまとめの一覧に患者名を添えます。オフではIDだけを載せます。"),
    "daily_digest.compact_with_periodic": ("朝のまとめの重複整理",
        "まとめ配信を使う日は、朝のまとめから新着の重複を省き、まとめ配信への1行の案内だけを残します。オフでは従来どおり両方を表示します。"),
    "daily_digest.skip_when_quiet": ("静かな朝は送信を省略",
        "要対応も新着もない朝は、朝のまとめを送りません。オフでは内容がなくても毎朝送ります。"),
    "self_posts": ("自分の投稿の取込み",
        "自分がMCSに投稿した内容も保存と通知の対象にします。"),
    "metadata_shadow": ("スタンプの再取得",
        "投稿に付いたスタンプを定期的に取り直して保存します。保存するだけで、画面や通知には出しません。"
        "未読のまま取得できることを確かめた環境でだけオンにします。"),
    "metadata_refresh_publish": ("再取得したスタンプの表示",
        "取り直したスタンプの結果を、カードや朝のまとめの表示に反映します。スタンプの再取得がオンのときに働きます。"),
    "metadata_actors": ("スタンプを押した人の表示",
        "スタンプを押した人の氏名・所属・職種を取得してスレッドに表示します。氏名は期限を設けずに保存します。"
        "スタンプの再取得がオンのときに働きます。"),
    "care_team_metadata": ("参加メンバーの職種の取得",
        "新規導入でも更新でも、未指定ならオンです。オフにした設定は更新後も維持します。"
        "本人確認済みのMCSで、個人の部屋ごとに24時間以上あけて参加メンバーを取得します。"
        "他職種一覧には事業所と職種を表示します。この取得で氏名や連絡先は保存しません。投稿者の情報はオフでも表示します。"),
    "clinical_metadata": ("登録薬剤・検査値の取得",
        "MCSに登録されている薬剤・検査項目・観測値を取得して保存します。既読にする操作は行いません。"),
    "deep_history": ("初回の過去投稿の取込み",
        "初回に過去の投稿をさかのぼって保存し、検索や患者ごとのまとめに使えるようにします。"),
    "discover_archived": ("アーカイブ済み患者の取込み",
        "MCSでアーカイブ済みの患者グループも収集の対象にします。"),
    "signals.notify": ("確認が必要な候補の表示",
        "返信のない依頼など、確認が必要そうな内容の候補を通知カードに表示します。カード通知を使う場合に選べます。"),
    "signals.digest": ("候補のまとめ通知",
        "候補が複数あるとき、1件ずつではなく1つの通知にまとめて送ります。"),
    "signals.self_reaction_response": ("自分のスタンプで依頼を対応済みに",
        "依頼の投稿に自分の「承知」「完了」スタンプが付いていたら、返信がなくても未応答の候補から外します。"
        "スタンプを取得できた投稿だけが対象です。"),
    "update.mode": ("新しい版の扱い",
        "新しい版が公開されたときに、知らせるかどうかを選びます。知らせる場合は、毎朝GitHubへ接続して確かめます。自動では適用しません"
        "（以前の「自動」（auto）の設定も、知らせるだけになります）。"
        "画面とチャットから更新を実行できるのは、mcs update developers で登録した人だけです。"),
    "stamps.enabled": ("MCSへのスタンプ送信",
        "書き込み可能なまちそいと通知カードに共通の設定です。送信のたびに操作者本人の操作と承認の記録が必要です。"),
    "attachment_ocr.enabled": ("添付の文字読取り（OCR）",
        "添付された画像やPDFの文字をこのMacの中で読み取り、原資料として保存します。"),
    "extract.patient_context.enabled": ("患者コンテキストの作成",
        "患者ごとに、これまでの投稿と添付をまとめた「患者コンテキスト」をこのMacで作ります。外部AIの利用を設定している場合は、外部AIでも作成が進みます。"),
    "extract.patient_context.publication": ("患者コンテキストの表示",
        "作成した患者コンテキストを、その患者を閲覧できる人に表示します。オフでは作成だけ行い、表示しません。"),
    "extract.patient_state_context": ("以前の報告を読取りの参考に",
        "同じ患者の以前の報告を、新しい投稿を読み取るときの参考情報として渡します。読み取りは通常このMacのAIで行います。"
        "保存済み投稿の再抽出に外部AIを使う期間を設定している場合は、参考情報も本文と一緒にその外部AIへ送ります。"),
    "urgency_escalation.mode": ("緊急投稿の再確認通知",
        "緊急度が高いと判定された投稿に反応がないとき、時間をおいて再確認の通知を送ります。"
        "「記録だけ」では通知を送らずに判定の記録だけを残します。"
        "通知するには LINE WORKS のカード通知か、Slack・Discord のカード通知とスレッドが必要です。"),
    "drug_info_watch": ("薬情報の更新確認",
        "添付文書など、公開されている薬情報が更新されていないかを定期的に確認します。患者の投稿本文は送りません。"),
    "auto_recovery.enabled": ("自動復旧",
        "常駐処理の再起動や通知の修復を、安全を確認できた場合に限り自動で行います。"),
}

# The on/off features the recommended course also asks about; the detailed course asks every item.
RECOMMENDED_FEATURES = frozenset({
    "notify.reply_cards", "daily_digest.enabled", "signals.notify", "stamps.enabled",
    "update.mode"})
# Features whose recommended value is the runtime default: keeping it on an unset
# item stores nothing, so a later release that changes the default still applies.
FOLLOWS_RELEASE_DEFAULT = frozenset({
    "care_team_metadata",
    "notify.reply_cards", "daily_digest.enabled", "signals.notify",
    "signals.self_reaction_response", "stamps.enabled", "attachment_ocr.enabled",
    "periodic_summary.enabled", "periodic_summary.morning_brief",
    "periodic_summary.morning_brief_suppress_digest",
    "daily_digest.compact_with_periodic", "daily_digest.skip_when_quiet",
    "extract.patient_context.enabled", "extract.patient_context.publication",
    "extract.patient_state_context", "urgency_escalation.mode", "update.mode",
    "auto_recovery.enabled", "drug_info_watch"})

# A block a config still keeps under its earlier name is read and written under that name, as the runtime does.
_LEGACY_BLOCKS = {"extract.patient_context": "extract.patient_context_nightly"}


def stored_key(cfg: dict, key: str) -> str:
    """The key this config keeps the item under: the earlier block name while only that block exists, else the key."""
    for block, legacy in _LEGACY_BLOCKS.items():
        if key.startswith(block + ".") and not has_key(cfg, block) and has_key(cfg, legacy):
            return legacy + key[len(block):]
    return key


def get_key(cfg: dict, dotted: str):
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def has_key(cfg: dict, dotted: str) -> bool:
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def set_key(cfg: dict, dotted: str, val):
    if dotted == "semantic.mode" and val == "auto":
        val = UNSET
    parts = dotted.split(".")
    if val is UNSET:
        chain = [cfg]
        for p in parts[:-1]:
            nxt = chain[-1].get(p)
            if not isinstance(nxt, dict):
                return
            chain.append(nxt)
        if parts[-1] not in chain[-1]:
            return
        del chain[-1][parts[-1]]
        # A block this removal leaves empty goes too: a bare notify.slack {}
        # is rejected at save, so going back must not leave one behind.
        for depth in range(len(parts) - 1, 0, -1):
            if chain[depth]:
                break
            del chain[depth - 1][parts[depth - 1]]
        return
    cur = cfg
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = cur[p] = {}
        cur = nxt
    cur[parts[-1]] = val


# Items whose validator rule compares them with an item answered earlier: the
# later answer is judged together with those earlier ones, and the mismatch the
# validator reports under their key is shown for the later answer.
# Items whose validator reports a bad value under the block name rather than the item key.
_REPORTED_UNDER_BLOCK = {"attachment_ocr.executable", "urgency_escalation.room_cooldown_min"}
_CHECKED_WITH_EARLIER = {
    "notify.lineworks.channel_id": ("notify_target", "notify_system_target"),
    # The @everyone role id equals the server id, so a role is judged against it.
    "notify.discord.allowed_role_ids": ("notify.discord.guild_id",),
    # The re-check notice needs a place to go: card threads or LINE WORKS.
    "urgency_escalation.mode": ("notify.card_thread",),
    "urgency_escalation.room_cooldown_min": ("urgency_escalation.mode",),
    "periodic_summary.morning_brief_suppress_digest": ("periodic_summary.morning_brief",),
}


def item_problem(cfg: dict, key: str, value) -> str | None:
    """Return why this answer alone is invalid, or None when it can be accepted.

    Only the answered item is judged, on an otherwise empty config that keeps the
    runtime mode and the notification format chosen earlier (items such as
    signals.notify are valid only together with it), plus the earlier items it
    must agree with, so nothing that depends on items asked later is rejected
    here. The full validation before saving still covers the other combinations."""
    from mcs_config import entry_problems, validate_config
    unanswered = value is UNSET or value is None
    if key == "stamps.enabled" and value is True and has_key(cfg, key):
        # Only an explicit true needs the account id; the unset default and false are always accepted.
        import mcs_account
        if mcs_account.account_user_id(cfg) is None:
            return ("MCSアカウントのユーザーIDが未設定のため、オンを保存できません。"
                    "いいえを選ぶか、MCSへのログイン設定でユーザーIDを登録してから設定してください。")
    if key == "notify_target" and (
            value == "slack:new"
            or unanswered and get_key(cfg, "notify.interactive") == "slack"):
        return None  # the Slack setup creates the patient channel after confirmation
    probe = {}
    if "runtime_mode" in cfg:
        probe["runtime_mode"] = cfg["runtime_mode"]
    if has_key(cfg, "notify.interactive"):
        probe["notify"] = {"interactive": get_key(cfg, "notify.interactive")}
    group, _, leaf = key.partition(".")
    if group == "notify" and leaf.split(".")[0] in ("slack", "discord"):
        # The scope checks run only for the active transport, and an empty
        # project list is valid while the scope resolves projects automatically.
        transport = leaf.split(".")[0]
        probe["notify"] = {"interactive": transport}
        if get_key(cfg, f"notify.{transport}.project_ids_auto") is True:
            probe["notify"][transport] = {"project_ids_auto": True}
    related = _CHECKED_WITH_EARLIER.get(key, ())
    for earlier in related:
        if has_key(cfg, earlier):
            set_key(probe, earlier, get_key(cfg, earlier))
    if not unanswered:
        set_key(probe, key, value)
    # A new answer must also avoid the common ID mistakes an existing config only
    # warns about; keeping the current value (Enter) leaves them warnings. Only the
    # answered item's own mistakes count: an earlier item copied into the probe keeps
    # its existing value, which stays a warning there.
    kept = not unanswered and has_key(cfg, key) and value == get_key(cfg, key)
    entries = [] if kept else [e for e in entry_problems(probe) if e.startswith(key + ":")]
    for error in validate_config(probe)[0] + entries:
        if error == f"必須の設定項目がありません: {key}":
            return "必須項目です。値を入力してください。"
        if error.startswith(key + ":"):
            return error[len(key) + 1:].strip()
        if error.startswith(key + " "):   # a rule on one value, such as urgency_escalation.mode "on"
            return error
        if any(error.startswith(earlier + ":") for earlier in related):
            return error
        if key in _REPORTED_UNDER_BLOCK and error.startswith(group + ":"):
            return error[len(group) + 1:].strip()
        # The semantic validator reports every item as "semantic: ...（詳細: config: semantic_<item>_invalid）".
        if group == "semantic" and error.startswith("semantic:") and f"semantic_{leaf}_invalid" in error:
            return error[len("semantic:"):].strip()
    return None


def _fmt(v) -> str:
    if type(v) is bool:
        return "オン" if v else "オフ"
    if isinstance(v, list):
        return ",".join(terminal_value(x) for x in v)
    return terminal_value(v)


def parse_answer(kind: str, raw: str):
    """Typed answer -> (ok, value|error message)."""
    if kind == "reqsections":
        sections = parse_sections(raw)
        if not sections:
            return False, f"1から{len(SECTIONS)}までの番号を入力してください。複数選ぶ例は 2,7 です。"
        return True, sections
    if kind in ("req", "opt"):
        return True, raw
    if kind == "bool":
        v = raw.lower()
        if v in ("y", "yes", "1", "true", "on", "はい", "オン"):
            return True, True
        if v in ("n", "no", "0", "2", "false", "off", "いいえ", "オフ"):
            return True, False
        return False, "1（はい）か 2（いいえ）で答えてください（y / n も使えます）"
    if kind == "int":
        try:
            return True, int(raw)
        except ValueError:
            return False, "整数で入力してください"
    if kind in ("num", "reqnum"):
        try:
            v = float(raw)
        except ValueError:
            return False, "数値で入力してください"
        if positive_number_problem(v) is not None:
            return False, "0より大きく10億以下の有限の数値で入力してください"
        return True, int(v) if v == int(v) else v
    if kind in ("csv", "reqcsv", "intlist", "reqintlist"):
        parts = [x.strip() for x in raw.split(",") if x.strip()]
        if kind.startswith("req") and not parts:
            return False, "1件以上の値をカンマ区切りで入力してください"
        if "intlist" in kind:
            try:
                return True, [int(x) for x in parts]
            except ValueError:
                return False, "整数をカンマ区切りで入力してください"
        return True, parts
    if kind.startswith("choice:"):
        opts = kind.split(":", 1)[1].split(",")
        if raw in {str(i) for i in range(1, len(opts) + 1)}:
            raw = opts[int(raw) - 1]
        return ((True, raw) if raw in opts
                else (False, "表示された番号、または次の値で入力: " + ", ".join(opts)))
    return True, raw


_CHOICE_LABELS = {
    "recommended": "必要な項目だけ設定する",
    "detailed": "すべての設定を一つずつ確認する（収集範囲や通知の表示を調整したい方）",
    "selected": "必要な機能を選ぶ（複数選択可）",
    "hermes": "Hermes と連携する（Hermes を導入済みの方）",
    "standalone": "MCS だけで動かす（推奨。Hermes は不要）",
    "notify.preview_privacy=full": "患者名・発信者名を表示。要約や原文の一部も表示（full）",
    "notify.preview_privacy=initial": "患者名の各部分の先頭だけを残し、発信者名を省略（initial）。"
                                      "所属・要約や原文の一部は表示。本文中の氏名は伏せません",
    "notify.preview_privacy=minimal": "患者名と本文を省略。緊急度・依頼の有無・確認候補の件数などは表示（minimal）",
    "notify.interactive=local": "まちそいだけで使う — 外部チャットへの通知なし",
    "notify.interactive=off": "カードを使わない（文字だけの通知）",
    "update.mode=off": "新しい版を確認しない",
    "update.mode=notify": "新しい版が出たら知らせる（適用は手動）",
    # No longer offered, but a saved value stays valid and works as notify.
    "update.mode=auto": "新しい版が出たら知らせる（以前の「自動」の設定。自動では適用しません）",
    "urgency_escalation.mode=shadow": "記録だけ（通知は送らない）",
    "urgency_escalation.mode=on": "再確認の通知を送る",
    "off": "使わない", "slack": "Slack のカード通知（通知を使う場合の推奨）",
    "discord": "Discord のカード通知（非推奨。既存の接続はそのまま使えます）",
    "lineworks": "LINE WORKS のカード通知（非推奨。既存の接続はそのまま使えます）",
    "auto": "このMacのAIで実行する（Jevキーがあれば外部Jevでも確認）",
    "assist": "解析結果を使用する（ローカルAI基本・Jevキー時は外部Jevでも確認）",
    "shadow": "結果を記録する（通知には使わない・ローカルAI基本）",
    "enforce": "承認済みの通知判断に使用する（ローカルAI基本）",
    "annotate": "抽出結果への監査注記を付ける（ローカルAI基本）",
    "follow": "既定に従う（版の既定が変われば追従します）",
    "show": "案内を表示する",
    "omit": "案内を省略する（今後の既定変更でも表示しません）",
}


def choice_label(key: str, option: str) -> str:
    """The label for this item's option, else the label shared by every item."""
    return _CHOICE_LABELS.get(f"{key}={option}") or _CHOICE_LABELS.get(option, terminal_value(option))


# optional feature -> (what the guidance is about, where it is explained)
OPTIONAL_FEATURES = {
    "csdc": ("CSDC（状態監視・遠隔支援）のセットアップ案内", "docs/guides/SDC_SELF_MONITORING.md"),
}


def _login_input(prompt: str) -> str:
    """Hide terminal input. Redirected answers already have no terminal echo."""
    import getpass
    import sys
    import warnings

    if not sys.stdin.isatty():
        return input(prompt)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(prompt)
    except (getpass.GetPassWarning, OSError):
        _tell("ログインIDを非表示で入力できません。本人のターミナルでやり直してください。")
        raise EOFError from None


def confirm_login_id(login_id: str) -> bool:
    """Check the first interactive login before any account or settings are saved."""
    answer = _login_input(terminal_text(
        "  初回の登録後は共有MCSアカウントを変更できません。\n"
        "  確認のため、同じログインIDをもう一度入力してください（非表示、Ctrl+Cで中止）。\n"
        "    設定項目: setup.confirm_login_id") + ": ").strip()
    if answer.lower() in ("q", "quit", "中止"):
        raise KeyboardInterrupt
    if answer == login_id.strip():
        return True
    _tell("ログインIDが一致しません。設定・辞書・認証情報は保存していません。"
          "共有アカウントのログインIDを確認して、mcs setup をやり直してください。")
    return False


def _go_back(answer: str, allow_back: bool) -> bool:
    """Handle the same navigation commands for visible and hidden answers."""
    if answer.lower() in ("q", "quit", "中止"):
        raise KeyboardInterrupt
    return allow_back and answer.lower() in ("b", "back", "戻る")


def _ask_login_id(desc: str, cur, default=None, present=False, *, allow_back=False):
    """Read the shared MCS login ID through hidden input only, separate from visible questions."""
    eff = cur if cur is not None else default
    marks = []
    if cur is not None:
        marks.extend(["現在: 入力済み（非表示）", "Enter で保持"])
    elif default is not None:
        marks.append("初期値: 入力済み（非表示）（Enter で選択）")
    elif not present:
        marks.append("必須")
    info = f"    {' / '.join(marks)}\n" if marks else ""
    prompt = terminal_text(f"  {desc}\n{info}    設定項目: mcs_login_id") + ": "
    while True:
        try:
            login = _login_input(prompt).strip()
            login.encode("utf-8")
            if _go_back(login, allow_back):
                return BACK
        except UnicodeError:
            _tell("    読み取れない文字が含まれています。もう一度入力してください。")
            continue
        if login in ("?", "わからない"):
            if eff is None:
                _tell("    この項目は施設ごとに異なるため、自動で決められません。"
                      "管理者に確認してください。q で保存せず中止できます。")
            else:
                _tell("    Enter で現在の設定を保持します。未設定なら表示した初期値や推奨値を使います。")
            continue
        if not login:
            if eff is None:
                _tell("    必須項目です — 値を入力してください。わからない場合は ?、中止は q。")
                continue
            return eff
        return login


def _ask_visible(key: str, kind: str, default, desc: str, cur, present=False, *, allow_back=False, choice_labels=None):
    """One visible wizard item using standard terminal input (never hidden credentials)."""
    eff = cur if cur is not None else default
    # explicit null on a required item is a valid stored value (e.g.
    # semantic.project_ids: null = all projects) — Enter keeps it
    keep_null = present and cur is None and key == "semantic.project_ids"
    marks = []
    initial = {"runtime_mode", "notify.interactive", "notify.preview_privacy",
               "notify.card_thread_archive_min", "setup.save"}
    default_label = "初期値" if key in initial or kind.startswith("req") else "推奨"
    if key == "notify.interactive" and default == "local" and cur is None:
        default_label = "推奨"
    if key == "care_team_metadata":
        default_label = "既定"
    invalid_team = key == "care_team_metadata" and present and type(cur) is not bool
    def label(value):
        return ("はい" if value else "いいえ") if kind == "bool" and isinstance(value, bool) else _fmt(value)
    value_label = ("MCS のログインID（非表示）" if eff is _USE_LOGIN_ID or (key == "drug_map.confirmed_by" and eff)
                   else label(eff))
    if keep_null:
        marks.append("現在: null（全対象） / Enter で保持")
    if invalid_team:
        marks.append("設定値が正しくありません。1か2を選んでください")
    elif cur is not None:
        marks.append(f"現在: {value_label}")
        if default is not None and kind == "bool" and cur != default:
            marks.append(f"{default_label}: {label(default)}")
        if not kind.startswith("choice:"):
            marks.append("Enter で保持")
    elif default is not None and not kind.startswith("choice:"):
        marks.append(f"{default_label}: {value_label}（Enter で選択）")
    elif kind.startswith("req") and not present:
        marks.append("必須")
    if kind == "bool":
        marks.append("1=はい / 2=いいえ")
    elif kind.startswith("choice:"):
        _tell(f"\n  {desc}")
        for number, option in enumerate(kind.split(":", 1)[1].split(","), 1):
            option_label = (choice_labels or {}).get(option) or choice_label(key, option)
            suffix = "（現在の設定・Enter で保持）" if option == cur else (
                f"（{default_label}・Enter で選択）" if cur is None and option == default
                else f"（{default_label}）" if option == default else "")
            if option == cur == default:
                suffix = f"（現在の設定・{default_label}・Enter で保持）"
            _tell(f"    {number}. {option_label}{suffix}")
    if cur is not None and kind in ("opt", "num", "csv", "intlist"):
        marks.append("`-` で削除")
    question = "番号を選んでください（設定名でも可）" if kind.startswith("choice:") else desc
    info = f"    {' / '.join(marks)}\n" if marks else ""
    prompt = terminal_text(f"  {question}\n{info}    設定項目: {key}") + ": "
    while True:
        try:
            raw = input(prompt).strip()
            raw.encode("utf-8")
            if _go_back(raw, allow_back):
                return BACK
        except UnicodeError:
            _tell("    読み取れない文字が含まれています。もう一度入力してください。")
            continue
        if invalid_team and raw in ("", "-", "?", "わからない"):
            _tell("    現在の設定は使えません。1（はい）か2（いいえ）を選んでください。")
            continue
        if raw in ("?", "わからない"):
            if kind == "reqsections":
                _show_sections()
                continue
            if key in ("notify_target", "notify_system_target"):
                _tell("    Slack は投稿先チャンネルを開き、チャンネル名 → 詳細の最下部でIDを確認します。"
                      "\n    slack: に続けてそのIDを入力します（入力形式の例: slack:C0123456789）。"
                      "\n    新しいSlackチャンネルを患者情報の送り先に作る場合は slack:new と入力します。"
                      "\n    Discord / LINE WORKS は担当者に通知先のIDを確認してください。"
                      "\n    手順: docs/guides/EASY_SETUP.md、詳しいIDの調べ方: docs/guides/INSTALLATION.md")
            if kind.startswith("req") and eff is None:
                _tell("    この項目は施設ごとに異なるため、自動で決められません。"
                      "管理者に確認してください。q で保存せず中止できます。")
                continue
            _tell("    Enter で現在の設定を保持します。未設定なら表示した初期値や推奨値を使います。")
            continue
        if not raw:
            if keep_null:
                return None
            if kind.startswith("req") and eff is None:
                _tell("    必須項目です — 値を入力してください。わからない場合は ?、中止は q。")
                continue
            return eff if eff is not None else UNSET
        if raw == "-" and cur is not None and not kind.startswith("req") and key != "care_team_metadata":
            return UNSET
        ok, val = parse_answer(kind, raw)
        if ok:
            return val
        _tell(f"    {val}")


def ask(key: str, kind: str, default, desc: str, cur, present=False, *, allow_back=False, choice_labels=None):
    """One wizard item. Returns the value to store, or UNSET.
    `present`: the key exists in cfg (so cur=None is an explicit null)."""
    if key == "mcs_login_id":
        return _ask_login_id(desc, cur, default, present, allow_back=allow_back)
    return _ask_visible(key, kind, default, desc, cur, present, allow_back=allow_back, choice_labels=choice_labels)


def _team_state(cfg):
    """Distinguish a release default from an explicit choice in both question and review."""
    if "care_team_metadata" in cfg and type(cfg["care_team_metadata"]) is not bool:
        return "設定値が正しくないため取得を停止"
    enabled = member_epoch.enabled(cfg)
    if "care_team_metadata" not in cfg and enabled != member_epoch.DEFAULT_ENABLED:
        return "設定を読み取れないため取得を停止"
    value = "オン" if enabled else "オフ"
    return value + ("（設定で指定）" if "care_team_metadata" in cfg else "（未指定のため既定値）")


def _show_sections():
    _tell("\n【設定する機能】選んだ機能と初期設定に必要な項目だけ質問します。"
          "\n  選んだだけで外部送信や課金は始まりません。"
          "\n  まとめ配信の送り先を設定・変更するときは「外部通知」も選んでください。")
    for number, (title, _) in enumerate(SECTIONS.values(), 1):
        _tell(f"  {number:2}. {title}")


def _selected_titles(sections):
    return "、".join(title for name, (title, _) in SECTIONS.items() if name in sections)


def wizard(cfg: dict) -> int | Selection:
    """Keep the next-step number for the full courses. Return explicit choices only for course 3."""
    _tell("\nMCS の設定を始めます。番号や値を入力し、Enter で進みます。"
          "\n設定済みの項目は Enter でそのまま使えます。未設定なら表示した初期値や推奨値を使います。"
          "\n「設定項目」の後の英字は項目名です。回答だけを入力してください。"
          "\n1つ前の項目へ戻るときは b、説明は ?、中止は q または Ctrl+C です。")
    while True:
        course = ask("setup_detail", "choice:recommended,detailed,selected", "recommended",
                     "設定の進め方を選んでください。初めての方は 1 をおすすめします。"
                     "\n  ログインや職員登録まで続けて進める場合は 1 か 2 を選びます。", None)
        if course != "selected":
            _tell("\n総数はここで入力する設定項目の質問部分だけの段階数です。選択に応じて変わります。"
                  "\nこの後にも追加機能の選択、保存前の確認、必要に応じた辞書・接続設定、診断があります。")
            return _wizard_items(cfg, detailed=course == "detailed")
        while True:
            _show_sections()
            sections = ask("setup_sections", "reqsections", None,
                           "番号を入力してください（例 2,7）。b で進め方に戻り、q で中止します。",
                           None, allow_back=True)
            if sections is BACK:
                break
            chosen = selected_wizard(cfg, sections)
            if chosen is not BACK:
                return chosen


def selected_wizard(cfg, sections, *, team_answered=False):
    """Use the same prompts and confirmation for the menu and the agent questionnaire."""
    _tell(f"\n  選んだ機能は「{_selected_titles(sections) or '基本設定のみ'}」です。"
          "\n  段階数は保存前の設定項目だけを数えます。回答に応じて変わります。")
    # Backing out of the first question must also undo implicit initial defaults.
    draft = copy.deepcopy(cfg)
    if "notifications" not in sections and workspace_default(draft):
        draft.setdefault("notify_target", "off")
    # A survey answer is shown again in the final review, not requested twice.
    questions = sections - {"team"} if team_answered else sections
    step = _wizard_items(draft, detailed=False, sections=questions)
    if step is BACK:
        return BACK
    cfg.clear()
    cfg.update(draft)
    return Selection(step, sections)


def _wizard_items(cfg: dict, *, detailed: bool, sections=None):
    """Ask visible questions and undo one answer at a time, including changes to dependent fields."""
    destinations = ("notify_target", "notify_system_target")
    basic = {"mcs_login_id", *destinations,
             "notify.interactive", "self_posts", "deep_history",
             "notify.card_thread", "signals.digest"} | RECOMMENDED_FEATURES
    # A standalone secondary transport also needs a channel for system notices.
    # Enabling patient cards later gives that same setting a different purpose.
    previous_system_key = None
    previous_system = cfg.get("notify_system_target")
    if isinstance(previous_system, str) and previous_system != cfg.get("notify_target"):
        transport, _, channel = previous_system.partition(":")
        if transport in ("slack", "discord") and channel and get_key(cfg, "notify.interactive") != transport:
            key = f"notify.{transport}.channel_id"
            if get_key(cfg, key) == channel:
                previous_system_key = key
                basic.add(key)
    if sections is not None:
        required = set()
        login = cfg.get("mcs_login_id")
        if not isinstance(login, str) or not login.strip():
            required.add("mcs_login_id")
            if "runtime_mode" not in cfg:
                required.add("runtime_mode")
        entries = selected_entries(WIZARD, sections, required)
    else:
        if not detailed and cfg.get("runtime_mode") in ("hermes", "standalone"):
            # The installer already built this runtime. Changing it here alone would
            # leave the jobs and connections on the previous one.
            _tell(f"\n  実行方法（導入時に選択済み）: {_CHOICE_LABELS[cfg['runtime_mode']]}"
                  "\n  変更する場合は、導入コマンドに --mode を付けて実行し直します。")
        else:
            basic.add("runtime_mode")
        entries = [(title, item) for title, items in WIZARD for item in items]

    # A patient target of "off" can still be followed by a system-only route.
    # Only the explicit workspace choice skips both destination questions.
    board_only = workspace_only(cfg)
    # A summary target grants that channel access to patient information, even
    # if the service is already connected. Keep it outside a schedule-only edit.
    keep_summary_target = sections is not None and "notifications" not in sections

    def visible(item):
        key, kind, _, _, when = item
        if key in destinations and board_only:
            return False
        if keep_summary_target and key == "periodic_summary.target":
            return False
        # A system-only Slack connection has no patient setup to supply the ID.
        recommended = (key in basic or kind.startswith("req")
                       or key.endswith(("project_ids", "project_ids_auto", "allowed_role_ids"))
                       or key == "notify.slack.channel_id" and cfg.get("runtime_mode") == "standalone"
                       and _system_channel_target(cfg, "slack") is not None)
        return (sections is not None or detailed or recommended) and (when is None or when(cfg))

    last_title = None
    history = []
    index = 0
    while index < len(entries):
        title, item = entries[index]
        if not visible(item):
            index += 1
            continue
        key, kind, default, desc, _when = item
        if title != last_title:
            visited = {entries[pos][0] for pos, *_ in history}
            step = len(visited | {title})
            total = len(visited | {section for section, item in entries[index:] if visible(item)})
            _tell(f"\n【手順 {step}】{title}（現在の選択では全{total}段階）")
            if not detailed and step == 1:
                _tell("  質問しない設定は現在の値を保持し、未設定ならその版の既定に従います。")
            last_title = title
        if sections is not None and key == "runtime_mode":
            default = "standalone"
        if key == "semantic.project_ids" and get_key(cfg, "semantic.mode") in ("shadow", "assist", "enforce"):
            kind = "reqintlist"
        stored = stored_key(cfg, key)
        old_present = has_key(cfg, stored)
        old_value = copy.deepcopy(get_key(cfg, stored))
        current, present = old_value, old_present
        choose_workspace = key == "notify.interactive" and workspace_default(cfg)
        if choose_workspace:
            # "local" is a wizard choice, not a new transport. Keep the existing wire format.
            kind, default = "choice:local,slack,discord,lineworks,off", "local"
            current = "local" if workspace_only(cfg) else None
            if current is None:
                desc = ("投稿をどこで確認しますか？ 初めての方は 1 で始められます。"
                        "\n  外部チャットは後から追加できます。患者通知を有効にすると、通知先に患者情報が届きます。")
        if key == previous_system_key and key == f"notify.{get_key(cfg, 'notify.interactive')}.channel_id":
            current, present = None, False
        if key in ("notify.slack.channel_id", "notify.discord.channel_id"):
            transport = key.split(".")[1]
            system = _system_channel_target(cfg, transport)
            if system:
                desc = "エラーや動作状況を送るチャンネルID"
            target = system or cfg.get("notify_target")
            if current is None and isinstance(target, str) and target.startswith(transport + ":"):
                channel = target.partition(":")[2]
                if ((transport == "slack" and re.fullmatch(r"[CGD][A-Z0-9]+", channel))
                        or (transport == "discord" and channel.isdecimal()
                            and any(c != "0" for c in channel))):
                    default = channel
        if key in ("notify.slack.project_ids_auto", "notify.discord.project_ids_auto") \
                and current is None and get_key(cfg, f"notify.{key.split('.')[1]}.project_ids"):
            # An existing list of project ids stays the scope unless the user widens it.
            default = False
        if key in FEATURES:
            _tell(f"\n  ［{FEATURES[key][0]}］{FEATURES[key][1]}")
        if key == "periodic_summary.enabled" and keep_summary_target:
            target = get_key(cfg, "periodic_summary.target")
            if target == "slack:new":
                _tell("  Slackの専用チャンネルは作成待ちです。今回は作成しません。")
            elif target:
                _tell(f"  オンにすると、設定済みの送り先 {terminal_value(target)} に患者名と要約を送ります。")
            else:
                _tell("  専用の送り先が未設定のため、オンにしても記録だけ残します。")
            _tell("  送り先を設定・変更・解除するときは「外部通知」と「まとめ配信」を一緒に選んでください。")
        if key == "care_team_metadata":
            _tell(f"  参加メンバーの職種の取得は現在{_team_state(cfg)}です。")
            if member_epoch.enabled(cfg):
                _tell("  オフにすると、再びオンにしても以前の名簿や電話の確認結果は引き継ぎません。")
        ask_options = {"allow_back": True}
        if key == "notify.interactive" and (notice := private_previsit_notice(cfg)):
            _tell(f"  {notice}")
            desc = "通常の通知方法を選んでください。訪問前の個別通知の設定は変わりません。"
            ask_options["choice_labels"] = {"local": "まちそいで確認する（訪問前の個別通知は継続）"}
        while True:
            answer = ask(stored, kind, default, desc, current, present, **ask_options)
            if answer is BACK:
                if not history:
                    if sections is not None:
                        return BACK
                    _tell("    これ以上前の項目はありません。")
                    continue
                # Restore the whole earlier structure in place: undoing only the
                # answered key would also drop a block that was already empty
                # before it, which changes which block the runtime reads.
                index, before, board_only = history.pop()
                cfg.clear()
                cfg.update(before)
                break
            if key in ("notify.slack.project_ids", "notify.discord.project_ids") \
                    and cfg.get("runtime_mode") == "standalone":
                transport = key.split(".")[1]
                automatic = get_key(cfg, f"notify.{transport}.project_ids_auto") is True
                if not automatic and (answer is UNSET or answer == []):
                    _tell("    自動解決がオフのため、1件以上のプロジェクトIDを入力してください。")
                    continue
            local = choose_workspace and answer == "local"
            problem = item_problem(cfg, stored, "off" if local else answer)
            if problem:
                _tell(f"    {problem}")
                continue
            history.append((index, copy.deepcopy(cfg), board_only))
            if key == "notify.interactive":
                board_only = local
            if local:
                cfg["notify_target"] = "off"
                answer = "off"
            elif choose_workspace:
                # A previous opt-out is not a destination. Ask for one, or allow Slack creation.
                cfg.pop("notify_target", None)
            if key in FOLLOWS_RELEASE_DEFAULT and not old_present and answer == default:
                answer = UNSET
            set_key(cfg, stored, answer)
            index += 1
            break
    return len({entries[pos][0] for pos, *_ in history}) + 1


def wizard_optional_features(cfg: dict, *, interactive: bool | None = None) -> None:
    """Choose per optional feature whether its setup guidance follows the release default.

    Only the guidance choice is stored; registration, consent, keys and sending
    stay with their own steps. Choosing the default removes the explicit key so a
    later release that changes the default applies. Without a terminal the current
    choice is only shown and nothing is written."""
    import sys
    from mcs_config import OPTIONAL_FEATURE_DEFAULTS
    if interactive is None:
        interactive = sys.stdin.isatty()
    current_all = cfg.get("optional_features")
    for name, (label, guide) in OPTIONAL_FEATURES.items():
        current = current_all.get(name) if isinstance(current_all, dict) else None
        current = current if type(current) is bool else None
        default = "表示" if OPTIONAL_FEATURE_DEFAULTS[name] else "省略"
        state = {None: "既定に従う", True: "案内を表示する", False: "案内を省略する"}[current]
        _tell(f"\n【任意機能】{label}（説明: {guide}）"
              f"\n  この版の既定: 案内を{default}。現在の選択: {state}。"
              "ここで選ぶのは案内の表示だけで、登録・同意・送信は行いません。")
        if not interactive:
            _tell("  変更する場合は端末で mcs setup features（PATH未設定なら ~/.local/bin/mcs setup features）を実行してください。")
            continue
        choice = ask(f"optional_features.{name}", "choice:follow,show,omit", "follow",
                     label, {None: None, True: "show", False: "omit"}[current])
        values = cfg.get("optional_features")
        values = dict(values) if isinstance(values, dict) else {}
        if choice == "show":
            values[name] = True
        elif choice == "omit":
            values[name] = False
        else:
            values.pop(name, None)
        if values:
            cfg["optional_features"] = values
        else:
            cfg.pop("optional_features", None)


def offer_sdc_enrollment(cfg: dict) -> None:
    """Offer optional monitoring only after core setup has saved its configuration."""
    from pathlib import Path
    from adapters.sdc.protocol import endpoint
    from adapters.sdc import provision
    from adapters.sdc.storage import Store
    import sdc_cli

    settings = cfg.get('sdc', {})
    root = settings.get('state_root') if isinstance(settings, dict) else None
    try:
        with Store(root) as store:
            if provision.monitor_endpoint(store) is not None:
                from time import time
                if not provision.status(store, now_ms=int(time() * 1000))['registration_started']:
                    print('状態監視の配布は保存済みですが、登録は保留しています。本体設定は保存済みです。'
                          '同じ --state-root と --import-provision FILE でConsoleの内容を再確認し、'
                          '--confirm-human・--reason を指定して再承認した後、同じ操作内で登録へ進んでください。'
                          '顧客の登録は --customer も指定します。')
                    return
            endpoint(store.read('endpoint.json'))
            selected = store.root
            kind = 'customer' if store.customer else ('self' if store.read('credential', {}) or store.read('state.json', {}) else 'new')
    except (OSError, ValueError, TypeError):
        print('任意の状態監視は未設定です。信頼済みの送信先が未配置か確認できません。'
              '本体設定は保存済みです。新規導入は導入担当が mcs connect --prepare-provision-root で専用領域を準備し、'
              '認証済みConsoleから受け取ったmonitor配布を --import-provision で確認・保存した後に登録できます。'
              '各操作には同じ --state-root を指定し、保存には --confirm-human と --reason が必要です。既存領域や復元元は作り直しません。')
        return
    _tell('\n【任意】CSDCの状態監視を登録しますか？')
    sdc_cli.show_monitor_scope()
    _tell('  登録コードと管理者の承認が必要です。登録時に送信内容を別途確認します。')
    try:
        argv = ['connect', '--state-root', str(Path(selected))]
        if kind == 'new':
            _tell('  1. 顧客として登録（Keychainに保存）\n  2. 自社検証として登録\n  3. 今は登録しない（Enter）')
            choice = input('用途の番号 [3]: ').strip()
            if choice == '1':
                kind = 'customer'
            elif choice != '2':
                return
        elif input('現在の登録用途を保持します。\n1: 登録へ進む / 2: 今はしない [2]: ').strip() != '1':
            return
        if kind == 'customer':
            # A menu choice is not the credential-change confirmation; the operator gives it explicitly.
            import shlex
            print('本体設定は保存済みです。顧客の状態監視の登録は保留しています（Keychainへの保存は本人の明示確認が必要です）。'
                  '\n次の操作で登録を再開してください。登録コードは実行時に入力します。\n'
                  'mcs connect --customer --state-root ' + shlex.quote(str(Path(selected)))
                  + " --confirm-human --reason '<秘密を含まない半角の理由>'")
            return
        result = sdc_cli.main(argv)
    except (EOFError, KeyboardInterrupt):
        result = 1
    if result:
        print('状態監視の登録は未完了です。同意記録と本体設定は保持します。mcs connect で再開できます。')


def _stamps_waiting(cfg):
    """Why stamp sending, switched on, still sends nothing; None once stamp_write would send."""
    import mcs_account
    import stamp_write
    if stamp_write.configured(cfg):
        return None
    if mcs_account.account_user_id(cfg) is None:
        return "MCSアカウントのユーザーIDを設定するまで送信しません"
    return "今の通知先の操作者を設定するまで送信しません"


def _stamp_summary(cfg):
    """Describe the saved settings for each surface without testing a live session or listing identities."""
    import mcs_account
    import stamp_contract
    import stamp_write
    from mcs_config import board_writable, remote_access

    stamps = cfg.get("stamps", {})
    if stamp_contract.config_error(stamps):
        return "  MCSスタンプ送信: まちそい・通知カード共通の stamps 設定を確認してください。"
    if stamps.get("enabled") is False:
        return "  MCSスタンプ送信: 現在の設定では無効（まちそい・通知カード共通）。"

    ready = "設定上は利用可能。操作者の個別操作と承認記録が必要です。"
    account = mcs_account.account_user_id(cfg)
    if not remote_access(cfg):
        board = "書き込み可能な固定URLの設定が必要です。"
    elif not board_writable(cfg):
        board = "閲覧専用のため送信できません。"
    elif account is None:
        board = "共有MCSアカウントの確認が必要です。"
    elif any(stamp_write.enabled_local(cfg, actor) for actor in stamp_contract.operator_set(stamps)):
        board = ready
    else:
        board = "操作者の職員が未登録です。"
    if not _cards_on(cfg):
        cards = "カード通知を使用しません。"
    elif account is None:
        cards = "共有MCSアカウントの確認が必要です。"
    else:
        cards = ready if stamp_write.enabled(cfg) else "今の通知先の操作者が未登録です。"
    return ("  MCSスタンプ送信"
            f"\n    まちそい: {board}"
            f"\n    通知カード: {cards}"
            "\n    まちそいで送信を許可する職員は、共有MCSアカウントを確認した後、"
            "stamps.operators に homecare:<職員ID> の形式で登録します。管理者にも登録が必要です。")


# A feature that is on in the settings but waits for another condition: what it still waits for, or None.
_TAKES_EFFECT_WHEN = {"stamps.enabled": _stamps_waiting}


def feature_summary(cfg: dict) -> list[str]:
    """One block per wizard section: each on/off feature that applies, its value and the recommended one."""
    def shown(key, kind, value):
        if value is None:
            return "未設定（その版の既定）"
        if kind.startswith("choice:"):
            return choice_label(key, value)
        return "オン" if value is True else "オフ" if value is False else _fmt(value)

    lines = []
    for title, items in WIZARD:
        parts = []
        for key, kind, default, _desc, when in items:
            if key not in FEATURES or when is not None and not when(cfg):
                continue
            if key == "care_team_metadata":
                parts.append(f"{FEATURES[key][0]}: {_team_state(cfg)}\n      {FEATURES[key][1]}")
                continue
            stored = stored_key(cfg, key)
            value = get_key(cfg, stored) if has_key(cfg, stored) else (
                default if key in FOLLOWS_RELEASE_DEFAULT else None)
            waiting = (_TAKES_EFFECT_WHEN[key](cfg)
                       if key in _TAKES_EFFECT_WHEN and value is True else None)
            parts.append(f"{FEATURES[key][0]}: {shown(key, kind, value)}"
                         + (f"（{waiting}）" if waiting else "")
                         + f"（推奨: {shown(key, kind, default)}）")
        if parts:
            lines.append(f"  ［{title}］\n    " + "\n    ".join(parts))
    return lines


def _preview_cloud_transfers(cfg, key_presence, transfer_status, semantic, shown):
    """Show each new destination and any separate continuation under a patient contract."""
    import cloud_llm_status
    import cloud_policy
    import cloud_profile_contract
    import external_transfer
    import provider_registry

    def key_present(name):
        return key_presence.get(name) is True

    cloud, _, cloud_held = cloud_policy.select_settings(cfg, key_present, transfer_status)
    provider = cloud["provider"]
    budgets = cloud["provider_budgets"]
    caps = " / ".join(
        f"{shown(name)} 1日 {shown(limit['daily_cost_limit_usd'])} USD・1か月 {shown(limit['monthly_cost_limit_usd'])} USD"
        for name, limit in budgets.items()) or "個別の指定なし"
    _tell(f"  AI利用先: {shown(cloud['provider'])} / モデル {shown(cloud['model'])}\n  API別上限: {caps}")
    if provider in provider_registry.CLOUD_PROVIDERS:
        for label, route, purpose in (("患者コンテキスト", "patient_context", "patient_context"),
                                      ("同じ患者コンテキストの品質修復", "patient_context", "quality_repair")):
            selection, profile_errors = cloud_profile_contract.profile_for_settings(cfg, cloud, route=route, purpose=purpose)
            if profile_errors:
                _tell(f"  {label}: 設定を確認できません")
            else:
                _tell(f"  {label}: {shown(selection['model'])} / 推論 {shown(selection['effort'])}")
    projects = cloud["project_ids"]
    cloud_scope = "全対象" if projects is None else shown(projects)
    if cloud["exclude_project_ids"]:
        cloud_scope += f"（除外 {shown(cloud['exclude_project_ids'])}）"
    plan = cloud_llm_status.transfer_plan(cfg, cloud, key_present, transfer_status, semantic=semantic)
    active, period, planned, offered = plan["active"], plan["period"], plan["planned"], plan["offered"]
    stopped = {"expired": "送信期間が終了しました", "zero_cap": "費用または要求件数の上限が0です",
               "window_history_unverified": "期間予算の使用額を確認できません"}.get(plan["stop"])
    destinations = "・".join(provider_registry.display_name(name) for name in offered)
    context = plan["context"]
    previous_providers = plan["continuing"] or plan["in_flight_only"]
    if (planned or previous_providers) and period == "not_started":
        _tell(f"  外部AIの送信期間は {shown(cloud['window_start'])} からです。それまでは送信しません。")
    if context and offered:
        _tell(f"  外部AI追加処理: {cloud['mode']} / 対象 {cloud_scope}。新しく始める患者コンテキストの作成・更新と同じコンテキストの品質修復で、"
              f"患者名を含む投稿本文・参考文脈を匿名化せず選択した{destinations}のAPIへ送信します。通常のAPI保持条件が適用されます。"
              "キー登録だけではZDRやHIPAAに関する契約は確認できません。保持条件と契約を利用者側で確認してください。"
              "詳細: docs/guides/CLOUD_LLM.md")
    elif active:
        reason = stopped or ("患者コンテキストの送信対象がありません" if not context else
                             "送信先にAPI別の費用上限がないか、上限が0です")
        _tell(f"  外部AI追加処理: {cloud['mode']} / {reason}。患者コンテキストの新規処理では送信しません。")
    elif cloud_held:
        _tell(f"  外部AI追加処理: {cloud['mode']}。"
              + external_transfer.hold_message(provider_registry.display_name(
                                                   cloud_held, provider_registry.display_name(provider_registry.DEFAULT_PROVIDER)),
                                               transfer_status()))
    elif plan["in_flight_only"]:
        _tell(f"  外部AI追加処理: {cloud['mode']} / 選択したサービスのキーを確認できません。"
              "患者コンテキストの新規処理では送信しません。")
    else:
        reason = ("この設定では外部へ送りません" if cloud["mode"] in ("off", "dry_run")
                  else "選択したサービスのキーを確認できないため、現在は外部へ送りません")
        _tell(f"  外部AI追加処理: {cloud['mode']} / {reason}。")
    if previous_providers:
        previous = "・".join(provider_registry.display_name(name) for name in previous_providers)
        if plan["in_flight_only"]:
            _tell("  次の処理回でクラウド送信は再開しません。すでに実行中の患者コンテキストに限り、"
                  f"開始時の提供元が{previous}なら、施設の許可と費用上限の範囲で送信が続く場合があります。"
                  "送信対象は患者名を含む投稿本文と参考文脈です。匿名化は行いません。")
        else:
            _tell(f"  処理途中の患者コンテキストは、開始時の提供元が{previous}なら、施設の許可と費用上限の範囲で、"
                  "引き続きその提供元に患者名を含む投稿本文・参考文脈を匿名化せず送信する場合があります。")
    open_windows = [f"{label} {cloud[key]} まで" if key in cloud else f"{label}（期限なし）"
                    for label, key, route in (("保存済み投稿の再抽出", "reextract_backlog_until", "reextract"),
                                              ("意味解析の滞留分", "semantic_backlog_until", "semantic_backlog"))
                    if route in plan["backlog"]]
    if open_windows:
        _tell(f"  {destinations}への個別の投稿・意味解析の送信期間: " + "、".join(open_windows)
              + f"。対象 {cloud_scope}。送信条件と費用上限を満たす場合に限り、患者名を含む投稿本文を匿名化せず送ります。"
              "添付OCRの新規送信は行いません。"
              "過去の課金済み回答や送信結果不明の回復・保留は維持します。")
    else:
        _tell("  OpenAI・Anthropicへの個別の投稿・添付OCR・意味解析の新規送信は行いません。"
              "過去の課金済み回答や送信結果不明の回復・保留は維持します。")
    daily_cap, monthly_cap = ("上限なし" if cloud[key] is None else f"{cloud[key]:g} USD"
                              for key in ("daily_cost_limit_usd", "monthly_cost_limit_usd"))
    _tell(f"  外部AI合計費用上限: 1日 {daily_cap} / 1か月 {monthly_cap}（両方の上限を適用）")


def show_tenant_scope(*, tenant_bound=True) -> None:
    """Explain the same device and account boundary for interactive and unattended setup."""
    _tell("  1台のMacに登録できるのは1テナントです。"
          "\n  現在のテナント種別は「薬局」のみです。"
          "\n  登録後はテナント種別・事業所・共有MCSアカウントを変更できません。")
    if not tenant_bound:
        _tell("  このMacはテナント未登録です。今回の設定変更では登録しません。"
              "\n  未登録でも共有MCSアカウントは切り替えられません。"
              "\n  同じアカウントで登録する場合だけ次のコマンドを実行してください。"
              "\n    mcs setup init --register-device")
        return
    _tell("  同じ職員の認証情報の更新も職員交代もできます。")


def selected_login_step(cfg) -> tuple[str, str] | None:
    """Keep login guidance identical before and after a selective save."""
    import account_setup
    import mcs_account

    if account_setup.local_staff_path(cfg):
        return "ログインと職員登録", "mcs setup accounts"
    if mcs_account.account_user_id(cfg) is None:
        return "MCSの共有アカウントの確認", "mcs setup browser"
    return None


def preview_transfer_review(new_installation, *, root=None):
    """A first publication creates a pending review unless a facility record exists."""
    import external_transfer

    state = external_transfer.status() if root is None else external_transfer.status(root)
    return external_transfer.PENDING if new_installation and state["state"] == "not_required" else state


def confirm_save(cfg: dict, *, plugin_profile, key_presence=None, new_installation=False, tenant_bound=True,
                 selection: Selection | None = None, first_login=False, transfer_review=None) -> bool:
    """Show the selected destinations and writes; require an explicit answer before saving.

    ``new_installation``: this save publishes the first config, which also
    writes the pending facility review record (setup_config_snapshot), so the
    preview applies that pending review instead of today's missing record."""
    import account_setup
    import external_transfer
    import local_llm
    import semantic_policy
    from semantic_policy import semantic_config
    import provider_registry

    def shown(value):
        if value is None or value == "":
            return "未設定"
        return terminal_value(value)[:300]

    ntf = cfg.get("notify") or {}
    mode = cfg.get("runtime_mode", "hermes")
    interactive = ntf.get("interactive", "off")
    local_only = workspace_only(cfg)
    patient_off = patient_delivery_off(cfg) and not ntf.get("routes")
    scope = ntf.get(interactive) or {}
    digest = cfg.get("daily_digest") or {}
    connect = selection is None or "notifications" in selection.sections

    @cache
    def transfer_status():
        return transfer_review if transfer_review is not None else preview_transfer_review(new_installation)
    jev_key = (semantic_policy.runtime_key_present(cfg, None) if key_presence is None
               else key_presence.get("jev") is True)
    semantic, _ = semantic_config(cfg, key_present=jev_key, transfer_status=transfer_status)
    jev_held = semantic_policy.review_held(cfg.get("semantic"), jev_key, transfer_status)
    if key_presence is None:
        from mcs_util import private_env_problem
        key_presence = {name: private_env_problem(module.KEY_ENV) is None
                        for name, module in provider_registry.PROVIDER_MODULES.items()}
    _tell("\n【保存前の確認】この設定で保存するか、最後に選んでください。"
          "\n  中止した場合、今回の設定・認証情報・辞書は保存しません。")
    if selection is not None:
        _tell(f"  今回選んだ機能は「{_selected_titles(selection.sections) or '基本設定のみ'}」です。"
              "\n  以下では、すでに設定してある通知先や外部送信の条件、費用上限も確認できます。")
    import notify_sender
    system_target = notify_sender.target(cfg, 'run_failed')
    _tell("\n1. 実行方法と通知先")
    show_tenant_scope(tenant_bound=tenant_bound)
    _tell(f"  実行方法: {shown(mode)}")
    if selection is not None:
        _tell("  固定URLや職員登録は変更しません。")
        if step := selected_login_step(cfg):
            label, command = step
            _tell(f"  {label}は保存後に {command} で進めます。")
    elif account_setup.direct_setup(cfg):
        if cfg.get("remote_access"):
            _tell("  固定URLと職員登録を引き継ぎます。登録が途中の場合は保存後に再開できます。")
        else:
            _tell("  保存後に、専用ChromeでのMCSログインと管理者の職員登録に進みます。"
                  "\n  Tailscale内の固定URLは、公開の証明書台帳に載る名前と権限を確認し、同意した場合に有効にします。")
    show_notification_scope(cfg)
    if local_only:
        _tell("  通常の通知先は後から mcs setup で追加できます。")
    else:
        _tell("  患者ごとの通知はオフです。" if patient_off else f"  通常通知先: {shown(cfg.get('notify_target'))}")
        _tell(f"  動作状況・エラー通知先: {shown(system_target) if system_target else 'なし'}")
    if mode == "hermes" and not local_only:
        _tell("  通知送信に使うHermes設定名: "
              + shown(cfg.get("notify_bot_profile") or "未指定（実行環境の既定を使用）"))
    if not local_only and not patient_off:
        _tell("  通知する情報: 患者名・施設、投稿者・日時、要約・投稿本文・送信対象の添付。"
              "\n  通知先の参加者が閲覧できます。送り先を確認してください。")
    if interactive in ("slack", "discord", "lineworks"):
        _tell(f"  ボタン付き通知: {shown(interactive)} / 接続設定名 {shown(scope.get('profile'))}"
              f" / チャンネルID {shown(scope.get('channel_id'))}")
        from notify_preview import preview_privacy
        privacy = choice_label("notify.preview_privacy", preview_privacy(cfg))
        _tell(f"  通知プレビュー: {privacy}。\n  カードの本文は変わりません。")
    elif not local_only:
        _tell("  ボタン付き通知: 使いません（文章のみの通知）")
    if _digest_on(cfg):
        _tell("  朝のまとめ通知: 有効 / 一覧の患者名: "
              + ("表示する" if digest.get("include_names") is True else "表示しない"))
    elif digest.get("enabled") is True:
        _tell("  朝のまとめ通知: 患者通知の送り先がないため配信しません。設定は保持します。")
    else:
        _tell("  朝のまとめ通知: 無効")
    summary = cfg.get("periodic_summary") or {}
    if summary.get("enabled") is True:
        target = shown(summary.get("target") or "なし（記録だけ残す）")
        if summary.get("target") == "slack:new":
            new_channel = selection is None or {"notifications", "periodic"} <= selection.sections
            target = ("Slackに専用チャンネル #mcs-matome を作成" if new_channel else
                      "Slackの専用チャンネルは作成待ち（作成するときは「外部通知」と「まとめ配信」を選択）")
        _tell("  まとめ配信: 有効（患者名と要約を含みます） / 専用の送り先: "
              + target)
    else:
        _tell("  まとめ配信: 無効")
    _tell("\n2. 機能ごとの設定と推奨値")
    for line in feature_summary(cfg):
        _tell(line)
    _tell("\n3. このMacでの処理と外部送信・費用")
    endpoint, _model = local_llm.resolve(cfg)
    _tell("  通常の要約・抽出: このMacのAIで処理します。接続先: "
          + shown(endpoint))
    scope_policy, _ = semantic_policy.jev_scope_policy(cfg)
    project_scope = "全対象" if scope_policy["project_ids"] is None else shown(scope_policy["project_ids"])
    features = ("mode", "summary_mode", "loop_mode", "extract_qc")
    local_judge = semantic_policy.local_judge(semantic)
    active_features = (semantic["summary_mode"] != "off" or semantic["loop_mode"] != "off"
                       or semantic["extract_qc"] != "off")
    active_mode = semantic["mode"] != "off"
    if semantic_policy.primary_verdicts_consumed(semantic):
        _tell(f"  意味解析: 対象プロジェクト {project_scope} の投稿本文をこのMacのAIで解析します。")
    if local_judge and active_mode and active_features:
        _tell(f"  ローカルJev形式追加解析: 対象プロジェクト {project_scope} の投稿本文を、"
              "機能ごとの許可条件がそろった場合にこのMacのAIで評価します。TypeSafeへは送りません。")
        if not jev_key and semantic_policy.primary_verdicts_consumed(semantic):
            _tell("  外部Jevは未導入です。意味解析はこのMacで継続します。")
    elif local_judge:
        _tell("  ローカルJev形式追加解析: 無効（有効なmodeと機能が必要です）")
    elif jev_held:
        _tell("  外部Jev追加解析: 無効。" + external_transfer.hold_message("Jev", transfer_status()))
    elif active_mode and active_features and semantic["daily_request_budget"] > 0 and not jev_key:
        _tell("  外部Jev追加解析: 未導入（Jevへの送信は行いません。意味解析はこのMacで継続します）")
    elif (active_mode and active_features and semantic["daily_request_budget"] > 0):
        _tell(f"  外部Jev追加解析: 対象プロジェクト {project_scope} の投稿本文を、"
              "機能ごとの許可条件がそろった場合にJev APIへ送ります。患者名を含む本文は匿名化しません。")
    else:
        _tell("  外部Jev追加解析: 無効（有効な機能と送信予算が必要です）")
    _tell("  意味解析判定器: " + shown(semantic["judge"]) + " / Jev設定: "
          + ", ".join(f"{key}={shown(semantic[key])}" for key in features)
          + f" / 1日の外部Jev要求上限 {semantic['daily_request_budget']} / 対象 {project_scope}")
    _preview_cloud_transfers(cfg, key_presence, transfer_status, semantic, shown)
    _tell("  公開薬情報の照会: 同梱公開マスターで照合した薬品名・一般疾患名・公式URLを"
          "\n    このMacのTinyFishゲートウェイへ送ります。患者本文は送りません。"
          "\n    トークンがない場合は照会を止め、ほかへは送りません。"
          "\n  定期的な薬情報更新確認: "
          + ("無効" if cfg.get("drug_info_watch") is False else "有効（強制再取得できるTinyFish経路のみ）"))
    _tell("\n4. MCSへの操作と保存する内容")
    _tell("  MCSの既読: 定期収集には、取得完了と取得時刻を確認した対象を既読にする経路があります。")
    _tell(_stamp_summary(cfg))
    if selection is None:
        _tell("  保存する操作: config.json、入力・環境で渡されたMCSパスワードのKeychainと本人用.env、"
              "渡された追加解析キーの.env保存。")
    else:
        _tell("  設定を config.json に保存します。")
        if first_login:
            _tell("  入力または環境変数で渡されたMCSパスワードをKeychainと本人用の.envに保存します。")
        if "keys" in selection.sections:
            _tell("  設定の保存後、提供元ごとにAPIキーを入力できます。保存を確認したキーだけを本人用の.envに保存します。"
                  "\n  環境変数のAPIキーは取り込みません。"
                  "\n  登録すると施設の許可と設定に応じて、患者情報の外部送信や利用料金が発生する場合があります。")
        if "guidance" in selection.sections:
            _tell("  CSDCは案内の表示方法だけを保存します。登録と送信には別途同意が必要です。")
    if selection is None or "dictionary" in selection.sections:
        _tell("  設定済みの医薬品辞書を引き継ぎます。" if cfg.get("drug_map") is not None else
              "  医薬品辞書の照合は既定でオンです。続く手順で利用条件と採用方針を確認します。"
              "照合には承認が必要です。辞書を作らない選択もできます。")
    if not connect:
        _tell("  外部通知の接続設定やチャンネル作成は行いません。")
    elif mode == "hermes" and interactive in ("slack", "discord"):
        profile = "未確定（接続設定を確認してください）" if plugin_profile is None else plugin_profile or "既定"
        _tell(f"  Hermesへの接続設定・認証情報の保存先: {shown(profile)}"
              "。利用条件がそろった場合は通知gateway設定も反映します。")
    elif mode == "standalone" and not local_only:
        _tell("  独立接続: Slack・Discord・LINE WORKSの認証情報と接続設定は、"
              "\n    利用する接続について本人用の保存先へ保存します。")
    if connect:
        _tell("  接続設定を中断しても、それまでに保存した内容は残ります。同じ手順で再開できます。")
    _tell("  この確認は個別のスタンプ操作の承認や、別サービスへの登録同意を作成しません。"
          "\n\n  空欄のまま Enter で中止します。保存するときだけ「はい」か 1 を入力します。")
    return ask("setup.save", "bool", False, "表示した送り先と保存内容で続ける", None) is True


def wizard_drug_map(cfg: dict, step: int, *, home) -> None:
    """Offer the bundled official medicine master as the matching dictionary
    (default: yes). Every operator input is shown and taken only from a real
    answer; EOF/Ctrl+C abort init like any other item. An existing `drug_map`
    pin is never touched, and a held or failed conversion leaves cfg as is."""
    if cfg.get("drug_map") is not None:
        return
    from datetime import date
    from types import SimpleNamespace
    import mcs_drug
    try:
        manifest, _ = mcs_drug.load_bundled_master(mcs_drug.BUNDLE)
    except (ValueError, OSError):
        _tell(f"\n【手順 {step}】医薬品辞書\n  同梱の公式医薬品マスターを読めないため、辞書の設定は省略します。")
        return
    _tell(f"\n【手順 {step}】医薬品辞書（薬剤名の照合は既定でオン）"
          f"\n  出典は厚生労働省の医薬品マスター（{manifest['edition']}版、{manifest['rows']:,}件）です。"
          "\n  まちそいがこのMacで原本を加工して辞書を作り、投稿の薬剤名と照合して候補を表示します。"
          "\n  利用条件の確認と採用の承認は運用者の入力として記録します。自動では埋めません。"
          f"\n  利用条件: {terminal_value(manifest['terms']['url'])}")
    if not ask("drug_map.bundled", "bool", True,
                "同梱の公式医薬品マスターで薬剤名を照合する", None):
        _tell("  辞書は設定しません。後から ~/.local/bin/mcs setup init で辞書の設定を選べます。")
        return
    today = date.today()
    while True:
        checked = ask("drug_map.terms_checked_on", "req", today.isoformat(),
                       "利用条件を確認した日（YYYY-MM-DD・Enter で今日）", None)
        try:
            if date.fromisoformat(checked) <= today:
                break
        except ValueError:
            pass
        _tell("    YYYY-MM-DD 形式で、今日以前の日付を入力してください")
    _tell("  採用方針（install-bundled と同じ）: 変更区分 0/3/5 の行だけを候補にし、抹消 1・廃止 9 と"
          "\n    収載日・変更日が今日より後の行は除外します。終了日 0・廃止日 99999999 は期限なしです。"
          "\n    辞書は薬剤名の照合候補を示すだけで、成分や治療上の同等性は確定しません。")
    entered = _ask_visible(
        "drug_map.confirmed_by", "req", _USE_LOGIN_ID if cfg.get("mcs_login_id") else None,
        "利用条件と採用方針を確認した人（氏名またはID）。次の質問で承認者を確認します", None)
    use_login = entered is _USE_LOGIN_ID
    approver = ("MCS のログインID（非表示）"
                if use_login or entered == cfg.get("mcs_login_id")
                else terminal_value(entered))
    approve = _ask_visible(
        "drug_map.approve", "bool", True,
        f"辞書の照合を有効にする（承認者として「{approver}」を記録。いいえなら参照のみで照合しない）",
        None)
    confirmed = cfg.get("mcs_login_id") if use_login else entered
    args = SimpleNamespace(terms_checked_on=checked, confirmed_by=confirmed,
                           approved_by=confirmed if approve else None, terms_record=None)
    try:
        out = mcs_drug.install_bundled(args, directory=mcs_drug.BUNDLE, home=home,
                                       reviewed_manifest=manifest)
    except (ValueError, OSError) as error:
        if getattr(error, "code", None) == "bundle_changed_during_review":
            _tell("  確認中に同梱の医薬品マスターの情報が変わりました。辞書は作成せず、照合も始めません。"
                  "\n  更新が完了した後に mcs setup init --sections dictionary で再確認してください。")
            return
        _tell(f"  辞書を作成できませんでした（{error}）。照合は有効になっていません。"
              "\n  設定は変更せず続行します。原因を確認してから ~/.local/bin/mcs setup をもう一度実行し、"
              "医薬品辞書の質問に答えてください。")
        return
    if out["path"] is None:
        _tell(f"  辞書の作成を保留しました（{out['held']}）。照合は有効になっていません。"
              "\n  設定は変更せず続行します。保留理由を解消してから ~/.local/bin/mcs setup をもう一度実行し、"
              "医薬品辞書の質問に答えてください。")
        return
    cfg["drug_map"] = {"path": out["path"], "sha256": out["sha256"]}
    _tell(f"  辞書を{'作成' if out['state'] == 'written' else '再利用'}しました: {out['path']}（{out['entries']}件）"
          + ("。照合は設定を保存した後の定期処理で有効になります。" if approve
             else "。承認者なしのため参照のみで、照合は行いません。"))
