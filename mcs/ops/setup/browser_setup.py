"""専用Chromeを開いて本人がMCSへログインし、収集に使うセッションを確認します。"""
from __future__ import annotations

import os
import sys

import mcs_util

# what each adapter state means for the person at the terminal
_STOP = {
    "manual_required:multi_user_host": (
        "このMacには他にログインできるユーザーがいるため、専用Chromeを開きませんでした。",
        "他のユーザーから接続できない状態にする必要があります。施設の管理担当者に相談してください。"
        "ユーザーの削除や安全確認の解除で回避しないでください。"),
    "failed": (
        "専用Chromeを起動できないか、応答がありませんでした。",
        "Google Chromeが /Applications に入っているか確認し、同じ専用Chromeが固まっている場合は"
        "そのウィンドウを閉じてから、もう一度 mcs setup browser を実行してください。"
        "それでも同じ表示になる場合は、別のソフトがポート9333を使っていないかを"
        "次のコマンドで確認し、管理担当者に相談してください。\n    lsof -nP -iTCP:9333 -sTCP:LISTEN"),
}


def _account_settings() -> tuple[dict, bool] | None:
    """Check before opening the shared browser and again after interactive sign-in."""
    import mcs_account
    import mcs_tenant
    try:
        cfg = mcs_util.load_config_marked(mcs_util.CONF_PATH)
        required = mcs_tenant.binding_required(mcs_util.HOME)
        if required:
            mcs_tenant.validate_config(mcs_util.HOME, cfg)
        if mcs_account.has_login_identity(cfg):
            return cfg, required
    except (OSError, ValueError, mcs_util.ProviderSettingsUnreadable):
        cfg = None
    if cfg is None or isinstance(cfg, mcs_util.UnreadableConfig) or mcs_account.config_problem(cfg):
        print("  設定した薬局のMCSアカウントを確認できません。"
              "「~/.local/bin/mcs setup」で同じアカウントの設定を確認してからやり直してください。")
    else:
        print("  薬局の共有MCSアカウントのログインIDが未設定です。"
              "\n  先に ~/.local/bin/mcs setup を実行し、共有アカウントのログインIDを設定してください。"
              "\n  まちそいの職員IDは使いません。")
    return None


