"""Set up this Mac so other devices can reach the patient workspace over the tailnet.

It saves the Tailscale name, publishes the workspace to the tailnet and runs it resident."""
from __future__ import annotations

import http.client
import json
import sqlite3
import os
from pathlib import Path
import shlex
import shutil
import socket
import time

import account_setup
import tailnet_client
import tailnet_https
from cli_args import terminal_value
from mcs_config import REMOTE_ACCESS_PORT, TAILNET_HOST, TAILNET_HTTPS_PORT, remote_access, remote_authority
from tailnet_client import owner_login, response, run as _run

# The App Store and standalone app both ship the command inside the bundle; Homebrew's formula puts it on PATH.
APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
# launchd starts the resident workspace without Homebrew's bin on PATH, so the formula's command is looked up by path.
BREW_CLIS = ("/opt/homebrew/bin/tailscale", "/usr/local/bin/tailscale")
# How long a just-(re)started workspace may take to answer before it is not published.
POLL_S, POLLS = 0.5, 40
# Direct HTTPS listens only after the certificate is issued: wait past that bound.
# Each TLS probe may itself take up to 8 s, so the wait is a time budget, not only a count.
HTTPS_WAIT_S = tailnet_https.CERT_TIMEOUT_S + 40
HTTPS_POLLS = int(HTTPS_WAIT_S / POLL_S)
# A path no page uses: the resident workspace answers it with its fixed unregistered-login refusal.
# The answer carries no clinical data and is also the only route owner-local probes may reach.
PROBE_PATH = "/mcs-setup-probe"


def tailscale_cli():
    found = shutil.which("tailscale")
    if found:
        return found
    return next((cli for cli in (APP_CLI, *BREW_CLIS) if os.access(cli, os.X_OK)), None)


def this_mac(cli):
    """This Mac's tailnet name when Tailscale is signed in and running, else the reason it is not usable."""
    done = _run(cli, "status", "--json")
    if done is None or done.returncode not in (0, 1):
        return None, "Tailscaleの状態を読めません。アプリを起動してから確認してください。"
    try:
        status = json.loads(done.stdout)
    except ValueError:
        return None, "Tailscaleの状態を読み取れません。アプリの更新を確認してください。"
    if not isinstance(status, dict) or status.get("BackendState") != "Running":
        return None, "Tailscaleアプリを開き、サインインと接続状態を確認してください。"
    name = (status.get("Self") or {}).get("DNSName") if isinstance(status.get("Self"), dict) else None
    host = name.rstrip(".").lower() if isinstance(name, str) else ""
    if not TAILNET_HOST.match(host):
        return None, ("このMacのTailscale端末名（*.ts.net）を確認できません。\n"
                      "管理画面でMagicDNSとHTTPS証明書を有効にしてください。")
    return host, None


def device_login(host):
    """The signed-in, untagged owner of this exact device. An unknown login is never a wildcard."""
    cli = tailscale_cli()
    return owner_login(response(_run(cli, "status", "--json", "--peers=false")), host) if cli else None


_LEGACY_ROUTES = "外部サービス用の設定は使えません。端末内計算用の設定を別に作成してください。"


def _route_settings(path):
    if path is None:
        return None, None
    path = Path(path).expanduser().absolute()
    try:
        info = path.stat()
    except OSError:
        return None, f"訪問ルートの設定ファイルが見つかりません: {path}"
    if info.st_mode & 0o077:
        return None, f"訪問ルートの設定ファイルは所有者だけが読めるようにしてください（chmod 600 {path}）"
    import homecare_route
    try:
        # The same check the resident server makes at start. It starts without routes when this fails.
        settings = homecare_route.RouteSettings(path, server=True)
        if not settings.local:
            return None, _LEGACY_ROUTES
        if settings.state == "invalid_region":
            return None, "訪問ルートの地域データと設定の組み合わせを確認してください。"
    except (OSError, SystemExit) as exc:
        return None, f"訪問ルートの設定ファイルを使えません: {exc}"
    return str(path), None


class UnixHTTPConnection(http.client.HTTPConnection):
    """A plain HTTP client over the workspace's Unix socket; never a proxy or redirect."""

    def __init__(self, path, timeout=2):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def probe_headers(host):
    return {"Host": host}


def is_workspace(status, body):
    from mcs_local_chat import UNREGISTERED
    return status == 403 and body == UNREGISTERED


