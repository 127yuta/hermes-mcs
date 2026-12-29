"""CI workflow guards: bounded jobs, complete failure output, a weekly run
and a macOS lane."""
import importlib.util
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = [ROOT / ".github/workflows" / name
             for name in ("ci.yml", "fresh-install.yml", "release-notes.yml", "main-sync.yml",
                          "main-check.yml", "pr-review-signal.yml")]


def _jobs(text):
    """Job name -> job block text (two-space keys under ``jobs:``)."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_has_a_timeout(workflow):
    jobs = _jobs(workflow.read_text())
    assert jobs
    for name, block in jobs.items():
        assert re.search(r"^    timeout-minutes: \d+$", block, re.M), name


def test_ci_reports_every_failure_and_runs_weekly():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert not re.search(r"run_tests\.sh[^\n]*\s-x\b", text)
    assert "--maxfail" not in text
    assert re.search(r"^  schedule:\n    - cron: \"[^\"]+\"$", text, re.M)


def test_ci_has_a_macos_lane_with_the_pinned_actions():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    jobs = _jobs(text)
    mac = [name for name, block in jobs.items() if "runs-on: macos-latest" in block]
    # only the test slices pay macOS minutes; the macos gate judges on ubuntu
    assert mac == ["pytest-macos"]
    assert "runs-on: ubuntu-latest" in jobs["macos"]
    linux = jobs["pytest-linux"]
    for action in ("actions/checkout@", "actions/setup-python@"):
        pin = re.search(re.escape(action) + r"[0-9a-f]{40}", linux)[0]
        assert pin in jobs["pytest-macos"]
    assert 'python-version: "3.14"' in jobs["pytest-macos"]
    assert "python3 ci/run_pytest_groups.py macos" in jobs["pytest-macos"]


def test_fresh_install_bounds_pr_concurrency_but_preserves_both_modes_and_runtime_paths():
    text = (ROOT / ".github/workflows/fresh-install.yml").read_text()
    events = text.split("\npermissions:", 1)[0]
    assert "tags: ['v*']" in events and "  schedule:" in events and "  workflow_dispatch:" in events
    assert events.count("    paths:") == 1
    paths = events.split("\n  pull_request:\n", 1)[1].split("\n  schedule:", 1)[0].split("    paths:\n", 1)[1]
    patterns = [line.strip().removeprefix("- ").strip("'") for line in paths.splitlines()]
    assert {"install.sh", "deployment/**", "scripts/**", "mcs/**", "mcs_standalone/**", "adapters/**",
            "hermes_plugin/**", "lineworks_adapter/**", "pyproject.toml", ".github/workflows/fresh-install.yml"} <= set(patterns)
    exclusions = {pattern for pattern in patterns if pattern.startswith("!")}
    assert exclusions == {"!scripts/development/**", "!scripts/diagnostics/**", "!scripts/evaluation/**",
                          "!mcs/views/local_chat/**/*.js", "!mcs/views/local_chat/**/*.css",
                          "!mcs/views/local_chat/**/*.html"}
    for pattern in exclusions:
        assert patterns.index(pattern.split("/")[0][1:] + "/**") < patterns.index(pattern)
    install = _jobs(text)["install"]
    assert "mode: [standalone, hermes]" in install and "fail-fast: false" in install
    assert "max-parallel: ${{ github.event_name == 'pull_request' && 1 || 2 }}" in install
    assert install.index("- name: block real services") < install.index("- name: preflight")


def test_parallel_test_lanes_keep_diagnostics_and_pinned_dependency_caches():
    jobs = _jobs((ROOT / ".github/workflows/ci.yml").read_text())
    setup_uv = "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951"
    uv_version = 'version: "0.14.0"'
    for name in ("lint", "pytest-linux", "pytest-macos", "standalone-sdk", "hermes-integration"):
        assert setup_uv in jobs[name]
        assert uv_version in jobs[name]
        # Keep setup-uv's event-aware cache policy; never cache venvs or results.
        assert "enable-cache: true" not in jobs[name]
    for workflow in ("check.yml", "main-check.yml", "ocr-install.yml", "copilot-setup-steps.yml"):
        text = (ROOT / ".github/workflows" / workflow).read_text()
        assert setup_uv in text and uv_version in text, workflow
    for name in ("hygiene", "incident-gates", "scope", "lint-test", "macos"):
        assert setup_uv not in jobs[name]
    for name, lane in (("pytest-linux", "linux"), ("pytest-macos", "macos")):
        block = jobs[name]
        assert f"python3 ci/run_pytest_groups.py {lane}" in block
        assert "uv venv --python 3.14 --managed-python .venv" in block
        assert "cache-python: true" in block
        # Upload both reports even on failure, but never start either step after cancellation.
        uploads = block.split("      - name: shard reports\n", 1)[1]
        reports, diagnostics = uploads.split("      - name: pytest diagnostics\n", 1)
        for step in (reports, diagnostics):
            assert step.splitlines()[0].strip() == "if: ${{ !cancelled() }}"
        assert "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in diagnostics
        assert "path: ${{ runner.temp }}/mcs-pytest-*/" in diagnostics
        assert "retention-days: 7" in diagnostics and "if-no-files-found: ignore" in diagnostics
        # each re-run attempt keeps its own diagnostics under a new name
        assert f"name: pytest-{lane}-${{{{ matrix.slice }}}}-${{{{ github.run_attempt }}}}" in diagnostics


@pytest.mark.parametrize('changed_vector,other_key,expected', [
    (False, False, 0),
    (True, False, 1),
    (False, True, 1),
])
def test_ci_secret_scan_exempts_only_exact_public_vector_bytes(tmp_path, changed_vector, other_key, expected):
    text = (ROOT / '.github/workflows/ci.yml').read_text()
    block = re.search(r'^      - name: secret pattern scan\n        run: \|\n(.*?)(?=^      - name:|\Z)',
                      text, re.M | re.S)[1]
    vector = 'adapters/sdc/contracts/releases/signature-vectors.json'
    target = tmp_path / vector
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT / vector).read_bytes() + (b'\n' if changed_vector else b''))
    paths = [vector]
    if other_key:
        (tmp_path / 'unexpected.txt').write_text('API_KEY=' + 'sk' + '-' + 'a' * 32)
        paths.append('unexpected.txt')
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', 'add', '--', *paths], cwd=tmp_path, check=True)
    result = subprocess.run(['sh', '-eu', '-c', textwrap.dedent(block)], cwd=tmp_path,
                            text=True, capture_output=True)
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert 'possible secret committed' in result.stdout


DOCS_EVENTS = ("if: ${{ !cancelled() && (github.event_name == 'pull_request' "
               "|| github.event_name == 'workflow_dispatch') }}")


def test_documentation_drift_is_checked_in_independent_fast_lane():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    jobs = _jobs(text)
    assert text.count("- name: check generated docs on PR") == 1
    assert "check generated docs on PR" not in jobs["lint-test"]
    hygiene = jobs["hygiene"]
    assert "runs-on: ubuntu-latest" in hygiene
    assert "needs:" not in hygiene  # no dependency on slow or failing tests
    assert "continue-on-error" not in hygiene
    assert "fetch-depth: 0" in hygiene  # the merge base must be reachable
    setup, drift = hygiene.split("      - uses: actions/setup-python@", 1)[1].split(
        "      - name: check generated docs on PR", 1)
    assert setup.startswith("6d4fd22b20465ccc0f7354476588e8df7c9ca0e0")
    assert 'python-version: "3.14"' in setup
    # workflow_dispatch: main-sync re-runs CI that way after updating a PR branch
    assert DOCS_EVENTS in setup.split("      - name: resolve hygiene merge base\n", 1)[0]
    assert "contents: read" in hygiene and "pull-requests: read" in hygiene
    assert "persist-credentials: false" in hygiene and ": write" not in hygiene
    resolver = setup.split("      - name: resolve hygiene merge base\n", 1)[1]
    assert "id: comparison" in resolver and DOCS_EVENTS in resolver
    assert "PR_HEAD_SHA: ${{ github.event.pull_request.head.sha }}" in resolver
    assert "PR_NUMBER: ${{ inputs.pr_number || '' }}" in resolver
    assert "DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}" in resolver
    assert "GH_TOKEN: ${{ inputs.pr_number && github.token || '' }}" in resolver
    assert 'run: python3 ci/hygiene_base.py >> "$GITHUB_OUTPUT"' in resolver
    assert "GH_TOKEN:" not in drift
    assert 'python3 scripts/development/update_readme.py --check --base "$base"' in drift
    assert "git diff --exit-code" not in drift  # DEVELOPMENT.md is not regenerated in PRs


@pytest.mark.parametrize("step_name,script,arguments", [
    ("check generated docs on PR", "scripts/development/update_readme.py", ["--check", "--base"]),
    ("require runtime change records on PR", "scripts/development/release_notes.py", ["check", "--base"]),
    ("meaning-contract gate on PR", "ci/meaning_contract_gate.py", []),
    ("stored-result gate on PR", "ci/stored_result_identity.py", []),
])
@pytest.mark.parametrize("generator_exit", [0, 1])
def test_fast_hygiene_step_checks_against_the_merge_base(tmp_path, generator_exit, step_name, script, arguments):
    # Execute the unchanged workflow shell against a synthetic generator/repo.
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    step = _jobs(workflow)["hygiene"].split(f"      - name: {step_name}\n", 1)[1].split("\n      - ", 1)[0]
    assert "if: ${{ !cancelled() && steps.comparison.outcome == 'success' }}" in step
    assert "base: ${{ steps.comparison.outputs.base }}" in step
    block = step.split("        run: ", 1)[1].splitlines()[0]
    generator = tmp_path / script
    generator.parent.mkdir(parents=True)
    generator.write_text("import sys\nfrom pathlib import Path\n"
                         "Path('args').write_text(' '.join(sys.argv[1:]))\n"
                         f"sys.exit({generator_exit})\n")

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t",
                               "-c", "user.email=t@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "pr")
    git("commit", "-q", "--allow-empty", "-m", "pr")
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "--detach", base)
    git("merge", "-q", "--no-ff", "-m", "merge ref", head)
    env = {"PATH": os.environ["PATH"], "PR_HEAD_SHA": head, "GITHUB_EVENT_NAME": "pull_request",
           "GITHUB_SHA": git("rev-parse", "HEAD")}
    output = subprocess.check_output([sys.executable, str(ROOT / "ci/hygiene_base.py")],
                                     cwd=tmp_path, env=env, text=True)
    assert output == f"base={base}\n"
    result = subprocess.run(["bash", "-eu", "-c", block], cwd=tmp_path,
                            env={"PATH": env["PATH"], "base": base},
                            capture_output=True, text=True)
    assert result.returncode == generator_exit, result.stdout + result.stderr
    assert (tmp_path / "args").read_text().split() == [*arguments, base]


@pytest.mark.parametrize("pr_touches_tables", [False, True])
def test_hygiene_blames_a_pr_only_for_its_own_change_after_main_moved(tmp_path, pr_touches_tables):
    spec = importlib.util.spec_from_file_location("update_readme_base", ROOT / "scripts/development/update_readme.py")
    update_readme = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(update_readme)
    doc = tmp_path / "docs/development/DEVELOPMENT.md"
    doc.parent.mkdir(parents=True)

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t",
                               "-c", "user.email=t@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(message, table=None):
        if table:
            doc.write_text(f"<!-- BEGIN GENERATED:modules -->\n{table}\n<!-- END GENERATED:modules -->\n")
        git("add", ".")
        git("commit", "-q", "--allow-empty", "-m", message)
        return git("rev-parse", "HEAD")

    def resolve(head):
        return subprocess.run([sys.executable, str(ROOT / "ci/hygiene_base.py")], cwd=tmp_path,
                              env={"PATH": os.environ["PATH"], "GITHUB_EVENT_NAME": "pull_request",
                                   "PR_HEAD_SHA": head, "GITHUB_SHA": git("rev-parse", "HEAD")},
                              capture_output=True, text=True)

    git("init", "-q", "-b", "main")
    opened_on = commit("base", "old")
    main = commit("main-sync rewrites the table", "new")
    git("checkout", "-q", "-b", "pr", opened_on)
    head = commit("pr", "edited by the pr" if pr_touches_tables else None)

    # The branch itself is not what GitHub merged: stop instead of guessing a base.
    refused = resolve(head)
    assert refused.returncode != 0 and refused.stdout == ""
    assert "not a pull_request merge commit" in refused.stderr

    git("checkout", "-q", "--detach", main)
    git("merge", "-q", "--no-ff", "-X", "theirs", "-m", "merge ref", head)
    assert resolve(main).returncode != 0  # a merge of some other head
    resolved = resolve(head)
    assert resolved.stdout == f"base={main}\n", resolved.stderr
    # The decision update_readme.py --check --base makes about the resolved base.
    touched = update_readme.touched_dev_blocks(doc.read_text(), git("show", f"{main}:docs/development/DEVELOPMENT.md"))
    assert touched == (["modules"] if pr_touches_tables else [])


def test_main_sync_keeps_its_push_key_on_main_and_never_runs_pr_code():
    text = (ROOT / ".github/workflows/main-sync.yml").read_text()
    head, _ = text.split("\njobs:\n", 1)
    assert "  push:\n    branches: [main]" in head
    assert "pull_request" not in head  # no PR-triggered run can reach the key
    assert "permissions: {}" in head
    jobs = _jobs(text)
    assert set(jobs) == {"dev-doc", "update-prs"}
    for name, block in jobs.items():
        assert re.search(r"^    timeout-minutes: \d+$", block, re.M), name
        assert "ref: main" in block, name
    doc = jobs["dev-doc"]
    assert "if: github.ref == 'refs/heads/main'" in doc
    assert "environment: main-docs" in doc
    assert "contents: read" in doc and "write" not in doc.split("steps:")[0]
    assert "update_readme.py --dev-doc" in doc
    assert '" M docs/development/DEVELOPMENT.md"' in doc  # nothing else is committed
    assert "--force" not in doc and "push -f" not in doc
    sync = jobs["update-prs"]
    assert "persist-credentials: false" in sync
    assert "if: ${{ !cancelled() }}" in sync
    assert "python3 ci/pr_branch_sync.py" in sync
    assert "environment: main-sync" in sync  # the maintainer token is readable only from main
    assert "SYNC_PUSH_TOKEN: ${{ secrets.SYNC_PUSH_TOKEN }}" in sync
    assert "SYNC_PUSH_TOKEN" not in doc


def test_test_matrices_finish_every_slice_with_their_own_artifacts():
    # Each slice is a separate hosted runner: one failing slice must not cancel
    # the others, and every slice keeps its own report and diagnostics. The
    # gates' fail-closed verdicts are pinned in test_ci_scope_gates.py.
    jobs = _jobs((ROOT / ".github/workflows/ci.yml").read_text())
    for lane in ("linux", "macos"):
        block = jobs[f"pytest-{lane}"]
        assert "fail-fast: false" in block
        assert f"name: pytest-report-{lane}-${{{{ matrix.slice }}}}" in block
        assert f"name: pytest-{lane}-${{{{ matrix.slice }}}}-${{{{ github.run_attempt }}}}" in block


def test_perf_budgets_run_serially_after_the_shards_on_slice_one_only():
    # Wall-time budgets are meaningless next to competing test processes:
    # slice 1 runs the perf-marked tests serially after its shards finish,
    # on tag pushes, the weekly schedule and manual runs only. The gates'
    # fail-closed verdicts are pinned in test_ci_scope_gates.py.
    jobs = _jobs((ROOT / ".github/workflows/ci.yml").read_text())
    block = jobs["pytest-linux"]
    pytest_step = block.split("      - name: pytest\n", 1)[1]
    perf = pytest_step.split("      - name: pytest perf (serial)\n", 1)[1]
    record = perf.split("      - name: record perf result\n", 1)[1]
    for step in (perf, record):
        assert "matrix.slice == 1 && github.event_name != 'pull_request'" in step
    assert "id: perf" in perf
    # a perf failure (or an empty collection, pytest exit 5) fails the job
    assert "continue-on-error" not in perf
    assert "run_tests.sh tests/homecare/test_perf_pharmacy_drug_timeline.py tests/homecare/test_perf_pharmacy_expected.py tests/notify/test_perf_cards.py tests/views/test_perf_cross_patient.py -m perf" in perf
    # the perf junit/log ride the slice's own diagnostics artifact glob
    assert "mcs-pytest-perf-linux" in perf
    # A prior failure still records the skipped perf run. A cancellation stops here.
    assert record.splitlines()[0].strip() == (
        "if: ${{ !cancelled() && matrix.slice == 1 && github.event_name != 'pull_request' }}")
    assert "PERF_OUTCOME: ${{ steps.perf.outcome }}" in record
    assert "perf-result.txt" in record
    # Native macOS checks have no perf step.
    assert "pytest perf" not in jobs["pytest-macos"]


@pytest.mark.parametrize('result,open_issues,newer_run,expected', [
    ('failure', '', '', 'create'),
    ('failure', '7', '', None),        # one issue for as long as main fails
    ('success', '7', '', 'close 7'),
    ('success', '', '', None),
    ('failure', '', '100 success', None),  # an old check run again says nothing about main now
    ('success', '7', '100 failure', None),
    ('failure', '', '100 null', 'create'),       # a newer run that waits or was cancelled has no result
    ('success', '7', '100 cancelled', 'close 7'),
])
def test_main_check_keeps_one_issue_while_main_fails(tmp_path, result, open_issues, newer_run, expected):
    block = _jobs((ROOT / '.github/workflows/main-check.yml').read_text())['report']
    script = textwrap.dedent(re.search(r'^        run: \|\n(.*)\Z', block, re.M | re.S)[1])
    gh = tmp_path / 'gh'
    gh.write_text('#!/bin/sh\ncase "$*" in *main-check.yml/runs*) printf "%s\\n" "$NEWER" "99 null" "98 failure"; exit;; esac\n'
                  'if [ "$1" = api ]; then printf %s "$OPEN"; else echo "$2 $3" >> "$CALLS"; '
                  'printf "%s\\n" "$@" > "$CALLS.args"; fi\n')
    gh.chmod(0o755)
    calls = tmp_path / 'calls'
    subprocess.run(['bash', '-c', script], check=True, env={
        'PATH': f'{tmp_path}:{os.environ["PATH"]}', 'OPEN': open_issues, 'NEWER': newer_run, 'RUN_ID': '99',
        'CALLS': str(calls), 'GH_REPO': 'o/r',
        'RESULT': result, 'SHA': 'a' * 40, 'RUN_URL': 'https://example.invalid/run'})
    if expected is None:
        assert not calls.exists()
        return
    assert calls.read_text().startswith(expected) and len(calls.read_text().splitlines()) == 1
    if expected == 'create':
        # the marker the next run looks for opens the body
        assert '\n<!-- main-check -->\n' in (tmp_path / 'calls.args').read_text()


def test_only_the_job_without_the_code_of_main_can_write_issues():
    jobs = _jobs((ROOT / '.github/workflows/main-check.yml').read_text())
    assert [name for name, block in jobs.items() if 'issues: write' in block] == ['report']
    assert 'uses:' not in jobs['report'] and 'git ' not in jobs['report']


@pytest.mark.parametrize('tag,source,ancestor,gate,passes,compared', [
    ('v9.9.9', 'local', 'b' * 40, 0, True, True),
    ('v9.9.9', 'local', 'b' * 40, 1, False, True),  # an undeclared move since the release fails main
    ('v9.9.9', 'late', 'b' * 40, 1, False, True),   # published after checkout
    ('v9.9.9', 'missing', 'b' * 40, 1, True, False),
    ('', 'none', 'b' * 40, 1, True, False),          # no release: warn without opening an issue
    ('v9.9.9', 'local', '', 0, False, False),       # no common ancestor must fail
])
def test_main_check_compares_the_approval_fingerprint_with_the_release(
        tmp_path, tag, source, ancestor, gate, passes, compared):
    block = _jobs((ROOT / '.github/workflows/main-check.yml').read_text())['static']
    assert 'fetch-depth: 0' in block
    step = block.split('- name: approval fingerprint since the published release\n')[1]
    script = textwrap.dedent(re.search(r'^        run: \|\n((?:          .*\n?|\n)+)', step, re.M)[1])
    for name, body in {
            'python3': 'case "$1" in ci/published_release.py) echo "tag=$TAG";; '
                       'ci/meaning_contract_gate.py) echo "$2 $3" > "$CALLS"; exit "$GATE";; *) exit 9;; esac',
            'git': 'case "$*" in "show-ref --verify --quiet refs/tags/$TAG") [ "$SOURCE" = local ];; '
                   '"fetch --no-tags origin refs/tags/$TAG:refs/tags/$TAG") touch "$CALLS.fetch"; [ "$SOURCE" = late ];; '
                   '"merge-base refs/tags/$TAG HEAD") [ -n "$ANCESTOR" ] && echo "$ANCESTOR";; *) exit 9;; esac'}.items():
        (tmp_path / name).write_text(f'#!/bin/sh\n{body}\n')
        (tmp_path / name).chmod(0o755)
    calls = tmp_path / 'calls'
    # GitHub runs a step without `shell:` as `bash -e`
    result = subprocess.run(['bash', '-e', '-c', script], capture_output=True, text=True, env={
        'PATH': f'{tmp_path}:{os.environ["PATH"]}', 'TAG': tag, 'ANCESTOR': ancestor, 'GATE': str(gate),
        'CALLS': str(calls), 'SOURCE': source})
    assert (result.returncode == 0) is passes
    assert calls.exists() is compared
    assert calls.with_suffix('.fetch').exists() is (source in ('late', 'missing'))
    if compared:
        assert calls.read_text().strip() == ancestor + ' --since-release'
    assert ('::warning::' in result.stdout) is (not tag or source == 'missing')
