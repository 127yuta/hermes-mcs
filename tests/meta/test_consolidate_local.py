"""Tests for scripts/development/consolidate_local.py, on real temporary git repositories."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "development"))
import consolidate_local  # noqa: E402

# the real function, captured before the autouse fixture swaps in the stub
_REAL_PR_STATES = consolidate_local.pr_states



def _git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _commit(repo, name, content):
    (Path(repo) / name).write_text(content)
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", f"add {name}")


@pytest.fixture(autouse=True)
def _no_real_gh(monkeypatch):
    """pr_states is stubbed everywhere; tests that need values override it."""
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {})


@pytest.fixture()
def repo(tmp_path):
    """A clone of a bare origin, with main and a merged/unmerged branch layout."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)],
                   capture_output=True, check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "--initial-branch=main", str(seed)], capture_output=True, check=True)
    _git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "root")
    _git(seed, "branch", "-M", "main")
    _git(seed, "push", "-q", str(origin), "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], capture_output=True, check=True)
    _git(clone, "config", "user.name", "t")
    _git(clone, "config", "user.email", "t@t")
    return clone


def _branch(repo, name, with_unique_commit):
    _git(repo, "branch", name)
    if with_unique_commit:
        _git(repo, "checkout", "-q", name)
        _commit(repo, f"{name.replace('/', '_')}.txt", "x")
        _git(repo, "checkout", "-q", "main")


def test_merged_branch_is_a_deletion_candidate(repo):
    _branch(repo, "done-work", with_unique_commit=False)
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "done-work" for d in report["branch_deletions"])


def test_branch_with_unique_commits_is_loose_never_deleted(repo):
    _branch(repo, "wip-work", with_unique_commit=True)
    report = consolidate_local.plan(str(repo))
    assert not any(d["branch"] == "wip-work" for d in report["branch_deletions"])
    assert any(loose["branch"] == "wip-work" for loose in report["loose"])


def test_release_and_group_prefixes_are_protected(repo):
    _git(repo, "branch", "release/9.9")
    report = consolidate_local.plan(str(repo))
    assert not any(d["branch"] == "release/9.9" for d in report["branch_deletions"])


def test_main_behind_is_a_fast_forward_action(repo):
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "newer.txt", "x")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "update-ref", "refs/heads/main", "origin/main~1")
    _git(repo, "checkout", "-q", "--detach")
    report = consolidate_local.plan(str(repo))
    assert report["main"]["action"] == "fast-forward"


def test_fast_forward_is_not_planned_while_main_is_checked_out(repo):
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "newer.txt", "x")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "update-ref", "refs/heads/main", "origin/main~1")
    report = consolidate_local.plan(str(repo))
    assert "action" not in report["main"]
    assert "チェックアウト中" in report["main"]["kept"]


def test_apply_skips_fast_forward_when_main_moved_after_plan(repo):
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "newer.txt", "x")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "update-ref", "refs/heads/main", "origin/main~1")
    _git(repo, "checkout", "-q", "--detach")
    report = consolidate_local.plan(str(repo))
    _git(repo, "checkout", "-q", "-b", "side", "main")
    _commit(repo, "side.txt", "x")
    _git(repo, "branch", "-f", "main", "side")
    _git(repo, "checkout", "-q", "--detach")
    _git(repo, "branch", "-D", "side")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line for line in done)
    assert _git(repo, "rev-parse", "main") != _git(repo, "rev-parse", "origin/main")


def test_apply_skips_remote_deletion_when_remote_moved(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"merged-pr": "MERGED"})
    _git(repo, "checkout", "-q", "-b", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "merged-pr")
    _git(repo, "branch", "-D", "merged-pr")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "merged-pr" for d in report["remote_deletions"])
    _git(repo, "checkout", "-q", "-b", "merged-pr", "origin/main")
    _commit(repo, "late.txt", "x")
    _git(repo, "push", "-q", "origin", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-D", "merged-pr")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line for line in done)
    assert _git(repo, "ls-remote", "--heads", "origin", "merged-pr")


def test_main_ahead_reports_unique_commits(repo):
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "local-only.txt", "x")
    report = consolidate_local.plan(str(repo))
    assert report["main"]["state"] == "ahead"
    assert any("local-only" in line or "add local-only.txt" in line for line in report["main"]["unique"])
    assert "action" not in report["main"]