def workspace_answers(socket_path, host, *, connection=UnixHTTPConnection, viewer=None):
    """Whether ``socket_path`` is the resident workspace for ``host``."""
    tls = viewer == "personal-https"
    probe = connection(socket_path, timeout=8 if tls else 2)
    try:
        if tls:
            probe.connect()
            probe.sock = tailnet_https.client_context().wrap_socket(probe.sock, server_hostname=host)
            probe.auto_open = False
        path = f"{PROBE_PATH}/{viewer}" if viewer else PROBE_PATH
        probe.request("GET", path, headers=probe_headers(host))
        answer = probe.getresponse()
        from mcs_local_chat import UNREGISTERED
        return is_workspace(answer.status, answer.read(len(UNREGISTERED) + 1))
    except (OSError, http.client.HTTPException):
        return False
    finally:
        probe.close()


def _workspace_listening(socket_path, host, viewer=None):
    tls = viewer == "personal-https"
    polls = HTTPS_POLLS if tls else POLLS
    deadline = time.monotonic() + HTTPS_WAIT_S if tls else None
    for attempt in range(polls):
        if workspace_answers(socket_path, host, viewer=viewer):
            return True
        if attempt + 1 >= polls or (deadline is not None and time.monotonic() + POLL_S >= deadline):
            break
        time.sleep(POLL_S)
    return False


def workspace_socket():
    import mcs_local_chat
    import mcs_util
    return mcs_local_chat.resident_socket_path(mcs_util.HOME)


def serve_target(socket_path):
    return f"unix:{socket_path}"


def legacy_tcp_target(port):
    return f"http://127.0.0.1:{port}"


def _serve_status(cli):
    return response(_run(cli, "serve", "status", "--json"))


def has_publication(cli, host, target):
    """Compare the exact root handler, also when removing a legacy or public handler."""
    data = _serve_status(cli)
    try:
        handler = data.get("Web", {}).get(f"{host}:443", {}).get("Handlers", {}).get("/", {})
        return handler.get("Proxy") == target
    except (AttributeError, TypeError):
        return None


def publication_state(cli, host, target, legacy=()):
    """Refuse an unknown listener, a public port or another app on the same HTTPS origin."""
    data = _serve_status(cli)
    if data is None:
        return "unknown"
    key = f"{host}:443"
    try:
        if any(value for name, value in data.get("AllowFunnel", {}).items() if name.endswith(":443")):
            return "public"
        tcp = data.get("TCP", {}).get("443")
        sites = {name: site for name, site in data.get("Web", {}).items() if name.endswith(":443")}
        if tcp is not None and (tcp.get("HTTPS") is not True or tcp.get("TCPForward")):
            return "other"
        if not sites and not tcp:
            return "free"
        if set(sites) != {key}:
            return "other"
        handlers = sites[key]["Handlers"]
        if set(handlers) != {"/"} or set(handlers["/"]) != {"Proxy"}:
            return "other"
        proxy = handlers["/"]["Proxy"]
        if proxy == target:
            return "ready"
        return "legacy" if proxy in legacy else "other"
    except (AttributeError, KeyError, TypeError):
        return "unknown"


def _publication_problem(state):
    messages = {
        "public": "HTTPSの443番でFunnelが有効です。Tailscaleの管理者に公開範囲を確認してください。",
        "other": "HTTPSの443番は他のサービスが使用中です。転送先は変更していません。",
        "unknown": "公開設定を確認できません。Tailscaleに接続してからもう一度実行してください。",
    }
    print(messages.get(state, "固定URLを確認できません。mcs setup remote で接続を設定してください。"))
    return 1


def _serve_argv(target, off=False):
    return ["serve", "--bg", target] + (["off"] if off else [])


def _serve(cli, target, off=False):
    # Never retried under sudo: the command is found through PATH or a user-replaceable app bundle, so
    # running it as root would let any process of this user become root.  When tailscaled needs more
    # privilege to open the socket, the caller prints `manual_serve_command` instead, when there is one.
    done = _run(cli, *_serve_argv(target, off))
    if done is not None and done.returncode and not off:
        diagnostic = (getattr(done, "stderr", "") or "").lower()
        if "unix" in diagnostic and "not supported on sandboxed macos" in diagnostic:
            return None  # Elevated privileges cannot add missing platform support.
    return done is not None and done.returncode == 0


def root_controlled(path):
    """Where ``path`` really is, when only root can replace it: the resolved file and every directory above
    it belong to root and are closed to group and other writers.  None otherwise, and when unknown."""
    try:
        real = node = os.path.realpath(path, strict=True)
        while True:
            found = os.stat(node)
            if found.st_uid != 0 or found.st_mode & 0o022:
                return None
            parent = os.path.dirname(node)
            if parent == node:
                return real
            node = parent
    except OSError:
        return None


