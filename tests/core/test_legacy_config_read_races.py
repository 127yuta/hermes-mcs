"""Synthetic interleavings while deciding whether config.json is still legacy."""
from contextlib import contextmanager
import errno
import os
from types import SimpleNamespace

import pytest

import mcs_util


OLD = b'{"synthetic":true}'
INLINE = b'{"provider_settings":{}}'
PENDING = ".provider-settings-pending.json"
AUTHORITY = ".provider-settings-authority.json"
BACKUP = ".provider-settings-backup-synthetic"
STAGE = ".provider-settings-stage-synthetic"
CHANGED = "provider_settings_changed"


@pytest.fixture
def legacy(tmp_path):
    config, data = tmp_path / "config.json", tmp_path / "data"
    config.write_bytes(OLD)
    data.mkdir(mode=0o700)
    return config, data


def _after_read(monkeypatch, number, action):
    original = mcs_util._read_local
    count = 0

    def read(path, limit):
        nonlocal count
        count += 1
        result = original(path, limit)
        if count == number:
            action()
        return result

    monkeypatch.setattr(mcs_util, "_read_local", read)


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("marker", [BACKUP, STAGE, STAGE + "-link"])
@pytest.mark.parametrize("scan_number", [1, 2, 3])
def test_remnant_after_prefix_scan_with_equal_times_or_on_retry(
        legacy, monkeypatch, allow, marker, scan_number):
    config, data = legacy
    original, stat, fstat = mcs_util._provider_artifact_present, os.stat, os.fstat
    before = data.stat()
    scans = []

    def same_tick(info):
        if os.path.samestat(before, info):
            assert (info.st_mode, info.st_uid) == (before.st_mode, before.st_uid)
            return before
        return info

    def scan(fd, *names):
        result = original(fd, *names)
        scans.append(fd)
        if scan_number == 3 and len(scans) == 2:
            # Force a retry for an unrelated update, before adding the remnant.
            (data / "runtime.tmp").touch()
            (data / "runtime.tmp").replace(data / "runtime")
            os.utime(fd, ns=(before.st_atime_ns, before.st_mtime_ns - 1_000_000_000))
        if len(scans) == scan_number:
            if marker == STAGE:
                (data / marker).mkdir()
            elif marker == BACKUP:
                (data / marker).touch()
            else:
                (data / marker).symlink_to("missing")
        return result

    if scan_number < 3:
        monkeypatch.setattr(os, "fstat", lambda fd: same_tick(fstat(fd)))
        monkeypatch.setattr(os, "stat", lambda *a, **kw: same_tick(stat(*a, **kw)))
    monkeypatch.setattr(mcs_util, "_provider_artifact_present", scan)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$"):
        mcs_util._load_config(config, allow_provider_unavailable=allow)
    assert len(scans) == max(2, scan_number)
    assert os.path.lexists(data / marker)


def test_observed_remnant_cannot_disappear_into_a_retry(legacy, monkeypatch):
    config, data = legacy
    original = mcs_util._provider_artifact_present
    scans = []

    def scan(fd, *names):
        scans.append(fd)
        if len(scans) != 2:
            return original(fd, *names)
        before = os.fstat(fd)
        (data / STAGE).mkdir()
        assert original(fd, *names)
        (data / STAGE).rmdir()
        os.utime(fd, ns=(before.st_atime_ns, before.st_mtime_ns - 1_000_000_000))
        return True

    monkeypatch.setattr(mcs_util, "_provider_artifact_present", scan)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$"):
        mcs_util._load_config(config)
    assert len(scans) == 2


@pytest.mark.parametrize("marker", [PENDING, AUTHORITY, "provider_settings"])
@pytest.mark.parametrize("scan_number", [2, 3])
def test_fixed_name_seen_before_body_recheck_survives_rollback(legacy, monkeypatch, marker, scan_number):
    config, data = legacy
    original = os.scandir
    scans, listed = [], []

    @contextmanager
    def scan(fd):
        scans.append(fd)
        attempt = len(scans)
        before = os.fstat(fd)
        if attempt == scan_number:
            entry = data / marker
            if marker == "provider_settings":
                entry.mkdir()
            else:
                entry.touch()
            with original(fd) as items:
                listed.extend(items)
            if entry.is_dir():
                entry.rmdir()
            else:
                entry.unlink()
            yield iter(listed)
        else:
            with original(fd) as items:
                yield items
        if attempt >= 2:
            os.utime(fd, ns=(before.st_atime_ns, before.st_mtime_ns - 1_000_000_000))

    with monkeypatch.context() as observation:
        observation.setattr(os, "scandir", scan)
        with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$") as error:
            mcs_util._load_config(config)
    assert mcs_util.provider_read_interrupted(error.value)
    assert [e.name for e in listed] == [marker] and not (data / marker).exists()
    assert len(scans) == scan_number
    assert mcs_util._load_config(config) == {"synthetic": True}


