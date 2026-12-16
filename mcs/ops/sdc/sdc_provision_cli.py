"""監視・支援の個別配布を本人確認付きで取り込み、登録後の受領を照合する。"""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
import time

from adapters.sdc import provision
from adapters.sdc.storage import Store
from adapters.sdc.transport import ProvisionTransport, TransportError


_EXPECTED = (
    ('console_origin', '認証済みConsoleのorigin（https://から、末尾/なし）'),
    ('bundle_hash', 'Consoleに表示されたbundle SHA-256（64文字）'),
    ('tenant', '対象のtenant ID'),
    ('installation', '対象のinstallation ID'),
    ('environment', '対象のenvironment'),
    ('enrollment_id', '対象のenrollment ID'),
    ('profile_id', '用途（profile ID は ' + ' / '.join(provision.PROFILES) + '）'),
    ('origin', '対象profileのorigin（https://から、末尾/なし）'),
    ('audience', '対象profileのaudience'),
)


class _Cancelled(Exception):
    pass


def add_arguments(parser, *, operation=None):
    """Add exclusive provision actions to the existing connection entry."""
    setup = operation in (None, "connect")
    inquiry = operation in (None, "connection")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare-provision-root", action="store_true",
                       help="新しい保存先を準備し、管理画面で使う領域IDを保存する" if setup else argparse.SUPPRESS)
    group.add_argument("--import-provision", type=Path, metavar="FILE",
                       help="管理画面から受け取った公開設定ファイルを取り込む" if setup else argparse.SUPPRESS)
    profiles = provision.PROFILES
    group.add_argument("--provision-ack", choices=profiles, metavar="PROFILE",
                       help="監視登録後に配布の受領を中央へ送信する" if inquiry else argparse.SUPPRESS)
    group.add_argument("--provision-status", choices=profiles, metavar="PROFILE",
                       help="中央に配布状態を照会する。PROFILE は " + " / ".join(profiles)
                       if inquiry else argparse.SUPPRESS)
    parser.add_argument("--confirm-human", action="store_true",
                        help="本人が保存・受領または認証情報の変更を確認したときに --reason と併せて指定する")
    parser.add_argument("--reason", help="記録用の理由（秘密や個人情報を含めず、半角英数字や記号で1〜128文字）")


def requested(args):
    return bool(args.prepare_provision_root or args.import_provision or args.provision_ack or args.provision_status)


def _reason_ok(args):
    return (args.confirm_human and isinstance(args.reason, str) and 1 <= len(args.reason) <= 128
            and bool(args.reason.strip()) and all(32 <= ord(c) <= 126 for c in args.reason))


def validate_arguments(parser, args):
    if not requested(args):
        if (args.confirm_human or args.reason is not None) and (
                args.command not in ('connect', 'rotate-key', 'disconnect') or not _reason_ok(args)):
            parser.guidance_error('--confirm-human / --reason は配布操作か connect / rotate-key / disconnect の資格情報変更と一緒に、'
                         '秘密を含まない半角の理由で指定してください')
        return
    command = 'connect' if args.prepare_provision_root or args.import_provision else 'connection'
    if args.command != command or (args.customer and not args.import_provision) or args.state_root is None:
        parser.guidance_error('配布操作は対応する connect / connection と --state-root で指定し、--customer は import 後の登録だけに指定してください')
    if not args.provision_status and not _reason_ok(args):
        parser.guidance_error('保存・受領操作には --confirm-human と秘密を含まない半角の --reason が必要です')
    if args.provision_status and (args.confirm_human or args.reason is not None):
        parser.guidance_error('状態照会は新しい同意を作りません。--confirm-human / --reason は指定しないでください')


def _read_bundle(path):
    """Read one bounded public regular file without following path symlinks."""
    path = Path(path).absolute()
    if '..' in path.parts:
        raise ValueError('SDC_PROVISION_FILE_INVALID')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        child = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            before = os.fstat(child)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 16384:
                raise ValueError('SDC_PROVISION_FILE_INVALID')
            with os.fdopen(child, 'rb', closefd=False) as stream:
                raw = stream.read(16385)
            after = os.fstat(child)
            if len(raw) != before.st_size or len(raw) > 16384 or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('SDC_PROVISION_FILE_INVALID')
            return raw
        finally:
            os.close(child)
    finally:
        os.close(fd)