def test_fast_forward_apply_advances_only_the_ref(repo, tmp_path):
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "newer.txt", "x")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "update-ref", "refs/heads/main", "origin/main~1")
    _git(repo, "checkout", "-q", "--detach")
    report = consolidate_local.plan(str(repo))
    consolidate_local.apply_plan(str(repo), report)
    assert _git(repo, "rev-parse", "main") == _git(repo, "rev-parse", "origin/main")


def test_apply_deletes_only_contained_branches(repo):
    _branch(repo, "done-work", with_unique_commit=False)
    _branch(repo, "wip-work", with_unique_commit=True)
    report = consolidate_local.plan(str(repo))
    consolidate_local.apply_plan(str(repo), report)
    branches = consolidate_local.refs(str(repo), "heads")
    assert "done-work" not in branches
    assert "wip-work" in branches


def test_remote_branches_are_report_only_without_gh(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: None)
    _git(repo, "checkout", "-q", "-b", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "merged-pr")
    report = consolidate_local.plan(str(repo))
    assert not report["remote_deletions"]


def test_unknown_pr_state_blocks_every_branch_deletion(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: None)
    _git(repo, "checkout", "-q", "-b", "merged-x")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert not report["branch_deletions"]
    assert any("PR の状態を確認できない" in line for line in report["kept"])


def _pr_row(branch, state, number, owner="octo", repo="hermes-mcs", created="2026-01-01T00:00:00Z"):
    return {"headRefName": branch, "state": state, "number": number, "createdAt": created,
            "headRepository": {"name": repo, "nameWithOwner": f"{owner}/{repo}"},
            "headRepositoryOwner": {"login": owner}}


def _as_github(monkeypatch, owner="octo", repo="hermes-mcs"):
    monkeypatch.setattr(consolidate_local, "gh_repo_coordinates",
                        lambda repo_: (owner, repo))
    monkeypatch.setattr(consolidate_local, "canonical_remote_repo",
                        lambda repo_, owner_, name_: (f"{owner}/{repo}", "upstream/hermes-mcs", "upstream/hermes-mcs"))


def test_pr_list_at_cap_is_treated_as_unknown(repo, monkeypatch):
    _as_github(monkeypatch)
    rows = [_pr_row(f"br-{i}", "CLOSED", i) for i in range(consolidate_local.PR_LIST_LIMIT)]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) is None


def test_pr_list_under_cap_is_used(repo, monkeypatch):
    _as_github(monkeypatch)
    rows = [_pr_row("feature-x", "OPEN", 1)]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {"feature-x": "OPEN"}


def test_open_pr_branch_is_not_deleted_even_when_contained(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"open-pr": "OPEN"})
    _git(repo, "checkout", "-q", "-b", "open-pr")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert not any(d["branch"] == "open-pr" for d in report["branch_deletions"])
    consolidate_local.apply_plan(str(repo), report)
    assert "open-pr" in consolidate_local.refs(str(repo), "heads")


def test_worktree_detached_at_the_same_sha_is_kept(repo):
    wt = Path(repo).parent / "wt-detached-same"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "detached-same")
    report = consolidate_local.plan(str(repo))
    assert any(item["branch"] == "detached-same" for item in report["worktree_removals"])
    _git(repo, "-C", str(wt), "checkout", "-q", "--detach")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line for line in done)
    assert wt.exists()
    _git(repo, "worktree", "remove", "--force", str(wt))


def test_worktree_switched_to_another_branch_at_same_sha_is_kept(repo):
    wt = Path(repo).parent / "wt-switched"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "switch-me")
    report = consolidate_local.plan(str(repo))
    assert any(item["branch"] == "switch-me" for item in report["worktree_removals"])
    _git(repo, "branch", "other-branch", "switch-me")
    _git(repo, "-C", str(wt), "checkout", "-q", "other-branch")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line for line in done)
    assert wt.exists()
    _git(repo, "worktree", "remove", "--force", str(wt))


