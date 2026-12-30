"""Inspect and change MCS operational settings through one terminal command."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import uuid

import config_edit
import install_options_contract
import mcs_util
from cli_args import JapaneseArgumentParser, print_guidance as _tell, terminal_value
from mcs_config import CONFIG_RULES, remote_access, remote_access_stopped, validate_config, validate_notify

CARD_CHOICES = ("off", "slack", "discord", "lineworks")
_BRIEF = "periodic_summary.morning_brief"
_SUPPRESS = "periodic_summary.morning_brief_suppress_digest"
_MORNING_OPTIONS = {
    "--digest-compact": "daily_digest.compact_with_periodic",
    "--digest-skip-quiet": "daily_digest.skip_when_quiet",
    "--morning-brief": _BRIEF,
    "--morning-brief-suppress-digest": _SUPPRESS,
}
_MISSING = object()
# What the notification runtime does when a notify key is absent (it reads card_thread with `is True`).
NOTIFY_ABSENT = {"interactive": "off", "preview_privacy": "full", "card_thread": False}


def _json_default(value):
    return "<unserializable>"


def _read_config():
    try:
        return config_edit.read_strict(), None
    except FileNotFoundError:
        return None, "config_missing"
    except (OSError, ValueError, TypeError, RecursionError):
        return None, "config_unreadable"


def _standalone_credentials(root, transport):
    """Whether the standalone connector can load its tokens (private JSON first, then .env)."""
    from mcs_standalone.config import load_credentials
    try:
        load_credentials(root, transport)
    except (OSError, ValueError):
        return False
    return True


def _credential_state(root):
    return {
        "slack": _standalone_credentials(root, "slack"),
        "discord": _standalone_credentials(root, "discord"),
        "lineworks": (Path(root) / "data" / "lineworks-credentials.json").is_file(),
    }


def _capabilities(cfg):
    args = cfg.get("install_args") if isinstance(cfg, dict) else None
    args = sorted(set(args)) if install_options_contract.valid(args) else []
    return {
        "tailscale": "selected" if "--with-tailscale" in args else "not_selected",
        "yomitoku": "selected" if "--with-yomitoku" in args else "not_selected",
        "local_ai": "disabled_by_installer" if "--no-llm" in args else "installer_enabled",
        "plugin": "disabled_by_installer" if "--no-plugin" in args else "installer_enabled",
        "services": "installer_managed",
        "recovery": "disabled_by_installer" if "--no-recovery" in args else "installer_enabled",
        "raw_install_args": args,
    }


SOURCE_LABELS = {"config": "設定", "default": "既定", "env": "環境変数"}
# shown as a count, never the patient IDs themselves
_PATIENT_SCOPES = ("project_ids", "exclude_project_ids")


def _sourced(value, source):
    return {"value": value, "source": source}


def _config_source(block, key):
    return "config" if key in block else "default"


def _cloud_state(cfg, root):
    """Every cloud_llm setting with its source, and the runtime's decision from cloud_policy.send_stops."""
    import cloud_policy
    block = cfg.get("cloud_llm") if isinstance(cfg.get("cloud_llm"), dict) else {}
    settings, errors, mode, stops = cloud_policy.send_stops(cfg, root)
    fields = {key: _sourced(("all" if value is None else len(value)) if key in _PATIENT_SCOPES else value,
                            _config_source(block, key))
              for key, value in settings.items()}
    if settings["model"] != block.get("model"):   # another provider's configured model does not apply
        fields["model"] = _sourced(settings["model"], "default")
    if "profiles" in block and "provider_profiles" in settings:   # resolved from the older spelling
        fields["provider_profiles"] = _sourced(settings["provider_profiles"], "config")
    # An omitted backlog end is absent from normalized settings; show its default, which
    # sends only under spending caps.
    # The caps are judged on the configured provider choice, as the sending path does.
    capped = cloud_policy.backlog_spending_capped(cloud_policy.cloud_config(cfg)[0])
    fields.update({key: {**_sourced(cloud_policy.BACKLOG_DEFAULT, "default"), "spending_capped": capped}
                   for key in cloud_policy.BACKLOG_KEYS if key not in block})
    return {**fields, "decision": {"mode": mode, "stops": stops}, "config_errors": sorted(set(errors))}


def _semantic_state(cfg, root):
    import semantic_policy
    block = cfg.get("semantic") if isinstance(cfg.get("semantic"), dict) else {}
    settings, errors = semantic_policy.runtime_config(cfg, root=root)
    cause = semantic_policy.off_cause(cfg, key_present=semantic_policy.runtime_key_present(cfg, root), root=root)
    return {"mode": _sourced(settings["mode"], _config_source(block, "mode")), "held": settings["jev_held"],
            "judge": _sourced(settings["judge"], _config_source(block, "judge")),
            "off_cause": cause, "config_errors": sorted(set(errors))}


def _local_ai_state(cfg):
    import llm_availability
    import local_llm
    from urllib.parse import urlsplit
    block = cfg.get("local_llm") if isinstance(cfg.get("local_llm"), dict) else {}
    endpoint, model = local_llm.resolve(cfg)
    try:
        parts = urlsplit(endpoint)
        address = f"{parts.hostname}:{parts.port}" if parts.hostname and parts.port else parts.hostname
    except ValueError:
        address = None

    def given(key):
        value = block.get(key)
        return "config" if isinstance(value, str) and value.strip() else "default"
    admission, admission_source = local_llm.admission_setting(cfg)
    guard, guard_source = llm_availability.disk_floor_setting(cfg)
    return {"address": _sourced(address, given("url")), "model": _sourced(model, given("model")),
            "admission": _sourced(admission, admission_source),
            "disk_guard_mb": _sourced(guard, guard_source)}


def _morning_default(cfg, dotted):
    # summary_schedule.settings inherits suppression from the morning brief.
    return dotted != _SUPPRESS or _current(cfg, _BRIEF) is not False


def _morning_flag(cfg, dotted):
    value = _current(cfg, dotted)
    if value is _MISSING:
        return _sourced(_morning_default(cfg, dotted), "default")
    return _sourced(value, "config")


def morning_delivery(cfg, *, now=None) -> str:
    """The chat form the next morning delivery takes, in one short operator-facing phrase."""
    from datetime import datetime, time, timedelta

    import notify_digest
    import summary_schedule
    digest = notify_digest.settings(cfg)
    digest_on = digest is not None and notify_digest.digest_destination_configured(cfg)
    summary = summary_schedule.settings(cfg)
    slot = None
    if summary and summary["morning_brief"] and summary_schedule.target(cfg) is not None:
        local = (datetime.now(summary_schedule.JST) if now is None
                 else datetime.fromtimestamp(now, summary_schedule.JST))
        day = local.date() if local.hour < 12 else local.date() + timedelta(days=1)
        slot = summary_schedule.morning_slot(summary, day)
    if slot is None:
        return "日次サマリーを単独で送信" if digest_on else "なし"
    if not digest_on:
        return "まとめ配信"
    # A later brief cannot suppress a digest already queued at its scheduled hour.
    if summary["morning_brief_suppress_digest"] and slot.time() <= time(digest["hour_jst"]):
        return "まとめ配信に合流（日次サマリーは抑止）"
    return "まとめ配信と日次サマリー"