def manual_serve_command(cli, target, off=False):
    """The line a person runs as root when publishing needs more privilege, every word quoted for the shell.
    The command is named by its resolved location, so the path that was checked is the path that runs.
    None when someone other than root could replace that command, or none was found: no line to run as
    root is offered then, and the caller prints `manual_serve_caution` in its place."""
    real = cli and root_controlled(cli)
    return shlex.join(["sudo", real, *_serve_argv(target, off)]) if real else None


def manual_serve_caution(cli, off=False):
    """Why no line to run as root is printed for ``cli``, and which section of the guide has the manual steps."""
    steps = f"docs/guides/LOCAL_CHAT.md の「{'公開を手で止める' if off else '手で起動する'}」を参照してください。"
    if cli is None:
        return ("tailscale が見つからないため、実行するコマンドは表示しません。\n"
                f"Tailscaleを入れ直して再実行するか、次を確認してください。\n{steps}")
    return (f"tailscale の場所　{terminal_value(cli)}\n"
            "管理者以外もこのファイルを置き換えられる可能性があります。\n"
            "管理者権限で実行するコマンドは表示しません。\n"
            f"Tailscaleが公式の配布物であることを確認してから、\n{steps}")


def _save(config_edit, changes):
    try:
        _, errors = config_edit.apply(changes, origin="remote_access")
    except (config_edit.ConfigConflict, OSError, ValueError):
        return False
    return not errors


def _legacy_ports(current):
    """The loopback TCP ports v1.3.2 and earlier published: the saved port and the default one."""
    return sorted({current.get("port", REMOTE_ACCESS_PORT), REMOTE_ACCESS_PORT})


def _turn_off(args, services, current, cli, socket_path):
    import config_edit
    # Stop the publications BEFORE erasing the config: the host and port are
    # the only evidence of what was published, so a failed stop must keep them
    # for the retry instead of clearing the record and reporting success.
    unpublished = True
    if cli is not None:
        targets = [serve_target(socket_path)]
        # v1.3.2 and earlier published a loopback TCP port.  Turn off only exact targets this feature used;
        # never `serve reset`, which would delete unrelated publications.  `target off` alone does not compare
        # the target in current Tailscale versions, so verify the root proxy before removing it.
        for port in _legacy_ports(current):
            targets.append(legacy_tcp_target(port))
        # Without a saved name this Mac's current tailnet name is checked: a
        # publication left behind is only counted stopped once the status
        # shows it gone, and an unknown name proves nothing.
        host = current.get("tailnet_host") or this_mac(cli)[0]
        for target in targets:
            present = has_publication(cli, host, target) if host else None
            if present is None:
                unpublished = False
            elif present:
                if not _serve(cli, target, off=True):
                    unpublished = False
                else:
                    # `off` returning success is the CLI's word, not proof:
                    # the stop is only counted once the status no longer
                    # shows the handler, and an unreadable status fails
                    # closed rather than reporting success unverified.
                    if has_publication(cli, host, target) is not False:
                        unpublished = False
    else:
        unpublished = False
    if not unpublished:
        line = manual_serve_command(cli, serve_target(socket_path), off=True)
        print("Tailscaleへの公開停止を確認できません。設定は保持しています。")
        print("ほかのサービスも止まるため、tailscale serve reset は使わないでください。")
        print("tailscale serve status でこの画面の公開先を確認してください。")
        if line:
            print("該当する場合だけ次のコマンドで公開を停止します。")
            print(f"  `{line}`")
        else:
            print(manual_serve_caution(cli, off=True))
        print("旧版のTCP公開が残っていれば個別に停止し、もう一度実行してください。")
        return 1
    changes = {f"remote_access.{key}": None for key in current}
    if changes and not _save(config_edit, changes):
        print("公開は停止済みです。設定を保存できず、mcs setup check で確認が必要です。")
        return 1
    print("遠隔接続をやめました。常駐サーバーを止めます。")
    return services(args)


def _direct_device(cli, host, current):
    """Refuse all Serve/Funnel configurations and any change of the pinned account or Mac."""
    if not cli or not tailnet_https.dedicated(cli):
        print("このMacの端末名をMCSのHTTPS接続だけに使えるか確認できません。")
        print("Tailscale ServeとFunnelの設定を確認してください。")
        return None
    local = tailnet_client.device(cli, host)
    if not local:
        print("このMacのTailscale専用アドレスとアカウントを確認できません。")
        print("Tailscaleへの接続、MagicDNS、HTTPS証明書の設定を確認してください。")
        return None
    if current.get("https_identity") and local.identity != current["https_identity"]:
        print("登録時のMac・端末名・アカウントと一致しません。")
        print("元のTailscale接続に戻してから確認してください。")
        return None
    return local


