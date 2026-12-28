"""MCSの導入・更新・初期設定・診断・医薬品マスター確認・状態監視・公開構成・遠隔支援同意の接続を行います。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Final
from xml.parsers.expat import ExpatError

REPO: Final = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "mcs"))
import _mcs_path  # noqa: E402, F401
from cli_args import JapaneseArgumentParser as _JapaneseParser  # noqa: E402
import mcs_runtime  # noqa: E402
from update_policy import release_tag  # noqa: E402
from mcs_util import HOME, ProviderSettingsUnreadable, load_config  # noqa: E402


# Keep the first page short enough to scan by purpose. The same data supplies
# the accepted names, so a forwarded command can't disappear from the guide.
_COMMANDS = {
    "日常の確認と設定": {
        "doctor": "稼働状況を診断する。処理の進み具合は mcs doctor pipelines",
        "settings": "運用設定を表示・確認・変更する",
        "jobs": "失敗した処理を調べ、再試行を予約する",
        "cloud-llm": "外部AIの利用量や予算、未精算の処理を確認する",
        "drug": "医薬品マスターや薬剤の記録を調べる",
    },
    "導入と更新": {
        "install": "このMacに導入する",
        "setup": "まちそいの初期設定、固定URL、テナント管理者・端末の登録、外部通知の追加",
        "update": "更新の確認・適用・復帰。計画だけなら mcs update plan",
        "recover": "中断した更新の復旧。状態の確認は mcs recover --status",
    },
    "CSDCへの接続": {
        "connection": "現在の接続状態を確認する",
        "connect": "状態監視を登録する",
        "disconnect": "送信を停止する",
        "rotate-key": "接続の鍵を交換する",
    },
    "CSDCで項目ごとに許可・停止する": {
        "inventory": "公開する構成情報",
        "diagnostics": "診断コードの送信",
        "telemetry": "稼働状況を示す項目の送信",
        "support": "遠隔支援への同意と停止",
    },
}


def _parser():
    guide = "\n\n".join(title + "\n" + "\n".join(f"  {name:14} {label}" for name, label in group.items())
                          for title, group in _COMMANDS.items())
    parser = _JapaneseParser(
        prog="mcs", usage="mcs 操作 [オプション]",
        description="操作ごとの説明は mcs 操作 --help で確認できます。\n"
                    "たとえば mcs setup --help で設定項目の一覧を表示します。\n\n"
                    "使う機能を1問ずつ選ぶ（変更なし）\n"
                    "  mcs install --survey  新規導入前\n"
                    "  mcs update survey     更新前\n\n" + guide)
    parser.add_argument("command", choices=tuple(name for group in _COMMANDS.values() for name in group),
                        metavar="操作", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Route arguments without shells, retaining downstream contracts."""
    ap = _parser()
    forwarded = list(sys.argv[1:] if argv is None else argv)
    args = ap.parse_args(forwarded[:1])
    rest = forwarded[1:]
    # A questionnaire never selects an installed runtime or starts the updater.
    if args.command == "install" or (args.command == "update" and rest[:1] != ["developers"]):
        survey = "--survey" if args.command == "install" else "survey"
        if rest[:1] == [survey]:
            import mcs_setup
            return mcs_setup.main(["survey", args.command, *rest[1:]])
        if "--survey" in rest or rest[:1] == ["survey"] or (args.command == "update" and "survey" in rest):
            ap.guidance_error(f"質問票は mcs {args.command} {survey} で開きます。導入・更新用の指定は外してください。")
    if args.command == "install":
        os.execv("/bin/sh", ["/bin/sh", str(REPO / "install.sh"), *rest])

    if args.command == "recover":
        recovery = _JapaneseParser(prog="mcs recover", description="中断した更新を対話形式で復旧します")
        recovery.add_argument("--status", action="store_true", help="状態を JSON で表示する（変更しない）")
        opts = recovery.parse_args(rest)
        import settings_migration_receipt
        if not opts.status and settings_migration_receipt.completion_pending(Path(HOME) / "data"):
            print("更新の後処理を確認できません。記録を削除せず、mcs update status で状態を確認し、管理者に連絡してください。")
            return 2
        tool = Path.home() / ".mcs-recovery" / "mcs_recover.py"
        if not tool.is_file():
            print("復旧ツールが見つかりません。担当者に導入状態の確認を依頼してください。", file=sys.stderr)
            return 1
        import runtime_inspection
        from run_log_install import helper_path, LogInstallError

        try:
            if not opts.status and "\nINTERACTIVE_GUIDE_VERSION = 1\n" not in tool.read_text(encoding="utf-8"):
                print("配備済みの復旧ツールは対話形式に未対応です。担当者にツールの更新を依頼してください。")
                return 1
            plist = Path.home() / "Library/LaunchAgents/org.mcs.recovery.plist"
            installed = runtime_inspection.read_recovery_plist(plist)
            command = installed.get("ProgramArguments")
            python = runtime_inspection.recovery_executable(installed)
            if ("Program" in installed or not isinstance(command, list)
                    or python is None or not os.access(python, os.X_OK)):
                raise ValueError
            wrapped = command[1:2] == ["-I"]
            if (command[7:] if wrapped else command) != [python, str(tool), "--if-stale"]:
                raise ValueError
            if wrapped and (command[5] != str(Path(HOME).resolve() / "data")
                    or command[2] != helper_path(HOME, tool.parent, require_installed=True)):
                raise ValueError
        except (OSError, ValueError, TypeError, AttributeError, ExpatError, LogInstallError):
            print("独立した復旧用の実行環境を確認できません。担当者に復旧ツールの導入状態を確認してもらってください。")
            return 1
        os.execv(python, [python, str(tool),
                             "--status" if opts.status else "--interactive"])
        return 1

    # The bootstrap can start on either installed runtime. Configuration
    # selects the one that owns the jobs, never whichever Python is on PATH.
    # Installer shims pin their actual interpreter, including custom Hermes homes.
    # The shipped guidance also works before a runtime is selected.
    guide = ((args.command == "setup" and rest[:1] in (["guide"], ["survey"]))
             or (args.command == "update" and rest in (["-h"], ["--help"])))
    if not guide and not os.environ.get("MCS_LIFECYCLE_PINNED"):
        try:
            python = mcs_runtime.python_executable(load_config())
        except (ValueError, ProviderSettingsUnreadable):
            python = sys.executable  # doctor must explain an invalid mode
        if os.path.abspath(python) != os.path.abspath(sys.executable):
            if not os.access(python, os.X_OK):
                if args.command != "doctor":
                    print("選択した実行環境のPythonが見つかりません。mcs install で導入してください。",
                          file=sys.stderr)
                    return 1
            else:
                os.execv(python, [python, str(Path(__file__).resolve()),
                                 args.command, *rest])

    match args.command:
        case "jobs":
            import job_cli
            return job_cli.main(rest)
        case "cloud-llm":
            import mcs_setup
            return mcs_setup.main(["cloud-llm", *rest])
        case "diagnostics":
            import sdc_diagnostic_cli
            return sdc_diagnostic_cli.main(rest)
        case "support":
            import sdc_support_cli
            return sdc_support_cli.main(rest)
        case "inventory":
            import sdc_inventory_cli
            return sdc_inventory_cli.main(rest)
        case "telemetry":
            import sdc_telemetry_cli
            return sdc_telemetry_cli.main(rest)
        case "connect" | "connection" | "disconnect" | "rotate-key":
            import sdc_cli
            return sdc_cli.main([args.command, *rest])
        case "settings":
            import settings_cli
            return settings_cli.main(rest)
        case "drug":
            import mcs_drug
            return mcs_drug.main(rest)
        case "setup":
            import mcs_setup
            if rest in (["-h"], ["--help"]):
                return mcs_setup.main(rest)
            # A named setup subcommand runs as given; anything else is init's options.
            # Installed updaters (scripts/mcs_upgrade.py) find api-keys and
            # slack-channels by reading this literal tuple; keep it.
            command = (rest[0] if rest and (rest[0] in ("api-keys", "slack-channels")
                                            or rest[0] in mcs_setup.subcommands())
                       else "init")
            forwarded = rest[1:] if rest and rest[0] == command else rest
            return mcs_setup.main([command, *forwarded])
        case "doctor":
            if rest[:1] == ["pipelines"]:
                import pipeline_doctor
                return pipeline_doctor.main(rest[1:])
            import mcs_setup
            return mcs_setup.main(["doctor", *rest])
        case "update" if rest[:1] == ["developers"]:
            import developer_cli
            return developer_cli.main(rest[1:])
        case "update":
            update = _JapaneseParser(
                prog="mcs update", description="mcs update survey で使う機能を1問ずつ選べます。設定の保存や更新は行いません。\n"
                                               "更新する前に mcs update plan で変更内容を確認できます。")
            update.add_argument("phase", nargs="?", default="guide",
                                choices=("guide", "status", "plan", "apply", "rollback"), metavar="操作",
                                help="guide    対話形式の更新案内（既定）\n"
                                     "survey   更新前の質問票を開く\n"
                                     "status   現在の版と更新履歴をこのMacで確認（JSON出力）\n"
                                     "plan     変更せず更新内容を確認（JSON出力）\n"
                                     "apply    更新を実行\n"
                                     "rollback 元の版に戻す\n"
                                     "developers 画面とチャットから更新を実行できる人を登録")
            update.add_argument("--to", help="更新する版（例: v1.0.23。省略時: GitHubで公開済みの最新の正式版）")
            update.add_argument("--no-fetch", action="store_true", help="版情報の事前取得を省く（Hermesではplan/guide/applyの版照合に通信。単独実行は導入済みupdaterに従う）")
            update.add_argument("--reinstall", action="store_true", help="更新時に必要なソフトと設定も再導入する")
            update.add_argument("--install-arg", action="append", default=[], help="再導入に渡すオプション（例: --install-arg=--no-llm。複数指定可）",
                                choices=("--no-llm", "--no-brew", "--no-plugin",
                                         "--no-recovery"))
            update.add_argument("--accept-homecare-loss", action="store_true",
                                help="rollback で在宅台帳を更新前のコピーに戻し、更新後の操作が失われることを了承する")
            opts = update.parse_args(rest)
            if opts.accept_homecare_loss and opts.phase != "rollback":
                update.guidance_error("--accept-homecare-loss は元の版に戻す操作（rollback）でのみ使えます")
            if opts.to and not release_tag(opts.to):
                update.guidance_error("--to には公開版を指定してください（例: --to v1.0.23）")
            if opts.phase != "apply" and (opts.reinstall or opts.install_arg):
                update.guidance_error("--reinstall と --install-arg は更新の実行（apply）でのみ使えます")
            if opts.phase in ("status", "rollback"):
                if opts.to is not None or opts.no_fetch:
                    update.guidance_error("status と rollback では --to と --no-fetch は指定できません")
                os.execv(sys.executable, [sys.executable, str(REPO / "mcs/ops/mcs_update.py"), opts.phase,
                                          *(["--accept-homecare-loss"] if opts.accept_homecare_loss else [])])
                return 1
            cmd = [sys.executable, str(REPO / "scripts/mcs_upgrade.py"),
                   "--repo", str(REPO)]
            if mcs_runtime.standalone(load_config()):
                cmd.append("--installed-standalone")
            if opts.phase == "plan" or opts.no_fetch:
                cmd.append("--no-fetch")
            cmd.append(opts.phase)
            if opts.to:
                cmd += ["--to", opts.to]
            if opts.reinstall:
                cmd.append("--reinstall")
            cmd += [f"--install-arg={value}" for value in opts.install_arg]
            if opts.phase == "plan":
                try:
                    result = subprocess.run(cmd, capture_output=True, text=True,
                                            timeout=600)
                except subprocess.TimeoutExpired:
                    print("更新内容の確認が時間内に終わりませんでした。接続状況を確認して再実行してください。",
                          file=sys.stderr)
                    return 1
                print(result.stdout, end="")
                print(result.stderr, end="", file=sys.stderr)
                if result.returncode:
                    return result.returncode
                try:
                    report = json.loads(result.stdout)
                    if not isinstance(report, dict):
                        raise ValueError
                except (ValueError, RecursionError):
                    print("更新内容の確認結果を読み取れませんでした（JSON形式ではありません）。更新は実行していません。管理者に確認してください。", file=sys.stderr)
                    return 1
                # A noop route can still carry blockers (interrupted update, corrupt record).
                return 1 if report.get("route") == "blocked" or report.get("blockers") else 0
            os.execv(sys.executable, cmd)
        case _:
            ap.guidance_error("この操作には対応していません。--help で操作名を確認してください")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