def _verify_account(adapter, ask) -> bool:
    """Bind the logged-in session to the configured execution account.

    Shows the /users/self identity (never the login id or secrets). A
    mismatch with a configured mcs_account_user_id stops without saving;
    an unbound install saves the id only after the user confirms this is
    the pharmacy-shared account — the API alone never decides that."""
    import mcs_account
    settings = _account_settings()
    if settings is None:
        return False
    cfg, required = settings
    bound = mcs_account.account_user_id(cfg)
    try:
        from self_identity import normalize_sender_id
        profile = adapter.self_profile()
    except Exception:
        if required:
            print("  MCSの本人情報を取得できません。収集を開始せずに終了します。")
            return False
        print("  注意: /users/self を読めず、ログイン中のアカウントを確認できませんでした。"
              "\n  収集は始まりますが、スタンプ送信はアカウントを証明できるまで動きません。")
        return True
    sid = normalize_sender_id(profile.get("sender_id")) if isinstance(profile, dict) else None
    if required and sid is None:
        print("  ログイン中のMCSアカウントの本人IDを確認できません。収集を開始せずに終了します。")
        return False
    if not isinstance(profile, dict):
        return False
    name = profile.get("name") or "（表示名なし）"
    orgs = "、".join(profile.get("organizations") or []) or "（所属施設なし）"
    print(f"  ログイン中のアカウント: {name}（施設: {orgs}）")
    if bound is not None:
        if sid is None:
            print("  注意: アカウントのユーザーIDを読み取れず、設定済みのMCSアカウントと照合できませんでした。"
                  "\n  収集は始まりますが、スタンプ送信はアカウントを証明できるまで動きません。")
        elif sid != bound:
            print("  停止: ログイン中のアカウントが設定済みのMCSアカウントと一致しません。"
                  "\n  対処: 薬局共有のMCSアカウントでログインし直してから、もう一度実行してください。")
            return False
        return True
    if sid is None:
        print("  注意: アカウントのユーザーIDを読み取れませんでした。mcs_account_user_id は保存していません。")
        return True
    if required:
        print("  この端末に登録する薬局のMCSアカウントを確認してください。登録後は変更できません。")
    while True:
        try:
            answer = ask("  このアカウントは薬局共有のMCSアカウントですか？ "
                         "共有アカウントなら y（または 1 / はい）を押してください（個人アカウントや不明なら Enter）: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer in ("y", "yes", "1", "はい"):
            break
        if answer in ("", "n", "no", "2", "いいえ"):
            if required:
                print("  アカウントは登録していません。薬局の共有アカウントで mcs setup browser をやり直してください。")
                return False
            print("  mcs_account_user_id は保存していません。薬局共有アカウントでの利用を推奨します。")
            import account_setup
            if isinstance(cfg, dict) and account_setup.direct_setup(cfg):
                print("  注意: 固定URLのまちそいを有効にするには、薬局共有アカウントの登録が必要です（後で mcs setup browser で登録できます）。")
            return True
        print("  y（はい）または Enter（いいえ）で入力してください。")
    import config_edit
    # The confirmation covers the unbound state read before the prompt: if
    # anything changed since, saving would overwrite a binding the user never
    # confirmed against, so the write is refused and retried from scratch.
    try:
        _saved, problems = config_edit.apply({"mcs_account_user_id": sid}, origin="setup_browser",
                                             expected=cfg)
    except config_edit.ConfigConflict:
        print("  停止: 設定が他の処理で更新されました。もう一度実行してください。")
        return False
    except (OSError, ValueError) as exc:
        problems = [str(exc) or type(exc).__name__]
    if problems:
        print(f"  停止: 設定を保存できませんでした（{problems[0]}）。")
        return False
    print("  薬局共有アカウントとして設定に保存しました（mcs_account_user_id）。")
    return True


def collection_never_succeeded(home: str) -> bool:
    """Whether no collection has succeeded yet: no health record, or one with no unread fetch and no success.

    The services start before the first sign-in, so a scheduled run usually
    records session_expired or bootstrap_error first; that record still means
    nothing was collected. An unreadable or linked record is not treated as a
    first run."""
    import safe_io
    health = os.path.join(home, "data", "health.json")
    if not os.path.lexists(health):
        return True
    try:
        record = safe_io.read_json_nofollow(health, 1024 * 1024)
    except (OSError, ValueError, RecursionError):
        return False
    return (isinstance(record, dict) and "unread_at" in record
            and record.get("unread_at") is None and record.get("last_ok_at") is None)


def trigger_initial_check(home: str, scripts_dir: str) -> bool:
    """Start one detached collection run after the interactive sign-in, while no collection has succeeded yet.

    ``scripts_dir`` is where the services deployed mcs_check.sh for this runtime."""
    import subprocess
    script = os.path.join(scripts_dir, "mcs_check.sh")
    if not collection_never_succeeded(home) or os.path.islink(script) \
            or not os.path.isfile(script) or not os.access(script, os.X_OK):
        return False
    try:
        subprocess.Popen(["/bin/bash", script], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        return True
    except OSError:
        return False


def run(*, adapter=None, ask=input, platform: str = sys.platform,
        chrome_bin: str = mcs_util.CHROME_BIN, profile_dir: str = mcs_util.CHROME_PROFILE,
        start_initial_check=None) -> int:
    """Guide the first sign-in: open the dedicated Chrome, wait for the user, confirm the session.

    No credential is filled: the user signs in by hand. Only the existing
    adapter path opens Chrome (refusing on a multi-user Mac) and confirms
    the session with one read-only API check, as auto_login does."""
    if platform != "darwin":
        print("  この操作はmacOSでのみ使えます。")
        return 1
    if not os.path.exists(chrome_bin):
        print(f"  Google Chromeが見つかりません: {chrome_bin}"
              "\n  対処: Google Chromeを入れてから、もう一度 mcs setup browser を実行してください。")
        return 1
    confirming = False
    while True:
        # Scheduled collection can reuse the session as soon as Chrome opens.
        if _account_settings() is None:
            return 1
        if not confirming:
            print("\n【MCSへのログイン】収集に使う専用のChromeを開き、MCSへのログインを確認します。"
                  "\n  普段のChromeとは別のウィンドウです。このChromeは閉じずに、そのまま使い続けます。")
            if adapter is None:
                from mcs_adapter import MCSAdapter
                adapter = MCSAdapter(token_cache=mcs_util.CACHE)
            os.makedirs(profile_dir, mode=0o700, exist_ok=True)
            os.chmod(profile_dir, 0o700)
        state = adapter.open_browser_session(profile_dir, chrome_bin)
        if state == "ok":
            if not _verify_account(adapter, ask):
                return 1
            started = bool(start_initial_check and start_initial_check(mcs_util.HOME))
            print("  完了: MCSへログインした状態を確認しました。定期収集はこのログインを使います。")
            if started:
                print("  初回のデータ収集をバックグラウンドで開始しました（完了次第まちそいと mcs doctor に反映されます）。")
            else:
                print("  次にすること: 10分ほど待ってから mcs doctor を実行し、収集と通知が届いたかを確認します。")
            return 0
        if state != "login_needed":
            reason, action = _STOP.get(state, _STOP["failed"])
            print(f"  停止: {reason}\n  対処: {action}")
            return 1
        if confirming:
            # login_needed also covers a check that could not reach MCS: Chrome may use a proxy, the check never does.
            print("  ログインを確認できませんでした。Chromeでログイン済みなら、少し待ってからもう一度 Enter を押してください。"
                  "\n  続く場合は、このMacからMCSへプロキシを通さずに接続できるかを管理担当者に確認してください。")
        print("\n  開いた専用ChromeでMCSのログイン画面に、ログインIDとパスワードを入力してログインしてください。"
              "\n  パスワードはChromeの画面にだけ入力し、ここやチャットには入力しません。")
        try:
            answer = ask("  ログインできたら Enter を押してください（q で中止）: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = "q"
        if answer in ("q", "quit", "中止"):
            print("  中止しました。ログインの確認は終わっていません。"
                  "\n  事業所を固定した端末では、登録した薬局のMCSアカウントを確認できるまで収集を止めます。"
                  "\n  確認済みの端末や固定前の端末では、定期収集（添付の取得と既読化を含む）が動くことがあります。"
                  "\n  mcs setup browser を実行して確認を再開してください。")
            return 130
        print("  ログインを確認しています…")
        confirming = True