def test_open_pr_branch_with_unique_commits_is_inventoried_not_deleted(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"open-pr": "OPEN"})
    _git(repo, "checkout", "-q", "-b", "open-pr")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "review feedback")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert not any(d["branch"] == "open-pr" for d in report["branch_deletions"])
    loose = [item for item in report["loose"] if item["branch"] == "open-pr"]
    assert loose and "open PR あり" in loose[0]["note"]
    assert any("review feedback" in c for c in loose[0]["commits"])


def test_unknown_pr_state_still_inventories_unmerged_work(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: None)
    _git(repo, "checkout", "-q", "-b", "wip-x")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "half done")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert not report["branch_deletions"]
    loose = [item for item in report["loose"] if item["branch"] == "wip-x"]
    assert loose and "確認に失敗" in loose[0]["note"]


def test_worktree_removal_is_skipped_when_its_head_moved(repo):
    wt = Path(repo).parent / "wt-moved"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "moved-wt")
    report = consolidate_local.plan(str(repo))
    assert any(item["branch"] == "moved-wt" for item in report["worktree_removals"])
    _git(repo, "-C", str(wt), "checkout", "-q", "--detach")
    _git(repo, "-C", str(wt), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "unpushed")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line for line in done)
    assert wt.exists()


def test_merged_pr_remote_branch_is_deleted(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"merged-pr": "MERGED"})
    _git(repo, "checkout", "-q", "-b", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "merged-pr")
    _git(repo, "branch", "-D", "merged-pr")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "merged-pr" for d in report["remote_deletions"])
    consolidate_local.apply_plan(str(repo), report)
    assert not _git(repo, "ls-remote", "--heads", "origin", "merged-pr")


def test_session_worktrees_are_never_removed(repo):
    wt = Path(repo).parent / ".t3" / "worktrees" / "x"
    wt.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "t3/session")
    _git(repo, "-C", str(wt), "checkout", "-q", "t3/session")
    report = consolidate_local.plan(str(repo))
    assert not any(item["path"] == str(wt) for item in report["worktree_removals"])
    assert any("セッション管理" in line for line in report["kept"])


def test_clean_merged_worktree_is_removed(repo):
    wt = Path(repo).parent / "wt-merged"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "merged-wt")
    report = consolidate_local.plan(str(repo))
    assert any(item["branch"] == "merged-wt" for item in report["worktree_removals"])
    consolidate_local.apply_plan(str(repo), consolidate_local.plan(str(repo)))
    assert not wt.exists() or not (wt / ".git").exists()


def test_cascade_branch_deletion_is_visible_in_the_plan(repo):
    wt = Path(repo).parent / "wt-cascade"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "cascade-wt")
    report = consolidate_local.plan(str(repo))
    cascade = [d for d in report["branch_deletions"] if d["branch"] == "cascade-wt"]
    assert cascade and cascade[0].get("after_worktree_removal")


def test_worktree_removal_frees_its_branch_in_the_same_run(repo):
    wt = Path(repo).parent / "wt-freed"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "freed-wt")
    consolidate_local.apply_plan(str(repo), consolidate_local.plan(str(repo)))
    assert "freed-wt" not in consolidate_local.refs(str(repo), "heads")


def test_worktree_with_ignored_files_is_kept(repo):
    (Path(repo) / ".gitignore").write_text(".venv/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "ignore venv")
    _git(repo, "push", "-q", "origin", "main")
    wt = Path(repo).parent / "wt-ignored"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "ignored-wt")
    (wt / ".venv").mkdir()
    (wt / ".venv" / "pyvenv.cfg").write_text("x")
    report = consolidate_local.plan(str(repo))
    assert not any(item["branch"] == "ignored-wt" for item in report["worktree_removals"])
    assert any("ignore 対象" in line for line in report["kept"])


def test_worktree_with_failed_probe_is_kept(repo):
    wt = Path(repo).parent / "wt-broken"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "broken-wt")
    (wt / ".git").unlink()
    report = consolidate_local.plan(str(repo))
    assert not any(item["branch"] == "broken-wt" for item in report["worktree_removals"])
    assert any("確認に失敗" in line for line in report["kept"])


