from pathlib import Path
import os,subprocess,xml.etree.ElementTree as ET
def run(label,bad):
    xml=Path(os.environ['RUNNER_TEMP'])/(label+'.xml')
    node="tests/llm/test_local_backend_results.py::test_one_critical_mistake_removes_the_fastest_model_from_every_task"
    p=subprocess.run(['sh','scripts/run_tests.sh',node,'--tb=short','--junitxml='+str(xml)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    if p.returncode!=int(bad):print(p.stdout[-850:])
    assert p.returncode==int(bad)
    case,=list(ET.parse(xml).iter('testcase'))
    assert case.find('skipped') is None and case.find('error') is None
    assert (case.find('failure') is not None)==bad
    print('RESULT',label,'caught' if bad else 'pass',case.get('time'),flush=True)
def toggle(patch,reverse):
    subprocess.run(['git','apply',*(['-R']if reverse else []),'-'],text=True,input=patch,check=True)
f=Path('scripts/evaluation/local_backend_results.py')
original=f.read_text()
def break_task(name):
    f.write_text(original.replace('reason = "critical_mistake"', 'reason = None if name == '+repr(name)+' else "critical_mistake"'))
fixture='diff --git a/tests/llm/local_results_testkit.py b/tests/llm/local_results_testkit.py\nindex 7015fd553..d58a177b3 100644\n--- a/tests/llm/local_results_testkit.py\n+++ b/tests/llm/local_results_testkit.py\n@@ -18,9 +18,19 @@ def small_suite():\n     suite = absolute.load_suite()\n     rules = copy.deepcopy(suite.rules)\n     rules["tasks"]["structured_output"]["min_cases"] = 25\n-    return replace(suite, rules=rules, cases={\n+    cases = {\n         key: case for key, case in suite.cases.items()\n-        if key[0] == suite.new_corpus and not any(fact["kind"] == "request" for fact in case["judge"]["facts"])})\n+        if key[0] == suite.new_corpus and not any(fact["kind"] == "request" for fact in case["judge"]["facts"])}\n+    # Ranking needs both lengths and all 75 attempts. Keep the ends and every event\n+    # in order, leaving the full-length input to the extraction benchmarks.\n+    for case in cases.values():\n+        if case["judge"]["length"] == "long":\n+            lines = case["body"].splitlines()\n+            events = case["judge"]["timeline"]\n+            case["body"] = "\\n".join(\n+                line for i, line in enumerate(lines)\n+                if i in (0, len(lines) - 1) or any(event["quote"] in line for event in events))\n+    return replace(suite, rules=rules, cases=cases)\n \n \n SUITE = small_suite()\n'
assertions='diff --git a/tests/llm/test_local_backend_results.py b/tests/llm/test_local_backend_results.py\nindex 72b19ffcc..4db18e4b8 100644\n--- a/tests/llm/test_local_backend_results.py\n+++ b/tests/llm/test_local_backend_results.py\n@@ -74,6 +74,9 @@ def test_one_critical_mistake_removes_the_fastest_model_from_every_task():\n     report = conclude(Model("a"), Model("b", 1.0, change=at("lm-dose", kit.critical, 3)), Model("c", 9.0))\n     for task in ("extraction", "summary", "structured_output"):\n         assert decision(report, task) == ("recommend", "faster_with_quality", [2])\n+    # This suite has no request examples, but the same critical error still disqualifies the model.\n+    assert decision(report, "tasks_deadlines") == ("none", "no_eligible_model", [])\n+    for task in kit.absolute.TASKS:\n         assert reasons(report, 1, task) == ("ineligible", ["critical_mistake"])\n     assert report["models"][1]["critical"] >= 1\n \n'
try:
    run('revised',False)
    toggle(assertions,True)
    toggle(fixture,True)
    run('original',False)
    break_task('summary')
    run('original-summary',True)
    toggle(fixture,False)
    run('smaller-summary',True)
    break_task('tasks_deadlines')
    run('old-check-no-deadline',False)
    toggle(assertions,False)
    run('new-check-deadline',True)
    break_task('summary')
    run('new-check-summary',True)
    print('PASS real ranking regressions detected')
finally:
    f.write_text(original)
