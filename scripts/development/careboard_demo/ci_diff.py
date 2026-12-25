"""Read a verified PR merge diff or the cumulative diff since a successful main check."""
import os
from pathlib import Path
import re
import subprocess


def _git(repo, *args):
    # Use only objects in this checkout, even in a partial clone. Ignore inherited
    # repository overrides, replacement objects and user-configured helpers.
    env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(["git", "--git-dir=.git", "-c", "core.hooksPath=/dev/null",
                           "-c", "core.fsmonitor=false", *args], cwd=repo, env=env,
                          capture_output=True, check=True, timeout=60).stdout


def _sha(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{40}", value) else None


def _paths(raw):
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        return None
    names = raw[:-1].decode("utf-8").split("\0")
    return names if all(names) else None


def _commit_parents(repo, commit: str | bytes) -> list[bytes]:
    header = _git(repo, "cat-file", "commit", commit).partition(b"\n\n")[0]
    return [line[7:] for line in header.split(b"\n") if line.startswith(b"parent ")]


def changed_paths(repo: Path, sha: str, *, base: str | None, head: str | None = None) -> list[str] | None:
    """Reject the wrong checkout or PR merge. Missing comparison evidence requests broad checks."""
    target, start = _sha(sha), _sha(base)
    if not target:
        raise ValueError("invalid candidate commit")
    try:
        actual = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").strip()
    except (OSError, subprocess.SubprocessError):
        raise ValueError("cannot verify checked-out commit") from None
    if actual != target.encode("ascii"):
        raise ValueError("checked-out commit does not match candidate")
    try:
        if head is not None:
            branch = _sha(head)
            if not branch or not start:
                raise ValueError("invalid PR parent identifiers")
            # rev-list hides parents at shallow boundaries. Check the recorded parent list first,
            # then require the PR head as the second parent. The event's base.sha can be stale when
            # the base branch moved, while the first parent is the base commit in this exact merge.
            # Compare with that parent, whether it is the current base or a stacked PR's virtual merge.
            parents = _commit_parents(repo, target)
            if len(parents) != 2 or parents[1] != branch.encode("ascii"):
                raise ValueError("candidate is not the expected PR merge")
            comparison = parents[0].decode("ascii")
            _git(repo, "merge-base", "--is-ancestor", branch, target)
        else:
            if not start:
                return None
            comparison = start
            # A newer run can supersede intermediate pushes. Never substitute HEAD^
            # for a missing or unrelated last successful base.
            _git(repo, "merge-base", "--is-ancestor", start, target)
        return _paths(_git(repo, "diff", "--no-renames", "--name-only", "-z", "--no-ext-diff",
                           "--no-textconv", "--ignore-submodules=none", comparison, target, "--"))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