def _root():
    return str(Path(mcs_util.HOME).expanduser())


def state(cfg, *, root=None):
    root = _root() if root is None else str(root)
    notify = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    remote = cfg.get("remote_access") if isinstance(cfg.get("remote_access"), dict) else {}
    ocr = cfg.get("attachment_ocr") if isinstance(cfg.get("attachment_ocr"), dict) else {}
    derp_policy = cfg.get("tailscale_derp_tokyo_only")
    capabilities = _capabilities(cfg)
    return {
        "runtime_mode": cfg.get("runtime_mode", "hermes"),
        "morning_delivery": morning_delivery(cfg),
        "daily_digest": {
            "compact_with_periodic": _morning_flag(cfg, "daily_digest.compact_with_periodic"),
            "skip_when_quiet": _morning_flag(cfg, "daily_digest.skip_when_quiet"),
        },
        "periodic_summary": {
            "morning_brief": _morning_flag(cfg, _BRIEF),
            "morning_brief_suppress_digest": _morning_flag(cfg, _SUPPRESS),
        },
        "notification": {
            "card": notify.get("interactive", NOTIFY_ABSENT["interactive"]),
            "patient_target": cfg.get("notify_target"),
            "system_target": cfg.get("notify_system_target"),
            "route_epoch": notify.get("route_epoch", 1),
            "preview_privacy": notify.get("preview_privacy", NOTIFY_ABSENT["preview_privacy"]),
            "card_thread": notify.get("card_thread", NOTIFY_ABSENT["card_thread"]),
            "scopes": {name: "configured" if isinstance(notify.get(name), dict) else "not_configured"
                       for name in ("slack", "discord", "lineworks")},
        },
        "local_screen": {
            "enabled": bool(remote_access(cfg)),
            "tailnet_host": remote.get("tailnet_host"),
            "tailscale_capability": capabilities["tailscale"],
            "tailscale_derp_tokyo_only": {
                "declared": type(derp_policy) is bool,
                "value": derp_policy if type(derp_policy) is bool else None,
            },
        },
        "local_ai": {**_local_ai_state(cfg), "installer": capabilities["local_ai"]},
        "ocr": {
            "enabled": ocr.get("enabled", False),
            "executable_configured": bool(ocr.get("executable")),
            "engine_capability": capabilities["yomitoku"],
        },
        "semantic": _semantic_state(cfg, root),
        "cloud": _cloud_state(cfg, root),
        "credentials_present": _credential_state(root),
        "install_capabilities": capabilities,
    }


_CLOUD_LABELS = {"mode": "mode", "project_ids": "対象患者", "exclude_project_ids": "除外する患者",
                 "routes": "処理経路", "provider": "利用先", "provider_order": "優先順位", "model": "モデル",
                 "max_concurrency": "同時送信数", "daily_request_budget": "1日の送信数の上限",
                 "daily_cost_limit_usd": "日次の費用上限(USD)", "monthly_cost_limit_usd": "月次の費用上限(USD)",
                 "provider_budgets": "利用先ごとの費用上限(USD)", "usd_jpy": "円換算のレート",
                 "until": "利用期限", "window_start": "期間予算の開始", "window_budget_usd": "期間予算(USD)",
                 "reextract_backlog_until": "保存済み投稿の再抽出の期限",
                 "semantic_backlog_until": "保存済み投稿の意味解析の期限",
                 "profiles": "用途ごとのモデル設定", "provider_profiles": "利用先・用途ごとのモデル設定"}
_STOP_TEXT = {None: "なし", "paused": "手動で停止中（cloud-llm resume で再開）",
              "unknown": "台帳を読み取れないため確認できません",
              "pricing_unverified": "料金表の確認期限切れのため停止中"}


def _shown(item, key=None):
    import cloud_policy
    value = item["value"]
    if key in _PATIENT_SCOPES:
        text = "全患者" if value == "all" else f"{value}件"
    elif key in cloud_policy.BACKLOG_KEYS and value == cloud_policy.BACKLOG_DEFAULT:
        text = "期限なし（費用上限あり）" if item.get("spending_capped") else "送信しない（費用上限なし）"
    elif key in cloud_policy.BACKLOG_KEYS and value is None:
        text = "停止中"
    elif value is None:
        text = "なし"
    elif isinstance(value, bool):
        text = "on" if value else "off"
    elif isinstance(value, list):
        text = ", ".join(str(v) for v in value) or "なし"
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True) if value else "なし"
    else:
        text = str(value)
    return f"{terminal_value(text)}（{SOURCE_LABELS[item['source']]}）"


def _cloud_runtime(current):
    """Runtime stops kept apart from settings: read from the ledger with the CLI's bounded reader."""
    import cloud_cli
    return {"stop": cloud_cli.stop_reason(current["cloud"]["model"]["value"])}


def _print_cloud(cloud, runtime, root):
    import cloud_policy
    import environment_diagnostics
    import provider_registry
    _tell("外部AI（Anthropic・OpenAI）:")
    for key, item in cloud.items():
        if key not in ("decision", "config_errors"):
            _tell(f"  {_CLOUD_LABELS.get(key, key)}: {_shown(item, key)}")
    provider = provider_registry.display_name(cloud["provider"]["value"], "外部AI")
    stops = cloud["decision"]["stops"]
    _tell(f"  実際の動作: {cloud['decision']['mode']}")
    for stop in stops:
        _tell("  " + environment_diagnostics.cloud_stop_message(stop, provider, root))
    blocking = cloud_policy.blocking_errors(cloud["config_errors"])
    if blocking:
        _tell("  設定の誤り: " + ", ".join(blocking))
    stop = runtime["stop"]
    _tell("  実行時の停止: " + _STOP_TEXT.get(stop, f"送信を一時停止中（{stop}）"))
    mode = cloud["mode"]
    if len(stops) == 1 and stops[0].startswith("key:"):
        # the decision names the key alone, so a usable key is all that is missing
        target = mode["value"] if mode["source"] == "config" else "on"
        _tell(f"  {provider}のキーを使えるようにすると {target} になります。")
    if mode["source"] == "default":
        _tell("  案内: cloud_llm.mode が設定に書かれていないため、APIキーと施設の確認から決めています。"
              "mode を明示するには mcs settings plan / apply の --set で書きます"
              "（止めたままにする例: --set 'cloud_llm.mode=\"off\"'）。")


