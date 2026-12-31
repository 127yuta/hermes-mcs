"""Published-release selection, release-note extraction and the offer the care board reads."""
import inspect
import io
import json
import os
import subprocess
from types import SimpleNamespace
import urllib.error

import pytest

import local_chat_update
import mcs_update
import mcs_util
import update_cli
import update_discovery
import update_offer
import update_policy
from mcs_update_testkit import updater as updater
from ops_testkit import _git, _make_repo, patch_updater, publish_releases
from test_mcs_upgrade import _grammar_launcher

NOW = 1_797_000_000.0
CHANGELOG = """# 変更履歴

## [Unreleased]

## [1.3.0] — 2026-12-20

**合成の要約3。**

本文。

> **更新前にご確認ください**
>
> - 合成の確認3

### 新機能

- 合成の機能3

### 技術詳細

- 出さない詳細

### 更新時の注意

- 合成の注意3

## [1.2.0] — 2026-12-10

見出しのない版。

## [1.1.0] — 2026-12-01

### 不具合修正

- 合成の修正1

### 更新時の注意

- 合成の注意1

## [1.0.0] — 2026-11-01

### 更新時の注意

- 対象外の注意
"""


class _Answers:
    """A GitHub stand-in keyed by tag: a JSON body, an HTTP status or a raised error."""

    def __init__(self, answers):
        self.answers, self.asked, self.handlers = answers, [], []
        self.urls = []

    def opener(self, *handlers):
        self.handlers.append(handlers)
        return self

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        tag = request.full_url.rpartition("/")[2]
        self.asked.append(tag)
        answer = self.answers.get(tag, 404)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "synthetic", {}, io.BytesIO(b""))
        return io.BytesIO(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


def _release(tag, **changes):
    return {"tag_name": tag, "draft": False, "prerelease": False, **changes}


def _both(monkeypatch, answers, tags, include_prerelease=False):
    """What the daily check and the terminal launcher each pick for the same origin."""
    remote = "https://github.com/synthetic/repo.git\n"
    listing = "".join(f"{index:040x}\trefs/tags/{tag}\n" for index, tag in enumerate(tags, 1))
    monkeypatch.setattr(update_discovery, "git", lambda args, *_a, **_k: update_discovery.subprocess.CompletedProcess(
        args, 0, listing if args[0] == "ls-remote" else remote, ""))
    daily, terminal = _Answers(answers), _Answers(answers)
    monkeypatch.setattr(mcs_util, "no_proxy_opener", daily.opener)
    try:
        picked = update_discovery.detect_latest(include_prerelease, checkout="/synthetic", environment={})[0]
    except update_discovery.DiscoveryError as error:
        picked = str(error)
    launcher = _grammar_launcher(stub_releases=False)
    monkeypatch.setattr(launcher, "_git", lambda _repo, command, *_a, **_k: {
        "tag": "\n".join(tags), "remote": remote}[command])
    monkeypatch.setattr(launcher.urllib.request, "build_opener", terminal.opener)
    try:
        chosen = launcher.latest_tag("/synthetic")
    except SystemExit as error:
        chosen = str(error)
    assert daily.handlers[0] == (mcs_util.NoRedirect,)
    assert terminal.handlers[0][0].proxies == {}
    assert terminal.handlers[0][1] is launcher._NoRedirect
    for redirect in (daily.handlers[0][0], terminal.handlers[0][1]):
        assert redirect().redirect_request(None, None, 302, None, None, "https://example.invalid/") is None
    return picked, chosen


@pytest.mark.parametrize("newest", [404, _release("v1.3.0", draft=True), _release("v1.3.0", prerelease=True)])
def test_check_and_terminal_skip_a_version_without_a_published_release(monkeypatch, newest):
    answers = {"v1.3.0": newest, "v1.2.0": _release("v1.2.0"), "v1.1.0": _release("v1.1.0")}
    assert _both(monkeypatch, answers, ["v1.1.0", "v1.3.0", "v1.2.0"]) == ("v1.2.0", "v1.2.0")


@pytest.mark.parametrize("newest", [403, 301, 500, OSError("SYNTHETIC_DETAIL"), b"not json", b"[]",
                                    _release("v1.3.0", draft=0), _release("v1.3.0", prerelease=None),
                                    b'{"tag_name":"v1.3.0","draft":true,"draft":false,"prerelease":false}',
                                    b'{"tag_name":"v1.3.0","draft":false,"prerelease":false,"n":1e999}',
                                    b'{"tag_name":"v1.3.0","draft":false,"prerelease":false,"n":NaN}',
                                    _release("v9.9.9"), b" " * (update_discovery.RELEASE_LIMIT + 1)])
def test_an_unconfirmed_release_names_no_version_at_all(monkeypatch, newest):
    picked, chosen = _both(monkeypatch, {"v1.3.0": newest, "v1.2.0": _release("v1.2.0")}, ["v1.2.0", "v1.3.0"])
    assert picked.startswith("release_unconfirmed") and "SYNTHETIC_DETAIL" not in picked
    assert "--to" in chosen and "SYNTHETIC_DETAIL" not in chosen


def test_opting_into_prereleases_does_not_accept_missing_release_fields(monkeypatch):
    answers = {"v1.3.0": {"tag_name": "v1.3.0", "draft": False}, "v1.2.0": _release("v1.2.0")}
    picked, chosen = _both(monkeypatch, answers, list(answers), include_prerelease=True)
    assert picked.startswith("release_unconfirmed") and "--to" in chosen


def test_a_prerelease_is_offered_only_on_request(monkeypatch):
    answers = {"v1.3.0-rc.1": _release("v1.3.0-rc.1", prerelease=True), "v1.2.0": _release("v1.2.0")}
    tags = ["v1.2.0", "v1.3.0-rc.1"]
    assert _both(monkeypatch, answers, tags, include_prerelease=True)[0] == "v1.3.0-rc.1"
    assert _both(monkeypatch, answers, tags) == ("v1.2.0", "v1.2.0")


def test_the_launcher_copy_matches_the_release_check():
    launcher = _grammar_launcher()
    for name in ("RELEASE_TIMEOUT_S", "RELEASE_LIMIT", "RELEASE_CHECKS", "GIT_NO_REDIRECT_ENV", "LOCAL_TIMEOUT_S"):
        assert getattr(launcher, name) == getattr(update_discovery, name)
    assert launcher.GITHUB_REMOTE_RE.pattern == update_discovery.GITHUB_REMOTE_RE.pattern
    assert launcher.GITHUB_REMOTE_RE.flags == update_discovery.GITHUB_REMOTE_RE.flags
    for name in ("_github_origin", "_run_git"):
        assert inspect.getsource(getattr(launcher, name)) == inspect.getsource(getattr(update_discovery, name))


@pytest.mark.parametrize("remote,name", [
    ("https://github.com/o/r.git", "o/r"), ("git@github.com:o/r.name.git", "o/r.name"),
    ("ssh://git@github.com/o/r", "o/r"), ("https://token@github.com/o/r", "o/r"),
    ("https://github.com.invalid/o/r", None), ("https://example.invalid/github.com/o/r", None), ("/srv/r.git", None),
])
def test_only_a_github_origin_names_a_repository(remote, name):
    match = update_discovery.GITHUB_REMOTE_RE.fullmatch(remote)
    assert (match and "/".join(match.groups())) == name


@pytest.mark.parametrize("remote,name", [
    ("https://github.com/yusuketakuma/hermes-mcs.git", "127yuta/machisoi"),
    ("git@github.com:yusuketakuma/hermes-mcs.git", "127yuta/machisoi"),
    ("ssh://git@github.com/yusuketakuma/hermes-mcs", "127yuta/machisoi"),
    ("https://github.com/yusuketakuma/hermes-mcs-tools.git", "yusuketakuma/hermes-mcs-tools"),
    ("https://github.com/yusuketakuma/machisoi.git", "yusuketakuma/machisoi"),
    ("git@github.com:yusuketakuma/machisoi.git", "yusuketakuma/machisoi"),
    ("ssh://git@github.com/yusuketakuma/machisoi", "yusuketakuma/machisoi"),
    ("https://github.com/yusuketakuma-synthetic/hermes-mcs.git", "yusuketakuma-synthetic/hermes-mcs"),
])
def test_only_the_old_project_is_mapped_under_the_former_account(tmp_path, remote, name):
    repo, _ = _make_repo(tmp_path)
    _git(repo, "remote", "set-url", "origin", remote)
    launcher = _grammar_launcher(stub_releases=False)
    checkout = {"checkout": str(repo), "environment": dict(os.environ)}
    # Exercise Git's URL expansion locally, before the exact project mapping.
    lookup = ["remote", "get-url", "origin"]
    assert update_discovery.git_output(lookup, **checkout).strip() == remote
    assert launcher._git(str(repo), *lookup).strip() == remote
    assert update_discovery.github_repository(**checkout) == name
    assert launcher._github_repository(str(repo)) == name
    assert _git(repo, "config", "remote.origin.url").stdout.strip() == remote  # the checkout itself is not edited


@pytest.mark.parametrize("owner", ["127yuta", "yusuketakuma"])
@pytest.mark.parametrize("source,target", [
    ("https://github.com/{}/hermes-mcs", "https://github.com/127yuta/machisoi.git"),
    ("https://synthetic:CANARY@github.com/{}/hermes-mcs.git/", "https://github.com/127yuta/machisoi.git"),
    ("git@github.com:{}/hermes-mcs.git", "git@github.com:127yuta/machisoi.git"),
    ("ssh://git@github.com/{}/hermes-mcs/", "ssh://git@github.com/127yuta/machisoi.git"),
])
def test_old_project_uses_one_public_repository_for_releases_and_tags(monkeypatch, owner, source, target):
    launcher = _grammar_launcher(stub_releases=False)
    repo, tag, sha = "/synthetic", "v1.2.3", "a" * 40
    remote = source.format(owner) + "\n"
    answers = _Answers({tag: _release(tag)})
    monkeypatch.setattr(mcs_util, "no_proxy_opener", answers.opener)
    monkeypatch.setattr(launcher.urllib.request, "build_opener", answers.opener)
    operations = []

    def run(argv, *args, **kwargs):
        assert all("CANARY" not in arg for arg in argv)
        env = kwargs["env"] if "env" in kwargs else args[1]
        assert all("CANARY" not in value for key, value in env.items() if key.startswith("GIT_CONFIG_"))
        assert argv[:3] == ["/usr/bin/git", "-C", repo]
        if argv[3:] == ["remote", "get-url", "origin"]:
            out = remote
        elif argv[3:] == ["ls-remote", "--get-url", target]:
            operations.append(argv[3:])
            out = target + "\n"
        elif argv[3:] == ["tag", "--list"]:
            out = tag
        elif argv[3:] == ["rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"]:
            out = sha
        else:
            operations.append(argv[3:])
            out = f"{sha}\trefs/tags/{tag}\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(update_discovery.owned_process, "run_owned", run)
    monkeypatch.setattr(launcher.subprocess, "run", run)
    checkout = {"checkout": repo, "environment": {}}
    assert update_discovery.detect_latest(**checkout) == (tag, sha)
    assert update_discovery.still_published(tag, **checkout)
    assert update_discovery.remote_tag_sha(tag, **checkout) == sha
    assert update_discovery.git(["fetch", "--tags", "origin"], **checkout).returncode == 0
    assert launcher.latest_tag(repo, launcher._origin_tags(repo)) == tag
    assert launcher._verified_release_commit(repo, tag) == sha
    assert launcher._git(repo, "fetch", "--tags", "origin", check=False) is not None
    assert answers.urls == [f"https://api.github.com/repos/127yuta/machisoi/releases/tags/{tag}"] * 3
    verify = ["ls-remote", target, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"]
    fetch = ["fetch", "--tags", target]
    probe = ["ls-remote", "--get-url", target]
    assert operations == [probe, ["ls-remote", "--tags", target], probe, verify, probe, fetch,
                          probe, ["ls-remote", "--tags", "--refs", target], probe, verify, probe, fetch]


@pytest.mark.parametrize("outcome", ["success", "expired", "failed", "rewritten"])
def test_generated_url_lookup_shares_the_original_deadline_and_redacts_failures(monkeypatch, outcome):
    target = "https://github.com/127yuta/machisoi.git"
    clock = iter([10, 12, 25 if outcome == "expired" else 15])
    monkeypatch.setattr(update_discovery, "time", SimpleNamespace(monotonic=clock.__next__))
    calls = []

    def run(argv, timeout, env):
        calls.append((argv[3:], timeout))
        if argv[3] == "remote":
            return subprocess.CompletedProcess(argv, 0, "https://github.com/127yuta/hermes-mcs.git\n", "")
        if argv[4] == "--get-url":
            result = "https://CANARY@example.invalid/repo" if outcome == "rewritten" else target
            return subprocess.CompletedProcess(argv, 128 if outcome == "failed" else 0, result + "\n", "CANARY")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(update_discovery.owned_process, "run_owned", run)
    expected = [(["remote", "get-url", "origin"], 15), (["ls-remote", "--get-url", target], 13)]
    if outcome == "success":
        update_discovery.git(["ls-remote", "--tags", "origin"], 15, checkout="/synthetic", environment={})
        expected.append((["ls-remote", "--tags", target], 10))
    else:
        reason = "git_timeout" if outcome == "expired" else "origin_unverified"
        with pytest.raises(update_discovery.DiscoveryError, match=reason) as error:
            update_discovery.git(["ls-remote", "--tags", "origin"], 15, checkout="/synthetic", environment={})
        assert "CANARY" not in str(error.value)
    assert calls == expected


@pytest.mark.parametrize("origin", [
    "https://synthetic:CANARY@github.com/127yuta/machisoi.git",
    "https://CANARY@github.com/fork/hermes-mcs.git",
    "https://example.invalid/project.git?key=CANARY",
])
def test_unmapped_credentials_stop_before_contacting_origin(monkeypatch, origin):
    launcher = _grammar_launcher(stub_releases=False)

    def local_only(argv, *args, **kwargs):
        assert argv[3:] == ["remote", "get-url", "origin"]
        return subprocess.CompletedProcess(argv, 0, origin + "\n", "")

    monkeypatch.setattr(update_discovery.owned_process, "run_owned", local_only)
    monkeypatch.setattr(launcher.subprocess, "run", local_only)
    with pytest.raises(update_discovery.DiscoveryError, match="git_failed: ls-remote") as daily:
        update_discovery.remote_tag_sha("v1.2.3", checkout="/synthetic", environment={})
    with pytest.raises(SystemExit, match="認証情報を含まない") as terminal:
        launcher._git("/synthetic", "fetch", "--tags", "origin", check=False)
    assert "CANARY" not in str(daily.value) + str(terminal.value)


@pytest.mark.parametrize("remote,repository", [
    ("https://github.com/127yuta/machisoi.git", "127yuta/machisoi"),
    ("https://github.com/yusuketakuma/machisoi.git", "yusuketakuma/machisoi"),
    ("git@github.com:yusuketakuma/hermes-mcs-tools.git", "yusuketakuma/hermes-mcs-tools"),
    ("https://github.com/127yuta/hermes-mcs-tools.git", "127yuta/hermes-mcs-tools"),
    ("git@github.com:127yuta/hermes-mcs.git-fork", "127yuta/hermes-mcs.git-fork"),
    ("ssh://git@github.com/fork/hermes-mcs.git", "fork/hermes-mcs"),
    ("https://github.com.invalid/127yuta/hermes-mcs.git", None),
    ("https://example.invalid/?@github.com/127yuta/hermes-mcs.git", None),
    ("git@github.com/127yuta/hermes-mcs.git", None),
    ("/srv/github.com/127yuta/hermes-mcs.git", None),
])
def test_similar_origins_keep_their_own_git_target(remote, repository):
    assert update_discovery._github_origin(remote + "\n") == (repository, "origin")


def test_release_notes_keep_every_skipped_version_and_survive_missing_headings():
    first, second, third = update_policy.parse_release_notes(CHANGELOG, "v1.3.0", "v1.0.0")
    assert (first["fixes"], first["notes"]) == ("- 合成の修正1", "- 合成の注意1")
    assert second == {"version": "1.2.0", "summary": "", "before": "", "features": "", "fixes": "",
                      "notes": "", "cut": []}
    assert third == {"version": "1.3.0", "summary": "合成の要約3。", "before": "- 合成の確認3",
                     "features": "- 合成の機能3", "fixes": "", "notes": "- 合成の注意3", "cut": []}


def test_improvements_are_bounded_and_optional_in_previous_offers(tmp_path, checkout):
    limit = update_policy.RELEASE_SECTIONS["improvements"][1]
    extra = "### 改善\n\n- " + "あ" * limit + "\n\n### 技術詳細"
    log = CHANGELOG.replace("### 技術詳細", extra)
    old, empty, new = versions = update_policy.parse_release_notes(log, "v1.3.0", "v1.0.0")
    assert "improvements" not in old and "improvements" not in empty
    assert new["improvements"] == "- " + "あ" * (limit - 2)
    assert new["cut"] == ["improvements"] and new["features"] == "- 合成の機能3"
    assert new["before"] == "- 合成の確認3" and new["notes"] == "- 合成の注意3"
    offer = _offer("a" * 40, versions=versions)
    update_offer.write(tmp_path, offer)
    assert update_offer.read(tmp_path, checkout, now=NOW)["versions"] == versions
    new["improvements"] = [1]
    update_offer.write(tmp_path, offer)
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "broken"}


def test_release_notes_name_the_text_cut_at_the_limit():
    limit = update_policy.RELEASE_SECTIONS["features"][1]
    item, = update_policy.parse_release_notes("## [1.1.0]\n### 新機能\n" + "あ" * (limit + 1), "v1.1.0", "v1.0.0")
    assert len(item["features"]) == limit and item["cut"] == ["features"]


def _offer(sha, **changes):
    plan = {"route": "apply", "blockers": [], "reinstall": [], "restarts": ["gateway"], "schema_bump": None,
            "rollback": "program"}
    return {**update_offer.build(
        {"tag": "v1.0.0", "sha": sha}, target={"tag": "v1.3.0", "sha": "b" * 40}, plan=plan,
        versions=update_policy.parse_release_notes(CHANGELOG, "v1.3.0", "v1.0.0"), now=NOW), **changes}


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    (root / ".git/HEAD").write_text("a" * 40 + "\n")
    return str(root)


def test_reader_returns_a_usable_offer_and_names_every_other_state(tmp_path, checkout):
    path = tmp_path / update_offer.FILENAME
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "none"}
    update_offer.write(tmp_path, _offer("a" * 40))
    assert path.stat().st_mode & 0o777 == 0o600
    offer = update_offer.read(tmp_path, checkout, now=NOW)
    assert offer["state"] == "available" and offer["impact"]["restarts"] == ["gateway"]
    assert update_offer.read(tmp_path, checkout, now=NOW + update_offer.STALE_S + 1)["state"] == "stale"
    update_offer.write(tmp_path, _offer("c" * 40))
    assert update_offer.read(tmp_path, checkout, now=NOW)["state"] == "moved"
    update_offer.write(tmp_path, update_offer.build({"tag": None, "sha": "a" * 40}, now=NOW))
    assert update_offer.read(tmp_path, checkout, now=NOW)["state"] == "current"
    update_offer.clear(tmp_path)
    update_offer.clear(tmp_path)
    assert not path.exists()