def _direct_ready(cli, host, socket_path, current):
    local = _direct_device(cli, host, current)
    if not local:
        return None
    if not tailnet_https.resolved_addresses(local):
        print("固定URLの接続先がこのMacの専用IPと一致しません。MagicDNSを確認してください。")
        return None
    if any(tailnet_client.peer_login(cli, local, (ip, TAILNET_HTTPS_PORT)) != local.login for ip in local.ips):
        print("Tailscaleのアドレスと所有者を照合できません。接続先を確認してください。")
        return None
    if not workspace_answers(socket_path, host, viewer="personal-https"):
        print("専用IPでの待ち受けとHTTPS証明書を確認できません。")
        print("初回は証明書の発行に時間がかかります。少し待ってから次を実行してください。")
        print("  mcs setup accounts  （固定URLの表示だけなら mcs setup remote --url）")
        print("数分待っても変わらない場合は docs/guides/LOCAL_CHAT.md の「接続できないとき」を確認してください。")
        return None
    return local


def _bookmark(host, identity):
    return "https://" + remote_authority(host, identity) + "/"


def _stop_direct(args, services, current):
    import config_edit
    if not _save(config_edit, {f"remote_access.{key}": None for key in current}):
        print("停止の設定を保存できません。ケアボードが動いている可能性があります。")
        print("  mcs setup check で確認してください。")
        return 1
    status = services(args)
    if status:
        print("Tailscale専用のHTTPS画面の停止を確認できません。mcs setup check で確認してください。")
    else:
        print("Tailscale専用のHTTPS画面を停止しました。端末登録の記録は残ります。")
    return status


def _show_url(cli, host, socket_path, current):
    """Print the bookmark only, without touching configuration, sessions or any record."""
    viewer = current.get("viewer")
    target = serve_target(socket_path)
    if not current:
        print("固定URLは未設定です。閲覧や編集の範囲に合う接続方法を選んでください。")
        print("  mcs setup remote --help")
        return 1
    if current["tailnet_host"] != host:
        print("登録した端末名と一致しません。配信元のMacとTailscale接続を確認してください。")
        return 1
    if current.get("https_identity"):
        if not _direct_ready(cli, host, socket_path, current):
            return 1
        print(_bookmark(host, current["https_identity"]))
        return 0
    status = publication_state(cli, host, target)
    if status != "ready":
        return _publication_problem(status)
    if not workspace_answers(socket_path, host, viewer=viewer):
        print("ケアボードから応答がありません。起動が終わってからもう一度確認してください。")
        return 1
    print(f"https://{host}/")
    return 0


def _publish(cli, host, target, legacy):
    # Recheck after starting the agent. The root handler could have changed in the meantime.
    state = publication_state(cli, host, target, legacy)
    if state == "legacy":
        previous = next((t for t in legacy if has_publication(cli, host, t)), None)
        if previous is None or not _serve(cli, previous, off=True):
            print("旧版のTCP公開を停止できませんでした。転送先を確かめてください。")
            return 1
        state = publication_state(cli, host, target)
    if state not in ("free", "ready"):
        return _publication_problem(state)
    published = _serve(cli, target) if state == "free" else True
    if published is None:
        print("このMacのTailscaleアプリはUnix socketへの転送に対応していません。")
        print("閲覧専用で使うには、転送に対応するTailscaleが必要です。")
        print("台帳も編集する場合は、個人端末や承認済みの共用PCからTailscale専用のHTTPSで開けます。")
        print("証明書の発行時に、端末名とtailnetのDNS名が公開されます。")
        print("  mcs setup remote --tailnet-https")
        return 1
    if not published:
        line = manual_serve_command(cli, target)
        print("Tailscaleへの公開を設定できません。管理画面でHTTPS証明書を有効にし、")
        print("必要な権限でUnix socketの転送を設定してください。")
        if line:
            print(f"  {line}")
        else:
            print(manual_serve_caution(cli))
        print("その後に mcs setup remote をもう一度実行してください。")
        return 1
    state = publication_state(cli, host, target)
    if state != "ready":
        return _publication_problem(state)
    return 0


