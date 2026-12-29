"""release_auto_locks の実lock取得を合成Store/flockで検証。

実MCS・実config・実dataには触れない。control/monitor rootはtmp_path配下の
合成Store、U/Rはtmp data dir、Cは注入fake。実flock semanticsを使う。
"""
import os
from contextlib import contextmanager

import pytest

import release_auto_locks as locks
import writer_lock
import adapters.sdc.storage as storage
from adapters.sdc.storage import Store


@pytest.fixture
def roots(tmp_path):
    control = tmp_path / 'control'
    monitor = tmp_path / 'monitor'
    data = tmp_path / 'data'
    with Store(control, create=True) as store:
        # Q inodeはmigrationが一度だけ作る — testでは同じ手順で事前作成
        store.install_runtime_entry_lock()
    with Store(monitor, create=True):
        pass
    return {'control': control, 'monitor': monitor, 'data': data}


def _native(roots, **kwargs):
    return locks.NativeLocks(
        control_root=str(roots['control']),
        monitor_root=str(roots['monitor']),
        data_dir=str(roots['data']), **kwargs)


def test_full_set_acquires_and_releases(roots):
    native = _native(roots, edit_lock=lambda: _fake_edit())
    with native.acquire_locks(locks.LOCK_ORDER):
        pass
    # 解放後は再取得できる(残存fd無し)
    with native.acquire_locks(('O',)):
        pass


def test_names_are_acquired_in_dag_order(roots, monkeypatch):
    import fcntl

    paths = {
        'G': roots['control'] / 'release-entry.lock',
        'U': roots['data'] / 'update.lock',
        'Q': roots['control'] / 'runtime-entry.lock',
        'R': roots['data'] / 'run.lock',
        'A': roots['control'] / 'release-authority.lock',
        'M': roots['monitor'] / 'tick.lock',
        'O': roots['control'] / 'release-owner.lock',
    }
    acquired = []
    released = []
    edit_events = []

    def assert_unlocked(path, *, allow_missing=False):
        try:
            file = path.open('r+b')
        except FileNotFoundError:
            if allow_missing:
                return
            raise
        with file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def assert_exclusive(path):
        # 別の記述子から共有取得もできないことを確かめる。
        with path.open('rb') as file:
            with pytest.raises(BlockingIOError):
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)

    @contextmanager
    def edit():
        edit_events.append(tuple(acquired))
        yield
        edit_events.append(tuple(released))

    native = _native(roots, edit_lock=edit)
    real_acquire = native._acquire

    @contextmanager
    def observe(name, control, monitor):
        path = paths.get(name)
        if path is not None:
            assert_unlocked(path, allow_missing=True)
        with real_acquire(name, control, monitor) as handle:
            if path is not None:
                assert_exclusive(path)
            acquired.append(name)
            yield handle
            if path is not None:
                assert_exclusive(path)
        if path is not None:
            assert_unlocked(path)
        released.append(name)

    monkeypatch.setattr(native, '_acquire', observe)
    # 実装の順序が変わっても検出できるよう、仕様の取得順を固定する。
    expected = list('GUQRCAMO')
    with native.acquire_locks(tuple(expected[::-1])):
        assert acquired == expected
        assert released == []
        for path in paths.values():
            assert_exclusive(path)
    # C の入場と正常退出がそれぞれ正しい位置で1回ずつあったことを確認する。
    assert edit_events == [tuple('GUQR'), tuple('OMA')]
    assert released == expected[::-1]


def test_unknown_lock_name_rejected(roots):
    native = _native(roots, edit_lock=lambda: _fake_edit())
    with pytest.raises(locks.LockAcquireError) as error:
        with native.acquire_locks(('G', 'Z')):
            pass
    assert error.value.code.startswith('LOCK_UNKNOWN')


def test_monitor_root_required_for_m(roots):
    native = locks.NativeLocks(
        control_root=str(roots['control']), monitor_root=None,
        data_dir=str(roots['data']), edit_lock=lambda: _fake_edit())
    with pytest.raises(locks.LockAcquireError) as error:
        with native.acquire_locks(('M',)):
            pass
    assert error.value.code == 'LOCK_UNAVAILABLE:M'


def test_unavailable_monitor_does_not_open_control_store(roots, monkeypatch):
    opened = []
    real_store = storage.Store

    def counting_store(root):
        opened.append(root)
        return real_store(root)

    monkeypatch.setattr(storage, 'Store', counting_store)
    native = locks.NativeLocks(
        control_root=str(roots['control']), monitor_root=None,
        data_dir=str(roots['data']), edit_lock=lambda: _fake_edit())
    with pytest.raises(locks.LockAcquireError) as error:
        with native.acquire_locks(('G', 'M')):
            pass
    assert error.value.code == 'LOCK_UNAVAILABLE:M'
    assert opened == []


def test_u_contention_releases_partial(roots):
    held = writer_lock.acquire_run_lock(
        os.path.join(str(roots['data']), 'update.lock'))
    assert held is not None
    native = _native(roots, edit_lock=lambda: _fake_edit())
    try:
        with pytest.raises(locks.LockAcquireError) as error:
            with native.acquire_locks(('G', 'U', 'Q')):
                pass
        assert error.value.code == 'LOCK_BUSY:U'
        # GはU失敗時に逆順解放済み — Gのみ再取得できる
        with native.acquire_locks(('G',)):
            pass
    finally:
        os.close(held)


def test_q_exclusive_blocks_second(roots):
    native = _native(roots, edit_lock=lambda: _fake_edit())
    with native.q_exclusive():
        with pytest.raises(Exception):
            with native.q_exclusive():
                pass
    # 解放後は再取得できる
    with native.q_exclusive():
        pass


def test_c_contention_releases_prior_locks(roots):
    @contextmanager
    def busy_edit():
        raise locks.LockAcquireError('LOCK_BUSY:C')
        yield

    native = _native(roots, edit_lock=lambda: busy_edit())
    with pytest.raises(locks.LockAcquireError) as error:
        with native.acquire_locks(('G', 'U', 'Q', 'R', 'C')):
            pass
    assert error.value.code == 'LOCK_BUSY:C'
    # 先行するG/U/Q/Rは全て解放済み — フルセット再取得が通る
    with _native(roots, edit_lock=lambda: _fake_edit()).acquire_locks(
            ('G', 'U', 'Q', 'R', 'C', 'A', 'M', 'O')):
        pass


def _fake_edit():
    @contextmanager
    def edit():
        yield 0
    return edit()