def test_main_checkout_is_never_a_removal_candidate(repo):
    _git(repo, "checkout", "-q", "-b", "merged-in-main")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--ff-only", "merged-in-main")
    _git(repo, "checkout", "-q", "merged-in-main")
    report = consolidate_local.plan(str(repo))
    assert not report["worktree_removals"]


def test_dirty_worktree_is_kept(repo):
    wt = Path(repo).parent / "wt-dirty"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "dirty-wt")
    (wt / "dirty.txt").write_text("uncommitted")
    report = consolidate_local.plan(str(repo))
    assert not any(item["branch"] == "dirty-wt" for item in report["worktree_removals"])
    assert any("未コミット" in line for line in report["kept"])



def test_rows_from_other_repositories_are_dropped(repo, monkeypatch):
    _as_github(monkeypatch)
    rows = [_pr_row("feature-x", "OPEN", 1, owner="someone-else")]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {}


def test_fork_pr_headed_in_origin_still_protects(repo, monkeypatch):
    # gh の既定先が upstream、origin が自分の fork でも、送り元が origin の
    # open PR は保護しなければならない（isCrossRepository は関係ない）
    _as_github(monkeypatch, owner="alice", repo="hermes-mcs")
    rows = [_pr_row("fix-feed", "OPEN", 1, owner="alice", repo="hermes-mcs")]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "OPEN"}


def test_unidentifiable_origin_reads_as_unknown(repo, monkeypatch):
    # テスト fixture の origin はローカルパスで GitHub リモートに見えない
    rows = [_pr_row("feature-x", "OPEN", 1)]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) is None


def test_open_state_wins_over_merged_regardless_of_order(repo, monkeypatch):
    _as_github(monkeypatch)
    for rows in (
        [_pr_row("br", "MERGED", 1), _pr_row("br", "OPEN", 2)],
        [_pr_row("br", "OPEN", 2), _pr_row("br", "MERGED", 1)],
    ):
        monkeypatch.setattr(consolidate_local, "run", lambda repo, argv, rows=rows: json.dumps(rows))
        assert _REAL_PR_STATES(str(repo)) == {"br": "OPEN"}


def test_apply_skips_branch_deletion_when_pr_opened_after_plan(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {})
    _git(repo, "checkout", "-q", "-b", "late-pr")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "late-pr" for d in report["branch_deletions"])
    # the pull request is opened between planning and applying
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"late-pr": "OPEN"})
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line and "late-pr" in line for line in done)
    assert "late-pr" in consolidate_local.refs(str(repo), "heads")


def test_apply_skips_every_deletion_when_gh_cannot_answer(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {})
    _git(repo, "checkout", "-q", "-b", "doomed")
    _git(repo, "checkout", "-q", "main")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "doomed" for d in report["branch_deletions"])
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: None)
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("skipped" in line and "doomed" in line for line in done)
    assert "doomed" in consolidate_local.refs(str(repo), "heads")


def test_newer_closed_beats_older_merged(repo, monkeypatch):
    _as_github(monkeypatch)
    for rows in (
        [_pr_row("br", "MERGED", 100, created="2026-01-01T00:00:00Z"),
         _pr_row("br", "CLOSED", 120, created="2026-02-01T00:00:00Z")],
        [_pr_row("br", "CLOSED", 120, created="2026-02-01T00:00:00Z"),
         _pr_row("br", "MERGED", 100, created="2026-01-01T00:00:00Z")],
    ):
        monkeypatch.setattr(consolidate_local, "run", lambda repo, argv, rows=rows: json.dumps(rows))
        assert _REAL_PR_STATES(str(repo)) == {"br": "CLOSED"}


def test_closed_unmerged_reuse_does_not_license_remote_deletion(repo, monkeypatch):
    # マージ済み PR #100 のあと同じ名前を再利用し、PR #120 を未マージで閉じた
    # ブランチは、先端が main に含まれていてもリモート削除の対象にしない
    monkeypatch.setattr(consolidate_local, "pr_states",
                        lambda repo: {"fix-feed": "CLOSED"})
    _git(repo, "push", "-q", "origin", "main:refs/heads/fix-feed")
    report = consolidate_local.plan(str(repo))
    assert not any(d["branch"] == "fix-feed" for d in report["remote_deletions"])