def test_a_plan_that_could_not_finish_still_shows_why(tmp_path, checkout, monkeypatch):
    """The reasons reach the page; what the plan never found out is not shown as settled."""
    monkeypatch.setattr(update_cli, "STATE_PATH", str(tmp_path / "update_state.json"))
    monkeypatch.setattr(update_cli, "_tag_fetched", lambda *_a: True)
    monkeypatch.setattr(update_cli, "release_notes", lambda *_a: [])
    monkeypatch.setattr(update_cli, "_rollback_reach", lambda *_a: pytest.fail("nothing is known about going back"))
    monkeypatch.setattr(update_cli, "plan", lambda _tag: {
        "route": "blocked", "current": {}, "target": {}, "blockers": ["plan_failed: synthetic"]})
    update_cli._publish_offer("v1.3.0", "b" * 40, "v1.0.0", "a" * 40, True, {})
    offer = update_offer.read(tmp_path, checkout)
    assert offer["state"] == "available" and offer["impact"]["blockers"] == ["plan_failed: synthetic"]
    assert (offer["impact"]["rollback"], offer["impact"]["restarts"]) == ("unverified", ["未確認"])
    assert local_chat_update._blocked(offer, {"free_bytes": 1, "need_bytes": 0}) == "blockers"


@pytest.mark.parametrize("changes", [
    {"v": 2}, {"checked_at": "now"}, {"checked_at": 10 ** 400}, {"checked_at": float("nan")}, {"target": {"tag": "v1.3.0; rm", "sha": "b" * 40}},
    {"versions": [{"version": "1.3.0"}]}, {"impact": None}, {"rolled_back": "yes"},
])
def test_reader_refuses_a_malformed_offer(tmp_path, checkout, changes):
    update_offer.write(tmp_path, _offer("a" * 40, **changes))
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "broken"}