def _print_semantic(semantic, root):
    import external_transfer
    _tell("意味チェック:")
    _tell(f"  mode: {_shown(semantic['mode'])}")
    _tell(f"  judge: {_shown(semantic.get('judge'))}")
    if semantic["config_errors"]:
        _tell("  設定の誤り: " + ", ".join(semantic["config_errors"]))
    if semantic["held"]:
        _tell("  " + external_transfer.hold_message("Jev", external_transfer.status(root)))


def _screen_mode(remote):
    if remote.get("https_identity"):
        return "個人端末・承認済みの共用PC（職員の権限に応じて編集可能）"
    return {"personal": "個人用・閲覧専用（配信元と同じTailscaleアカウント）",
            "staff": "職員用・閲覧専用"}.get(remote.get("viewer"), "職員用（職員の権限に応じて編集可能）")


def _print_screen(cfg, local):
    """Describe the saved policy. Only the remote command actually probes the workspace."""
    remote = remote_access(cfg)
    _tell("まちそい")
    if remote:
        method = "Tailscale専用IPのHTTPS" if remote.get("https_identity") else "Tailscale Serve"
        _tell(f"  利用設定: {_screen_mode(remote)}")
        _tell(f"  接続方法: {method}")
        _tell("  固定URLの確認\n    mcs setup remote --url")
    elif remote_access_stopped(cfg):
        _tell("  利用設定: 停止済み")
        _tell("  固定URLの再開（Tailscale専用HTTPS）\n    mcs setup accounts --local-staff")
    elif "remote_access" in cfg:
        _tell("  設定を読み取れません。mcs settings doctor で内容を確認してください。")
    else:
        _tell("  利用設定: なし")
    selected = local["tailscale_capability"] == "selected"
    _tell(f"  導入時のTailscaleの選択: {'あり' if selected else 'なし'}")
    policy = local["tailscale_derp_tokyo_only"]
    declared = ("on" if policy["value"] else "off") if policy["declared"] else "未宣言"
    _tell(f"  tailscale_derp_tokyo_only: {declared}")
    _tell("  中継地域を東京だけに使う方針の宣言です。on のときだけ mcs doctor --probe services で確認し、\n"
          "    Tailscaleの設定は変えません。")
    if selected and "remote_access" not in cfg:
        _tell("  固定URLとテナント管理者の初回設定\n    mcs setup accounts")


def _print_list(cfg, as_json):
    root = _root()
    current = state(cfg, root=root)
    runtime = _cloud_runtime(current)
    if as_json:
        print(json.dumps({**current, "cloud_runtime": runtime}, ensure_ascii=False, indent=2,
                         sort_keys=True, default=_json_default))
        return
    import notify_sender
    from notify_preview import preview_privacy
    from setup_wizard import FEATURES, choice_label, private_previsit_notice
    ntf = current["notification"]
    system_target = notify_sender.target(cfg, "run_failed")
    _tell("通知")
    _tell(f"  カード通知: {terminal_value(ntf['card'])}")
    _tell(f"  患者通知の送信先: {terminal_value(notify_sender.target(cfg, 'new_messages') or 'なし')}")
    _tell(f"  運用通知の送信先: {terminal_value(system_target or 'なし')}")
    if notice := private_previsit_notice(cfg):
        _tell(f"  {notice}")
    if ntf["card"] != "off":
        _tell("  通知プレビュー: " + choice_label("notify.preview_privacy", preview_privacy(cfg)))
        _tell("  カードの本文は変わりません。")
    scopes = [name for name, status in ntf["scopes"].items() if status == "configured"]
    _tell("  接続設定があるサービス: " + ("・".join(scopes) or "なし"))
    _tell(f"  朝の配信: {current['morning_delivery']}")
    for dotted in _MORNING_OPTIONS.values():
        section, key = dotted.split(".")
        label = FEATURES[dotted][0] if sys.stdout.isatty() else dotted
        _tell(f"  {label}: {_shown(current[section][key])}")
    _tell("  日次サマリーの重複整理をやめる場合の確認例")
    _tell("    mcs settings plan --digest-compact off")
    _print_screen(cfg, current["local_screen"])
    ai = current["local_ai"]
    _tell("ローカルAI:")
    _tell(f"  接続先: {_shown(ai['address'])}")
    _tell(f"  モデル: {_shown(ai['model'])}")
    _tell(f"  受付の共通管理(admission): {_shown(ai['admission'])}")
    _tell(f"  ディスク残量の下限(MB): {_shown(ai['disk_guard_mb'])}")
    _tell(f"  installer: {ai['installer']}")
    _tell("OCR:")
    _tell(f"  利用: {'on' if current['ocr']['enabled'] else 'off'} / engine: {current['ocr']['engine_capability']}")
    _print_semantic(current["semantic"], root)
    _print_cloud(current["cloud"], runtime, root)
    _tell("認証情報は内容を表示せず、登録の有無だけを確認しています。")


def _on_off(value, name):
    result = {"on": True, "off": False, "true": True, "false": False}.get(str(value).lower())
    if result is None:
        raise ValueError(f"{name} は on/off で指定してください")
    return result


def _json_value(text, position):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError(f"{position}個目の --set の値をJSONで指定してください。"
                         "文字列は二重引用符で囲み、KEY=JSON 全体を単一引用符で囲みます。") from None


def _target(value):
    if value in ("", "none"):
        return None
    if value == "off":
        return value
    if value == "local":
        return value
    transport, sep, channel = value.partition(":")
    if not sep or transport not in ("slack", "discord", "lineworks") or not channel:
        raise ValueError("通知先は slack:<ID>・discord:<ID>・lineworks:<ID>・off で指定してください")
    return value


def _current(cfg, dotted, default=_MISSING):
    section, sep, key = dotted.partition(".")
    if not sep:
        return cfg.get(section, default)
    block = cfg.get(section)
    return block.get(key, default) if isinstance(block, dict) else default


def _put(changes, cfg, dotted, value, default=_MISSING):
    """Record ``dotted`` only when it differs from the saved value; ``None`` means removal,
    except for a setting whose explicit null is kept (cloud_policy.NULL_KEPT_SETTINGS)."""
    import cloud_policy
    current = _current(cfg, dotted, default)
    removal = value is None and dotted not in cloud_policy.NULL_KEPT_SETTINGS
    if (current is _MISSING and removal) or current == value:
        return False
    changes[dotted] = value
    return True


def _csv(value, name, *, integer=False):
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items:
        raise ValueError(f"{name} には1件以上をカンマ区切りで指定してください")
    if integer:
        try:
            return [int(item) for item in items]
        except ValueError:
            raise ValueError(f"{name} は整数をカンマ区切りで指定してください") from None
    return items