def _confirmed(prompt):
    if input(prompt + ' 1: 進む / 2: 中止 [2]: ').strip() != '1':
        raise _Cancelled


def _expected():
    print('信頼しているConsoleを自分で開き、対象とhashを確認してください。'
          '次の値は受け取ったファイルから転記せず、Consoleの表示から入力します。秘密・登録コードは入力しません。')
    _confirmed('独立したConsole表示を確認できましたか？')
    expected = {}
    for name, label in _EXPECTED:
        value = input(label + '（空欄で中止）: ').strip()
        if not value:
            raise _Cancelled
        if len(value) > 512 or any(not 32 <= ord(c) <= 126 for c in value):
            raise ValueError('SDC_PROVISION_EXPECTED_INVALID')
        expected[name] = value
    return expected


def _show(value):
    # Core APIs return only their closed, non-secret status/receipt projection.
    print(json.dumps(value, ensure_ascii=True, sort_keys=True))


def _initialize_profile(store, profile):
    from adapters.sdc import restart_client, support_client
    import sdc_support_signatures

    if profile == 'support':
        def initialize():
            support_client.initialize_local_state(store, check_pins=sdc_support_signatures.validate_pins)
    elif profile == 'restart':
        def initialize():
            restart_client.initialize_local_state(store)
    elif profile == 'auto':
        # autoにはconsumer state fileが無い — 初期化はpermitの消費だけ。
        def initialize():
            pass
    else:
        raise ValueError('SDC_PROVISION_UNSUPPORTED')
    provision.initialize_profile(store, profile=profile, now_ms=int(time.time() * 1000), initializer=initialize)


def _check_existing_profile(store, profile):
    from adapters.sdc import restart_client, support_client

    now_ms = int(time.time() * 1000)
    provision.profile_snapshot(store, profile=profile, now_ms=now_ms)
    if profile == 'auto':
        return  # consumer stateを持たないためclient statusは無い
    client = support_client if profile == 'support' else restart_client
    client.status(store, now_ms=now_ms)


def _status_hint(profile):
    return ("STATE_ROOT を配布の取り込み時と同じ保存先の絶対パスに置き換えてください。引用符は残します。\n"
            f"  mcs connection --state-root 'STATE_ROOT' --provision-status {profile}")


def receipt_steps(profile):
    """Explain the optional receipt only after the registration or profile is ready."""
    print("まず中央の配布状態を確認します。")
    print(_status_hint(profile))
    print("対象が一致し、本人が受領を確認した場合だけ、受領を中央へ送ります。")
    print("同じ保存先を指定し、末尾の '' の間に理由を入れてください。秘密や個人情報を含まない半角英数字・記号で1〜128文字です。")
    print(f"  mcs connection --state-root 'STATE_ROOT' --provision-ack {profile} --confirm-human --reason ''")
    if profile in ('support', 'restart'):
        action = 'connect' if profile == 'support' else 'plan-restart'
        print("受領を確認したら、CASE_ID を管理画面で本人が照合した案件のUUIDに置き換え、同じ保存先を指定します。")
        print(f"  mcs support {action} CASE_ID --state-root 'STATE_ROOT'")


def _pending_receipt(profile, result):
    if result.get('state') == 'denied':
        print('照合で拒否または不一致が記録され、受領を確認できません。再送せず、管理画面で対象と期限を確認してください。')
        return
    if result.get('ack_attempts') == 0:
        print('受領は未確認です。この保存先に受領の送信を試みた記録はありません。'
              '初回の送信前に、管理画面で対象と配布状態を照合してください。')
        return
    print('受領をまだ確認できません。再送やIDの作り直しはせず、同じ対象の状態を照会してください。')
    print(_status_hint(profile))