def test_open_wins_even_when_older(repo, monkeypatch):
    # open は番号に関係なく常に保護する（古い open + 新しい merged でも）
    _as_github(monkeypatch)
    rows = [_pr_row("br", "OPEN", 100), _pr_row("br", "MERGED", 120)]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {"br": "OPEN"}


def test_userinfo_github_url_is_parsed(repo):
    _git(repo, "remote", "set-url", "origin", "https://alice@github.com/octo/hermes-mcs.git")
    assert consolidate_local.gh_repo_coordinates(str(repo)) == ("octo", "hermes-mcs")


def test_rename_keeps_open_protection(repo, monkeypatch):
    # remote URL は改名前のまま、API は現在の名前を返し、行も現在の名前を持つ
    monkeypatch.setattr(consolidate_local, "gh_repo_coordinates",
                        lambda repo_: ("octo", "old-name"))
    monkeypatch.setattr(consolidate_local, "canonical_remote_repo",
                        lambda repo_, owner_, name_: ("octo/new-name", None, None))
    rows = [_pr_row("fix-feed", "OPEN", 1, owner="octo", repo="new-name")]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "OPEN"}


def test_fork_internal_pull_requests_are_inventoried(repo, monkeypatch):
    # upstream の一覧には出ない fork 内部の PR も、origin への問合せで拾う。
    # upstream 側に同名の古い MERGED 行があっても、新しい CLOSED が勝つ
    _as_github(monkeypatch)
    upstream_rows = [_pr_row("fix-feed", "MERGED", 100, created="2026-01-01T00:00:00Z")]
    origin_rows = [_pr_row("fix-feed", "CLOSED", 5, created="2026-02-01T00:00:00Z")]

    def fake_run(repo, argv):
        if "upstream/hermes-mcs" in argv:
            return json.dumps(upstream_rows)
        return json.dumps(origin_rows)

    monkeypatch.setattr(consolidate_local, "run", fake_run)
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "CLOSED"}


def test_failed_origin_listing_reads_as_unknown(repo, monkeypatch):
    # 片方の問合せが失敗したら網羅できないので unknown（削除は全て止まる）
    _as_github(monkeypatch)

    def fake_run(repo, argv):
        if "octo/hermes-mcs" in argv:
            return ""
        return json.dumps([_pr_row("fix-feed", "CLOSED", 1)])

    monkeypatch.setattr(consolidate_local, "run", fake_run)
    assert _REAL_PR_STATES(str(repo)) is None


def test_rows_without_name_with_owner_fall_back_to_owner_and_name(repo, monkeypatch):
    # nameWithOwner を返さない gh 版でも open PR の保護が効く
    _as_github(monkeypatch)
    rows = [{"headRefName": "fix-feed", "state": "OPEN", "number": 1,
             "createdAt": "2026-01-01T00:00:00Z",
             "headRepository": {"name": "hermes-mcs"},
             "headRepositoryOwner": {"login": "octo"}}]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "OPEN"}


def test_unshapeable_rows_read_as_unknown(repo, monkeypatch):
    # 帰属を組み立てられない行がある台帳は信用できないので unknown
    _as_github(monkeypatch)
    rows = [{"headRefName": "fix-feed", "state": "OPEN", "number": 1,
             "createdAt": "2026-01-01T00:00:00Z",
             "headRepository": {}, "headRepositoryOwner": None}]
    monkeypatch.setattr(consolidate_local, "run", lambda repo, argv: json.dumps(rows))
    assert _REAL_PR_STATES(str(repo)) is None


def test_inherited_git_dir_does_not_leak_into_git_calls(repo, monkeypatch):
    # GIT_DIR を継いだ環境で起動されても、子の git は対象 repo を正しく見る
    monkeypatch.setenv("GIT_DIR", "/nonexistent-bogus-git-dir")
    monkeypatch.setenv("GIT_WORK_TREE", "/nonexistent-bogus-tree")
    assert consolidate_local.git(str(repo), "rev-parse", "--verify", "refs/heads/main").strip()
    assert "GIT_DIR" not in consolidate_local.clean_env()
    assert "GIT_WORK_TREE" not in consolidate_local.clean_env()