def command(args, *, services) -> int:
    import config_edit
    import mcs_util

    cfg = mcs_util.load_config_checked(missing_ok=True)
    if cfg is None:
        print("設定を読み取れないため変更していません。mcs setup check で確認してください。")
        return 1
    current = remote_access(cfg) or {}
    if cfg.get("remote_access") and not current:
        print("遠隔接続の設定を確認できません。接続範囲を変更せずに終了します。")
        return 1
    socket_path = workspace_socket()
    cli = tailscale_cli()
    show_url = getattr(args, "url", False)
    request_https = getattr(args, "tailnet_https", False)
    if getattr(args, "guided", False) and request_https and current:
        print("固定URLの設定が変更されました。設定を保持しています。mcs setup accounts で再開してください。")
        return 1
    personal = getattr(args, "my_devices", False) or request_https
    read_only = getattr(args, "read_only", False)
    if (args.off or show_url) and (args.port is not None or args.route_settings or personal or read_only):
        print("固定URLの確認や接続の停止と、設定の変更は別々に実行してください。")
        return 1
    if args.off:
        if current.get("https_identity"):
            return _stop_direct(args, services, current)
        return _turn_off(args, services, current, cli, socket_path)
    if args.port is not None:
        print("--port は使えません。転送先は所有者専用のUnix socketです。")
        print("Tailscale専用のHTTPSは固定ポートを使います。")
        return 1
    if cli is None:
        print("Tailscaleが見つかりません。導入後にもう一度実行してください。")
        print("  ./install.sh --with-tailscale  または  https://tailscale.com/download")
        print("  導入時に --no-llm や --no-services などを付けた場合は、install.sh にも同じ指定を付けてください。"
              "付けないと、省いた項目も導入されます。")
        return 1
    host, problem = this_mac(cli)
    if problem:
        print(problem)
        return 1
    target = serve_target(socket_path)
    viewer = current.get("viewer")
    if show_url:
        return _show_url(cli, host, socket_path, current)
    if personal:
        viewer = "personal"
    elif read_only and not viewer:
        viewer = "staff"
    direct = request_https or bool(current.get("https_identity"))
    my_devices_only = getattr(args, "my_devices", False) and not request_https
    if direct and (read_only or my_devices_only):
        # The direct personal workspace always writes; a read-only request (--read-only, or --my-devices
        # without --tailnet-https) must not be dropped silently.
        print("Tailscale専用のHTTPS画面は閲覧専用にできません。閲覧専用で使う場合は mcs setup remote --off で止めてから、"
              "mcs setup remote --my-devices で設定し直してください。現在の設定は変更していません。")
        return 1
    if viewer == "personal" and not direct and device_login(host) is None:
        print("このMacのTailscaleアカウントを確認できません。個人用の設定は変更していません。")
        return 1
    if viewer and not direct and (args.route_settings or current.get("route_settings")):
        print("閲覧専用の画面では訪問ルートを使えません。現在の設定は変更していません。")
        return 1
    local = None
    if direct:
        local = _direct_device(cli, host, current)
        if local is None:
            return 1
    else:
        ports = _legacy_ports(current)
        legacy = [legacy_tcp_target(port) for port in ports] if current.get("tailnet_host") == host else []
        state = publication_state(cli, host, target, legacy)
        if state not in ("free", "ready", "legacy"):
            return _publication_problem(state)
    # Only a newly given file must be usable: the workspace starts without routes when the saved one is not.
    route, problem = _route_settings(args.route_settings or current.get("route_settings"))
    if problem:
        print(problem)
        if args.route_settings:
            return 1
    drop_routes = problem == _LEGACY_ROUTES
    if problem and not drop_routes:
        print("保存済みの指定を残して続けます。直すまで、移動時間は手入力してください。")
    changes = {"remote_access.tailnet_host": host, "remote_access.port": None}
    if viewer:
        changes["remote_access.viewer"] = viewer
    if direct:
        changes["remote_access.https_identity"] = local.identity
        if not current.get("https_identity"):
            print("HTTPS証明書を発行すると、このMacの端末名とtailnetのDNS名が"
                  "\n公開の証明書台帳に記録されます。", flush=True)
    if route is not None:
        changes["remote_access.route_settings"] = route
    elif drop_routes:
        changes["remote_access.route_settings"] = None
    if not _save(config_edit, changes):
        print("設定を保存できませんでした。mcs setup check で接続設定を確認してください。")
        return 1
    if drop_routes:
        print("訪問ルートの設定ファイルの指定を外しました。ファイルは残しています。")
    status = services(args)
    if status != 0:
        return status
    # Test the exact service, its bound interfaces and certificate. A Mac can reject traffic to its own
    # tunnel address even when an external device is able to use it.
    if direct:
        _workspace_listening(socket_path, host, "personal-https")
        if not _direct_ready(cli, host, socket_path, {"https_identity": local.identity}):
            return 1
    else:
        if not _workspace_listening(socket_path, host, viewer):
            print(f"{terminal_value(socket_path)} で応答していることを確認できなかったため、")
            print("tailnetには公開していません。mcs setup check で常駐サービスを確認し、")
            print("少し待ってから mcs setup remote をもう一度実行してください。")
            return 1
        if _publish(cli, host, target, legacy):
            return 1
    print(f"ケアボードの固定URL　{_bookmark(host, local.identity if direct else None)}")
    print("URLの再表示は mcs setup remote --url で行えます。")
    if viewer == "personal":
        if not getattr(args, "guided", False):
            account_setup.personal_devices(print, editable=bool(direct))
        return 0
    if viewer:
        print("職員認証後も閲覧専用です。")
    print("同じtailnetで、登録済みの職員だけが使えます。")
    print("台帳に職員がいない場合、最初の管理者が使う登録リンクを発行します。")
    print("  mcs setup remote-enroll --first-admin")
    account_setup.staff_devices(print)
    return 0


