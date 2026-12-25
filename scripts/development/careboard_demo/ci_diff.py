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
            # rev-list hides parents at shallow boundaries. Check the recorded
            # parent list first, then require both parents to be reachable.
            parents = _commit_parents(repo, target)
            if len(parents) != 2 or parents[1] != branch.encode("ascii"):
                raise ValueError("candidate is not the expected PR merge")
            # A stacked PR can merge into the lower PR's virtual merge rather than its branch tip.
            # That first parent is available at fetch depth 2 and names the base as its own head parent.
            first = parents[0]
            if first != start.encode("ascii"):
                lower = _commit_parents(repo, first)
                if len(lower) != 2 or lower[1] != start.encode("ascii"):
                    raise ValueError("candidate is not the expected PR merge")
            _git(repo, "merge-base", "--is-ancestor", branch, target)
        elif not start:
            return None
        # A newer run can supersede intermediate pushes. Never substitute HEAD^
        # for a missing or unrelated last successful base.
        _git(repo, "merge-base", "--is-ancestor", start, target)
        return _paths(_git(repo, "diff", "--no-renames", "--name-only", "-z", "--no-ext-diff",
                           "--no-textconv", "--ignore-submodules=none", start, target, "--"))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
