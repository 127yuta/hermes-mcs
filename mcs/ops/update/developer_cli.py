"""mcs update developers — 更新とロールバックを承認できる開発者を、このMacの端末で登録・解除・一覧する。"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing

import mcs_config
import mcs_util
import update_developers
from cli_args import JapaneseArgumentParser
from homecare_staff_login import staff_login

_FAILED = "登録一覧を保存できませんでした。ほかの設定作業が終わってから、もう一度実行してください。"
_VIEW_ONLY = ("このMacのケアボードは、固定URLが未設定か閲覧専用のため、開発者の画面を開けません。\n"
              "画面から更新するには、編集できる接続を設定してください: mcs setup remote --tailnet-https\n"
              "このMacの端末からの更新（mcs update）は、このまま使えます。")


def _staff_with(login):
    """The staff member, working or retired, whose login is ``login``. A ledger that cannot be read raises."""
    import homecare_store
    import local_backup
    if not os.path.exists(local_backup.HOMECARE_DB):
        return None
    with closing(homecare_store.connect_readonly(local_backup.HOMECARE_DB)) as db:
        return db.execute("SELECT staff_id,name,active FROM staff WHERE tailscale_login=? ORDER BY active DESC",
                          (login,)).fetchone()


def _unlinked_state(actor) -> str:
    """How an entry tied to no staff member reads in the list. Somebody registered as staff since is named."""
    if not actor.startswith("tailscale:"):
        return "チャット"
    state = "更新だけできる登録"
    try:
        member = _staff_with(actor.partition(":")[2])
    except (OSError, sqlite3.Error):
        return f"{state}（職員との照合ができません）"
    if member is None:
        return state
    if member["active"]:
        return f"{state}（在籍中の職員ID {member['staff_id']} と同じログイン名です。登録し直すか解除してください）"
    return f"{state}（退職済みの職員ID {member['staff_id']} と同じログイン名です。解除してください）"


def _save(cfg, entries) -> bool:
    import config_edit
    try:
        _cfg, errors = config_edit.apply({update_developers.SETTING: entries or None}, expected=cfg,
                                         origin="settings")
    except (OSError, ValueError, RuntimeError, mcs_util.ProviderSettingsUnreadable):
        errors = [_FAILED]
    for error in errors:
        print(error)
    return not errors


def _list(cfg) -> int:
    value = cfg.get("update", {}).get("developers", [])
    problems = update_developers.problems(value)
    if problems:
        print("\n".join(problems))
        print("この状態では、画面とチャットから更新を実行できる人はいません。")
        return 1
    if not value:
        print("登録された開発者はいません。画面とチャットからは、誰も更新・ロールバックを実行できません。")
        print("登録: mcs update developers add --login <Tailscaleのログイン名>")
        return 0
    for entry in value:
        if entry.get("staff_id") is None:
            state = _unlinked_state(entry["actor"])
        elif update_developers.registration(cfg, entry["actor"], login_of=staff_login):
            state = f"職員ID {entry['staff_id']}"
        else:
            state = f"無効（職員ID {entry['staff_id']} の在籍かログイン名が変わったか、台帳を読めません）"
        print(f"{entry['actor']}  {state}")
    return 0


def _add(cfg, actor) -> int:
    current = cfg.get("update", {}).get("developers", [])
    if problems := update_developers.problems(current):
        # entries() would return an empty list, discarding every other registration on save.
        print("\n".join(problems))
        print("現在の開発者の一覧を変更せず、登録を中止しました。")
        return 1
    entry = {"actor": actor}
    if actor.startswith("tailscale:"):
        try:
            member = _staff_with(actor.partition(":")[2])
        except (OSError, sqlite3.Error):
            print("ケアボードの台帳を確認できないため、登録していません。mcs setup check で確認してください。")
            return 1
        if member and not member["active"]:
            print(f"退職済みの職員（職員ID {member['staff_id']}）と同じログイン名のため、登録していません。")
            if any(item["actor"] == actor for item in update_developers.entries(cfg)):
                print("以前の登録が残っています。解除してください: "
                      f"mcs update developers remove --login {actor.partition(':')[2]}")
            return 1
        if member:
            entry["staff_id"] = member["staff_id"]
    held = update_developers.registration(cfg, actor, login_of=staff_login)
    # A new registration starts now: what the same person approved before a removal stays ended.
    entry = held if held and held.get("staff_id") == entry.get("staff_id") else {**entry, "registered_at": time.time()}
    kept = [item for item in current if item["actor"] != actor]
    if not _save(cfg, [*kept, entry]):
        return 1
    print(f"開発者を登録しました: {actor}")
    board = mcs_config.board_writable(cfg)
    if "staff_id" in entry:
        print(f"職員「{member['name']}」（職員ID {entry['staff_id']}）と結び付けました。"
              + ("ふだんのログインのまま使えます。" if board else ""))
        print("この職員の在籍かログイン名が変わると、登録は無効になります。")
    elif actor.startswith("tailscale:"):
        print("更新だけできる登録です。患者の画面は開けません。")
        if board:
            print(f"画面から使うには登録リンクを発行してください: mcs update developers link --login {actor.partition(':')[2]}")
    if actor.startswith("tailscale:") and not board:
        print(_VIEW_ONLY)
    return 0


def _ledger_call(action):
    """Run ``action(db)`` on the care board ledger, or report why it cannot be opened."""
    import homecare_catalog
    import homecare_store
    import remote_access_setup
    context = remote_access_setup._registration_context()
    if not context:
        return None
    ledger, modules, remote = context
    try:
        with closing(homecare_store.connect(ledger, homecare_catalog.registry(modules).modules)) as db:
            return action(db), remote
    except (OSError, sqlite3.Error, RuntimeError):
        print("台帳を開けませんでした。mcs setup check で確認してください。")
        return None


def _remove(cfg, actor) -> int:
    import local_backup
    raw = (cfg.get("update") or {}).get("developers", []) if isinstance(cfg.get("update"), dict) else []
    bad = update_developers.problems(raw)
    if bad:
        print("update.developers の設定に不備があります。先に config.json を直してください: " + ", ".join(bad))
        return 1
    entries = update_developers.entries(cfg)
    kept = [item for item in entries if item["actor"] != actor]
    # The registration goes first: every check reads it, so a leftover session opens nothing.
    # Sessions are revoked even when it is gone already: an earlier removal may have stopped there.
    registered = len(kept) != len(entries)
    if registered:
        if not _save(cfg, kept):
            return 1
        print(f"開発者の登録を解除しました: {actor}")
        print("この人の受付済みの承認は、未実行の更新・ロールバック・DB復元には使えなくなります。")
    else:
        print(f"登録されていません: {actor}")
    if actor.startswith("tailscale:") and os.path.exists(local_backup.HOMECARE_DB):
        import homecare_developers
        if _ledger_call(lambda db: homecare_developers.revoke(db, actor.partition(":")[2])) is None:
            print("登録は解除済みですが、ログインの記録を無効にできませんでした。再登録する前にもう一度解除を実行してください。")
            return 1
        if not registered:
            print("残っていたログインの記録と登録リンクは無効にしました。")
            return 0
    return 0 if registered else 1


def _link(cfg, actor) -> int:
    import homecare_developers
    import remote_access_setup
    entry = update_developers.registration(cfg, actor, login_of=staff_login)
    if entry is None:
        print("先に登録してください: mcs update developers add --login <Tailscaleのログイン名>")
        return 1
    if not mcs_config.board_writable(cfg):
        print(_VIEW_ONLY)
        return 1
    if entry.get("staff_id") is not None:
        print("この開発者は職員として登録済みです。ふだんのログインのまま使えます。リンクは不要です。")
        return 0
    issued = _ledger_call(lambda db: homecare_developers.issue_link(db, actor.partition(":")[2]))
    if issued is None:
        return 1
    token, remote = issued
    host = remote.get("tailnet_host")
    print("登録リンクは30分以内に1回だけ使えます。本人以外に渡さないでください。")
    if not remote.get("https_identity"):
        print("本人専用の端末で開いてください。この接続方式では共用PCかどうかを確認できません。")
    if host:
        print(f"URL: {remote_access_setup._bookmark(host, remote.get('https_identity'))}developer#t={token}")
    print(f"登録コード: {token}")
    return 0


def main(argv) -> int:
    parser = JapaneseArgumentParser(
        prog="mcs update developers",
        description="更新・ロールバック・復元を画面とチャットから承認できる人を、このMacで決めます。")
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("list", help="登録を一覧する（省略時の動作）")
    for name, text in (("add", "開発者を登録する"), ("remove", "登録を解除する"),
                       ("link", "更新だけできる人に、画面の登録リンクを発行する")):
        command = sub.add_parser(name, help=text)
        who = command.add_mutually_exclusive_group(required=True)
        who.add_argument("--login", help="Tailscaleのログイン名（ケアボードの画面から使う人）")
        if name != "link":
            who.add_argument("--chat", help="チャットの操作者（例: slack:T0123:U0123、discord:123456789、"
                                            "lineworks:<ドメイン>:<利用者>）。未登録の人が /mcs で更新を"
                                            "承認しようとすると、返信に表示されます")
    args = parser.parse_args(argv)
    import settings_ops
    try:
        cfg = settings_ops.read_current()[1]
    except (OSError, ValueError, RecursionError, mcs_util.ProviderSettingsUnreadable):
        print("設定を読めません。mcs setup check で確認してください。")
        return 1
    if args.action != "remove" and not isinstance(cfg.get("update", {}), dict):
        print("更新の設定を読めません。mcs setup check で update を確認してください。")
        return 1
    if args.action in (None, "list"):
        return _list(cfg)
    chat = getattr(args, "chat", None)
    actor = chat.strip() if chat is not None else "tailscale:" + args.login.strip().lower()
    if not update_developers.valid_actor(actor) or chat is not None and actor.startswith("tailscale:"):
        print("指定の形式が正しくありません。mcs update developers --help で例を確認してください。")
        return 1
    return {"add": _add, "remove": _remove, "link": _link}[args.action](cfg, actor)