def _scope_value(scope, key):
    """Use the connector's default for manual projects and ignore ID order."""
    value = scope.get(key, False if key == "project_ids_auto" else _MISSING)
    if key.endswith("_ids") and isinstance(value, list):
        return sorted(value, key=mcs_util.canonical)
    return value


def _scope_changes(cfg, changes, effects, transport, args, overrides):
    values = {
        "channel_id": getattr(args, transport + "_channel", None),
        "application_id": getattr(args, transport + "_application", None),
        "profile": getattr(args, transport + "_profile", None),
    }
    tenant = "guild_id" if transport == "discord" else "team_id"
    values[tenant] = getattr(args, transport + ("_guild" if transport == "discord" else "_team"), None)
    users = getattr(args, transport + "_users", None)
    projects = getattr(args, transport + "_projects", None)
    if users is not None:
        values["allowed_user_ids"] = _csv(users, f"--{transport}-users")
    if projects is not None:
        values["project_ids"] = _csv(projects, f"--{transport}-projects", integer=True)
        values["project_ids_auto"] = False
    values = {key: value for key, value in values.items() if value is not None}
    if not values:
        return
    key = f"notify.{transport}"
    scope = _current(cfg, key)
    if not isinstance(scope, dict):
        raise ValueError(f"{key} の接続設定がまだありません。先に mcs setup init で接続設定を作成してください")
    if "notify" in overrides or key in overrides:
        explicit = overrides.get(key, _current(overrides, key))
        if not isinstance(explicit, dict) or any(
                _scope_value(explicit, k) != _scope_value(values, k) for k in values):
            raise ValueError(f"{key} と接続範囲の指定が一致しません")
        if projects is not None:
            explicit.setdefault("project_ids_auto", False)
        return
    if _put(changes, cfg, key, {**scope, **values}):
        effects.extend(["notification_cards", "notification_worker"])


def _notification_changed(changes):
    return any(key in ("notify", "notify_target", "notify_system_target") or key.startswith("notify.")
               for key in changes)


def _notification_route(cfg):
    """Compare destinations and access scopes, excluding display options and generation counters."""
    import notify_scope
    notify = notify_scope.notify_cfg(cfg)
    route = {"notify_target": cfg.get("notify_target"), "notify_system_target": cfg.get("notify_system_target"),
             "interactive": notify.get("interactive", NOTIFY_ABSENT["interactive"])}
    for transport in notify_scope.SUPPORTED_TRANSPORTS:
        scope = notify.get(transport)
        if isinstance(scope, dict):
            fields = (*notify_scope.scope_fields(transport), "allowed_user_ids", "project_ids", "project_ids_auto")
            if transport == "discord":
                fields += ("allowed_chat_ids", "allowed_role_ids")
            route[transport] = {key: _scope_value(scope, key) for key in fields}
    return route


def _validate(changes):
    """Refuse the ledger's forbidden keys before any value is printed or recorded."""
    import settings_ops
    error = settings_ops.validate_changes(changes)
    if error == "settings_key_forbidden" and settings_ops.forbidden_setting(changes) == "update.developers":
        raise ValueError("更新を実行できる開発者は mcs settings では変更できません。"
                         "このMacの端末で mcs update developers を使ってください")
    if error == "settings_key_forbidden":
        raise ValueError(f"{terminal_value(settings_ops.forbidden_setting(changes))} は認証情報か実行方式の項目のため、"
                         "mcs settings では保存できません。値は表示・保存していません")
    if error:
        raise ValueError(error)


def _set_values(items):
    """Check every input, including superseded values, before comparing the final assignments."""
    values = {}
    for position, item in enumerate(items or [], start=1):
        key, sep, raw = item.partition("=")
        if not sep or not key:
            raise ValueError("--set は KEY=JSON の形式で指定してください")
        if key.count(".") > 1:
            raise ValueError("--set は SECTION.KEY までです。通知接続範囲は --slack-channel などの専用オプションを使ってください")
        value = _json_value(raw, position)
        _validate({key: value})
        values[key] = value
    return values


def _notify_options(args, overrides, cfg):
    """Resolve explicit member options against an explicit section before filtering no-ops."""
    options = {"notify.interactive": args.notify_card, "notify.preview_privacy": args.preview_privacy,
               "notify.card_thread": _on_off(args.card_thread, "--card-thread") if args.card_thread is not None else None}
    options = {key: value for key, value in options.items() if value is not None and key not in overrides}
    if "notify" not in overrides:
        return options
    notify = overrides["notify"]
    # Only an omitted counter inherits the saved generation. A separate
    # notify.route_epoch=null explicitly removes it, regardless of option order.
    saved_epoch = _current(cfg, "notify.route_epoch")
    if isinstance(notify, dict) and saved_epoch is not _MISSING and "notify.route_epoch" not in overrides:
        notify.setdefault("route_epoch", saved_epoch)
    for key, value in {**options, **overrides}.items():
        if not key.startswith("notify."):
            continue
        member = key.removeprefix("notify.")
        if not isinstance(notify, dict) or (
                member in notify and mcs_util.canonical(notify[member]) != mcs_util.canonical(value)):
            raise ValueError(f"notify と {key} の指定が一致しません")
        if value is not None:
            notify[member] = value
        overrides.pop(key, None)
    return {}


