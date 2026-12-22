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
``"meaning_contract": "constants_changed"`` declaration.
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
# Runs in its own process per tree: the flat import path can hold only one copy.
_PROBE = """
import importlib, json, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/mcs"]
import _mcs_path
import semantic_candidate as candidate
constants = {}
for name in candidate._MODULES:
    for key, value in vars(importlib.import_module(name)).items():
        if key.isupper() and key not in candidate._RUNTIME_STATE.get(name, ()):
            constants[name + "." + key] = candidate.payload_hash(candidate._constant(value, meaning=True))
print(json.dumps({"fingerprint": candidate.candidate_fingerprint({}), "constants": constants}))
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
    """Return the default-config fingerprint of one committed tree, computed away from any real data.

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
    result = subprocess.run([sys.executable, "-c", _PROBE, str(tree)], cwd=home, env=env,
                            capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"cannot compute the candidate fingerprint of {revision}:\n{result.stderr[-2000:]}")
    return json.loads(result.stdout.splitlines()[-1])


def _latest_release(base):
    """Return the newest release tag the merge base contains, or None."""
    result = subprocess.run(["git", "-C", str(ROOT), "describe", "--tags", "--abbrev=0",
                             "--match", "v[0-9]*.[0-9]*.[0-9]*", "--exclude", "*-*", base],
                            capture_output=True, text=True, timeout=60)
    return result.stdout.strip() or None


def _declarations(base):
    """Yield (path, value) for each meaning_contract declaration this change adds."""
    for path in _git("diff", "--name-only", "-z", "--diff-filter=AM", base, "HEAD", "--", "changes").split("\0"):
        if not path.endswith(".json"):
            continue
        try:
            fragment = json.loads(_git("show", f"HEAD:{path}"))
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


def _approval_lapses(base):
    """Report a fingerprint that neither the merge base nor the latest release has."""
    with tempfile.TemporaryDirectory() as workspace:
        head, before = (_approval_identity(revision, workspace) for revision in ("HEAD", base))
        if head["fingerprint"] == before["fingerprint"]:
            return False
        release = _latest_release(base)
        if release and head["fingerprint"] == _approval_identity(release, workspace)["fingerprint"]:
            print(f"meaning-contract gate: candidate fingerprint is back to {release}")
            return False
    old, new = before["constants"], head["constants"]
    moved = sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))
    print("::error::meaning-contract gate: this change makes approved (fact_source=canonical) "
          "installations stop semantic analysis until they approve again:")
    for key in moved or ["a prompt, schema, version or default setting"]:
        print(f"  - {key}")
    print("Keep unrelated values out of the pipeline modules' constants. If the change is intended, "
          'declare "meaning_contract": "constants_changed" in a changes/*.json fragment and describe '
          "the re-approval in its upgrade text.")
    return True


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
    if current > previous:
        print(f"meaning-contract gate: contract bumped with {len(touched)} module change(s)")
        return 0
    declared = dict(_declarations(base))
    if "constants_changed" not in declared.values() and _approval_lapses(base):
        return 1
    if not touched:
        print("meaning-contract gate: no pipeline module changed")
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