def test_parent_inventory_protects_open_pull_request(repo, monkeypatch):
    # fork 内部の一覧には出ず、親への PR としてだけ存在する open PR も保護する
    _as_github(monkeypatch)
    parent_rows = [_pr_row("fix-feed", "OPEN", 7)]
    origin_rows = []

    def fake_run(repo, argv):
        if "upstream/hermes-mcs" in argv:
            return json.dumps(parent_rows)
        return json.dumps(origin_rows)

    monkeypatch.setattr(consolidate_local, "run", fake_run)
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "OPEN"}


def test_divergent_push_url_blocks_remote_deletion(repo, monkeypatch):
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"merged-pr": "MERGED"})
    _git(repo, "checkout", "-q", "-b", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "merged-pr")
    _git(repo, "branch", "-D", "merged-pr")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "merged-pr" for d in report["remote_deletions"])
    _git(repo, "remote", "set-url", "--push", "origin", "git@github.com:someone-else/other.git")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("push 先" in line and "merged-pr" in line for line in done)
    assert _git(repo, "ls-remote", "--heads", "origin", "merged-pr")


def test_second_divergent_push_url_also_blocks_remote_deletion(repo, monkeypatch):
    # 最初の push 先が一致していても、2番目が分岐していれば削除しない
    monkeypatch.setattr(consolidate_local, "pr_states", lambda repo: {"merged-pr": "MERGED"})
    _git(repo, "checkout", "-q", "-b", "merged-pr")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "push", "-q", "origin", "merged-pr")
    _git(repo, "branch", "-D", "merged-pr")
    report = consolidate_local.plan(str(repo))
    assert any(d["branch"] == "merged-pr" for d in report["remote_deletions"])
    fetch = _git(repo, "remote", "get-url", "origin")
    _git(repo, "remote", "set-url", "--push", "origin", fetch)
    _git(repo, "remote", "set-url", "--add", "--push", "origin", "git@github.com:someone-else/other.git")
    done = consolidate_local.apply_plan(str(repo), report)
    assert any("push 先" in line and "merged-pr" in line for line in done)
    assert _git(repo, "ls-remote", "--heads", "origin", "merged-pr")


def test_network_root_inventory_protects_open_pull_request(repo, monkeypatch):
    # フォークを重ねた構成で、直接の親ではなく起点に出した open PR も保護する
    monkeypatch.setattr(consolidate_local, "gh_repo_coordinates",
                        lambda repo_: ("alice", "hermes-mcs"))
    monkeypatch.setattr(consolidate_local, "canonical_remote_repo",
                        lambda repo_, owner_, name_: ("alice/hermes-mcs", "mid/hermes-mcs", "root/hermes-mcs"))
    rows_by_repo = {"root/hermes-mcs": [_pr_row("fix-feed", "OPEN", 3, owner="alice")],
                    "mid/hermes-mcs": [], "alice/hermes-mcs": []}

    def fake_run(repo, argv):
        for target, rows in rows_by_repo.items():
            if target in argv:
                return json.dumps(rows)
        return "[]"

    monkeypatch.setattr(consolidate_local, "run", fake_run)
    assert _REAL_PR_STATES(str(repo)) == {"fix-feed": "OPEN"}


def test_subdirectory_of_a_repository_is_refused(repo, monkeypatch, tmp_path, capsys):
    sub = Path(repo) / "sub"
    sub.mkdir()
    monkeypatch.setattr(sys, "argv", ["consolidate_local.py", "--repo", str(sub)])
    assert consolidate_local.main() == 2
    assert "top-level" in capsys.readouterr().err


def test_repository_root_ending_in_whitespace_is_accepted(repo, monkeypatch, capsys):
    # 末尾に空白があるルートでも、空白はパスの一部として比較される
    spaced = Path(repo).parent / "repo-with-space "
    subprocess.run(["git", "clone", "-q", str(repo), str(spaced)], capture_output=True, check=True)
    monkeypatch.setattr(sys, "argv", ["consolidate_local.py", "--repo", str(spaced)])
    monkeypatch.setattr(consolidate_local, "fetch", lambda repo_: None)
    assert consolidate_local.main() == 0