def collect_changes(args, cfg):
    import settings_ops
    changes = {}
    effects = []
    overrides = _set_values(args.set)
    for key, value in _notify_options(args, overrides, cfg).items():
        if _put(changes, cfg, key, value, NOTIFY_ABSENT[key.removeprefix("notify.")]):
            effects.append("notification_worker" if key == "notify.interactive" else "notification_cards")
    if args.semantic_mode is not None and "semantic.mode" not in overrides:
        _put(changes, cfg, "semantic.mode", None if args.semantic_mode == "auto" else args.semantic_mode)
    if args.ocr is not None:
        enabled = _on_off(args.ocr, "--ocr")
        if enabled and not (args.ocr_executable or (cfg.get("attachment_ocr") or {}).get("executable")):
            raise ValueError("OCRをonにするには --ocr-executable を指定するか、既存の実行ファイル設定が必要です")
        if "attachment_ocr.enabled" not in overrides:
            changes["attachment_ocr.enabled"] = enabled
    if args.ocr_executable and "attachment_ocr.executable" not in overrides:
        changes["attachment_ocr.executable"] = args.ocr_executable
    if args.local_llm_url is not None and "local_llm.url" not in overrides:
        changes["local_llm.url"] = args.local_llm_url or None
    if args.local_llm_model is not None and "local_llm.model" not in overrides:
        changes["local_llm.model"] = args.local_llm_model or None
    if args.local_llm_admission is not None and "local_llm.admission" not in overrides:
        changes["local_llm.admission"] = _on_off(args.local_llm_admission, "--local-llm-admission")
    for option, key in _MORNING_OPTIONS.items():
        attr = option.removeprefix("--").replace("-", "_")
        raw = getattr(args, attr, None)
        if raw is not None and key not in overrides and _put(
                changes, cfg, key, _on_off(raw, option), _morning_default(cfg, key)):
            effects.append("config")
    if args.runtime_mode is not None:
        raise ValueError("実行方式の切替はinstall.sh --mode と常駐サービス移行が必要なため、mcs settings では保存しません。"
                         "先に導入環境を切り替えてから設定してください")
    for transport in ("slack", "discord", "lineworks"):
        _scope_changes(cfg, changes, effects, transport, args, overrides)
    target_options = {"notify_target": args.notify_text, "notify_system_target": args.notify_system}
    for key, value in overrides.items():
        if key in target_options or not _put(changes, cfg, key, value):
            continue
        effects.append("config")
        if key.startswith("notify.") or key == "notify":
            effects.extend(["notification_worker", "notification_cards"])
    for key, raw in target_options.items():
        option = _target(raw) if raw is not None else _MISSING
        value = overrides.get(key, option)
        if value is _MISSING:
            continue
        required, check = CONFIG_RULES[key]
        if required and value is None:
            raise ValueError("notify_target は必須です。患者通知を止める場合は --notify-text off を指定してください")
        if value is not None and (problem := check(value)):
            raise ValueError(f"{key}: {problem}")
        if _put(changes, cfg, key, value):
            effects.append("notification_worker")
            if key in overrides:
                effects.append("config")
    # Derive the approval preview from the surviving assignments, regardless of
    # whether they came from a named option or a final --set.
    if changes.keys() & {"semantic", "semantic.mode"}:
        effects.append("external_ai")
    if changes.keys() & {"attachment_ocr", "attachment_ocr.enabled", "attachment_ocr.executable"}:
        effects.append("ocr")
    if changes.keys() & {"local_llm", "local_llm.url", "local_llm.model", "local_llm.admission"}:
        effects.append("local_ai")
    # A member-only edit must not silently opt into suppressing the digest.
    # A whole-section replacement or explicit reset owns its own defaults.
    if (_BRIEF in changes and changes[_BRIEF] in (True, None) and _current(cfg, _BRIEF) is False
            and _current(cfg, _SUPPRESS) is _MISSING and "periodic_summary" not in changes
            and _SUPPRESS not in overrides):
        changes.setdefault(_SUPPRESS, False)
    if _notification_changed(changes) and _notification_route(cfg) != _notification_route(
            settings_ops.edit_copy(cfg, changes)):
        effects.append("route_epoch")
        notify = cfg.get("notify", {})
        if not isinstance(notify, dict):
            raise ValueError("config_section_invalid")
        epoch = notify.get("route_epoch", 1)
        # Never turn an invalid saved generation into a valid one by incrementing it.
        errors = validate_notify({"route_epoch": epoch}) or validate_notify({"route_epoch": epoch + 1})
        if errors:
            raise ValueError(errors[0])
        if isinstance(changes.get("notify"), dict):
            changes["notify"].pop("route_epoch", None)
        changes["notify.route_epoch"] = epoch + 1
    _validate(changes)
    return changes, sorted(set(effects))


def _capability_notes(cfg, changes):
    notes = []
    caps = _capabilities(cfg)
    if changes.get("attachment_ocr.enabled") is True and caps["yomitoku"] != "selected":
        notes.append("導入時に --with-yomitoku が選択されていません。OCRの実行ファイルを確認してください。")
    if changes.get("local_llm.url") is not None and caps["local_ai"] == "disabled_by_installer":
        notes.append("ローカルAIサーバーはinstallerで省略されています。--no-llm を外す再導入計画が必要です")
    if "tailscale_derp_tokyo_only" in changes:
        notes.append("tailscale_derp_tokyo_only は診断の対象を決めるだけで、Tailscaleの設定は変えません。")
    return notes


def _screen_note(trial, enable):
    if not enable:
        return "このMacのまちそいを停止すると、登録済みの全端末で固定URLが使えなくなります。"
    remote = remote_access(trial)
    if trial.get("remote_access") and not remote:
        return "まちそいの設定に誤りがあります。利用範囲を確認できません。"
    return f"まちそいを有効にする設定: {_screen_mode(remote or {})}。固定URLの確認だけなら mcs setup remote --url を使います。"


def _settings_snapshot():
    """Read persistent settings and their execution view as one approval base."""
    import settings_ops
    persistent, cfg, _meta = settings_ops.read_current()
    return persistent, cfg, settings_ops.approval_hash(persistent, cfg, _meta)


def plan(args):
    import settings_ops
    try:
        _persistent, cfg, expected_hash = _settings_snapshot()
    except (OSError, ValueError, TypeError, RecursionError, mcs_util.ProviderSettingsUnreadable) as exc:
        print(json.dumps({"error": mcs_util.safe_error_code(exc), "changed": False}, ensure_ascii=False))
        return 1
    try:
        changes, effects = collect_changes(args, cfg)
        trial = settings_ops.edit_copy(cfg, changes)
        problem = config_edit.tenant_problem(cfg, trial)
        if problem is not None:
            raise ValueError(problem)
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "changed": False}, ensure_ascii=False))
        return 2
    except (TypeError, RecursionError):
        print(json.dumps({"error": "settings_invalid", "changed": False}))
        return 2
    before = state(cfg)
    notes = _capability_notes(cfg, changes)
    if args.local_screen is not None:
        action = _on_off(args.local_screen, "--local-screen")
        effects.append("local_screen_on" if action else "local_screen_off")
        notes.append(_screen_note(trial, action))
        if action and before["local_screen"]["tailscale_capability"] != "selected":
            notes.append("導入時に --with-tailscale が選択されていません。このMacでTailscaleに接続できるか確認してください。")
    report = {
        "route": "apply" if changes or args.local_screen is not None else "noop",
        "changes": changes,
        "effects": sorted(set(effects)),
        "notes": notes,
        "current": before,
        "requires_human_confirmation": bool(changes or args.local_screen is not None),
        "expected_config_hash": expected_hash,
        "apply_args": ["--expected-config-hash", expected_hash],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=_json_default))
    return 0 if report["route"] == "apply" or not notes else 1


