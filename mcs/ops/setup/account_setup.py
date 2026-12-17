"""Guide the separate MCS, administrator and staff account setup paths."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import mcs_account
from mcs_config import remote_access, remote_access_stopped
from mcs_util import positive


def local_staff_path(cfg: dict) -> bool:
    """Whether this installation chose the resident staff workspace path."""
    if not isinstance(cfg, dict) or remote_access_stopped(cfg):
        return False
    args = cfg.get("install_args")
    return remote_access(cfg) is not None or isinstance(args, list) and "--with-tailscale" in args


def branch(cfg: dict, requested: str | None = None) -> str:
    if requested in ("mcs-only", "local-staff"):
        return requested
    return "local-staff" if local_staff_path(cfg) else "mcs-only"


def direct_setup(cfg):
    """A new tailnet workspace uses direct HTTPS. Never convert an existing Serve workspace."""
    current = remote_access(cfg)
    return bool(current.get("https_identity")) if current else local_staff_path(cfg)


def _administrator_state(home, host, *, login=None):
    import homecare_passkeys
    import homecare_store

    try:
        with closing(homecare_store.connect_readonly(homecare_store.default_path(home))) as db:
            return homecare_passkeys.administrator_state(db, host, login=login)
    except (OSError, sqlite3.Error):
        return "unreadable"


def setup_warning(cfg, home):
    """Local, read-only checks. Never contact Tailscale, create a ledger or issue a code."""
    if not direct_setup(cfg):
        return None
    current = remote_access(cfg)
    if mcs_account.account_user_id(cfg) is None:
        problem = "専用Chromeで薬局共有のMCSアカウントを確認してください"
    elif not current:
        problem = "固定URLは未設定です"
    else:
        state = _administrator_state(home, current["tailnet_host"])
        if state == "ready":
            return None
        problem = {"empty": "テナント管理者は未登録です",
                   "needs_passkey": "管理者の個人端末とパスキーの登録を確認できません",
                   "unavailable": "有効な管理者とTailscaleアカウントの対応を確認してください",
                   "unreadable": "職員台帳を確認できません"}[state]
    return problem + "。配信元のMacで mcs setup accounts を実行してください。"


def stamp_actor_guidance(cfg: dict) -> str | None:
    """Exact opt-in guidance when reaction actors are not fully enabled."""
    cfg = cfg if isinstance(cfg, dict) else {}
    if cfg.get("metadata_shadow") is True and cfg.get("metadata_actors") is True:
        return None
    return ("有効にすると、スタンプを押した人の氏名・所属・職種を無期限保持します。\n"
            "  利用する場合だけ次のコマンドを実行してください。\n"
            "  mcs setup init --set metadata_shadow=true --set metadata_actors=true")


def flow_lines(mode: str, viewer=None, *, editable=False) -> list[str]:
    steps = ["専用Chromeで薬局共有のMCSアカウントを確認する"]
    if mode == "mcs-only":
        steps.append("固定URLを使わないため、画面用の職員登録は省略する")
    elif editable:
        steps.extend(["ケアボードの固定URLをTailscale内で設定・確認する",
                      "テナント管理者本人の端末で氏名とパスキーを登録する（閲覧と訪問台帳の編集に使う）"])
    elif viewer == "personal":
        steps.extend(["このMacと同じTailscaleアカウントで固定URLを開く",
                      "端末やブラウザごとに同じ職員として登録する（閲覧専用）"])
    elif viewer == "staff":
        steps.extend(["職員用の固定URLを確認する（閲覧専用）",
                      "本人のTailscaleアカウントに対応する登録リンクを発行する"])
    else:
        steps.extend(["固定URLを確認し、職員がいなければ最初の管理者を登録する",
                      "管理者が職員を登録し、職員ごとに登録リンクを発行する"])
    return steps


def overview(cfg: dict, mode: str | None = None) -> list[str]:
    """The account path printed after init and by `mcs setup accounts`."""
    lines = ["\nアカウントの設定手順"]
    remote = remote_access(cfg) or {}
    # Only the direct personal HTTPS workspace starts with write access (mcs_local_chat.resident_argv).
    mode = mode or branch(cfg or {})
    steps = flow_lines(mode, remote.get("viewer"), editable=not remote or bool(remote.get("https_identity")))
    lines += [f"  {index}. {line}" for index, line in enumerate(steps, 1)]
    guidance = stamp_actor_guidance(cfg)
    if guidance is not None:
        lines.append("  " + guidance)
    return lines


def staff_count(path) -> int | None:
    """Number of registered staff, or None before the ledger exists."""
    path = Path(path)
    if not path.exists():
        return None
    probe = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(probe.execute("SELECT count(*) FROM staff").fetchone()[0])
    finally:
        probe.close()


def _confirm(ask, prompt: str, default: bool = True) -> bool:
    try:
        choices = "1 はい（Enter） / 2 いいえ" if default else "1 はい / 2 いいえ（Enter）"
        answer = ask(f"{prompt}\n  {choices}: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    if not answer:
        return default
    return answer in ("y", "yes", "1", "はい")


def staff_number(raw: str) -> int:
    """Parse a staff row id for both the prompt and the command line."""
    value = int(raw) if raw.isdecimal() else None
    if not positive(value):
        raise ValueError("staff_id")
    return value


def _check_workspace(cfg, remote, ask, out):
    configured = remote_access(cfg) is not None
    if configured:
        out("設定済みの固定URLと画面の応答を確認します。設定は変わりません。")
        prompt = "mcs setup remote --url で確認しますか？"
    else:
        out("固定URLは、職場のTailscaleに接続した端末でケアボードを開くためのアドレスです。")
        out("このMacでTailscaleを開き、最初の管理者本人のアカウントでサインインしてください。")
        out("iPhoneで登録する場合は、iPhoneにもTailscaleを入れ、同じアカウントで接続します。")
        out("このMacのTailscale専用IPでHTTPS（8443番）を起動し、ケアボードの固定URLを設定します。")
        out("認証済みの職員は権限に応じて全患者の記録を閲覧し、台帳を編集できます。")
        out("証明書の発行時に、このMacの端末名とtailnetのDNS名が公開の証明書台帳に記録されます。")
        out("閲覧専用で使う場合は 2 を選び、mcs setup remote --help を確認してください。")
        out("同意するときだけ 1 を入力します。Enter だけでは固定URLは有効になりません。")
        prompt = "この範囲で固定URLを有効にしますか？"
    if not _confirm(ask, prompt, default=configured):
        out("登録リンクは発行していません。再開は mcs setup accounts --local-staff です。")
        if configured:
            out("固定URLだけを確認するには mcs setup remote --url を使います。")
        return 1
    status = remote(url=configured)
    if status:
        out("接続を確認できなかったため、登録リンクは発行していません。")
        out("mcs setup check で状態を確認し、接続を復旧してからやり直してください。")
    return status


def _setup_administrator(home, current, *, owner, reload_cfg, enroll, ask, out):
    """Use only the existing Tailscale-bound personal flow, and verify its result in the ledger."""
    host = current["tailnet_host"]
    login = owner(host) if owner else None
    if not login:
        out("このMacのTailscaleアカウントを確認できません。接続を確認してください。")
        return 1
    state = _administrator_state(home, host, login=login)
    if state == "unreadable":
        out("職員台帳を読み取れません。mcs setup check でケアボードを確認してください。")
        return 1
    if state == "unavailable":
        out("このMacのTailscaleアカウントに一致する有効な管理者を確認できません。")
        out("既存の職員と権限は変更していません。登録済みの管理者に確認してください。")
        return 1
    if state != "ready":
        first = state == "empty"
        out("最初のテナント管理者を登録します。" if first else
            "管理者は登録済みです。同じ職員に個人端末とパスキーを登録します。")
        out("パスキーは、端末の顔認証や指紋認証、画面ロックの解除などでログインする方法です。")
        out("管理者本人だけが使う端末を選んでください。共用PCは後から承認します。")
        out("  1. このMacで開く（自分専用のMacなら推奨）")
        out("  2. iPhoneでQRコードを読む（このMacを共用する場合に推奨）")
        out("  3. 登録状態を再確認（すでに登録を済ませた場合）")
        out("  0. 後で続ける")
        try:
            choice = ask("選択 [1 / 2 / 3 / 0]: ").strip()
            if choice not in ("1", "2", "3"):
                out("登録は完了していません。再開するには mcs setup accounts を実行してください。")
                return 1
            if choice != "3":
                out(("氏名を入力し、" if first else "氏名を空欄にして、") +
                    "「登録して開く」→「パスキーを登録」の順に進み、端末で本人確認をしてください。")
                if enroll(first_admin=first, staff_id=None, me=True, qr=choice == "2", open_here=choice == "1",
                          administrator=(current, login)):
                    # The reason was printed above; any failure may still be finished from an iPhone.
                    if choice != "1" or not _confirm(ask, "このMacでは登録を完了できませんでした。続けて iPhone 用の QR コードを表示して登録しますか？"):
                        return 1
                    if enroll(first_admin=first, staff_id=None, me=True, qr=True, open_here=False,
                              administrator=(current, login)):
                        return 1
            ask("パスキーを登録したら、ここでEnterを押してください: ")
        except (EOFError, KeyboardInterrupt):
            out("初回登録を中断しました。mcs setup accounts で再開できます。")
            return 1
        if (reload_cfg is not None and remote_access(reload_cfg()) != current) or owner(host) != login:
            out("固定URLかTailscaleアカウントが変わりました。mcs setup accounts で再確認してください。")
            return 1
        if _administrator_state(home, host, login=login) != "ready":
            out("管理者の端末とパスキーの登録を確認できません。登録後に mcs setup accounts で再開してください。")
            return 1
    out("テナント管理者の職員登録、個人端末、パスキーを確認しました。")
    out("固定URLをブックマークしてください。再表示は mcs setup remote --url です。")
    personal_devices(out, editable=True)
    return 0


def personal_devices(out, *, editable=False):
    """Explain how to register additional browsers, without issuing credentials."""
    if editable:
        out("閲覧と訪問台帳の編集ができます。共用PCは端末ごとに管理者が承認します。")
        out("  mcs setup remote-device --help")
    else:
        out("個人用の閲覧画面です。ほかの職員の登録リンクは発行しません。")
    out("このMacと同じTailscaleアカウントの端末で、同じ職員が" + ("使えます。" if editable else "閲覧できます。"))
    out("初めて使う端末には、このMacで登録コードを発行します。" if editable else
        "1台目の登録後に、このMacで端末・ブラウザごとに登録コードを発行します。")
    if editable:
        out("パスキーを登録すると、次回から同じ固定URLでログインできます。")
    out("  iPhone      mcs setup remote-enroll --me --qr")
    out("  別のMac     mcs setup remote-enroll --me")
    out("  このMac     mcs setup remote-enroll --me --open")
    out("このMacから自分自身に接続できない場合は、別の端末で開いてください。")
    out("登録コードは30分以内に1回だけ使えます。ほかの人に渡さないでください。")


def staff_devices(out):
    """Give administrators the same browser enrollment steps in both setup flows."""
    out("管理者は、登録済みの職員の氏名・職員ID・Tailscaleログイン名を確認してください。")
    out("STAFF_ID を本人の職員ID（数字）に置き換え、端末・ブラウザごとに発行します。")
    out("  mcs setup remote-enroll --staff-id STAFF_ID")
    out("リンクは本人だけに渡してください。発行から30分以内に1回だけ使えます。")


def run(args, *, cfg: dict, home, browser, remote, enroll, owner=None, ask=input, out=print) -> int:
    """Run the guided account setup. Side effects stay in the injected existing commands."""
    import homecare_store

    mode = branch(cfg or {}, getattr(args, "account_mode", None))
    for line in overview(cfg, mode):
        out(line)
    staff_id = getattr(args, "staff_id", None)
    if staff_id is not None and (mode != "local-staff" or not remote_access(cfg)
                                 or remote_access(cfg).get("viewer") == "personal"):
        out("この構成では職員IDを指定して登録リンクを発行できません。")
        out("職員IDの指定を外し、画面の案内に従ってください。")
        return 1
    mcs_result = 0
    if not getattr(args, "skip_mcs", False):
        if mcs_account.account_user_id(cfg or {}) is not None:
            out("MCSアカウントは設定済みです。ログインの再確認には mcs setup browser を使います。")
        elif _confirm(ask, "続けて専用Chromeを開き、薬局共有のMCSアカウントでログインしますか？"):
            mcs_result = browser()
            if mcs_result:
                out("MCSのログインを確認できません。後で mcs setup accounts を実行してください。")
                return mcs_result
            reload_cfg = getattr(args, "reload_config", None)
            if reload_cfg is not None:
                cfg = reload_cfg()
            if mcs_account.account_user_id(cfg or {}) is None:
                out("Chromeにログインしましたが、薬局共有のMCSアカウントが登録されていません。")
                out("アカウントを確かめ、mcs setup browser をやり直してください。")
                mcs_result = 1
        else:
            out("MCSアカウントは未確認です。後で `mcs setup browser` を実行してください。")
            mcs_result = 1
    if mode == "mcs-only":
        out("MCSの確認で終了します。管理者・スタッフアカウントの登録は省略します。")
        return mcs_result

    previous = remote_access(cfg)
    if not previous and "remote_access" in cfg and not remote_access_stopped(cfg):
        out("保存済みの固定URL設定を確認できません。mcs setup check で設定を確認してください。")
        return 1
    if mcs_result and (not previous or previous.get("https_identity")):
        return mcs_result
    result = _check_workspace(cfg, remote, ask, out)
    if result:
        return result
    reload_cfg = getattr(args, "reload_config", None)
    current = remote_access(reload_cfg() if reload_cfg is not None else cfg)
    if current is None:
        out("固定URLの設定が見つかりません。mcs setup check で確認してください。")
        return 1
    if (previous and previous != current) or (not previous and not current.get("https_identity")):
        out("固定URLの設定が変わりました。登録を中止しました。mcs setup accounts で確認してください。")
        return 1
    if current.get("https_identity"):
        return _setup_administrator(home, current, owner=owner, reload_cfg=reload_cfg,
                                    enroll=enroll, ask=ask, out=out) or mcs_result
    if current.get("viewer") == "personal":
        personal_devices(out, editable=bool(current.get("https_identity")))
        return 1 if staff_id is not None else mcs_result

    ledger = homecare_store.default_path(home)
    try:
        count = staff_count(ledger)
    except (OSError, sqlite3.Error):
        out("職員台帳を読み取れませんでした。`mcs setup check` で確認してください。")
        return 1
    if count is None:
        out("職員台帳が見つかりません。ケアボードの設定後に次を実行してください。")
        out("  mcs setup accounts --local-staff")
        return 1
    if count == 0:
        if staff_id is not None:
            out("職員が未登録のため、指定した職員のリンクは発行できません。")
            out("最初の管理者を登録するには、職員IDの指定を外してやり直してください。")
            return 1
        out("職員が未登録です。最初にこの画面を使う管理者を登録します。")
        if _confirm(ask, "最初の管理者の登録リンクを発行しますか？"):
            result = enroll(first_admin=True, staff_id=None)
            if result == 0:
                out("最初の管理者が自分の端末で登録リンクを開き、氏名を登録します。")
                if current.get("viewer") != "staff":
                    out("その後、管理者が「職員」でほかの職員を登録します。")
            return result or mcs_result
        out("管理者の登録を後回しにしました。")
        return 1

    out(f"職員は{count}人登録されています。")
    if current.get("viewer") == "staff":
        out("閲覧専用です。職員の追加や変更は、台帳を編集できる管理者に依頼してください。")
    else:
        out("管理者は「職員」で職員とTailscaleログイン名を登録できます。")
    if staff_id is None:
        try:
            raw = ask("登録リンクを発行する職員ID（空欄で終了）: ").strip()
        except (EOFError, KeyboardInterrupt):
            raw = ""
        if raw:
            try:
                staff_id = staff_number(raw)
            except ValueError:
                out("登録リンクは発行していません。職員IDの数字を確認してください。")
                return 1
    if staff_id is not None:
        result = enroll(first_admin=False, staff_id=staff_id)
        if result == 0:
            out("表示されたURLを対象スタッフの端末で開いてください。30分以内・1回だけ使えます。")
        return result or mcs_result
    out("リンクは発行していません。")
    staff_devices(out)
    return mcs_result