def _viewer_enrollment(db, login, *, first_admin=False, staff_id=None):
    """Only the desktop's own login may redeem a personal link, including the first one."""
    import homecare_sessions
    if first_admin or (staff_id is None and db.execute("SELECT 1 FROM staff LIMIT 1").fetchone() is None):
        return homecare_sessions.issue_enrollment(db, first_admin=True, login=login)
    staff = db.execute("SELECT staff_id FROM staff WHERE tailscale_login=? AND active=1", (login,)).fetchall()
    if len(staff) != 1 or staff_id is not None and staff[0][0] != staff_id:
        raise ValueError("enrollment_login_mismatch")
    return homecare_sessions.issue_enrollment(db, staff_id=staff[0][0])


def _registration_context():
    """Read the same installed workspace and module set for enrollment and device administration."""
    import homecare_catalog
    import homecare_store
    import mcs_util

    ledger = homecare_store.default_path(mcs_util.HOME)
    if not ledger.exists():
        print("職員台帳が見つかりません。固定URLの設定とケアボードの状態を確認してください。")
        print("  mcs setup remote --help")
        print("  mcs setup check")
        return None
    cfg = mcs_util.load_config_checked(missing_ok=True)
    if cfg is None:
        print("config.json を読み取れません。mcs setup check で確認してください。")
        return None
    try:
        modules = homecare_catalog.configured(cfg)
    except ValueError:
        print(homecare_catalog.refusal(cfg))
        return None
    remote = remote_access(cfg) or {}
    return ledger, modules, remote


def device_command(args):
    """Pair only an exactly named node of this tailnet, or revoke it even when offline."""
    import homecare_catalog
    import homecare_devices
    import homecare_store

    context = _registration_context()
    if not context:
        return 1
    ledger, modules, remote = context
    peer = None
    if args.shared or args.personal:
        if not remote.get("https_identity") or remote.get("viewer") != "personal":
            print("端末の承認にはTailscale専用のHTTPSが必要です。mcs setup remote --help で確認してください。")
            return 1
        local = _direct_ready(tailscale_cli(), remote["tailnet_host"], workspace_socket(), remote)
        if not local:
            return 1
        try:
            peer = local.named_peer(args.shared or args.personal)
        except ValueError:
            print("同じTailscale内の端末名を確認してください。外部共有やタグ付きの端末は指定できません。")
            return 1
    db = None
    try:
        db = homecare_store.connect(ledger, homecare_catalog.registry(modules).modules)
        if peer:
            homecare_devices.approve(db, peer, shared=bool(args.shared))
            if args.shared:
                print("共用PCとして承認しました。職員のパスキーが必要です。5分間操作がないとロックします。")
            else:
                print("職員の個人端末として承認しました。")
            print("初回登録は mcs setup remote-enroll --staff-id 職員ID --device 端末名 を使います。")
        else:
            rows = homecare_devices.list_devices(db)
            if args.revoke:
                matches = [r for r in rows if args.revoke in (r["label"], r["device_key"][:16])]
                if len(matches) != 1:
                    print("端末を特定できません。--list にある端末IDを指定してください。")
                    return 1
                homecare_devices.revoke(db, matches[0]["device_key"])
                print("承認を解除しました。この端末では再承認までログインできません。")
            elif args.list:
                print("端末ID            種別     端末名")
                for row in rows:
                    mode = "共用PC" if row["mode"] == "shared" else "個人用"
                    print(row["device_key"][:16], mode, terminal_value(row["label"]))
            else:
                print("端末名を指定してください。")
                return 1
    except ValueError:
        print("端末の利用者に一致する在籍中の職員とTailscaleログイン名を確認してください。")
        return 1
    except (sqlite3.Error, OSError, RuntimeError):
        print("端末情報を確認できません。mcs setup check で台帳を確認してください。")
        return 1
    finally:
        if db is not None:
            db.close()
    return 0