def test_reader_refuses_an_offer_without_its_target_field(tmp_path, checkout):
    offer = _offer("a" * 40)
    offer.pop("target")
    update_offer.write(tmp_path, offer)
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "broken"}


def test_reader_refuses_unreadable_bytes_and_links(tmp_path, checkout):
    path = tmp_path / update_offer.FILENAME
    path.write_text("not json")
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "broken"}
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert update_offer.read(tmp_path, checkout, now=NOW) == {"state": "broken"}


def test_an_oversized_offer_drops_descriptions_but_no_operator_step(tmp_path, checkout, monkeypatch):
    offer = _offer("a" * 40)
    for item in offer["versions"]:
        item["features"] = "- 合成の説明" * 100
        item["improvements"] = "- 合成の改善" * 100
    monkeypatch.setattr(update_offer, "LIMIT", len(json.dumps(offer, ensure_ascii=False).encode()) - 1)
    update_offer.write(tmp_path, offer)
    monkeypatch.setattr(update_offer, "LIMIT", 100)
    with pytest.raises(ValueError, match="update_offer_too_large"):
        update_offer.write(tmp_path, offer)
    monkeypatch.setattr(update_offer, "LIMIT", 1 << 20)
    versions = update_offer.read(tmp_path, checkout, now=NOW)["versions"]
    assert [item["notes"] for item in versions] == ["- 合成の注意1", "", "- 合成の注意3"]
    assert [item["before"] for item in versions] == [item["before"] for item in offer["versions"]]
    assert not any(item["features"] or item["fixes"] for item in versions)
    assert all({"features", "fixes"} <= set(item["cut"]) for item in versions)
    assert all(item["improvements"] == "" and "improvements" in item["cut"] for item in versions)


