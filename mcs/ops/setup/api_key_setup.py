"""対話で外部解析のAPIキーを本人専用の環境ファイルへ保存します。"""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import warnings

import mcs_util
import safe_io

KEYS = (("TYPESAFE_API_KEY", "Jev"), ("MCS_ANTHROPIC_API_KEY", "Anthropic"),
        ("MCS_OPENAI_API_KEY", "OpenAI"))

# 提供元が公開している既知の接頭辞。形式は提供元が変え得るため、合わなくても警告だけにとどめる。
KNOWN_PREFIXES = {"MCS_ANTHROPIC_API_KEY": "sk-ant-", "MCS_OPENAI_API_KEY": "sk-"}


def malformed_key(value: str) -> bool:
    """Whether an API key carries whitespace or a control character, which the env file cannot hold."""
    return not value.isprintable() or any(c.isspace() for c in value)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _snapshot(path):
    try:
        raw, info = safe_io.read_regular_nofollow(
            path, mcs_util.DOTENV_MAX_BYTES, lambda: ValueError('env_unreadable'), with_stat=True)
    except FileNotFoundError:
        if os.path.lexists(path):
            raise ValueError('env_unreadable') from None
        return b'', None
    current = os.lstat(path)
    if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1 or len(raw) > mcs_util.DOTENV_MAX_BYTES
            or _identity(current) != _identity(info)):
        raise ValueError('env_unreadable')
    raw.decode('utf-8')
    return raw, (_identity(info), hashlib.sha256(raw).digest())


def _provider_updates(root, updates):
    """A key repair cannot inherit an otherwise dormant permission to send."""
    updates = dict(updates)
    for key, switch in mcs_util.provider_switches().items():
        if key not in updates:
            continue
        enabled = mcs_util.provider_enabled(key, root, require_explicit=True)
        if enabled is None or not updates[key] or malformed_key(updates[key]):
            raise EnvChangedBeforeReplace('env_unreadable')
        if enabled and mcs_util.stored_provider_key_problem(key, root) is not None:
            updates[switch] = 'off'
    return updates


def _merge(raw, updates):
    text = raw.decode('utf-8')
    providers = mcs_util.provider_switches()
    names = updates.keys() & (providers.keys() | set(providers.values()))
    # Only LF and CRLF delimit provider assignments. Never discard a
    # neighbouring credential hidden behind a damaged line separator.
    lines = io.StringIO(text).readlines() if names else text.splitlines(keepends=True)
    remove = set()
    for name in names:
        assignment = re.compile(r'^[ \t\ufeff]*(?:export[ \t]+)?' + re.escape(name) + r'[ \t]*=')
        for line in mcs_util._private_assignments(lines, name, strict=True):
            if not assignment.match(line) or len(line.splitlines()) != 1:
                raise EnvChangedBeforeReplace('env_unreadable')
            remove.add(line)
    other = updates.keys() - names
    kept = [line for line in lines if line not in remove
            and line.split('=', 1)[0].removeprefix('export ') not in other]
    if names and kept and kept[-1].endswith('\r'):
        raise EnvChangedBeforeReplace('env_unreadable')
    if kept and not kept[-1].endswith(('\n', '\r')):
        kept[-1] += '\n'
    for key, value in updates.items():
        encoded = json.dumps(value, ensure_ascii=False) if any(c in value for c in "\"'\\") else value
        kept.append(f'{key}={encoded}\n')
    body = ''.join(kept).encode('utf-8')
    if len(body) > mcs_util.DOTENV_MAX_BYTES:
        raise ValueError('env_too_large')
    return body


class EnvLockError(ValueError):
    pass


class EnvLockBusy(BlockingIOError, EnvLockError):
    """Another writer holds the edit lock; no replacement was attempted."""


class EnvChangedBeforeReplace(ValueError):
    """The reviewed file or its admission conditions changed before replacement."""