def sync_hermes_card_scope(cfg, previous=None):
    """Copy the saved card scope into the process-held Hermes plugin settings."""
    if cfg.get("runtime_mode", "hermes") != "hermes":
        return True
    notify = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    transport = notify.get("interactive")
    if transport not in ("slack", "discord"):
        return True
    scope = notify.get(transport)
    if not isinstance(scope, dict):
        return False
    import mcs_util
    import service_management
    import setup_integration
    exe = mcs_util.hermes_exe(cfg)
    profile = scope.get("profile")
    if not isinstance(profile, str) or not profile.strip():
        return False
    prefix = "slack_" if transport == "slack" else ""
    values = {
        prefix + "profile": scope.get("profile"),
        prefix + "application_id": scope.get("application_id"),
        prefix + ("team_id" if transport == "slack" else "guild_id"): scope.get("team_id" if transport == "slack" else "guild_id"),
        prefix + "channel_id": scope.get("channel_id"),
    }
    users_key = "slack_allowed_user_ids" if transport == "slack" else "allowed_user_ids"
    # Legacy Hermes settings can be the only copy of the operator lists.
    # Never replace those with an empty/absent config value; write them only
    # when the MCS config explicitly carries the new intended list.
    if isinstance(scope.get("allowed_user_ids"), list):
        values[users_key] = json.dumps(scope["allowed_user_ids"], ensure_ascii=False)
    projects = scope.get("project_ids")
    if isinstance(projects, list):
        values["project_ids"] = json.dumps(projects, ensure_ascii=False)
    # A manual list must also turn off an earlier automatic selection in
    # Hermes. Do not touch a legacy plugin-only scope if both keys are absent.
    automatic = scope.get("project_ids_auto", False if isinstance(projects, list) and projects else None)
    if type(automatic) is bool:
        values["project_ids_auto"] = json.dumps(automatic)
    if transport == "discord":
        chats = scope.get("allowed_chat_ids")
        previous_notify = previous.get("notify") if isinstance(previous, dict) and isinstance(previous.get("notify"), dict) else {}
        previous_scope = previous_notify.get("discord") if isinstance(previous_notify.get("discord"), dict) else {}
        channel_changed = scope.get("channel_id") != previous_scope.get("channel_id")
        profile_changed = scope.get("profile") != previous_scope.get("profile")
        if not isinstance(chats, list) and (channel_changed or profile_changed) and isinstance(scope.get("channel_id"), str):
            chats = [scope["channel_id"]]
        if isinstance(chats, list):
            values["allowed_chat_ids"] = json.dumps(chats, ensure_ascii=False)
    ok = True
    for key, value in values.items():
        if value is None:
            continue
        result = service_management.hermes_cli(
            exe, profile, "config", "set",
            setup_integration.PLUGIN_SETTINGS + "." + key, str(value))
        ok = bool(result and result.returncode == 0) and ok
    return ok


def sync_services():
    """Converge the owned runtime services after a settings save."""
    import mcs_setup
    return mcs_setup.main(["services"])


def restart_connections(cfg):
    """Restart only the interactive connector side whose config is process-held."""
    from update_services import restart_services
    restart_services(cfg, True)


def _human_ok(args):
    import settings_ops
    if args.confirm_human is True and isinstance(args.reason, str) and args.reason.strip() \
            and len(args.reason) <= settings_ops.REASON_MAX:
        return True
    _tell(f"設定の変更には --confirm-human と{settings_ops.REASON_MAX}字以内の --reason が必要です。"
          "先に mcs settings plan で内容を確認してください。")
    return False



def record_settings_approval(req):
    """Send one operational-settings approval through the command receipt ledger."""
    import mcs_requests
    return mcs_requests.apply_local_operation(req)


def _cli_args_hash(args):
    """Bind replay to the supplied options, including values hidden by automatic changes."""
    return mcs_util.payload_hash({key: value for key, value in vars(args).items()
                                  if key not in ("fn", "cmd", "command_id") and value is not None})


def _changed_approval(local_screen):
    _tell("承認後に設定か最新の承認が変わったため、この操作の反映を中止しました。"
          "mcs settings doctor で現在の設定を確認し、必要な変更だけを新しい mcs settings plan で確認してください。")
    if local_screen is not None:
        _tell("まちそいの切替中に中断した場合は mcs setup check で稼働状態を確認してください。"
              "切替が必要な場合は --local-screen だけを指定し、改めて承認を得て新しい操作IDで適用してください。")
    return 3