def enroll_command(args) -> int:
    """Issue a single-use enrollment link for the resident screen's staff sessions."""
    import homecare_catalog
    import homecare_sessions
    import homecare_store

    context = _registration_context()
    if not context:
        return 1
    ledger, modules, remote = context
    administrator = getattr(args, "administrator", None)
    if administrator and remote != administrator[0]:
        print("固定URLの設定が変わったため、登録リンクは発行していません。")
        return 1
    host = remote.get("tailnet_host")
    personal = remote.get("viewer") == "personal"
    if getattr(args, "me", False) and not personal:
        print("個人用の画面が未設定です。接続方法を確認してください。")
        print("  mcs setup remote --help  （--tailnet-https または --my-devices）")
        return 1
    qr = getattr(args, "qr", False)
    interactive = qr or getattr(args, "open_here", False)
    direct = remote.get("https_identity")
    target = getattr(args, "device", None)
    if target is not None and (not target.strip() or not personal or not direct or not args.staff_id or interactive):
        print("--device はTailscale専用HTTPSで --staff-id と一緒に使います。--qr と --open は指定できません。")
        return 1
    if interactive:
        import remote_registration
        if not (personal and getattr(args, "me", False) and remote_registration.available()):
            print("--open と --qr は、個人用の画面で --me と一緒にこのMacで使います。")
            return 1
    if direct:
        local = _direct_ready(tailscale_cli(), host, workspace_socket(), remote)
        if local is None:
            return 1
        if getattr(args, "open_here", False) and not tailnet_https.answers(local):
            print("このMac自身から固定URLに接続できず、登録リンクを発行できません。")
            print("別の端末で開くには、このMacで次のコマンドを使います。")
            print("  iPhone      mcs setup remote-enroll --me --qr")
            print("  別のMac     mcs setup remote-enroll --me")
            return 1
        login = local.login
    elif interactive:
        cli, sock = tailscale_cli(), workspace_socket()
        if not cli or publication_state(cli, host, serve_target(sock)) != "ready" or not workspace_answers(
                sock, host, viewer="personal"):
            print("固定URLを確認できません。mcs setup remote --url で接続状態を確認してください。")
            return 1
    if not direct:
        login = device_login(host) if personal else None
    if personal and not login:
        print("このMacのTailscaleアカウントを確認できないため登録リンクは発行していません。")
        return 1
    db = None
    try:
        db = homecare_store.connect(ledger, homecare_catalog.registry(modules).modules)
        try:
            if target:
                peer = local.named_peer(target)
                token = homecare_sessions.issue_enrollment(db, staff_id=args.staff_id, peer=peer)
            elif personal:
                if administrator:
                    import homecare_passkeys
                    if login != administrator[1] or homecare_passkeys.administrator_state(db, host, login=login) != (
                            "empty" if args.first_admin else "needs_passkey"):
                        print("管理者の登録状況か接続情報が変わりました。mcs setup accounts で再確認してください。")
                        return 1
                token = _viewer_enrollment(db, login, first_admin=args.first_admin, staff_id=args.staff_id)
            elif args.first_admin:
                token = homecare_sessions.issue_enrollment(db, first_admin=True)
            else:
                token = homecare_sessions.issue_enrollment(db, staff_id=args.staff_id)
        except ValueError as exc:
            problem = {"unknown_device": "同じTailscale内にある対象の端末名を確認してください。",
                       "device_not_approved": "端末の承認を確認してください。mcs setup remote-device --list",
                       "enrollment_login_mismatch": "このMacのTailscaleアカウントに一致する有効な職員を確認してください。",
                       "enrollment_not_first": "職員がすでに登録されているため、初回管理者の登録リンクは発行できません。",
                       "enrollment_staff_invalid": "その職員IDは登録されている有効な職員ではありません。",
                       "enrollment_login_unset": "職員のTailscaleログイン名を登録してから発行してください。"}
            print(problem.get(str(exc), "登録リンクを発行できませんでした。"))
            return 1
    except (OSError, sqlite3.Error, RuntimeError):
        # RuntimeError: homecare_store refuses a file that is not its ledger.
        print("台帳を開けませんでした。mcs setup check で確認してください。")
        return 1
    finally:
        if db is not None:
            db.close()
    if target:
        print("登録コードは指定した端末で30分以内に1回だけ使えます。本人以外に渡さないでください。")
        print("指定した端末の固定URLから、対象の職員本人がコードを入力してください。")
        print("共用PCでは本人のスマホかセキュリティキーにパスキーを登録してからログインします。")
        print(f"登録コード: {token}")
        return 0
    print("登録リンクは30分以内に1回だけ使えます。本人以外に渡さないでください。", flush=True)
    if personal or args.first_admin:
        print("氏名を入力するのは最初の管理者だけです。")
    if not args.first_admin:
        print("端末の追加は、氏名を空欄にして「登録して開く」を押してください。")
    if host:
        marker = "#" if personal else "?"
        address = f"{_bookmark(host, direct)}enroll{marker}t={token}"
        if interactive:
            if remote_registration.present(address, qr=qr):
                print("QRコードを閉じました。" if qr else "ブラウザで登録を完了してください。")
                return 0
            print("登録リンクは発行済みです。画面を表示できないか、表示時間が終了しました。")
            print("固定URLで登録状態を確認し、未登録ならこのMacで再発行してください。")
            return 1
        print(f"URL: {address}")
    if host:
        print("固定URLから登録する場合は「登録コード」欄に登録リンクかトークンを貼ります。")
    print(f"トークン: {token}")
    return 0


