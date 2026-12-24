"""Fail when the semantic pipeline modules change without a meaning-contract decision.

The candidate fingerprint no longer reads module code bytes (owner-approved #899):
meaning changes invalidate stored candidates only through
``semantic_candidate.MEANING_CONTRACT_VERSION``. Forgetting to bump it would keep
stale results valid, so any pull request touching the fingerprinted pipeline
modules must either bump the constant or record an explicit
``"meaning_contract": "unchanged"`` declaration in a ``changes/*.json`` fragment.

The fingerprint does read their constants, prompts, schemas and defaults, and an
owner's canonical approval stops matching when it moves: semantic analysis then
stays off until it is approved again. "unchanged" is a claim about meaning, not
about that value, and a constant can arrive from a module outside the pipeline
list, so the value itself is computed for both trees. A change that moves it away
from both the merge base and the latest release needs a version bump or the
``"meaning_contract": "constants_changed"`` declaration. With ``--since-release``
each decision belongs to the first-parent change that introduced it on main.
"""
import ast
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATE = "mcs/semantic/semantic_candidate.py"
DECLARATIONS = {"unchanged", "constants_changed"}
# The defaults, and an approved installation that also sets the keys _fingerprint omits or
# normalizes: a change to that handling moves only the second one.
_CONFIGS = [{}, {
    "semantic": {"fact_source": "canonical", "mode": "on", "summary_mode": "on", "loop_mode": "on",
                 "project_ids": ["synthetic"], "until": "2099-01-01T00:00:00+09:00", "daily_request_budget": 1,
                 "attempt_timeout_seconds": 1, "job_budget_seconds": 1, "max_attempts_per_try": 1,
                 "max_questions_per_request": 1, "delayed_notice_seconds": 1},
    "extract": {"upgrade_scope": "synthetic", "patient_context": True, "patient_context_nightly": True,
                "thin_cue_coverage": False, "fewshot_select": False}}]
# Runs in its own process per tree: the flat import path can hold only one copy.
# The constants only name the cause, so a tree whose helpers differ reports none.
_PROBE = """
import importlib, json, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/mcs"]
import _mcs_path
import semantic_candidate as candidate
fingerprints = [candidate.candidate_fingerprint(cfg) for cfg in json.loads(sys.argv[2])]
constants = {}
try:
    for name in candidate._MODULES:
        for key, value in vars(importlib.import_module(name)).items():
            if key.isupper() and key not in candidate._RUNTIME_STATE.get(name, ()):
                constants[name + "." + key] = candidate.payload_hash(candidate._constant(value, meaning=True))
except (AttributeError, TypeError, ValueError):
    constants = None
print(json.dumps({"fingerprints": fingerprints, "constants": constants}))
"""


def _git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True,
                          capture_output=True, timeout=60).stdout.decode()


def _module_paths():
    sys.path.insert(0, str(ROOT / "mcs"))
    import _mcs_path  # noqa: F401  (installs the flat import path)
    import semantic_candidate
    import importlib
    from extract_llm_source_contract import _LOADED_SOURCE_PATHS
    out = {CANDIDATE}
    out.update(str(Path(path).resolve().relative_to(ROOT)) for path in _LOADED_SOURCE_PATHS.values())
    for name in semantic_candidate._MODULES:
        module = importlib.import_module(name)
        if module.__file__:
            out.add(str(Path(module.__file__).resolve().relative_to(ROOT)))
    return out


def _version(source):
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "MEANING_CONTRACT_VERSION"
                for target in node.targets):
            value = ast.literal_eval(node.value)
            if type(value) is not int or value < 1:
                raise ValueError("invalid MEANING_CONTRACT_VERSION")
            return value
    return 0  # Before the meaning contract was introduced.


def _approval_identity(revision, workspace):
    """Return the fingerprints of one committed tree for ``_CONFIGS``, computed away from any real data.

    Some constants are paths under the code or data root, so every revision is
    computed at the same place in ``workspace``."""
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", revision, "mcs"],
                             check=True, capture_output=True, timeout=60).stdout
    tree, home = Path(workspace, "tree"), Path(workspace, "home")
    for directory in (tree, home):
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        files.extractall(tree, filter="data")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home), "MCS_ROOT": str(home),
           "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-c", _PROBE, str(tree), json.dumps(_CONFIGS)], cwd=home, env=env,
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"cannot compute the candidate fingerprint of {revision}:\n{result.stderr[-2000:]}")
    return json.loads(result.stdout.splitlines()[-1])


def _latest_release(base):
    """Return the published stable release tag the CI supplied when the merge base contains it."""
    tag = os.environ.get("MCS_PUBLISHED_RELEASE_TAG", "").strip()
    if not tag or tag.startswith("-") or "-" in tag:
        return None
    parts = tag.removeprefix("v").split(".")
    if not tag.startswith("v") or len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    result = subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", tag, base],
                            capture_output=True, text=True, timeout=60)
    return tag if result.returncode == 0 else None


def _declarations(base, head="HEAD"):
    """Yield (path, value) for each meaning_contract declaration this change adds."""
    for path in _git("diff", "--name-only", "-z", "--diff-filter=AM", base, head, "--", "changes").split("\0"):
        if not path.endswith(".json"):
            continue
        try:
            fragment = json.loads(_git("show", f"{head}:{path}"))
        except json.JSONDecodeError:
            continue
        value = fragment.get("meaning_contract") if isinstance(fragment, dict) else None
        if value not in DECLARATIONS:
            continue
        if _git("ls-tree", base, "--", path):
            old = json.loads(_git("show", f"{base}:{path}"))
            if isinstance(old, dict) and old.get("meaning_contract") == value:
                continue
        yield path, value