@pytest.mark.parametrize("temporary", [None, b'{"synthetic":1}', INLINE, OLD + b" ", b"{"])
@pytest.mark.parametrize("route", ["strict", "missing_ok", "state"])
def test_rollback_before_last_probe_never_supplies_the_transient_body(legacy, monkeypatch, temporary, route):
    config, data = legacy
    original = mcs_util._read_local
    saved = data / STAGE
    calls = 0

    def read(path, limit):
        nonlocal calls
        calls += 1
        if calls != 2:
            return original(path, limit)
        (data / PENDING).touch()
        config.rename(saved)
        try:
            if temporary is not None:
                config.write_bytes(temporary)
            return original(path, limit)
        finally:
            saved.replace(config)
            (data / PENDING).unlink()

    monkeypatch.setattr(mcs_util, "_read_local", read)
    if route == "strict":
        with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$") as error:
            mcs_util._load_config(config)
        assert error.value.__cause__ is None and mcs_util.provider_read_interrupted(error.value)
    elif route == "missing_ok":
        assert mcs_util.load_config_checked(config, missing_ok=True) is None
    else:
        assert mcs_util.config_read_state(config) == ({}, "unreadable")
    assert calls == 3 and mcs_util._load_config(config) == {"synthetic": True}


@pytest.mark.parametrize("number", [1, 2])
def test_inline_appearing_after_the_first_probe_is_a_change(legacy, monkeypatch, number):
    config, _ = legacy
    _after_read(monkeypatch, number, lambda: config.write_bytes(INLINE))
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$") as error:
        mcs_util.load_config_marked(config)
    assert error.value.__cause__ is None and mcs_util.provider_read_interrupted(error.value)


@pytest.fixture
def linked_config(tmp_path):
    root = tmp_path / "actual"
    (root / "child").mkdir(parents=True)
    (tmp_path / "link").symlink_to(root / "child")
    (tmp_path / "config.json").write_bytes(b"{}")
    (tmp_path / "data").mkdir()
    (root / "config.json").write_bytes(OLD)
    (root / "data").mkdir()
    return tmp_path / "link" / ".." / "config.json"


def test_compare_the_input_and_its_own_data_after_a_link_and_dotdot(linked_config):
    config = linked_config
    assert mcs_util._load_config(config) == {"synthetic": True}
    (config.parent / "data" / PENDING).touch()
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$"):
        mcs_util._load_config(config)


@pytest.mark.parametrize("relative", [False, True])
def test_stable_inline_only_at_link_target_is_not_an_interrupted_save(linked_config, tmp_path, monkeypatch, relative):
    linked_config.write_bytes(INLINE)
    monkeypatch.chdir(tmp_path)
    path = str(linked_config.relative_to(tmp_path) if relative else linked_config)
    for reader in (mcs_util._load_config, mcs_util.load_config_marked):
        with pytest.raises(mcs_util.ProviderSettingsUnreadable, match="^provider_authority_missing$") as error:
            reader(path)
        assert error.value.__cause__ is None and not mcs_util.provider_read_interrupted(error.value)
    assert mcs_util.load_config_checked(path, missing_ok=True) is None
    assert mcs_util.config_read_state(path) == ({}, "unreadable")


@pytest.mark.parametrize("marker", [PENDING, BACKUP, "inline"])
def test_link_and_dotdot_still_check_the_normalized_parent(linked_config, tmp_path, monkeypatch, marker):
    monkeypatch.chdir(tmp_path)
    path = str(linked_config.relative_to(tmp_path))
    assert mcs_util._load_config(path) == {"synthetic": True}

    def migrate_normalized():
        if marker == "inline":
            (tmp_path / "config.json").write_bytes(INLINE)
        else:
            (tmp_path / "data" / marker).touch()

    _after_read(monkeypatch, 2, migrate_normalized)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$"):
        mcs_util.load_config_marked(path)


@pytest.mark.parametrize("temporary", [None, b'{"synthetic":2}'])
def test_link_and_dotdot_check_the_input_marker_between_body_reads(linked_config, monkeypatch, temporary):
    config = linked_config
    data = config.parent / "data"
    original = mcs_util._read_local
    reads = []

    def read(path, limit):
        if os.fspath(path) != str(config):
            return original(path, limit)
        reads.append(path)
        if len(reads) == 1:
            (data / PENDING).touch()
            config.rename(data / STAGE)
            if temporary is not None:
                config.write_bytes(temporary)
        return original(path, limit)

    monkeypatch.setattr(mcs_util, "_read_local", read)
    assert mcs_util.load_config_checked(config, missing_ok=True) is None
    assert len(reads) == 1
    (data / STAGE).replace(config)
    (data / PENDING).unlink()
    assert mcs_util._load_config(config) == {"synthetic": True}


