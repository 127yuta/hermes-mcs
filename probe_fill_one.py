"""Prove that three targeted production mutations are caught by the retained tests."""
from pathlib import Path
import os
import subprocess
import xml.etree.ElementTree as ET


def mutate(items):
    for filename, old, new, _target in items:
        path = Path(filename)
        original = path.read_text()
        assert original.count(old) == 1, filename
        path.write_text(original.replace(old, new))


MUTANTS = [
    ("mcs/semantic/semantic_candidate.py",
     "if key.isupper() and key not in _RUNTIME_STATE.get(name, ())})",
     "if key.isupper() and key != \"EXTRACTION_KINDS\" and key not in _RUNTIME_STATE.get(name, ())})",
     "tests/core/test_current_message_read_scope.py::test_extraction_kinds_change_the_loaded_candidate_contract"),
    ("scripts/evaluation/local_backend_results.py",
     "if report[\"critical\"] or verdict == \"critical\":",
     "if verdict == \"critical\":",
     "tests/llm/test_local_backend_results.py::test_one_critical_mistake_removes_the_fastest_model_from_every_task"),
    ("mcs/core/ledger/ledger_semantic_sources.py",
     "if invalidated_roots is None or key not in invalidated_roots:",
     "if True:",
     "tests/core/test_thread_projection_invalidation_batch.py::test_each_save_invalidates_each_changed_thread_once"),
]
TARGETS = [item[3] for item in MUTANTS]


def run(nodes, tag, expected_code):
    xml = Path(os.environ["RUNNER_TEMP"]) / (tag + ".xml")
    proc = subprocess.run(
        ["sh", "scripts/run_tests.sh", *nodes, "--tb=short", "-o", "junit_family=xunit1", "--junitxml=" + str(xml)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != expected_code:
        print(proc.stdout[-4000:])
    assert proc.returncode == expected_code, (tag, proc.returncode, expected_code)
    return list(ET.parse(xml).iter("testcase"))


normal = run([
    "tests/adapters/discord/test_mcs_discord_delivery.py::test_crash_after_second_part_resumes_without_dupes",
    "tests/adapters/discord/test_mcs_discord_supervisor.py::test_supervisor_registers_and_stops",
    "tests/adapters/standalone/test_standalone_runtime.py::test_nonregular_private_input_is_rejected_without_waiting_for_a_writer",
    "tests/llm/test_local_backend_results.py",
    TARGETS[0],
    TARGETS[2],
], "normal", 0)
assert sum(case.find("skipped") is None for case in normal) > 120
print("RESULT normal pass", len(normal), flush=True)

mutate(MUTANTS)
cases = run(TARGETS, "mutations", 1)
changed = {
    case.get("file") + "::" + case.get("name").split("[")[0]
    for case in cases
    if case.find("failure") is not None
}
assert changed == set(TARGETS) and not any(case.find("error") is not None for case in cases), changed
print("PASS all three mutations are caught", sorted(changed), flush=True)