@contextmanager
def _env_edit_lock(path):
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise EnvLockError('env_parent_untrusted')
    fd = os.open(str(path) + '.edit.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size
                or _identity(os.stat(str(path) + '.edit.lock', follow_symlinks=False)) != _identity(info)):
            raise EnvLockError('env_lock_invalid')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise EnvLockBusy(exc.errno, 'env_lock_busy') from exc
        if _identity(os.stat(str(path) + '.edit.lock', follow_symlinks=False)) != _identity(info):
            raise EnvLockError('env_lock_changed')
        yield
    finally:
        os.close(fd)


def _parent_identity(path):
    info = path.parent.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('env_parent_untrusted')
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode


def edit_base(path):
    """Keep only the owner and file identities during a human review, never the old values."""
    return _parent_identity(path), _snapshot(path)[1]


def _check_admission(admission):
    if admission is not None:
        try:
            allowed = admission() is True
        except Exception:
            allowed = False
        if not allowed:
            raise ValueError('configuration_changed')


def _save(path, updates, expected, *, parent_identity=None, admission=None):
    def check(*, replaced=False):
        try:
            if parent_identity is not None and _parent_identity(path) != parent_identity:
                raise ValueError('env_parent_changed')
            _check_admission(admission)
        except ValueError as exc:
            if replaced:
                raise
            raise EnvChangedBeforeReplace(*exc.args) from exc

    check()
    with _env_edit_lock(path):
        check()
        raw, base = _snapshot(path)
        if base != expected:
            raise EnvChangedBeforeReplace('env_changed')
        updates = _provider_updates(path.parent, updates)
        body = _merge(raw, updates)
        def write_checked(stream):
            check()
            stream.write(body)
            check()
            if _snapshot(path)[1] != base:
                raise EnvChangedBeforeReplace('env_changed')
        # The edit lock serializes cooperating writers. An external edit after
        # the final snapshot can still be overwritten: atomic_write flushes,
        # fsyncs and chmods the staged file before an unconditional os.replace.
        safe_io.atomic_write(str(path), write_checked, 0o600, binary=True,
                             tmp_prefix='.env.stage-', makedirs=False)
        check(replaced=True)
        saved, _ = _snapshot(path)
        if saved != body or any(mcs_util.stored_provider_key_problem(key, path.parent) is not None
                                or not mcs_util.saved_provider_key_matches(key, path.parent, value)
                                for key, value in updates.items() if key in dict(KEYS)):
            raise ValueError('env_save_unverified')


def _format_warning(key, value):
    """入力されたキーが提供元の既知の形式と合わないときの警告を返します。"""
    if key == 'MCS_OPENAI_API_KEY' and value.startswith('sk-ant-'):
        return 'そのキーはAnthropicの形式（sk-ant-で始まる）です。OpenAIの欄に別の提供元のキーを入力しようとしています。'
    expected = KNOWN_PREFIXES.get(key)
    if expected is not None and value == expected:
        return f'{dict(KEYS)[key]}のキーの先頭部分しか入力されていません。キー全体をコピーしたか確認してください。'
    if expected is not None and not value.startswith(expected):
        label = dict(KEYS)[key]
        return (f'そのキーは{label}の既知の形式（{expected}で始まる）と合いません。'
                'キーの提供元と転写を確認してください。')
    return None


def _choose(prompt, default='2'):
    while True:
        answer = input(prompt).strip()
        if answer in ('', '1', '2', '0'):
            return answer or default
        print('1、2、0 のいずれかを入力してください。')