def add_parser(sub, services) -> None:
    description = "同じ tailnet の端末から、職員認証でケアボードを開けるようにします。"
    p = sub.add_parser("remote", help=description, description=description)
    p.add_argument("--port", type=int, help="旧版のTCP待受番号。v1.3.3以降は指定できません")
    p.add_argument("--route-settings", help="訪問ルートの設定ファイル（所有者だけが読めるJSON）")
    p.add_argument("--read-only", action="store_true", help="職員認証でMCSの保存済み情報だけを閲覧できます")
    p.add_argument("--my-devices", action="store_true",
                   help="このMacと同じTailscaleアカウントの端末用。--tailnet-https を使わない場合は閲覧専用です")
    p.add_argument("--tailnet-https", action="store_true",
                   help=f"このMacのTailscale専用IPでHTTPS（{TAILNET_HTTPS_PORT}番）を有効にします。自分の端末と明示的に承認した端末で利用できます。"
                        "証明書の発行時に端末名とtailnetのDNS名が公開されます")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--url", action="store_true", help="公開範囲とケアボードを確認し、固定URLを表示します")
    action.add_argument("--off", action="store_true", help="遠隔接続をやめ、常駐サーバーを止めます")
    p.set_defaults(fn=lambda args: command(args, services=services))
    d = sub.add_parser("remote-device", help="Tailscale内の個人端末・共用PCの承認と解除",
                       description="配信元のMacでTailscaleの端末名を指定します。種別を変更すると、その端末のログインが終了します。")
    mode = d.add_mutually_exclusive_group(required=True)
    mode.add_argument("--shared", metavar="端末名", help="共用PCとして承認。利用には各職員のパスキーが必要")
    mode.add_argument("--personal", metavar="端末名", help="Tailscaleログイン名が一致する職員の個人端末として承認")
    mode.add_argument("--list", action="store_true", help="承認済みの端末一覧を表示")
    mode.add_argument("--revoke", metavar="端末ID", help="一覧にある端末IDまたは端末名で承認を解除")
    d.set_defaults(fn=device_command)
    e = sub.add_parser(
        "remote-enroll", help="職員の初回登録や端末の追加に使うリンクやコードを発行します",
        description="初めて使う端末やブラウザに登録リンクを発行します。\n"
                    "リンクとコードは30分以内に1回だけ使えます。本人以外には渡さないでください。\n\n"
                    "個人用の画面に端末を追加する例\n"
                    "  mcs setup remote-enroll --me --qr\n"
                    "    iPhoneでQRコードを読み取ります。\n"
                    "  mcs setup remote-enroll --me\n"
                    "    ほかのMacでリンクを開きます。\n"
                    "    2台目から氏名欄は空欄で進めます。\n\n"
                    "承認済みの共用PCでパスキーを初めて登録する例\n"
                    "  mcs setup remote-enroll --staff-id 職員ID --device 端末名\n"
                    "    共用PCでは本人のスマホかセキュリティキーを使います。\n"
                    "    パスキーを登録済みの職員にはコードの再発行は不要です。\n\n"
                    "職員ごとに管理する画面では、同じ職員のIDを --staff-id に指定します。")
    group = e.add_mutually_exclusive_group(required=True)
    group.add_argument("--me", action="store_true",
                       help="個人用。このMacと同じTailscaleアカウントで登録")
    group.add_argument("--first-admin", action="store_true",
                       help="職員がいない台帳で最初の管理者を登録")
    group.add_argument("--staff-id", type=account_setup.staff_number, help="職員ID（数字）を指定して本人の端末用の登録リンクを発行")
    e.add_argument("--device", metavar="端末名", help="--staff-id と併用し、承認済みの指定端末だけで使えるコードを発行")
    display = e.add_mutually_exclusive_group()
    display.add_argument("--open", dest="open_here", action="store_true",
                         help="--me のリンクを表示せず、このMacで開く")
    display.add_argument("--qr", action="store_true",
                         help="--me のリンクを表示せず、iPhone用のQRを表示")
    e.set_defaults(fn=enroll_command)
