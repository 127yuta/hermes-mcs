"""The stored-result gate compares computed identities and never passes on values it could not compute."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ci"))
import meaning_contract_gate as meaning
import stored_result_identity as gate

ROOT = Path(__file__).resolve().parents[2]

# The real probe's output format over one synthetic module.
PROBE = """
import json, os, sys
sys.path.insert(0, sys.argv[1] + "/mcs")
import identity
values, errors = {"home": os.environ["MCS_ROOT"]}, {}
for name in ("GENERATION", "PROMPT"):
    try:
        values[name] = getattr(identity, name)
    except AttributeError as error:
        errors[name] = str(error)
print(json.dumps({"values": values, "errors": errors}))
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A synthetic repository whose v1.0.0 release stores results under generation 1."""
    root = tmp_path / "repo"
    (root / "mcs").mkdir(parents=True)
    (root / "changes/archive/1.0.0").mkdir(parents=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(source="GENERATION = 1\nPROMPT = 'p'\n", note=None, path="changes/note.json"):
        (root / "mcs/identity.py").write_text(source)
        if note is not None:
            (root / path).write_text(json.dumps(note))
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "synthetic")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    commit.base = commit()
    git("tag", "v1.0.0")
    monkeypatch.setattr(meaning, "ROOT", root)
    monkeypatch.setattr(gate, "_PROBE", PROBE)
    monkeypatch.delenv("MCS_PUBLISHED_RELEASE_TAG", raising=False)
    return commit


MOVED = "GENERATION = 2\nPROMPT = 'p'\n"
DECLARED = {"stored_results": "invalidated"}


def test_a_moved_value_fails_and_only_it_is_named(repo, capsys):
    repo(MOVED)
    assert gate.main(["gate", repo.base]) == 1
    out = capsys.readouterr().out
    assert "GENERATION: 1 -> 2" in out and "PROMPT" not in out and "home" not in out


def test_a_change_that_keeps_every_value_passes(repo):
    repo("# refactored\nGENERATION = 0 + 1\nPROMPT = 'p'\n")
    assert gate.main(["gate", repo.base]) == 0


def test_a_new_declaration_lets_the_value_move_and_lists_it(repo, capsys):
    repo(MOVED, DECLARED)
    assert gate.main(["gate", repo.base]) == 0
    assert "GENERATION: 1 -> 2" in capsys.readouterr().out


@pytest.mark.parametrize("note", [{"meaning_contract": "constants_changed"}, {"stored_results": "unchanged"}, []])
def test_no_other_record_covers_a_moved_value(repo, note):
    repo(MOVED, note)
    assert gate.main(["gate", repo.base]) == 1


def test_a_declaration_already_in_the_base_is_not_reused(repo):
    base = repo(MOVED, DECLARED)
    repo("GENERATION = 3\nPROMPT = 'p'\n")
    assert gate.main(["gate", base]) == 1


def test_a_declaration_in_the_released_records_is_not_accepted(repo):
    repo(MOVED, DECLARED, path="changes/archive/1.0.0/note.json")
    assert gate.main(["gate", repo.base]) == 1


def test_a_value_head_cannot_compute_fails_even_when_declared(repo, capsys):
    # Both trees lacking the value must not read as "unchanged" either.
    base = repo("GENERATION = 1\n")
    repo("GENERATION = 1\n", DECLARED)
    assert gate.main(["gate", base]) == 1
    assert "PROMPT" in capsys.readouterr().out


def test_a_value_only_head_has_counts_as_moved(repo):
    base = repo("GENERATION = 1\n")
    repo()
    assert gate.main(["gate", base]) == 1


def test_returning_to_the_published_release_passes(repo, monkeypatch, capsys):
    base = repo(MOVED)
    repo()
    assert gate.main(["gate", base]) == 1
    monkeypatch.setenv("MCS_PUBLISHED_RELEASE_TAG", "v1.0.0")
    assert gate.main(["gate", base]) == 0
    assert "back to v1.0.0" in capsys.readouterr().out


def test_a_tree_that_cannot_be_loaded_is_an_error(repo):
    repo("GENERATION = undefined_name\n")
    with pytest.raises(RuntimeError, match="cannot compute"):
        gate.main(["gate", repo.base])


def test_the_real_probe_computes_every_value_of_this_tree(tmp_path):
    result = gate._identities(ROOT, tmp_path)
    assert result["errors"] == {}
    values = result["values"]
    assert {"semantic.bundle_fingerprint", "semantic.member_keys", "semantic.policy_fingerprint.production",
            "semantic.execution_generation.production", "extraction.upgrade_contract",
            "extraction.context_contract", "extraction.attachment_contract", "ocr_model_contract.RUNTIME_CONTRACT",
            "patient_context.contract", "patient_context.summary_contract", "patient_context.quality.code",
            "patient_context_quality_identity.QA_VERSION"} <= set(values)
    # The cloud settings really open the cloud: a refused one would compare two local routes.
    assert values["patient_context.route.cloud_off"]["provider"] is None
    assert values["patient_context.route.anthropic"]["provider"]["backend"] == "anthropic"


def test_the_real_probe_sees_a_local_judge_prompt_change(tmp_path):
    """judge=local binds its own prompt version; an installation on Jev keeps its results."""
    tree, home = tmp_path / "tree", tmp_path / "home"
    shutil.copytree(ROOT / "mcs", tree / "mcs", ignore=shutil.ignore_patterns("__pycache__"))

    def computed():
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir()
        result = gate._identities(tree, home)
        assert result["errors"] == {}
        return result

    before = computed()
    source = tree / "mcs/semantic/semantic_local_jev.py"
    text = source.read_text()
    assert text.count('PROMPT_VERSION = "local-jev-prompt/1"') == 1
    source.write_text(text.replace('"local-jev-prompt/1"', '"local-jev-prompt/synthetic"'))
    assert gate._moved(before, computed()) == [
        "patient_context.quality.assessment_code.local_judge", "patient_context.quality.local_judge_code",
        "semantic.execution_generation.local_judge", "semantic.local_judge.meta",
        "semantic.policy_fingerprint.local_judge", "semantic_local_jev.PROMPT_VERSION"]
