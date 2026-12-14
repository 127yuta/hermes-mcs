#!/usr/bin/env python3
"""Consolidate a machine's local git state with the remote: report, sync, clean up.

Agents and the owner create a worktree and a branch for every task, and the
merged ones pile up: local branches whose content is already in main,
worktrees of merged pull requests, remote branches nobody deleted, and a
local ``main`` that drifts behind ``origin/main`` or silently collects
unpushed work. This script is the machine-side half of the consolidation
workflow in docs/development/GITHUB_WORKFLOW.md. It never merges pull
requests and never changes what any checkout is on; it fetches, reads,
fast-forwards the local ``main`` ref when that is a pure fast-forward, and
removes worktrees and branches whose content is already contained in
``origin/main``.

Usage:
    python3 scripts/development/consolidate_local.py              # report only (dry run)
    python3 scripts/development/consolidate_local.py --apply      # perform the safe actions
    python3 scripts/development/consolidate_local.py --repo PATH  # repository root (default: cwd)

Safety rules, which --apply never overrides:

- A worktree is removed only when it has no uncommitted changes, its branch
  tip is contained in ``origin/main``, and no open pull request uses that
  branch. ``git worktree remove`` itself also refuses a dirty worktree.
- A local branch is deleted only with ``git branch -d`` (git's own merged
  check) and only when its tip is contained in ``origin/main``. ``main``,
  ``release/*`` and ``group/*`` are never candidates, and neither is any
  branch a worktree is on (git refuses those as well).
- A remote branch is deleted only when its pull request is merged — never
  merely closed — and its tip is contained in ``origin/main``. Without a
  usable `gh` CLI, remote branches are only reported.
- The local ``main`` ref is advanced only when it is strictly behind
  ``origin/main`` (a pure fast-forward of the ref; no checkout is touched)
  and no worktree has ``main`` checked out — advancing the ref under a
  checkout would leave its tree and index stale with diffs that reverse
  the upstream changes. A diverged or ahead ``main`` is reported with its
  unique commits and left alone: unpushed local work is a finding, never
  something to reset away.
- Nothing here checks out, switches, resets --hard, or force-pushes.
- Planning and applying are separate, and another seat may push or commit
  in between. ``--apply`` therefore re-verifies every invariant against the
  repository as it is at that moment — containment, cleanliness, the exact
  ``main`` tip, the exact remote tip after a fresh fetch — and skips any
  action whose state moved, instead of acting on the stale plan.

Branches with commits that are not contained in ``origin/main`` are reported
as loose local work with their commit subjects, whether or not a worktree
holds them, so a seat can push them and open a pull request instead of
leaving them invisible on one machine.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

PROTECTED_EXACT = {"main", "master"}
PROTECTED_PREFIXES = ("release/", "group/")


# Repo-selecting variables must never leak into child git processes: an
# inherited GIT_DIR or GIT_WORK_TREE silently re-points every invocation at
# a different repository regardless of the cwd we pass.
_GIT_ENV_STRIP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                  "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")


def clean_env():
    env = dict(os.environ)
    for key in _GIT_ENV_STRIP:
        env.pop(key, None)
    return env


def run(repo, args):
    """Command in the repository; stdout on success, empty string on any failure."""
    try:
        proc = subprocess.run(args, cwd=repo, capture_output=True, text=True, env=clean_env())
    except OSError:
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def git(repo, *args):
    return run(repo, ["git", *args])


def probe(repo, *args):
    """stdout on success, None on any failure — for checks that must fail closed."""
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, env=clean_env())
    return proc.stdout if proc.returncode == 0 else None


def worktree_state(repo, path):
    """(dirty, ignored, unknown): unknown is True when the probes themselves fail."""
    if not os.path.isdir(path):
        return False, False, False
    status = probe(repo, "-C", path, "status", "--porcelain")
    clean = probe(repo, "-C", path, "clean", "-ndX")
    if status is None or clean is None:
        return False, False, True
    return bool(status.strip()), bool(clean.strip()), False


def is_ancestor(repo, tip, base):
    """True when every commit of tip is already in base."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", tip, base], env=clean_env(),
                          cwd=repo, capture_output=True).returncode == 0


def fetch(repo):
    git(repo, "fetch", "origin", "--prune")


def worktrees(repo):
    """(path, branch) per worktree; branch is empty for a detached checkout.

    The first porcelain entry is the main checkout, which `git worktree remove`
    can never remove; it is marked so it never becomes a removal candidate.
    """
    entries, current = [], {}
    for line in git(repo, "worktree", "list", "--porcelain").splitlines() + [""]:
        if line.startswith("worktree "):
            current = {"path": line[len("worktree "):], "branch": ""}
        elif line.startswith("branch "):
            current["branch"] = line[len("branch "):].removeprefix("refs/heads/")
        elif not line.strip() and current:
            entries.append(current)
            current = {}
    if entries:
        entries[0]["main_checkout"] = True
    return entries