def run(args, *, connect):
    """Execute one explicit operation; registration and service activation stay separate."""
    try:
        if args.prepare_provision_root:
            print('新規導入用の私有領域とroot IDを保存します。既存・復元した領域は使えません。'
                  '過去の導入や復元履歴がないことは導入担当が別に確認してください。')
            _confirmed('新規導入として領域を準備しますか？')
            with Store(args.state_root, create_new=True) as store:
                _show(provision.prepare_root(store, confirm_human=args.confirm_human, reason=args.reason, now_ms=int(time.time() * 1000)))
            print('保存したroot IDを認証済みConsoleで指定し、monitor bundleを発行してください。監視送信はまだ始まりません。')
        elif args.import_provision:
            raw = _read_bundle(args.import_provision)
            expected = _expected()
            with Store(args.state_root) as store:
                plan = provision.prepare_import(store, raw, expected=expected, now_ms=int(time.time() * 1000))
                profile = plan['bundle']['profile_id']
                if args.customer and profile != 'monitor':
                    raise ValueError('SDC_PROVISION_UNSUPPORTED')
                previous = (provision.status(store, now_ms=int(time.time() * 1000), profile=profile)
                            if profile != 'monitor' else None)
                print('ファイルの正規形式・hash・保存先を照合しました。確認した対象:')
                _show(expected)
                _confirmed('この対象の' + profile + '配布を保存しますか？')
                receipt = provision.commit_import(store, plan, confirm_human=args.confirm_human, reason=args.reason, now_ms=int(time.time() * 1000))
                _show(receipt)
                if profile != 'monitor':
                    if previous['local_receipt_id'] is None:
                        _initialize_profile(store, profile)
                        if profile == 'auto':
                            print('自動更新用の配布設定を有効にしました。自動更新には別途、継続的な同意と照合用の公開鍵（pin）の配置が必要です。')
                        else:
                            print('対象profileの空の支援記録を準備しました。診断への同意やサービス操作はまだ開始しません。')
                    else:
                        _check_existing_profile(store, profile)
                        print('保存済みのprofile' + ('' if profile == 'auto' else 'と支援記録') + 'を確認しました。停止状態や同意は作り直しません。')
                    receipt_steps(profile)
                    return 0
                print('配布を保存しました。管理画面で対象と登録コードを確認してから、状態監視の登録に進んでください。')
                print('状態監視の登録が完了した後に、配布の状態を照会し、本人確認のうえで受領を送ります。')
                print('次の登録用途: ' + ('顧客（Keychain保存）' if args.customer else '自社検証。顧客として登録する場合は保留し、--customer を追加して同じ取り込みを再実行してください。'))
                if input('このまま同じ領域で状態監視の登録へ進みますか？ 1: 進む / 2: 保留 [2]: ').strip() == '1':
                    print('接続を完了すると、既存の監視ジョブがある場合はこの領域へ切り替わります。'
                          'この後に表示される監視内容へ別途同意するまで登録は完了しません。')
                    return connect(store)
                print('配布記録は保存済みで、監視登録は保留しました。再開は同じ --import-provision FILE と --state-root で、'
                      'Consoleの独立確認・--confirm-human・--reason を指定して再承認してください。')
        else:
            action = 'ack' if args.provision_ack else 'status'
            with Store(args.state_root) as store:
                if action == 'ack':
                    print('R1登録の成功だけでは配布対象の一致は確定しません。保存済みbundle・現在の端末・中央の配布状態を照合します。')
                    _confirmed('保存済み配布の受領を確認しますか？')
                result = provision.ack_once(store, profile=args.provision_ack or args.provision_status,
                                            transport_factory=ProvisionTransport, clock=time.time, action=action,
                                            confirm_human=args.confirm_human, reason=args.reason)
                _show(result)
                if not result.get('acknowledged'):
                    _pending_receipt(args.provision_ack or args.provision_status, result)
                    return 1
        return 0
    except (_Cancelled, EOFError, KeyboardInterrupt):
        print('操作を中止しました。保存済みの記録は保持します。送信後の結果が不明な場合は同じ対象の状態を照会してください。')
        return 1
    except TimeoutError:
        profile = args.provision_ack or args.provision_status
        if profile in provision.PROFILES:
            print('配布操作が時間内に完了せず、結果は確定していません。'
                  '再送やIDの作り直しはせず、同じ対象の状態を照会してください。', file=sys.stderr)
            print(_status_hint(profile), file=sys.stderr)
        else:
            print('配布操作が時間内に完了しませんでした。保存済み記録を保持し、'
                  'Consoleの対象・期限・私有領域を確認してください。秘密値を共有しないでください。', file=sys.stderr)
        return 1
    except BlockingIOError:
        print('送信処理が終了待ちです。同じ指定で再実行してください。保存済みの配布と同意を保持し、完了は再実行後の結果で確認してください。', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, TransportError):
        print('配布操作を完了できませんでした。保存済み記録を保持し、Consoleの対象・期限・私有領域を確認してください。秘密値を共有しないでください。', file=sys.stderr)
        return 1