def test_head_is_read_without_git_from_every_checkout_shape(tmp_path):
    repo, _bare = _make_repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert update_offer.head_sha(str(repo)) == head            # a branch
    _git(repo, "pack-refs", "--all")
    assert update_offer.head_sha(str(repo)) == head            # a packed branch
    _git(repo, "worktree", "add", "-q", "-b", "side", str(tmp_path / "side"), "v1.0.0")
    assert update_offer.head_sha(str(tmp_path / "side")) == _git(repo, "rev-parse", "side").stdout.strip()
    _git(repo, "checkout", "-q", "--detach", "v1.1.0")
    assert update_offer.head_sha(str(repo)) == _git(repo, "rev-parse", "v1.1.0^{commit}").stdout.strip()
    assert update_offer.head_sha(str(tmp_path / "missing")) is None


def test_daily_check_writes_the_offer_and_turning_it_off_removes_it(updater, tmp_path, monkeypatch):
    repo, bare = _make_repo(tmp_path)
    work = tmp_path / "remote-work"
    (work / "CHANGELOG.md").write_text(CHANGELOG)
    _git(work, "add", ".")
    _git(work, "commit", "-qm", "synthetic release")
    _git(work, "tag", "v1.3.0")
    _git(work, "push", "-q", str(bare), "main", "v1.3.0")
    _git(repo, "checkout", "-q", "--detach", "v1.0.0")
    patch_updater(monkeypatch, "REPO", str(repo))
    publish_releases(monkeypatch, "v1.0.0", "v1.3.0")
    mode = {"mode": "notify"}
    monkeypatch.setattr(mcs_util, "load_config", lambda: {"update": mode})
    patch_updater(monkeypatch, "scan_pending_approvals", lambda state: ([], []))
    monkeypatch.setattr(update_cli, "_drug_info_notices", lambda cfg: None)
    notices = []
    patch_updater(monkeypatch, "_enqueue_notice", lambda text, **kw: notices.append(kw["summary"]) or True)
    monkeypatch.setattr(update_cli, "plan", lambda tag: {
        "route": "reinstall", "blockers": [], "reinstall": ["install_sh_changed"], "restarts": []})
    state = mcs_update.journal_store.default_state()
    state["attempts"] = {"v1.3.0": {"result": "rolled_back", "at": 1.0}}
    mcs_update.journal_store.save_state(updater.STATE_PATH, state)

    assert updater.cmd_check() == 0
    data = os.path.dirname(updater.STATE_PATH)
    offer = update_offer.read(data, str(repo))
    assert offer["state"] == "available" and offer["rolled_back"] is True
    assert offer["target"]["tag"] == "v1.3.0" and offer["impact"]["route"] == "reinstall"
    assert offer["impact"]["rollback"] == "program"       # no home-care ledger here
    assert [item["version"] for item in offer["versions"]] == ["1.1.0", "1.2.0", "1.3.0"]
    assert len(notices) == 1 and "合成の要約3" in notices[0]

    _git(repo, "checkout", "-q", "--detach", "v1.3.0")
    assert update_offer.read(data, str(repo))["state"] == "moved"
    assert updater.cmd_check() == 0
    assert update_offer.read(data, str(repo))["state"] == "current"
    mode["mode"] = "off"
    assert updater.cmd_check() == 0
    assert update_offer.read(data, str(repo)) == {"state": "none"}