def _release_reference(base, published, workspace):
    """Advance the accepted fingerprint only across a decision on main itself.

    Check the two ends of each decision, not every intermediate push. A decision
    made on top of an unresolved move cannot authorize that earlier move. A merge
    is one change relative to its first parent, just as it is for the PR gate.
    """
    accepted = published
    revisions = _git("rev-list", "--first-parent", "--reverse", f"{base}..HEAD", "--", CANDIDATE, "changes")
    for revision in revisions.splitlines():
        parent = revision + "^1"
        before = _version(_git("show", f"{parent}:{CANDIDATE}"))
        after = _version(_git("show", f"{revision}:{CANDIDATE}"))
        if after <= before and not any(value == "constants_changed" for _, value in _declarations(parent, revision)):
            continue
        prior = _approval_identity(parent, workspace)["fingerprints"]
        if prior not in (published["fingerprints"], accepted["fingerprints"]):
            print(f"meaning-contract gate: an undeclared move predates {revision}")
            continue
        accepted = _approval_identity(revision, workspace)
        print(f"meaning-contract gate: contract decision at {revision}")
    return accepted


def _moved(base, *, since_release=False):
    """Return ``(reverted_release, moved_list)`` comparing ``HEAD`` against ``base`` and the published release."""
    with tempfile.TemporaryDirectory() as workspace:
        head, before = (_approval_identity(revision, workspace) for revision in ("HEAD", base))
        if head["fingerprints"] == before["fingerprints"]:
            return None, []
        if since_release:
            before = _release_reference(base, before, workspace)
            if head["fingerprints"] == before["fingerprints"]:
                return None, []
        release = None if since_release else _latest_release(base)
        if release and head["fingerprints"] == _approval_identity(release, workspace)["fingerprints"]:
            print(f"meaning-contract gate: candidate fingerprint is back to {release}")
            return release, []
    old, new = before["constants"], head["constants"]
    if old is None or new is None:
        return None, ["unknown: the constants of the two trees cannot be compared"]
    return None, (sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))
                  or ["a prompt, schema, version, default or configuration rule"])


def _reverted_files_match(release, touched):
    """True when every touched pipeline module is byte-identical to ``release``."""
    return bool(touched) and not _git("diff", "--name-only", release, "HEAD", "--", *touched).strip()


def _report_declared_move(base):
    """List what an accepted decision covers, so an unrelated constant in the same change is visible."""
    try:
        _reverted, moved = _moved(base)
    except (RuntimeError, subprocess.SubprocessError) as error:
        print(f"::warning::meaning-contract gate: {error}")
        return
    if moved:
        print("::notice::meaning-contract gate: approved installations must approve again; moved: "
              + ", ".join(moved))


def _refuse(moved):
    print("::error::meaning-contract gate: this change makes approved (fact_source=canonical) "
          "installations stop semantic analysis until they approve again:")
    for key in moved:
        print(f"  - {key}")
    print("Keep unrelated values out of the pipeline modules' constants. If the change is intended, "
          'declare "meaning_contract": "constants_changed" in a changes/*.json fragment and describe '
          "the re-approval in its upgrade text.")
    return 1


def main(argv):
    base = argv[1] if len(argv) > 1 else None
    if not base:
        print("meaning-contract gate: no merge base given, skipped")
        return 0
    changed = _git("diff", "--name-only", "-z", base, "HEAD").split("\0")
    if not any(path.startswith("mcs/") for path in changed):
        print("meaning-contract gate: no pipeline module changed")
        return 0
    previous = _version(_git("show", f"{base}:{CANDIDATE}"))
    current = _version(_git("show", f"HEAD:{CANDIDATE}"))
    if not current or current < previous:
        print("::error::meaning-contract gate: missing or decreased contract version")
        return 1
    paths = _module_paths()
    touched = sorted(path for path in changed if path in paths)
    since_release = "--since-release" in argv[2:]
    declared = {} if current > previous else dict(_declarations(base))
    reverted = None
    if not since_release and (current > previous or "constants_changed" in declared.values()):
        _report_declared_move(base)
    else:
        reverted, moved = _moved(base, since_release=since_release)
        if moved:
            return _refuse(moved)
    if current > previous:
        print(f"meaning-contract gate: contract bumped with {len(touched)} module change(s)")
        return 0
    if not touched:
        print("meaning-contract gate: no pipeline module changed")
        return 0
    if reverted and _reverted_files_match(reverted, touched):
        print(f"meaning-contract gate: pipeline module(s) reverted to {reverted}")
        return 0
    if declared:
        path, value = next(iter(declared.items()))
        print(f"meaning-contract gate: explicit {value} declaration in {path}")
        return 0
    print("::error::meaning-contract gate: pipeline modules changed without a contract decision:")
    for path in touched:
        print(f"  - {path}")
    print("Either bump MEANING_CONTRACT_VERSION in mcs/semantic/semantic_candidate.py "
          "(the change alters how facts are interpreted), or add a changes/*.json fragment "
          'with "meaning_contract": "unchanged" (it does not).')
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