@pytest.mark.parametrize("entry", ["file", "loop"])
def test_failed_body_open_keeps_original_path_error(legacy, entry):
    config, _ = legacy
    parent = config.parent / entry
    if entry == "file":
        parent.touch()
    else:
        parent.symlink_to(entry)
    path = parent / ".." / "config.json"
    with pytest.raises(OSError) as error:
        mcs_util._load_config(path)
    assert error.value.errno == (errno.ENOTDIR if entry == "file" else errno.ELOOP)
    assert isinstance(mcs_util.load_config_marked(path), mcs_util.UnreadableConfig)


@pytest.mark.parametrize("late", [False, True])
def test_data_reappearance_preserves_the_interruption_classification(legacy, monkeypatch, late):
    config, data = legacy
    data.rmdir()
    if late:
        _after_read(monkeypatch, 3, data.mkdir)
    else:
        original = os.open
        probes = []

        def opening(path, *args, **kwargs):
            try:
                return original(path, *args, **kwargs)
            except FileNotFoundError:
                if path == str(data):
                    probes.append(path)
                    if len(probes) == 2:
                        data.mkdir()
                raise

        monkeypatch.setattr(os, "open", opening)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable) as error:
        mcs_util._load_config(config)
    assert str(error.value.__cause__) == (CHANGED if late else "provider_settings_unreadable")
    assert mcs_util.provider_read_interrupted(error.value) is late


def test_long_input_checks_markers_relative_to_data(legacy, monkeypatch):
    config, data = legacy
    limit = os.pathconf(config, "PC_PATH_MAX")
    path = str(config.parent) + "/." * ((limit - len(os.fsencode(config)) - 1) // 2) + "/config.json"
    assert len(os.fsencode(path)) < limit
    assert len(os.fsencode(os.path.join(os.path.dirname(path), "data", AUTHORITY))) >= limit
    assert mcs_util._load_config(path) == {"synthetic": True}
    _after_read(monkeypatch, 2, (data / PENDING).touch)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$"):
        mcs_util._load_config(path)


def _fail_authority_lstat(monkeypatch, path, code):
    original = os.lstat
    target = os.path.join(os.path.dirname(path), "data", AUTHORITY)
    failures = []

    def lstat(name, *args, **kwargs):
        if name == target:
            failures.append(name)
            raise OSError(code, "synthetic")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return failures


@pytest.mark.parametrize("path", ["link/../config.json", "../config.json"])
@pytest.mark.parametrize("marker", [AUTHORITY, PENDING, "provider_settings", BACKUP, STAGE])
def test_long_relative_marker_checks_the_input_directory(legacy, monkeypatch, path, marker):
    config, data = legacy
    child = config.parent / "child"
    child.mkdir()
    (child / "link").symlink_to(".")
    (child / "config.json").write_bytes(b"{}")
    monkeypatch.chdir(child)
    failures = _fail_authority_lstat(monkeypatch, path, errno.ENAMETOOLONG)
    assert mcs_util.config_read_state(path) == ({"synthetic": True}, "read")
    _after_read(monkeypatch, 2, (data / marker).touch)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match=f"^{CHANGED}$") as error:
        mcs_util.load_config_marked(path)
    assert error.value.__cause__ is None and mcs_util.provider_read_interrupted(error.value)
    assert len(failures) == 2


@pytest.mark.parametrize(("path", "code"), [
    ("config.json", errno.ENAMETOOLONG), ("config.json", errno.EACCES), ("config.json", errno.EIO),
    ("./config.json", errno.EACCES), ("./config.json", errno.EIO),
])
def test_marker_probe_errors_still_hold_the_read(legacy, monkeypatch, path, code):
    config, _ = legacy
    monkeypatch.chdir(config.parent)
    failures = _fail_authority_lstat(monkeypatch, path, code)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable, match="^provider_settings_unreadable$") as error:
        mcs_util.load_config_marked(path)
    cause = error.value.__cause__
    assert isinstance(cause, OSError) and cause.errno == code
    assert not mcs_util.provider_read_interrupted(error.value)
    assert mcs_util.load_config_checked(path, missing_ok=True) is None
    assert mcs_util.config_read_state(path) == ({}, "unreadable")
    assert len(failures) == 3