def apply_settings(args):
    import locked_command
    import settings_ops
    try:
        persistent, cfg, current_hash = _settings_snapshot()
    except config_edit.ConfigConflict as exc:
        _tell("ほかの設定保存処理と競合したため変更していません。"
              f"少し待って再試行してください。理由={mcs_util.safe_error_code(exc)}")
        return 3
    except (OSError, ValueError, TypeError, RecursionError, mcs_util.ProviderSettingsUnreadable):
        _tell("設定ファイルを読み取れないため変更していません。mcs doctor で確認してください。")
        return 1
    expected_hash = current_hash
    if getattr(args, "expected_config_hash", None) is not None:
        if not mcs_util.valid_hash(args.expected_config_hash):
            _tell("--expected-config-hash は mcs settings plan が出した64桁の値を指定してください。")
            return 2
        if args.expected_config_hash != current_hash and not args.command_id:
            _tell("planを確認した後に設定が変わったため適用していません。"
                  "mcs settings plan を実行し直して内容を確認してください。")
            return 3
        expected_hash = args.expected_config_hash
    try:
        changes, _ = collect_changes(args, cfg)
    except ValueError as exc:
        _tell(f"指定内容に誤りがあります: {exc}")
        return 2
    local_screen = None if args.local_screen is None else _on_off(args.local_screen, "--local-screen")
    if not changes and local_screen is None and not args.command_id:
        _tell("変更はありません。")
        return 0
    if not _human_ok(args):
        return 2
    notify_after = changes.get("notify") if isinstance(changes.get("notify"), dict) else cfg.get("notify", {})
    interactive_after = changes.get("notify.interactive", notify_after.get("interactive"))
    if interactive_after == "lineworks" and cfg.get("runtime_mode", "hermes") != "standalone":
        import service_contract
        home = Path.home()
        service_files = (
            home / "Library/LaunchAgents" / f"{service_contract.LINEWORKS_LABEL}.plist",
            home / ".config/systemd/user" / service_contract.LINEWORKS_UNIT,
        )
        if not any(path.is_file() for path in service_files):
            _tell("LINE WORKSアダプターの常駐設定がないため切替を保存していません。"
                  "lineworks_adapter service で常駐設定を登録してから再実行してください。")
            return 1
    command_id = args.command_id or str(uuid.uuid4())
    req = {"version": 1, "cmd": settings_ops.CMD, "command_id": command_id,
           "actor": args.actor, "human_confirmed": True, "project_id": None,
           "reason": args.reason.strip(), "changes": changes,
           "expected_config_hash": expected_hash, "cli_args_hash": _cli_args_hash(args)}
    if local_screen is not None:
        req["local_screen"] = local_screen
    try:
        retry = settings_ops.published_request(req, persistent, current_hash) if args.command_id else None
        if retry is not None:
            req = retry
        elif not changes and local_screen is None:
            raise ValueError("settings_change_required")
        receipt = record_settings_approval(req)
    except config_edit.ConfigConflict as exc:
        reason = exc.args[0] if len(exc.args) == 1 else ""
        if reason in ("config_busy", "config_lock_changed"):
            _tell("ほかの設定保存処理と競合したため変更を確定していません。"
                  f"少し待って同じ command_id={command_id} で再試行してください。理由={mcs_util.safe_error_code(exc)}")
        else:
            _tell("ほかの設定保存で設定が変わったため変更を確定していません。"
                  "mcs settings plan からやり直し、新しい command_id で適用してください。"
                  f"理由={mcs_util.safe_error_code(exc)}")
        return 3
    except ValueError as exc:
        if str(exc) == "settings_changed":
            return _changed_approval(local_screen)
        if str(exc) in ("command_id_conflict", "settings_change_required"):
            _tell("この操作IDと指定内容に一致する承認を確認できません。"
                  "再開には元の引数を使い、別の変更は mcs settings plan からやり直してください。")
            return 1
        _tell("承認記録または設定保存を完了できなかったため変更を確定していません。"
              f"command_id={command_id}、理由={mcs_util.safe_error_code(exc)}")
        return 1
    except (OSError, RecursionError, mcs_util.ProviderSettingsUnreadable) as exc:
        _tell("承認記録または設定保存を完了できなかったため変更を確定していません。"
              f"command_id={command_id}、理由={mcs_util.safe_error_code(exc)}")
        return 1
    if receipt is None:
        _tell("ほかの設定保存処理が終わってから再試行してください。")
        return 3
    if receipt.get("outcome") != "applied":
        receipt_error = receipt.get("error")
        if receipt_error == "settings_tenant_unverified":
            _tell("この端末の事業所か共有MCSアカウントを確認できないため、設定変更を拒否しました。"
                  f"初期設定の登録内容を確認してください。command_id={command_id}")
            return 1
        if receipt_error == "settings_changed":
            _tell("planを確認した後に設定が変わったため適用していません。"
                  "mcs settings plan を実行し直して内容を確認してください。")
            return 3
        _tell("承認記録または設定保存を完了できなかったため変更を確定していません。"
              f"command_id={command_id}" + (f"、理由={receipt_error}" if receipt_error else ""))
        return 1
    # The approval writer has released run.lock. Fence the effects against a later
    # approval, including a screen-only operation that did not change config.json.
    try:
        rc = locked_command.run_locked(lambda ledger: _apply_saved(ledger.db, receipt))
    except (OSError, ValueError, RecursionError, mcs_util.ProviderSettingsUnreadable) as exc:
        if str(exc) == "settings_changed":
            return _changed_approval(local_screen)
        _tell("承認記録は作成しましたが、保存後の設定と反映状況を確認できません。"
              f"同じ command_id={command_id} で再試行する前に mcs doctor を実行してください。")
        return 1
    if rc is None:
        _tell(f"ほかの保存処理が終わってから同じ command_id={command_id} で反映を再開してください。")
        return 3
    return rc


def _apply_saved(db, receipt):
    """Run only the most recent approval's effects while other approvals are excluded."""
    import settings_ops
    saved = settings_ops.approved_settings(db, receipt)
    info = receipt["settings_apply"]
    effect_changes = info["changes"]
    local_screen = info["local_screen"]
    if effect_changes:
        _tell("設定を保存しました。")
    notification_changed = _notification_changed(effect_changes)
    if notification_changed:
        previous = None
        scope = info.get("before_card_scope")
        if isinstance(scope, dict) and scope.get("transport") in ("slack", "discord"):
            previous = {"notify": {scope["transport"]: {
                "profile": scope.get("profile"), "channel_id": scope.get("channel_id")}}}
        if not sync_hermes_card_scope(saved, previous):
            _tell("設定は保存しましたが、Hermesのカード権限・接続範囲へ反映できませんでした。"
                  "mcs setup init で接続設定を確認してください。")
            return 1
    # setup remote synchronizes services itself, after saving remote_access. Keep
    # that separate write last so a pending restart never needs a relaxed hash.
    if effect_changes and local_screen is None:
        rc = sync_services()
        if rc:
            _tell("設定は保存しましたが、常駐サービスへの反映を完了できませんでした。"
                  "mcs setup services を再実行してください。")
            return rc
    if notification_changed:
        restart_connections(saved)
        _tell("通知設定を保存しました。再起動の完了はまだ確認していません。"
              "次の通常通知で宛先と内容を確認してください。")
    if local_screen is not None:
        import mcs_setup
        if notification_changed:
            # Direct setup editors can save without taking the command writer lock.
            settings_ops.approved_settings(db, receipt)
        rc = mcs_setup.main(["remote"] + (["--off"] if not local_screen else []))
        if rc:
            _tell("まちそいの切替は完了していません。mcs setup check で稼働状態を確認してください。")
            return rc
    if not effect_changes:
        _tell("設定を保存しました。")
    _tell("設定は mcs settings doctor で、常駐処理の稼働状態は mcs doctor --probe services で確認してください。")
    return 0


def doctor(args):
    cfg, error = _read_config()
    if error:
        print(json.dumps({"ok": False, "problems": [error]}, ensure_ascii=False))
        return 1
    problems = []
    warnings = []
    errors, config_warnings = validate_config(cfg)
    problems.extend(errors)
    warnings.extend(config_warnings)
    current = state(cfg)
    ntf = current["notification"]
    card = ntf["card"]
    if card in ("slack", "discord", "lineworks") and ntf["scopes"].get(card) != "configured":
        problems.append(f"notify.{card}: カード通知に必要な接続設定がありません")
    if card in ("slack", "discord") and not current["credentials_present"].get(card) \
            and current["runtime_mode"] == "standalone":
        problems.append(f"{card}: standalone接続の認証情報が登録されていません")
    if card == "lineworks" and not current["credentials_present"]["lineworks"]:
        warnings.append("lineworks: 認証情報ファイルを確認できません。adapter initが必要な場合があります")
    if current["local_screen"]["enabled"] and current["local_screen"]["tailscale_capability"] != "selected":
        problems.append("local_screen: まちそいの設定がありますが、導入時にTailscaleが選択されていません。mcs setup remote --url で接続先を確認してください")
    if current["ocr"]["enabled"] and current["ocr"]["engine_capability"] != "selected":
        warnings.append("ocr: OCRが有効ですが、導入時にYomitokuが選択されていません")
    report = {"ok": not problems, "problems": problems, "warnings": warnings,
              "state": current}
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, default=_json_default))
    return 0 if not problems else 1


