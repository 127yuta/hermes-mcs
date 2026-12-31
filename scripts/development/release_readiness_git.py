"""Read fixed Git objects for release checks without checking them out or running their code."""
from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
import subprocess

SHA = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
_MAX_BLOB = 16 * 1024 * 1024
_MAX_TOTAL = 96 * 1024 * 1024


def _run(repo, *args, data=b"", allow_no=False):
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        proc = subprocess.run(["/usr/bin/git", "--literal-pathspecs", "-c", "core.fsmonitor=false",
                               "-c", "protocol.allow=never", "-c", "core.hooksPath=/dev/null",
                               "-C", str(repo), *args], input=data, capture_output=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("git_unavailable") from None
    if allow_no and proc.returncode == 1:
        return None
    if proc.returncode:
        raise ValueError("git_unverified")
    return proc.stdout


def _sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("invalid_sha")
    return value


def commit(repo: Path, ref: str) -> str:
    if not (isinstance(ref, str) and ref.startswith("refs/tags/v") and VERSION.fullmatch(ref[11:])):
        _sha(ref)
    oid = _sha(_run(repo, "rev-parse", "--verify", ref + "^{commit}").decode().strip())
    if SHA.fullmatch(ref) and oid != ref:
        raise ValueError("not_a_commit")
    return oid


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return _run(repo, "merge-base", "--is-ancestor", _sha(older), _sha(newer), allow_no=True) is not None


def parents(repo: Path, sha: str) -> tuple[str, ...]:
    """Read the recorded parent order, including at a shallow history boundary."""
    header = _run(repo, "cat-file", "commit", _sha(sha)).partition(b"\n\n")[0]
    return tuple(_sha(line[7:].decode("ascii")) for line in header.split(b"\n") if line.startswith(b"parent "))


def changed(repo: Path, older: str, newer: str) -> set[str]:
    raw = _run(repo, "diff", "--name-only", "--no-ext-diff", "--no-textconv", "--no-renames",
               "-z", _sha(older), _sha(newer), "--")
    return set(raw.decode().split("\0")) - {""}


def pull_references(repo: Path, older: str, newer: str) -> tuple[set[int], set[int]]:
    """Separate explicit GitHub merges from ambiguous subject suffixes. Keep no commit text."""
    subjects = _run(repo, "log", "--no-patch", "--format=%s", _sha(older) + ".." + _sha(newer), "--")
    pattern = rb"(?:^Merge pull request #([1-9][0-9]{0,9})\b|\(#([1-9][0-9]{0,9})\)$)"
    merges, suffixes = set(), set()
    for match in re.finditer(pattern, subjects, re.M):
        if match[1]:
            merges.add(int(match[1]))
        else:
            suffixes.add(int(match[2]))
    return merges, suffixes


def pull_numbers(repo: Path, older: str, newer: str) -> set[int]:
    """Without GitHub type evidence all merge and squash candidates are required."""
    merges, suffixes = pull_references(repo, older, newer)
    return merges | suffixes


@lru_cache(maxsize=6)
def tree(repo: Path, sha: str) -> dict[str, tuple[str, str, int]]:
    """Map repository-relative names to mode, object id and length. Keep non-files visible."""
    result = {}
    for row in _run(repo, "ls-tree", "-rlz", _sha(sha)).split(b"\0"):
        if not row:
            continue
        metadata, path = row.split(b"\t", 1)
        mode, kind, oid, size = metadata.decode("ascii").split()
        result[path.decode()] = (mode, _sha(oid), int(size) if kind == "blob" else -1)
    return result


def files(repo: Path, sha: str, prefix: str = "") -> set[str]:
    return {name for name, (mode, _, _) in tree(repo, sha).items()
            if name.startswith(prefix) and mode in ("100644", "100755")}


def blobs(repo: Path, sha: str, paths: Iterable[str]) -> dict[str, bytes]:
    entries = tree(repo, sha)
    wanted = {}
    total = 0
    for name in paths:
        if name not in entries:
            raise ValueError("missing_file")
        mode, oid, length = entries[name]
        total += length
        if mode not in ("100644", "100755") or not 0 <= length <= _MAX_BLOB or total > _MAX_TOTAL:
            raise ValueError("invalid_file")
        wanted[name] = (oid, length)
    data = "".join(oid + "\n" for oid, _ in wanted.values()).encode()
    stream = BytesIO(_run(repo, "cat-file", "--batch", data=data))
    result = {}
    for name, (oid, length) in wanted.items():
        if stream.readline() != f"{oid} blob {length}\n".encode():
            raise ValueError("unexpected_blob")
        result[name] = stream.read(length)
        if stream.read(1) != b"\n":
            raise ValueError("incomplete_blob")
    return result


def blob(repo: Path, sha: str, path: str) -> bytes:
    return blobs(repo, sha, [path])[path]


def commit_prefix(repo: Path, prefix: str) -> str:
    if not isinstance(prefix, str) or not re.fullmatch("[0-9a-f]{7,40}", prefix):
        raise ValueError("invalid_prefix")
    matches = _run(repo, "rev-parse", "--disambiguate=" + prefix).decode().splitlines()
    if len(matches) != 1 or not matches[0].startswith(prefix):
        raise ValueError("ambiguous_prefix")
    return commit(repo, _sha(matches[0]))