@pytest.mark.parametrize("remote, told", [
    (None, [False]), ({"tailnet_host": "synthetic.example-tailnet.ts.net", "viewer": "staff"}, [False]),
    ({"tailnet_host": "synthetic.example-tailnet.ts.net"}, [])])
def test_a_version_the_board_cannot_show_yet_is_announced_only_where_the_terminal_is_named(
        updater, tmp_path, monkeypatch, remote, told):
    repo, _bare = _make_repo(tmp_path)
    _git(repo, "checkout", "-q", "--detach", "v1.0.0")
    patch_updater(monkeypatch, "REPO", str(repo))
    monkeypatch.setattr(update_discovery, "detect_latest", lambda *_a, **_k: ("v1.9.0", "b" * 40))     # not fetched
    monkeypatch.setattr(mcs_util, "load_config", lambda: {
        "update": {"mode": "notify"}, **({"remote_access": remote} if remote else {})})
    patch_updater(monkeypatch, "scan_pending_approvals", lambda state: ([], []))
    monkeypatch.setattr(update_cli, "_drug_info_notices", lambda cfg: None)
    monkeypatch.setattr(update_cli, "_publish_offer", lambda *_a: None)
    notices = []
    patch_updater(monkeypatch, "_enqueue_notice", lambda text, **kw: notices.append(kw["care_board"]) or True)
    assert updater.cmd_check() == 0 and notices == told
    assert mcs_update.journal_store.load_state(updater.STATE_PATH).get("notified_at") == ("v1.9.0" if told else None)
    if not told:
        monkeypatch.setattr(update_cli, "_tag_fetched", lambda *_a: True)       # the next day's check got it
        assert updater.cmd_check() == 0 and notices == [True]