def test_body_comparison_is_bracketed_by_fixed_probes_on_the_same_fd(legacy, monkeypatch):
    config, data = legacy
    opening, close, scan, stat = os.open, os.close, os.scandir, os.stat
    opened, closed, walks, events = [], [], [], []

    def open_data(path, flags, *args, **kwargs):
        fd = opening(path, flags, *args, **kwargs)
        if path == str(data):
            assert flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW
            opened.append(fd)
        return fd

    def close_data(fd):
        if len(opened) > len(closed) and fd == opened[-1]:
            closed.append(fd)
        close(fd)

    def walk(fd):
        assert fd == opened[-1] and len(closed) == len(opened) - 1
        walks.append(len(opened))
        return scan(fd)

    def check(name, *args, **kwargs):
        if kwargs.get("dir_fd") is not None and len(opened) == 2:
            assert kwargs["dir_fd"] == opened[-1] and kwargs["follow_symlinks"] is False
            events.append(name)
        return stat(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_data)
    monkeypatch.setattr(os, "close", close_data)
    monkeypatch.setattr(os, "scandir", walk)
    monkeypatch.setattr(os, "stat", check)
    _after_read(monkeypatch, 3, lambda: events.append("comparison"))
    assert mcs_util._load_config(config) == {"synthetic": True}
    assert events == [AUTHORITY, PENDING, "provider_settings", "comparison", PENDING, AUTHORITY, "provider_settings"]
    assert walks == [1, 2, 2] and opened == closed


@pytest.mark.parametrize("change", ["replace", "mode", "denied"])
def test_final_directory_and_marker_checks_fail_closed(legacy, monkeypatch, change):
    config, data = legacy
    original = os.stat

    def change_directory():
        if change == "replace":
            data.rename(data.with_name("previous"))
            data.mkdir(mode=0o700)
        elif change == "mode":
            data.chmod(0o755)
        else:
            def denied(name, *args, **kwargs):
                if name == PENDING:
                    raise PermissionError
                return original(name, *args, **kwargs)
            monkeypatch.setattr(os, "stat", denied)

    _after_read(monkeypatch, 3, change_directory)
    with pytest.raises(mcs_util.ProviderSettingsUnreadable) as error:
        mcs_util._load_config(config, allow_provider_unavailable=True)
    if change == "denied":
        assert isinstance(error.value.__cause__, PermissionError)
    else:
        assert str(error.value.__cause__) == CHANGED


@pytest.mark.parametrize(("count", "marker", "failure"), [
    (100000, None, None), (100000, STAGE, CHANGED), (1, AUTHORITY, CHANGED),
    (100001, None, "provider_artifact_scan_limit"), (100001, BACKUP, "provider_artifact_scan_limit"),
    (1, PENDING, "io"),
])
def test_final_scan_keeps_observed_names_and_later_failures(legacy, monkeypatch, count, marker, failure):
    _assert_scan_result(legacy, monkeypatch, 3, count, marker, failure)


@pytest.mark.parametrize(("count", "marker", "failure"), [
    (100000, PENDING, CHANGED), (100001, PENDING, "provider_artifact_scan_limit"),
    (1, AUTHORITY, "io"), (100001, BACKUP, CHANGED),
])
def test_pre_read_scan_stops_at_remnants_only(legacy, monkeypatch, count, marker, failure):
    _assert_scan_result(legacy, monkeypatch, 2, count, marker, failure)


def _assert_scan_result(legacy, monkeypatch, scan_number, count, marker, failure):
    config, _ = legacy
    original = os.scandir
    scans = []

    def entries():
        yield SimpleNamespace(name=marker or "runtime")
        other = SimpleNamespace(name="unrelated")
        for _ in range(count - 1):
            yield other
        if failure == "io":
            raise PermissionError

    @contextmanager
    def scan(fd):
        scans.append(fd)
        if len(scans) == scan_number:
            yield entries()
        else:
            with original(fd) as items:
                yield items

    monkeypatch.setattr(os, "scandir", scan)
    if failure is None:
        assert mcs_util._load_config(config) == {"synthetic": True}
    else:
        with pytest.raises(mcs_util.ProviderSettingsUnreadable) as error:
            mcs_util._load_config(config)
        if failure == "io":
            assert isinstance(error.value.__cause__, PermissionError)
        elif failure == CHANGED:
            assert str(error.value) == CHANGED
        else:
            assert str(error.value.__cause__) == failure
        assert mcs_util.provider_read_interrupted(error.value) == (failure == CHANGED)
    assert len(scans) == scan_number
    with pytest.raises(OSError) as closed:
        os.fstat(scans[-1])
    assert closed.value.errno == errno.EBADF
