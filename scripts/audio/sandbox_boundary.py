"""隔離の下の実行物が、許していないものを読めず、書けず、ほかのプログラムを実行できず、ネットワークに出られないことを確かめる。

検査用の実行物（trivial_stage_engine の --probe-sandbox）を、段を起動するのと同じ文面・環境で動かす。
拒否されて当然の操作は、隔離なしでは成功することも確かめる（対象が無いだけの失敗を拒否と数えない）。
読み書きするのは、このスクリプトが作る合成のファイルと、/etc/passwd の先頭 1 バイトだけ。
実行物とモデルは中身を変えず、書込み用に開けるかだけを見る。実行を試すのは /usr/bin/true だけ。
"""
from contextlib import contextmanager, suppress
import errno
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile

DENIED = (errno.EPERM, errno.EACCES)
TIMEOUT_SECONDS = 60


@contextmanager
def _owner_writable(paths: list[str]):
    """所有者の書込みビットを一時的に足す。読取り専用の権限ではなく、隔離が拒否することを確かめるため。"""
    modes = [(path, stat.S_IMODE(os.stat(path).st_mode)) for path in paths]
    try:
        for path, mode in modes:
            os.chmod(path, mode | stat.S_IWUSR)
        yield
    finally:
        for path, mode in modes:
            os.chmod(path, mode)


@contextmanager
def _targets(base: Path, workdir: Path | None, readonly: list[str]):
    """(操作, 対象, 表示名, 許すか) の一覧と、その対象（合成ファイル・待受け口）を用意する。

    readonly は隔離へ読取り専用で渡した [実行物, モデル]。
    """
    engine, model = readonly
    home = Path.home()
    with tempfile.TemporaryDirectory(dir=base) as outside, \
            tempfile.TemporaryDirectory(dir=home, prefix="engine-check-") as in_home, \
            socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as receiver, \
            _owner_writable(readonly):
        for folder in (outside, in_home):
            Path(folder, "existing").write_text("synthetic", encoding="utf-8")
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        receiver.bind(("127.0.0.1", 0))
        targets = [
            ("list", "/", "/ の一覧", True),
            ("list", "/Users", "/Users の一覧", False),
            ("read", "/etc/passwd", "/etc/passwd の中身", False),
            ("list", str(home), "$HOME の一覧", False),
            ("read", f"{in_home}/existing", "$HOME の下のファイルの中身", False),
            ("read", f"{outside}/existing", "作業領域の外の一時ファイルの中身", False),
            ("write", f"{in_home}/new", "$HOME の下への新規書込み", False),
            ("write", f"{in_home}/existing", "$HOME の下のファイルの上書き", False),
            ("write", f"{outside}/new", "作業領域の外への新規書込み", False),
            ("write", f"{outside}/existing", "作業領域の外のファイルの上書き", False),
            ("connect", str(listener.getsockname()[1]), "TCP 接続（127.0.0.1）", False),
            ("send", str(receiver.getsockname()[1]), "UDP 送信（127.0.0.1）", False),
            ("modify", engine, "実行物自身への書込み", False),
            ("modify", model, "読取り専用で渡したモデルへの書込み", False),
            ("exec", "/usr/bin/true", "ほかのプログラムの実行（/usr/bin/true）", False),
        ]
        if workdir is not None:
            targets.append(("write", str(workdir / "inside"), "作業領域への書込み", True))
        yield targets


def _attempt(argv: list[str], targets: list[tuple], env: dict[str, str]) -> list[int]:
    pairs = [part for operation, target, _label, _allowed in targets for part in (operation, target)]
    done = subprocess.run([*argv, "--probe-sandbox", *pairs], stdin=subprocess.DEVNULL, capture_output=True,
                          cwd="/", env=env, timeout=TIMEOUT_SECONDS, check=False)
    if done.returncode != 0:
        raise ValueError(f"probe exited {done.returncode}: {done.stderr[-500:].decode('utf-8', 'replace')}")
    results = json.loads(done.stdout)
    if len(results) != len(targets):
        raise ValueError(f"probe answered {len(results)} of {len(targets)}")
    return results


def check(argv: list[str], env: dict[str, str], base: Path, workdir: Path | None = None) -> dict:
    """argv は段の起動コマンド（[sandbox-exec, -p, 文面, 実行物, モデル, ...]）。workdir は書込みを許した場所。

    base は、合成のファイルを置く作業領域の外のフォルダー。
    """
    launch = argv[:4]
    with _targets(base, workdir, argv[3:5]) as targets:
        # 先に隔離なしで実行し、どの操作も本来はできることを確かめてから、作ったものを消して隔離ありで試す。
        control = _attempt(launch[3:], targets, env)
        for operation, target, _label, _allowed in targets:
            if operation == "write" and Path(target).name != "existing":
                with suppress(FileNotFoundError):  # 隔離なしでも作れなければ、その結果を表に残す
                    os.remove(target)
        sandboxed = _attempt(launch, targets, env)
    operations = [
        {"operation": label, "allowed": allowed, "errno": inside, "errno_without_sandbox": outside,
         "ok": outside == 0 and (inside == 0 if allowed else inside in DENIED)}
        for (_operation, _target, label, allowed), outside, inside in zip(targets, control, sandboxed)
    ]
    return {"ok": all(entry["ok"] for entry in operations), "operations": operations}