def refs(repo, namespace):
    """short name -> tip sha for each ref under refs/<namespace>."""
    out = git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", f"refs/{namespace}/")
    return {parts[0]: parts[1] for line in out.splitlines() if (parts := line.split())}


PR_LIST_LIMIT = 1000


def unique_subjects(repo, tip, base="origin/main", limit=5):
    return git(repo, "log", f"{base}..{tip}", "--format=%h %s").splitlines()[:limit]


def gh_repo_coordinates(repo):
    """Lowercased (owner, name) of the origin remote; ``None`` when it is not a GitHub remote."""
    url = git(repo, "remote", "get-url", "origin").strip()
    m = re.match(r"(?:git@github\.com:|https://(?:[^/@]+@)?github\.com/|ssh://git@github\.com/)([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return None
    return m.group(1).lower(), m.group(2).lower()


def canonical_remote_repo(repo, owner, name):
    """(canonical, parent, source) of a GitHub repository, lowercased; ``(None, None, None)`` when unknown.

    ``parent`` is the direct fork parent and ``source`` the root of the fork
    network — pull requests can be opened from origin branches against any of
    them, so the inventory needs both.

    Repositories can be renamed while the local remote keeps the old URL. The
    API follows the rename and answers with the current coordinates, so rows
    gh returns (always current) stay comparable. Any failure reads as unknown:
    attribution is then impossible and the caller treats the inventory as
    unavailable rather than as unprotected.
    """
    out = run(repo, ["gh", "api", f"repos/{owner}/{name}", "--jq",
                     '.full_name + " " + (.parent.full_name // "") + " " + (.source.full_name // "")'])
    parts = out.strip().lower().split()
    if not parts or "/" not in parts[0]:
        return None, None, None
    def _at(index):
        return parts[index] if len(parts) > index and "/" in parts[index] else None
    return parts[0], _at(1), _at(2)


def _pr_rows(repo, extra_args):
    """Raw gh pull request rows for one inventory query; ``None`` on any failure."""
    out = run(repo, ["gh", "pr", "list", "--state", "all", "--limit", str(PR_LIST_LIMIT),
                     "--json", "headRefName,state,number,createdAt,headRepository,headRepositoryOwner",
                     *extra_args])
    if not out.strip():
        return None
    try:
        rows = json.loads(out)
    except (json.JSONDecodeError, TypeError):
        return None
    if type(rows) is not list:
        return None
    required = ("headRefName", "state", "number", "createdAt", "headRepository", "headRepositoryOwner")
    if any(type(pr) is not dict or any(key not in pr for key in required)
           or type(pr["headRepository"]) not in (dict, type(None)) for pr in rows):
        # a shape gh did not document cannot be attributed safely
        return None
    if len(rows) >= PR_LIST_LIMIT:
        # hitting the cap means unlisted pull requests may exist; treat the
        # inventory as unknown rather than as "no open PRs"
        return None
    return rows


def pr_states(repo):
    """branch -> 'OPEN'/'MERGED'/'CLOSED' via gh; ``None`` when gh cannot answer.

    A missing or unauthenticated gh must not read as "no open PRs": the caller
    then skips every deletion the PR state protects. Deletions target branches
    that live in ``origin``, so only pull requests whose head repository *is*
    origin count either way. Attribution compares each row's head
    coordinates (``nameWithOwner``, rebuilt from owner and name on gh
    versions that do not expose it) against origin's current coordinates
    resolved through the API, which follows renames — a stale remote URL
    must not silently drop open protection. Rows gh cannot shape at all
    make the whole inventory unknown rather than unprotected.

    The inventory never relies on gh's default resolution (which ``gh repo
    set-default`` can point at the fork itself, hiding the parent's listings):
    rows come explicitly from origin's own repository — covering pull
    requests filed inside it — plus the fork's parent when one exists,
    covering pull requests opened from origin branches against it. A failure
    of either means pull requests may exist that nothing counted — unknown.

    An open pull request always protects its branch. Otherwise the newest
    pull request decides: reusing a branch name after a merge must not let
    the old MERGED row license deletion when the latest pull request was
    closed unmerged.
    """
    coords = gh_repo_coordinates(repo)
    if coords is None:
        return None
    canonical, parent, source = canonical_remote_repo(repo, *coords)
    if canonical is None:
        return None
    # The inventory does not depend on gh's default resolution at all: rows
    # come from origin's own repository (pull requests filed inside it) plus
    # the parent when origin is a fork (pull requests opened from origin
    # branches against the parent). Either one failing means pull requests
    # may exist that nothing counted — unknown.
    repos_to_query = {canonical} | {r for r in (parent, source) if r}
    rows = []
    for target in sorted(repos_to_query):
        found = _pr_rows(repo, ["--repo", target])
        if found is None:
            return None
        rows += found
    if not rows:
        return {}
    per_branch = {}
    for pr in rows:
        head_repo = pr["headRepository"]
        if head_repo is None:
            # the head repository itself is gone; the row cannot protect
            # a branch that lives in origin
            continue
        coords = head_repo.get("nameWithOwner")
        if not coords:
            # gh builds before nameWithOwner was exposed only carry the bare
            # name; the owner object then completes the coordinates
            owner, name = pr.get("headRepositoryOwner"), head_repo.get("name")
            if type(owner) is dict and owner.get("login") and name:
                coords = f"{owner['login']}/{name}"
        if not coords:
            # a row we cannot attribute at all means the inventory cannot be
            # trusted to surface this branch's protection
            return None
        if coords.lower() != canonical:
            continue
        per_branch.setdefault(pr["headRefName"], []).append(pr)
    states = {}
    for branch, prs in per_branch.items():
        if any(pr["state"] == "OPEN" for pr in prs):
            states[branch] = "OPEN"
        else:
            newest = max(prs, key=lambda pr: (pr.get("createdAt") or "", pr.get("number") or 0))
            states[branch] = newest["state"]
    return states


def protected_branch(branch):
    return branch in PROTECTED_EXACT or branch.startswith(PROTECTED_PREFIXES)


def plan(repo):
    """Inspect the repository; return findings and the actions that are safe."""
    fetch(repo)
    base = "origin/main"
    if not git(repo, "rev-parse", "--verify", base):
        return None
    branches = refs(repo, "heads")
    remotes = {name.removeprefix("origin/"): tip
               for name, tip in refs(repo, "remotes").items()
               if name.startswith("origin/") and name != "origin/HEAD"}
    trees = worktrees(repo)
    prs = pr_states(repo)
    prs_unknown = prs is None
    if prs_unknown:
        prs = {}
    on_worktree = {t["branch"] for t in trees if t["branch"]}

    report = {"main": {"state": "missing"}, "worktree_removals": [], "branch_deletions": [],
              "remote_deletions": [], "loose": [], "kept": []}
    if prs_unknown:
        report["kept"].append("gh で PR の状態を確認できないため、削除は行わない")

    if branches.get("main"):
        main_covers_base = is_ancestor(repo, base, "main")
        base_covers_main = is_ancestor(repo, "main", base)
        if main_covers_base and base_covers_main:
            report["main"] = {"state": "in-sync"}
        elif base_covers_main:
            if "main" in on_worktree:
                report["main"] = {"state": "behind",
                                  "kept": "main をチェックアウト中の worktree があるため同期しない"}
            else:
                report["main"] = {"state": "behind", "action": "fast-forward",
                                  "tip": branches["main"]}
        elif main_covers_base:
            report["main"] = {"state": "ahead", "unique": unique_subjects(repo, "main")}
        else:
            report["main"] = {"state": "diverged", "unique": unique_subjects(repo, "main")}

    for tree in trees:
        branch, path = tree["branch"], tree["path"]
        if not branch or protected_branch(branch) or branch not in branches:
            continue
        if tree.get("main_checkout"):
            continue
        if "/.t3/" in path:
            report["kept"].append(f"{path}: セッション管理の worktree（T3 が片付ける）")
            continue
        dirty, ignored, unknown = worktree_state(repo, path)
        if unknown:
            report["kept"].append(f"{path}: 状態の確認に失敗（壊れた worktree の可能性。手で確かめる）")
        elif dirty:
            report["kept"].append(f"{path}: 未コミットの変更あり")
        elif ignored:
            report["kept"].append(f"{path}: ignore 対象のファイルあり（中身を確認して手で片付ける）")
        elif prs_unknown or prs.get(branch) == "OPEN":
            if not prs_unknown:
                report["kept"].append(f"{path}: open PR のブランチ")
        elif is_ancestor(repo, branches[branch], base):
            report["worktree_removals"].append({"path": path, "branch": branch})

    for branch, tip in sorted(branches.items()):
        if protected_branch(branch):
            continue
        deletion_safe = not prs_unknown and prs.get(branch) != "OPEN"
        if is_ancestor(repo, tip, base):
            if deletion_safe and branch != "main" and branch not in on_worktree:
                report["branch_deletions"].append({"branch": branch, "tip": tip[:9]})
        else:
            if prs_unknown:
                note = "PR 状態の確認に失敗"
            else:
                note = {"OPEN": "open PR あり", "MERGED": "PR はマージ済みだが差分あり"}.get(
                    prs.get(branch), "PR なし")
            where = "worktree あり" if branch in on_worktree else "worktree なし"
            report["loose"].append({"branch": branch, "note": f"{note}・{where}",
                                    "commits": unique_subjects(repo, tip)})

    removed_wt = {item["branch"] for item in report["worktree_removals"]}
    planned = {item["branch"] for item in report["branch_deletions"]}
    for branch, tip in sorted(branches.items()):
        if (branch in on_worktree and branch in removed_wt and branch not in planned
                and branch != "main" and not protected_branch(branch) and not prs_unknown
                and prs.get(branch) != "OPEN" and is_ancestor(repo, tip, base)):
            report["branch_deletions"].append({"branch": branch, "tip": tip[:9],
                                               "after_worktree_removal": True})

    for branch, tip in sorted(remotes.items()):
        if protected_branch(branch) or branch == "main":
            continue
        if not prs_unknown and prs.get(branch) == "MERGED" and is_ancestor(repo, tip, base):
            report["remote_deletions"].append({"branch": branch})
    return report


def apply_plan(repo, report):
    """Perform only the actions whose preconditions still hold; return what happened.

    The plan is minutes old by the time it is applied, and another seat may have
    pushed or committed meanwhile. Every action re-verifies its invariant against
    the repository as it is now — never against the plan alone — and is skipped
    when the state moved.
    """
    done = []
    base = "origin/main"
    # The plan's PR snapshot is stale by the time deletions run: a pull
    # request opened after planning must still protect its branch. Re-read
    # the states here; when gh cannot answer, every deletion is skipped
    # fail-closed (the main fast-forward deletes nothing and still runs).
    prs_now = pr_states(repo)
    prs_unanswered = prs_now is None
    if prs_unanswered:
        prs_now = {}

    def pr_guard(branch):
        if prs_unanswered:
            return "PR 状態を確認できない"
        if prs_now.get(branch) == "OPEN":
            return "計画後に open PR あり"
        return None

    for item in report["worktree_removals"]:
        guard = pr_guard(item["branch"])
        if guard:
            done.append(f"worktree skipped ({guard}): {item['path']}")
            continue
        tip = git(repo, "rev-parse", "--verify", f"refs/heads/{item['branch']}").strip()
        head = git(repo, "-C", item["path"], "rev-parse", "HEAD").strip() if os.path.isdir(item["path"]) else ""
        checked = git(repo, "-C", item["path"], "branch", "--show-current").strip() if os.path.isdir(item["path"]) else ""
        dirty, ignored, unknown = worktree_state(repo, item["path"])
        # The checkout must still be the planned branch at its tip: a detached or advanced
        # HEAD may hold unpushed commits the branch tip knows nothing about, and a checkout
        # that moved to another branch (even at the same SHA, even a protected one) is not
        # the worktree the plan vouched for.
        if unknown or not tip or head != tip or checked != item["branch"] \
                or not is_ancestor(repo, tip, base) or dirty or ignored:
            done.append(f"worktree skipped (state moved or unknown): {item['path']}")
            continue
        proc = subprocess.run(["git", "worktree", "remove", item["path"]], cwd=repo,
                              capture_output=True, text=True, env=clean_env())
        done.append(f"worktree removed: {item['path']}" if proc.returncode == 0
                    else f"worktree removal refused: {item['path']} ({proc.stderr.strip()[:80]})")
    if report["main"].get("action") == "fast-forward":
        current = git(repo, "rev-parse", "--verify", "refs/heads/main").strip()
        checked_out = any(t["branch"] == "main" for t in worktrees(repo))
        if checked_out:
            done.append("main skipped: チェックアウト中の worktree がある")
        elif current != report["main"].get("tip"):
            done.append("main skipped: 計画後に main が動いた（未 push の commit を外さない）")
        elif not is_ancestor(repo, "main", base) or is_ancestor(repo, base, "main"):
            done.append("main skipped: 純粋な fast-forward でなくなった")
        else:
            proc = subprocess.run(["git", "update-ref", "refs/heads/main", "origin/main", current],
                                  cwd=repo, capture_output=True, text=True, env=clean_env())
            if proc.returncode == 0:
                done.append("main fast-forwarded to origin/main")
            else:
                done.append("main skipped: 確認と更新の間に main が動いた")
    occupied = {t["branch"] for t in worktrees(repo) if t["branch"]}
    candidates = list(report["branch_deletions"])
    for item in candidates:
        guard = pr_guard(item["branch"])
        if guard:
            done.append(f"branch skipped ({guard}): {item['branch']}")
            continue
        tip = git(repo, "rev-parse", "--verify", f"refs/heads/{item['branch']}").strip()
        if not tip or not is_ancestor(repo, tip, base):
            done.append(f"branch skipped (state moved): {item['branch']}")
            continue
        if item["branch"] in occupied:
            done.append(f"branch kept (worktree に残存): {item['branch']}")
            continue
        proc = subprocess.run(["git", "branch", "-d", item["branch"]], cwd=repo,
                              capture_output=True, text=True, env=clean_env())
        done.append(f"branch deleted: {item['branch']}" if proc.returncode == 0
                    else f"branch kept (git refused): {item['branch']}")
    # Verification happened against refs fetched from origin's fetch URL,
    # but ``git push origin`` uses the push URL — a divergent pushurl would
    # delete branches in a repository nothing verified.
    push_urls = git(repo, "remote", "get-url", "--push", "--all", "origin").splitlines()
    fetch_url = git(repo, "remote", "get-url", "origin").strip()
    push_matches_fetch = bool(fetch_url) and push_urls == [fetch_url]
    for item in report["remote_deletions"]:
        if not push_matches_fetch:
            done.append(f"remote skipped (push 先が fetch 先と違う): {item['branch']}")
            continue
        guard = pr_guard(item["branch"])
        if guard:
            done.append(f"remote skipped ({guard}): {item['branch']}")
            continue
        git(repo, "fetch", "origin", f"+refs/heads/{item['branch']}:refs/remotes/origin/{item['branch']}")
        tip = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{item['branch']}").strip()
        if not tip or not is_ancestor(repo, tip, base):
            done.append(f"remote skipped (main にない commit あり): {item['branch']}")
            continue
        lease = f"--force-with-lease=refs/heads/{item['branch']}:{tip}"
        proc = subprocess.run(["git", "push", "origin", "--delete", item["branch"], lease],
                              cwd=repo, capture_output=True, text=True, env=clean_env())
        done.append(f"remote deleted: {item['branch']}" if proc.returncode == 0
                    else f"remote kept (push refused): {item['branch']}")
    return done


def print_report(report, applied):
    main = report["main"]
    print(f"main: {main.get('state', '?')}")
    if main.get("kept"):
        print(f"  kept: {main['kept']}")
    for line in main.get("unique", []):
        print(f"  ローカルのみ: {line}")
    for item in report["worktree_removals"]:
        print(f"remove worktree: {item['path']} ({item['branch']})")
    for item in report["branch_deletions"]:
        suffix = "（worktree の削除後）" if item.get("after_worktree_removal") else ""
        print(f"delete branch: {item['branch']} ({item['tip']}){suffix}")
    for item in report["remote_deletions"]:
        print(f"delete remote: {item['branch']}")
    for item in report["loose"]:
        print(f"loose: {item['branch']} — {item['note']}")
        for commit in item["commits"]:
            print(f"  {commit}")
    for line in report["kept"]:
        print(f"kept: {line}")
    for line in applied:
        print(f"done: {line}")
    pending = (report["worktree_removals"] or report["branch_deletions"]
               or report["remote_deletions"] or main.get("action"))
    if not applied and pending:
        print("dry run: 実行は --apply")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="perform the safe actions")
    parser.add_argument("--repo", default=".", help="repository root")
    args = parser.parse_args()
    repo = os.path.abspath(args.repo)
    if not git(repo, "rev-parse", "--git-dir"):
        print("not a git repository", file=sys.stderr)
        return 2
    # Refuse paths inside another repository: with the child's ceiling
    # variables stripped, discovery walks upward as far as it can, and every
    # operation would then consolidate a repository nobody pointed at.
    # strip() would also eat a trailing whitespace that is part of the path
    # itself; only the terminating newline is git's framing
    top = git(repo, "rev-parse", "--show-toplevel").rstrip("\n")
    if not top or os.path.realpath(top) != os.path.realpath(repo):
        print("not the top-level of its repository", file=sys.stderr)
        return 2
    report = plan(repo)
    if report is None:
        print("origin/main is required", file=sys.stderr)
        return 2
    applied = apply_plan(repo, report) if args.apply else []
    print_report(report, applied)
    return 0


if __name__ == "__main__":
    sys.exit(main())