def edit(args):
    cfg, error = _read_config()
    if error:
        _tell("設定ファイルを読み取れません。mcs doctor で確認してください。")
        return 1
    _tell("現在の設定と変更手順を表示します。ここでは入力や保存は行いません。\n")
    _print_list(cfg, False)
    _tell("\n設定を変更する手順")
    _tell("  1. mcs settings plan で変更内容を確認します。")
    _tell("     例として、通知のプレビューから患者名と本文を省く場合")
    _tell("     mcs settings plan --preview-privacy minimal")
    _tell("  2. changes（変更内容）と effects（影響）、notes（注意点）を確認します。")
    _tell("  3. 人が承認した場合だけ、同じ指定で mcs settings apply を使います。")
    _tell("     --expected-config-hash に plan の値を指定し、--confirm-human と --reason を付けます。")
    _tell("     詳細は mcs settings apply --help で確認できます。")
    return 0


def _add_change_args(p):
    notice = p.add_argument_group("通知とまちそい")
    notice.add_argument("--notify-card", choices=CARD_CHOICES, help="操作ボタン付きのカードを送るサービス")
    target = "slack:ID、discord:ID、lineworks:ID、local、off"
    notice.add_argument("--notify-text", metavar="TARGET", help="患者通知の送信先。" + target)
    notice.add_argument("--notify-system", metavar="TARGET", help="運用通知の送信先。" + target + "、none（設定を削除）")
    notice.add_argument("--preview-privacy", choices=("full", "initial", "minimal"),
                        help="full は氏名を表示。initial は患者名の各部分の先頭だけ表示し、本文中の氏名は残します。"
                             "minimal は患者名と本文を省略。カード本文は変わりません")
    notice.add_argument("--card-thread", choices=("on", "off"), help="詳細のスレッド表示を設定。Slackの投稿への返信は常にスレッドに表示")
    notice.add_argument("--local-screen", choices=("on", "off"),
                        help="まちそいを有効化または停止。初回の on は職員の権限に応じて編集可能。"
                             "固定URLの確認だけなら mcs setup remote --url")
    from setup_wizard import FEATURES
    daily = p.add_argument_group("朝の配信")
    for option, key in _MORNING_OPTIONS.items():
        daily.add_argument(option, choices=("on", "off"), help=FEATURES[key][1])
    analysis = p.add_argument_group("解析と文字の読み取り")
    analysis.add_argument("--semantic-mode", choices=("auto", "off", "shadow", "assist", "enforce"),
                          help="意味チェックの方式。auto は明示した設定を削除")
    analysis.add_argument("--ocr", choices=("on", "off"), help="添付から文字を読み取る")
    analysis.add_argument("--ocr-executable", metavar="FILE", help="OCRの実行ファイル")
    analysis.add_argument("--local-llm-url", metavar="URL", help="ローカルAIの接続先")
    analysis.add_argument("--local-llm-model", metavar="NAME", help="ローカルAIのモデル")
    analysis.add_argument("--local-llm-admission", choices=("on", "off"), help="ローカルAIへの依頼を一括で管理")
    scope = p.add_argument_group("設定済みの通知先と操作できる人")
    for transport in ("slack", "discord", "lineworks"):
        scope.add_argument(f"--{transport}-channel", metavar="ID", help="通知先のチャンネルID")
        scope.add_argument(f"--{transport}-application", metavar="ID", help="接続アプリのID")
        scope.add_argument(f"--{transport}-profile", metavar="NAME", help="接続プロファイル")
        scope.add_argument(f"--{transport}-users", metavar="IDS", help="操作を許可するユーザーID（カンマ区切り）")
        scope.add_argument(f"--{transport}-projects", metavar="IDS", help="対象のMCS ID（数字をカンマ区切り）")
    scope.add_argument("--slack-team", metavar="ID", help="SlackのワークスペースID")
    scope.add_argument("--discord-guild", metavar="ID", help="DiscordのサーバーID")
    scope.add_argument("--lineworks-team", metavar="ID", help="LINE WORKSのチームID")
    other = p.add_argument_group("個別の設定と制限")
    other.add_argument("--set", action="append", metavar="KEY=JSON",
                       help="項目ごとに指定。null で削除。認証情報や実行方式の変更はできません")
    other.add_argument("--runtime-mode", choices=("hermes", "standalone"),
                       help="実行方式の変更には導入作業が必要です。このコマンドでは保存できません")


def main(argv=None):
    ap = JapaneseArgumentParser(
        prog="mcs settings", description="運用設定を確認・変更します。現在の設定は mcs settings list で確認できます。\n"
                                         "変更手順は edit で表示します。plan で内容を確認し、承認後に apply で保存します。")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="現在の設定を表示します")
    p.add_argument("--json", action="store_true", help="設定をJSONで表示します")
    p.set_defaults(fn=lambda args: _list_command(args))
    p = sub.add_parser("doctor", help="設定の誤り、認証情報の有無、導入時の選択をJSONで確認します")
    p.set_defaults(fn=doctor)
    for name, fn, help_text in (("plan", plan, "保存前に変更内容と影響をJSONで確認します"),
                                ("apply", apply_settings, "確認済みの設定変更を保存し反映します")):
        saving = name == "apply"
        usage = "%(prog)s [変更する項目]" + (" --confirm-human --reason REASON [記録の指定]" if saving else "")
        description = ("plan で確認した変更と同じ項目、値を指定します。人の承認と理由が必要です。" if saving else
                       "設定を保存せず、変更内容と影響をJSONで表示します。\n"
                       "例: mcs settings plan --preview-privacy minimal")
        p = sub.add_parser(name, help=help_text, description=description, usage=usage)
        p.set_defaults(fn=fn)
        _add_change_args(p)
        approval = p.add_argument_group("保存時の承認と記録" if saving else "保存時の指定（plan では使いません）")
        approval.add_argument("--confirm-human", action="store_true", help="人が変更内容を承認したことを記録")
        approval.add_argument("--reason", metavar="REASON", help="人が承認した理由（200字以内）")
        approval.add_argument("--command-id", metavar="ID", help="同じ変更を再開するときに使う操作ID")
        approval.add_argument("--actor", metavar="ACTOR", help="承認記録に残す実行者", default="local-human")
        if saving:
            approval.add_argument("--expected-config-hash", metavar="HASH",
                                  help="plan が返す expected_config_hash。確認後に設定が変わったら保存を止めます")
    p = sub.add_parser("edit", help="現在の設定と変更手順を表示します。保存はしません")
    p.set_defaults(fn=edit)
    args = ap.parse_args(argv)
    return args.fn(args)


def _list_command(args):
    cfg, error = _read_config()
    if error:
        _tell("設定ファイルを読み取れません。mcs doctor で確認してください。")
        return 1
    _print_list(cfg, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
