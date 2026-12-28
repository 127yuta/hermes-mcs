"""Group existing setup questions by purpose without duplicating their defaults or gates."""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Selection:
    """Next step number and the work explicitly requested in the selective course."""

    step: int
    sections: frozenset[str]


# Menu order is independent of question order. WIZARD still puts destinations
# before connector setup and card settings before the features that need them.
# The last three choices have their own setup and consent steps outside WIZARD.
SECTIONS = {
    "collection": ("投稿・履歴と薬剤・検査値の取得",
                   ("self_posts", "clinical_metadata", "deep_history", "discover_archived",
                    "trickle_pages", "job_budget_seconds")),
    "team": ("他職種一覧のための参加メンバーの取得", ("care_team_metadata",)),
    "stamps": ("スタンプの取得・表示と送信",
               ("stamps", "metadata_shadow", "metadata_refresh_publish", "metadata_actors")),
    "notifications": ("外部通知の送り先・接続・表示",
                      ("notify", "notify_target", "notify_system_target", "notify_bot_profile",
                       "notify_max_age_h", "notify_all_replies", "hermes_bin")),
    "periodic": ("まとめ配信と朝のまとめ通知", ("periodic_summary", "daily_digest")),
    "local": ("このMacで動くAIの接続先とモデル", ("local_llm",)),
    "ocr": ("画像・PDFの文字読み取り（OCR）", ("attachment_ocr",)),
    "extract": ("投稿の情報抽出と患者コンテキスト", ("extract",)),
    "signals": ("確認が必要な候補と緊急時の再通知", ("signals", "urgency_escalation")),
    "semantic": ("意味解析の対象と外部Jevの利用上限", ("semantic",)),
    "maintenance": ("本体・薬情報の更新確認と自動復旧", ("update", "auto_recovery", "drug_info_watch")),
    "dictionary": ("医薬品辞書の導入", ()),
    "keys": ("外部AIのAPIキーの設定", ()),
    "guidance": ("状態監視・遠隔支援（CSDC）の案内", ()),
}
BY_ROOT = {root: name for name, (_, roots) in SECTIONS.items() for root in roots}


def parse_sections(raw: str) -> frozenset[str]:
    """Accept Japanese or ASCII digits and separators. Never accept a partial selection."""
    numbers = {str(number): name for number, name in enumerate(SECTIONS, 1)}
    tokens = re.split(r"[,，、\s]+", raw.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    if any(token not in numbers for token in tokens):
        return frozenset()
    return frozenset(numbers[token] for token in tokens)


def requested_sections(raw: str) -> frozenset[str]:
    """Stable section names for a survey handoff. The menu's numbers also work."""
    if raw == "basic":
        return frozenset()
    sections = parse_sections(raw) or frozenset(raw.split(","))
    if not sections or not sections.issubset(SECTIONS):
        raise ValueError("unknown_setup_section")
    return sections


def selection_problem(args, selected: Selection, cfg, before):
    """Reject any extra setup or pending connection outside the selected scope."""
    import slack_channel_setup
    import slack_summary_channel

    sections = selected.sections
    connect = "notifications" in sections
    destinations = connect and "periodic" in sections
    if not connect and (
            args.notify_target is not None or
            any(value is not None for name, value in vars(args).items() if name.startswith("plugin_")) or
            slack_channel_setup.needs_provisioning(cfg)):
        return "通知先や接続を設定するときは「外部通知」も選んでください。"
    if not destinations and slack_summary_channel.requested(cfg):
        return "まとめ配信の送り先の作成には「外部通知」と「まとめ配信」を一緒に選んでください。"
    for item in args.set or ():
        key = item.partition("=")[0].strip()
        root = key.partition(".")[0]
        if root == "periodic_summary" and not destinations and key in (root, root + ".target"):
            return "まとめ配信の送り先を変更するには「外部通知」と「まとめ配信」を一緒に選んでください。"
        if BY_ROOT.get(root) not in sections:
            if BY_ROOT.get(root) == "notifications":
                return "通知の項目を指定した場合は「外部通知」も選んでください。"
            return "選択した機能以外の設定が指定されています。--set の対象を確認してください。"
    if (args.runtime_mode is not None or args.recovery_python is not None or
            args.login_id is not None and before.get("mcs_login_id") or
            "semantic" not in sections and (args.semantic_mode or args.project_ids is not None) or
            "signals" not in sections and (args.signals_notify is not None or args.self_orgs or args.self_professions)):
        return "選択した機能以外の指定を外してやり直してください。"
    if not connect and "periodic" in sections:
        # A dormant target can outlive its connector. Standalone and LINE WORKS
        # text delivery validate that connector even when cards are off.
        from mcs_config import validate_notify
        from notify_sender import hermes_free
        from summary_schedule import target

        destination = target(cfg)
        if destination and destination != target(before) and hermes_free(cfg, destination):
            transport = destination.partition(":")[0]
            notify = cfg.get("notify")
            if not isinstance(notify, dict) or validate_notify({**notify, "interactive": transport}):
                return ("まとめ配信の送り先に必要な接続設定を確認できません。"
                        "「外部通知」と「まとめ配信」を一緒に選んで接続を設定してください。")
    return None


def selected_entries(wizard, sections, required):
    """Regroup mixed sections and keep the original sequence of the notification questions."""
    groups = {}
    for title, items in wizard:
        for item in items:
            key = item[0]
            name = BY_ROOT.get(key.partition(".")[0])
            if name not in sections and key not in required:
                continue
            heading = title if name in (None, "notifications", "periodic") else SECTIONS[name][0]
            groups.setdefault(heading, []).append(item)
    return [(title, item) for title, items in groups.items() for item in items]
