"""The meaning-contract gate computes the approval fingerprint instead of trusting a declaration."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci"))
import meaning_contract_gate as gate

CANDIDATE = """
import hashlib, json
import shared
from shared import *
MEANING_CONTRACT_VERSION = {version}
_MODULES = ("shared",)
_RUNTIME_STATE = {{"shared": frozenset({{"CACHE"}})}}
def payload_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
def _constant(value, *, {keyword}=False):
    return value
def candidate_fingerprint(cfg):
    constants = {{key: value for key, value in vars(shared).items()
                 if key.isupper() and key not in _RUNTIME_STATE["shared"]}}
    return payload_hash([MEANING_CONTRACT_VERSION, constants, {prompt!r},
                         {{key: value for key, value in cfg.get("extract", {{}}).items() if key != {omitted!r}}}])
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A synthetic repository whose v1.0.0 release has one pipeline constant from an unlisted module."""
    root = tmp_path / "repo"
    (root / "mcs/semantic").mkdir(parents=True)
    (root / "changes").mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(codes=("a",), *, version=1, prompt="p", cache=1, note=None, body="pass",
               keyword="meaning", omitted="patient_context"):
        files = {
            "mcs/_mcs_path.py": "import os, sys\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), 'semantic'))\n",
            "mcs/semantic/codes.py": f"CODES = {list(codes)!r}\n",
            "mcs/semantic/shared.py": ("import os\nfrom codes import CODES\nHOME = os.environ['MCS_ROOT']\n"
                                       f"CACHE = {cache}\ndef work():\n    {body}\n"),
            gate.CANDIDATE: CANDIDATE.format(version=version, prompt=prompt, keyword=keyword,
                                             omitted=omitted)}
        for path, text in files.items():
            (root / path).write_text(text)
        if note is not None:
            (root / "changes/note.json").write_text(json.dumps({"meaning_contract": note}))
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "synthetic")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    commit.base = commit()
    git("tag", "v1.0.0")
    monkeypatch.setattr(gate, "ROOT", root)
    monkeypatch.setattr(gate, "_module_paths", lambda: {gate.CANDIDATE, "mcs/semantic/shared.py"})
    return commit


def test_an_unlisted_module_that_moves_the_fingerprint_fails_and_is_named(repo, capsys):
    repo(("a", "b"))
    assert gate.main(["gate", repo.base]) == 1
    out = capsys.readouterr().out
    assert "shared.CODES" in out and "shared.HOME" not in out


def test_unchanged_does_not_cover_a_moved_fingerprint(repo):
    repo(("a", "b"), note="unchanged")
    assert gate.main(["gate", repo.base]) == 1


@pytest.mark.parametrize("change", [{"note": "constants_changed"}, {"version": 2}])
def test_an_explicit_decision_lets_the_fingerprint_move_and_lists_it(repo, change, capsys):
    repo(("a", "b"), **change)
    assert gate.main(["gate", repo.base]) == 0
    assert "moved: shared.CODES" in capsys.readouterr().out


@pytest.mark.parametrize("decision", [{"note": "constants_changed"}, {"version": 2}])
def test_main_check_a_decision_covers_its_merge_only(repo, decision):
    check = ["gate", repo.base, "--since-release"]
    version = decision.get("version", 1)
    repo(("a", "b"), **decision)
    assert gate.main(check) == 0
    repo(("a", "b", "c"), version=version)
    assert gate.main(check) == 1
    repo(("a", "b", "c"), version=version, body="return 1")
    assert gate.main(check) == 1  # an unrelated push must not close the issue
    repo(("a", "b"), version=version)
    assert gate.main(check) == 0  # remove only the undeclared move
    repo(("a",))
    assert gate.main(check) == 0  # back to the release itself


def test_main_check_a_later_decision_cannot_hide_an_earlier_move(repo):
    check = ["gate", repo.base, "--since-release"]
    repo(("a", "b"), note="constants_changed")
    repo(("a", "b", "c"))
    repo(("a", "b", "c", "d"), version=2)
    assert gate.main(check) == 1
    repo(("a", "b"))
    assert gate.main(check) == 0
    repo(("a", "b", "d"), version=2)
    assert gate.main(check) == 0


def test_a_change_that_only_moves_a_configured_installation_fails(repo):
    repo(omitted="upgrade_scope", note="unchanged")
    assert gate.main(["gate", repo.base]) == 1


def test_a_different_diagnostic_helper_does_not_fail_an_unmoved_fingerprint(repo):
    repo(keyword="renamed", note="unchanged")
    assert gate.main(["gate", repo.base]) == 0


def test_a_declaration_already_in_the_base_is_not_reused(repo):
    base = repo(("a", "b"), note="constants_changed")
    repo(("a", "b", "c"))
    assert gate.main(["gate", base]) == 1


def test_a_prompt_change_fails_without_a_moved_constant(repo, capsys):
    repo(prompt="q", note="unchanged")
    assert gate.main(["gate", repo.base]) == 1
    assert "a prompt, schema" in capsys.readouterr().out


def test_a_base_that_already_moved_does_not_fail_later_changes(repo):
    base = repo(("a", "b"))
    repo(("a", "b"), body="return 1", note="unchanged")
    assert gate.main(["gate", base]) == 0


def test_returning_to_the_latest_release_passes(repo, monkeypatch, capsys):
    base = repo(("a", "b"))
    repo(("a",))
    monkeypatch.setenv("MCS_PUBLISHED_RELEASE_TAG", "v1.0.0")
    assert gate.main(["gate", base]) == 0
    assert "back to v1.0.0" in capsys.readouterr().out


def test_unpublished_or_missing_release_tag_never_exempts(repo, monkeypatch):
    base = repo(("a", "b"))
    repo(("a",))
    monkeypatch.delenv("MCS_PUBLISHED_RELEASE_TAG", raising=False)
    assert gate.main(["gate", base]) == 1
    monkeypatch.setenv("MCS_PUBLISHED_RELEASE_TAG", "v2.0.0-draft")
    assert gate.main(["gate", base]) == 1


def test_reverting_a_pipeline_module_to_published_release_passes_without_declaration(repo, monkeypatch, capsys):
    base = repo(("a", "b"), body="return 1")
    repo(("a",), body="pass")
    monkeypatch.setenv("MCS_PUBLISHED_RELEASE_TAG", "v1.0.0")
    assert gate.main(["gate", base]) == 0
    assert "reverted to v1.0.0" in capsys.readouterr().out


def test_reverting_fingerprint_with_other_pipeline_edit_still_requires_declaration(repo, monkeypatch):
    base = repo(("a", "b"), body="pass")
    repo(("a",), body="return 1")
    monkeypatch.setenv("MCS_PUBLISHED_RELEASE_TAG", "v1.0.0")
    assert gate.main(["gate", base]) == 1


def test_diagnostic_subprocess_timeout_is_a_warning(repo, monkeypatch, capsys):
    repo(("a", "b"), note="constants_changed")

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired(["git"], 60)

    monkeypatch.setattr(gate, "_moved", boom)
    assert gate.main(["gate", repo.base]) == 0
    assert "::warning::" in capsys.readouterr().out


def test_code_and_runtime_state_edits_still_need_only_the_unchanged_declaration(repo):
    repo(body="return 1", cache=2)
    assert gate.main(["gate", repo.base]) == 1
    repo(body="return 1", cache=2, note="unchanged")
    assert gate.main(["gate", repo.base]) == 0


def test_a_tree_that_cannot_be_computed_is_an_error(repo):
    repo(("a",), version=1, prompt="p", body="return 1", cache="undefined_name", note="unchanged")
    with pytest.raises(RuntimeError, match="cannot compute"):
        gate.main(["gate", repo.base])