def is_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def run(root=None, *, admission=None):
    """非表示入力でAPIキーを選択し、既存の認証情報を保護して保存します。"""
    if not is_terminal():
        print('APIキーの設定は本人の端末で mcs setup api-keys を実行してください。')
        return 2
    root = Path(mcs_util.HOME if root is None else root)
    path = root / '.env'
    saving = False
    try:
        _check_admission(admission)
        parent_identity, base = edit_base(path)
        print('外部解析のAPIキーを設定します。キーは表示されず、このMCSの本人専用 .env に保存します。')
        print('有効な場合、Jev・Anthropic・OpenAIへ投稿や患者の文脈が送られ、費用が発生することがあります。対象範囲と上限は設定で確認してください。')
        print('意味解析の判定先と動作モードがどちらも未指定の場合、Jevキーを登録すると次の処理から判定先がこのMacからJevに変わります。')
        print('送信範囲や費用上限などの条件を満たすと、未処理のまま残っている過去の投稿や要約もAnthropicまたはOpenAIに送られることがあります。')
        updates = {}
        for key, label in KEYS:
            problem = mcs_util.stored_provider_key_problem(key, root)
            status = '登録済み' if problem is None else '未登録' if problem in ('env_file_missing', 'key_missing') else '確認が必要'
            if problem and mcs_util.provider_enabled(key, root, require_explicit=True) is True:
                status += '（登録後は送信オフ）'
            elif mcs_util.provider_enabled(key, root) is False:
                status += '（送信オフ。キーを変更しても再開しません）'
            print(f'{label}: {status}\n  1) 入力・変更する\n  2) 現在のまま（推奨）\n  0) 中止する')
            choice = _choose('選択 [2]: ')
            if choice == '0':
                print('APIキーの変更は保存していません。')
                return 0
            if choice == '1':
                while True:
                    with warnings.catch_warnings():
                        warnings.simplefilter('error', getpass.GetPassWarning)
                        value = getpass.getpass(f'{label}のAPIキー（非表示、Ctrl+Cで中止）: ')
                    if not value or malformed_key(value):
                        print('空欄や空白・制御文字は使えません。もう一度入力してください。')
                        continue
                    warning = _format_warning(key, value)
                    if warning is not None:
                        print(warning)
                        print('  1) もう一度入力する\n  2) このまま使う\n  0) 中止する')
                        choice = _choose('選択 [1]: ', default='1')
                        if choice == '0':
                            print('APIキーの変更は保存していません。')
                            return 0
                        if choice == '1':
                            continue
                    updates[key] = value
                    break
        if not updates:
            print('APIキーは変更していません。')
            return 0
        print('選んだAPIキーを保存します。既存のその他の認証情報は保持します。')
        if _choose('1) 保存する  2) 保存しない（推奨）  0) 中止 [2]: ') != '1':
            print('APIキーの変更は保存していません。')
            return 0
        saving = True
        _save(path, updates, base, parent_identity=parent_identity, admission=admission)
    except (KeyboardInterrupt, EOFError):
        print('\nAPIキーの保存結果を確認できません。既存の認証情報の状態を確認してください。'
              if saving else '\nAPIキーの変更は保存していません。')
        return 130
    except (OSError, ValueError, UnicodeError, getpass.GetPassWarning) as error:
        if str(error) == 'configuration_changed' and (not saving or isinstance(error, EnvChangedBeforeReplace)):
            print('APIキーは保存していません。この操作を始めた後に設定が変更されました。現在の設定を確認して再実行してください。')
        elif isinstance(error, EnvChangedBeforeReplace) and str(error) == 'env_unreadable':
            print('APIキーは保存していません。既存の.envのキーと送信設定の行を確認してください。')
        elif saving:
            print('APIキーの保存結果を確認できません。本人専用の保存先と現在の設定を確認してください。')
        elif isinstance(error, getpass.GetPassWarning):
            print('APIキーは保存していません。この端末では入力を非表示にできません。本人の端末で mcs setup api-keys を実行してください。')
        elif isinstance(error, UnicodeError):
            print('APIキーは保存していません。既存の.envをUTF-8の文字として読み取れません。.envの内容を確認してください。')
        else:
            print('APIキーは保存していません。既存の.envが本人だけ読み書きできる通常のファイル（権限0600）か、'
                  '保存先と現在の設定を確認してください。')
        return 1
    print('選んだAPIキーを保存しました。サービスの利用条件と設定を確認してください。')
    return 0
