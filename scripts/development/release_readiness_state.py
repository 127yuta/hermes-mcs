"""Versioned local release notebook. Only normalized assessments are written, never source responses."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import release_readiness_git as git

PARTS = ("inventory", "evidence", "acceptance", "production", "publication")
LIMIT = 4 * 1024 * 1024
DEFAULT = Path.home() / ".local/state/hermes-mcs/release-state"


def _encode(value):
    raw = (json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()
    if len(raw) > LIMIT:
        raise ValueError("state_too_large")
    return raw


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate_key")
    return dict(pairs)


def decode(raw):
    def invalid(_):
        raise ValueError("nonfinite")
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=invalid)
    if not isinstance(value, dict):
        raise ValueError("expected_object")
    return value


def directory(root: Path, repo: Path, version: str, *, create=False):
    """State belongs outside every checkout and the live data directory."""
    if not git.VERSION.fullmatch(version):
        raise ValueError("invalid_version")
    if root.is_symlink() or not root.is_absolute() or ".." in root.parts:
        raise ValueError("unsafe_root")
    root = root.resolve()
    if (root.is_relative_to(repo.resolve()) or root.is_relative_to((Path.home() / ".mcs").resolve())
            or any((p / ".git").exists() or p.name == ".git" for p in (root, *root.parents))):
        raise ValueError("state_inside_checkout")
    folder = root / version
    for parent in (root, folder):
        if create:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not parent.exists() and not parent.is_symlink():
            return folder
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("unsafe_directory")
    if (folder / ".git").exists():
        raise ValueError("state_inside_checkout")
    return folder


@contextmanager
def _lock(folder, *, exclusive):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def _read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                or st.st_mode & 0o077 or st.st_size > LIMIT):
            raise ValueError("unsafe_file")
        return stream.read(LIMIT + 1)


def _write(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".release-tmp-", delete=False) as temp:
        try:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def _views(state):
    version, revision = state["version"], state["revision"]
    for key in PARTS:
        yield key + ".json", _encode({"version": version, "revision": revision, key: state[key]})
    lines = [f"# v{version} のリリース状況", "", f"記録 {revision} ・ {state['updated_at']}", ""]
    lines.extend(f"- {key}  {sha or '未確認'}" for key, sha in sorted(state["pins"].items()))
    lines.extend(["", "## 判定", ""])
    lines.extend(f"- {key}  {'確認済み' if value else '未確認または保留'}" for key, value in sorted(state["acceptance"].items()))
    labels = {"no_observations": "観測対象なし（0件）", "not_applicable": "対象外",
              "no_baseline": "比較元なし", "unmeasured": "未観測", "invalid": "記録不備",
              "degraded": "悪化", "incomparable": "比較不能", "scope_changed": "対象範囲の変更"}
    for phase, title in (("after_update", "更新後"), ("after_publish", "公開後")):
        areas = state["production"].get(phase, {}).get("areas", {})
        details = []
        for name, area in sorted(areas.items()):
            flags = [labels[area["status"]]] if area.get("status") in labels else []
            for window, period in (("before", "比較元"), ("after", title)):
                if area.get(window, {}).get("status") == "no_observations":
                    flags.append(period + "は0件")
            if flags:
                details.append(f"- {name}  " + "、".join(flags))
        if details:
            lines.extend(["", f"## {title}の観測条件と注意点", "", *details])
    lines.extend(["", "## 保留・未確認", ""])
    lines.extend(f"- {code}" for code in state["blockers"])
    lines.extend(["", "## 次の確認", ""])
    lines.extend(f"- {code}" for code in state["next"])
    lines.extend(["", "この記録は操作を許可しません。再開時に実際の適用先と公開先を照合してください。", ""])
    yield "report.md", "\n".join(lines).encode()


def _load(folder, name="state.json"):
    raw = _read(folder / name)
    if raw is None:
        if any(folder.iterdir()):
            raise ValueError("state_missing")
        return None
    state = decode(raw)
    checksum = state.pop("checksum")
    if (checksum != hashlib.sha256(_encode(state)).hexdigest() or state["schema"] != 1
            or state["version"] != folder.name or type(state["revision"]) is not int or state["revision"] < 1):
        raise ValueError("corrupt_state")
    return state | {"checksum": checksum}


def archived(folder, revision):
    result = _load(folder, f"revision-{revision:06d}.json")
    if not result or result["revision"] != revision:
        raise ValueError("invalid_revision")
    return result


def _stale(folder, state):
    return [name for name, expected in _views(state) if _read(folder / name) != expected]


def load(folder, *, repair=False):
    """Resume is read-only. Explicit repair restores only derived views after an interruption."""
    if not folder.exists():
        return None, []
    with _lock(folder, exclusive=repair):
        if repair and not (folder / "state.json").exists():
            # Only a failed first write can leave exclusively our temporary files.
            # Never discard an orphaned revision, report, symlink or unrelated file.
            files = list(folder.iterdir())
            if files and all(re.fullmatch(r"\.release-tmp-[a-z0-9_]{8}", p.name) for p in files):
                for path in files:
                    _read(path)
                for path in files:
                    path.unlink()
        state = _load(folder)
        stale = _stale(folder, state) if state else []
        if repair and stale:
            for name, raw in _views(state):
                if name in stale:
                    _write(folder / name, raw)
        return state, stale


def save(folder, snapshot, revision):
    """CAS on revision. Commit the authoritative file first, then rebuild replaceable views."""
    with _lock(folder, exclusive=True):
        prior = _load(folder)
        if revision != (prior["revision"] if prior else 0) or snapshot["version"] != folder.name:
            raise ValueError("stale_revision")
        if prior:
            if _stale(folder, prior):
                raise ValueError("repair_views_first")
            if snapshot["updated_at"] < prior["updated_at"]:
                raise ValueError("clock_moved_backwards")
            archive = folder / f"revision-{revision:06d}.json"
            previous = _read(archive)
            if previous is not None and previous != _encode(prior):
                raise ValueError("conflicting_history")
            if previous is None:
                _write(archive, _encode(prior))
        state = snapshot | {"schema": 1, "revision": revision + 1,
                            "started_at": prior["started_at"] if prior else snapshot["updated_at"],
                            "previous_checksum": prior["checksum"] if prior else None}
        state["checksum"] = hashlib.sha256(_encode(state)).hexdigest()
        views = list(_views(state))
        _write(folder / "state.json", _encode(state))
        for name, raw in views:
            _write(folder / name, raw)
        return state
