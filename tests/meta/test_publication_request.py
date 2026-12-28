"""publication_request.py (W12 hint生成) を合成envで検証。"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "development" / "publication_request.py"

ENV = {
    'REPOSITORY_ID': '12345',
    'REF_NAME': 'v1.2.3',
    'SHA': 'a' * 40,
    'HEAD_COMMIT_ID': 'b' * 40,
    'RUN_ID': '987654',
    'RUN_ATTEMPT': '2',
}


def _run(tmp_path, env_over=None, extra=()):
    env = dict(os.environ)
    env.update(ENV)
    env.update(env_over or {})
    out = tmp_path / 'publication-request.json'
    return subprocess.run([sys.executable, str(SCRIPT), str(out), *extra],
                          capture_output=True, text=True, timeout=15, env=env), out


def test_hint_contains_only_allowed_fields(tmp_path):
    result, out = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['schema_version'] == 'mcs.publication-request-hint.v1'
    assert doc['repository_id'] == 12345
    assert doc['tag'] == 'v1.2.3'
    assert doc['tag_oid'] == 'a' * 40
    assert doc['source_sha'] == 'b' * 40
    assert doc['upstream_run_id'] == 987654
    assert doc['upstream_run_attempt'] == 2
    assert out.stat().st_size <= 4096


def test_missing_head_commit_yields_null_source(tmp_path):
    result, out = _run(tmp_path, {'HEAD_COMMIT_ID': ''})
    assert result.returncode == 0
    assert json.loads(out.read_text())['source_sha'] is None


def test_missing_required_env_fails(tmp_path):
    result, out = _run(tmp_path, {'REPOSITORY_ID': ''})
    assert result.returncode != 0
    assert not out.exists()


def test_publication_job_checks_out_exact_event_source_without_credentials():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    job = workflow.split("  publication-request:\n", 1)[1].split("\n  scope:", 1)[0]
    assert "if: github.event_name == 'push'" in job
    assert "runs-on: ubuntu-latest" in job
    checkout, execute = job.split("      - name: write publication request hint", 1)
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in checkout
    assert "ref: ${{ github.sha }}" in checkout
    assert "persist-credentials: false" in checkout
    assert "run: python3 scripts/development/publication_request.py" in execute
    assert "permissions:" not in job  # inherits contents:read, never write
    assert "contents: read" in workflow.split("jobs:", 1)[0]
    assert "secrets." not in job
    assert "if-no-files-found: error" in job


def test_hint_needs_checkout_and_succeeds_from_synthetic_workspace(tmp_path):
    # No remote request, tag creation or artifact upload. The same relative
    # command fails before checkout and runs once its tracked source exists.
    import shutil

    env = dict(os.environ, **ENV)
    command = [sys.executable, "scripts/development/publication_request.py"]
    before = subprocess.run(command, cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=15)
    assert before.returncode == 2
    assert not (tmp_path / "publication-request.json").exists()
    target = tmp_path / "scripts/development/publication_request.py"
    target.parent.mkdir(parents=True)
    shutil.copyfile(SCRIPT, target)
    after = subprocess.run(command, cwd=tmp_path, env=env,
                           capture_output=True, text=True, timeout=15)
    assert after.returncode == 0, after.stderr
    hint = json.loads((tmp_path / "publication-request.json").read_text())
    assert hint["tag_oid"] == ENV["SHA"]
    assert hint["repository_id"] == int(ENV["REPOSITORY_ID"])


def _publish_step(name):
    import re
    import textwrap

    workflow = (ROOT / ".github/workflows/release-publish.yml").read_text()
    step = workflow.split(f"      - name: {name}\n", 1)[1]
    script = step.split("        run: |\n", 1)[1]
    return textwrap.dedent(re.split(r"\n {0,9}\S", script, maxsplit=1)[0])


def test_route_downloads_hint_once_and_excludes_only_install_release(tmp_path):
    from scripts.development.release_install_only import TAG

    script = _publish_step("select central publication target")
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/sh
set -eu
[ "$*" = "run download 42 -n publication-request -D hint --repo synthetic/repo" ]
echo attempt >> attempts
[ "$FAIL_DOWNLOAD" != yes ] || exit 7
mkdir -p "$7"
printf '%s' "$HINT" > "$7/publication-request.json"
""")
    gh.chmod(0o700)
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o700)
    (tmp_path / "python3").symlink_to(sys.executable)
    assert TAG == "v1.5.3"
    cases = [
        ("workflow_run", "yes", "", "publication-request"),
        ("workflow_run", "", "", "hint/publication-request.json"),
        ("workflow_run", "", "{}", "publication-request tag missing"),
        ("workflow_run", "", " " * 4097, "publication-request exceeds 4 KiB"),
        ("workflow_dispatch", "", "", ""),
        ("workflow_run", "", json.dumps({"tag": TAG}), ""),
        ("workflow_run", "", json.dumps({"tag": "v1.5.4", "value": "x\nhint=other"}, indent=2), ""),
        ("workflow_run", "", json.dumps({"tag": "v1.5.30"}), ""),
    ]
    for index, (event, fail, hint, diagnostic) in enumerate(cases):
        work = tmp_path / str(index)
        work.mkdir()
        output = work / "output"
        output.touch()
        result = subprocess.run(["bash", "-c", script], cwd=work, timeout=10, capture_output=True, text=True,
                                env={"PATH": str(tmp_path) + os.pathsep + os.defpath,
                                     "GITHUB_EVENT_NAME": event, "REPO": "synthetic/repo", "UPSTREAM_RUN_ID": "42",
                                     "GITHUB_OUTPUT": str(output), "FAIL_DOWNLOAD": fail, "HINT": hint})
        assert (result.returncode == 0) == (not diagnostic), result
        if event == "workflow_dispatch":
            assert not (work / "attempts").exists()
        else:
            assert len((work / "attempts").read_text().splitlines()) == (6 if fail else 1)
        if diagnostic and not hint:
            assert "::error::" in result.stdout and diagnostic in result.stdout
        elif diagnostic:
            assert diagnostic in result.stderr
        if not diagnostic and hint and json.loads(hint)["tag"] != TAG:
            line, = output.read_text().splitlines()
            assert line.startswith("hint=") and json.loads(line[5:]) == json.loads(hint)
        else:
            assert not output.read_bytes()


def test_identify_uses_only_the_routed_hint_or_signed_dispatch_source(tmp_path):
    script = _publish_step("fetch upstream hint and acceptance artifacts")
    python3 = tmp_path / "python3"
    python3.write_text("""#!/bin/sh
set -eu
case "$1" in
    -c) exec "$PYTHON" "$@" ;;
    scripts/development/check_release_publish_config.py) echo check >> calls; exit 0 ;;
    scripts/development/fetch_release_acceptance.py)
        [ "$2 $3 $4 $5 $6 $7" = "--acceptance-id aid --request-id rid --pins deployment/release-publisher/pins.json" ]
        echo fetch >> calls ;;
    scripts/development/collect_release_acceptance.py)
        [ "$2 $3 $4 $5 $6 $7" = "--tag v1.5.4 --run-id 42 --run-attempt 1" ]
        echo collect >> calls ;;
    *) exit 8 ;;
esac
mkdir -p acceptance
echo '{}' > acceptance/acceptance.json
""")
    python3.chmod(0o700)
    for event in ("workflow_dispatch", "workflow_run"):
        work = tmp_path / event
        work.mkdir()
        hint = json.dumps({"tag": "v1.5.4", "source_sha": "a" * 40})
        result = subprocess.run(["bash", "-c", script], cwd=work, timeout=10, capture_output=True, text=True,
                                env={"PATH": str(tmp_path) + os.pathsep + os.defpath, "PYTHON": sys.executable,
                                     "GITHUB_EVENT_NAME": event, "PUBLICATION_HINT": hint, "UPSTREAM_RUN_ID": "42",
                                     "INPUT_REQUEST_ID": "rid", "INPUT_ACCEPTANCE_ID": "aid",
                                     "UPSTREAM_RUN_ATTEMPT": "1", "REPOSITORY_ID": "12345",
                                     "REPOSITORY_OWNER_ID": "777", "MCS_RELEASE_POLICY_SHA256": "f" * 64})
        assert result.returncode == 0, result
        assert (work / "acceptance/acceptance.json").exists()
        calls = (work / "calls").read_text().splitlines()
        if event == "workflow_dispatch":
            assert not (work / "hint").exists()
            assert calls == ["check", "fetch"]
        else:
            assert json.loads((work / "hint/publication-request.json").read_text()) == json.loads(hint)
            assert calls == ["check", "collect"]


def test_resolve_ignores_a_leftover_hint_on_manual_recovery(tmp_path):
    script = 'python3() { printf "%s\\n" "$@"; }\n' + _publish_step("resolve build request (PUB10)")
    (tmp_path / "hint").mkdir()
    (tmp_path / "hint/publication-request.json").write_text('{"tag":"v1.5.4"}')
    for event in ("workflow_dispatch", "workflow_run"):
        result = subprocess.run(["bash", "-c", script], cwd=tmp_path, timeout=10, capture_output=True, text=True,
                                env={"GITHUB_EVENT_NAME": event, "REQUEST_ID": "rid", "ACCEPTANCE_ID": "aid"})
        assert result.returncode == 0, result
        args = result.stdout.splitlines()
        assert args[:2] == ["scripts/development/build_request.py", "--from-env"]
        assert args[2:args.index("--expect-request-id")] == (
            ["--hint", "hint/publication-request.json"] if event == "workflow_run" else [])
        assert args[args.index("--expect-request-id") + 1] == "rid"
        assert args[args.index("--expect-acceptance-id") + 1] == "aid"


def test_identify_does_not_gate_or_bind_tag_to_unreliable_workflow_run_head_branch():
    workflow = (ROOT / ".github/workflows/release-publish.yml").read_text()
    route = workflow.split("  route:\n", 1)[1].split("\n  identify:", 1)[0]
    identify = workflow.split("  identify:\n", 1)[1].split("\n  package:", 1)[0]
    condition = route.split("    if: >-\n", 1)[1].split("    runs-on:", 1)[0]
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "workflow_run.head_branch" not in condition
    assert "permissions:\n      actions: read\n" in route
    assert all(word not in route for word in ("environment:", "id-token:", "secrets.", "checkout@", "MCS_PUBLISH_"))
    assert "hint: ${{ steps.target.outputs.hint }}" in route
    assert "needs: route\n    if: github.event_name == 'workflow_dispatch' || needs.route.outputs.hint != ''" in identify
    assert "PUBLICATION_HINT: ${{ needs.route.outputs.hint }}" in identify
    assert "workflow_run.head_branch" not in identify
    resolve = identify.split("      - name: resolve build request (PUB10)\n", 1)[1]
    assert "TAG:" not in resolve.split("        run: |\n", 1)[0]
    assert "--hint hint/publication-request.json" in resolve


def _publication_git_env():
    return dict(os.environ, GIT_CONFIG_NOSYSTEM='1',
                GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME='t',
                GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                GIT_COMMITTER_EMAIL='t@t')


def _git(cwd, *args, env, check=True):
    return subprocess.run(['git', '-C', str(cwd), *args], capture_output=True,
                          text=True, env=env, check=check, timeout=30)


def _publication_history(tmp_path):
    env = _publication_git_env()
    seed = tmp_path / 'seed'
    origin = tmp_path / 'origin.git'
    seed.mkdir()
    subprocess.run(['git', 'init', '--quiet', str(seed)], env=env, check=True)
    _git(seed, 'branch', '-M', 'main', env=env)
    (seed / 'source.txt').write_text('target\n')
    _git(seed, 'add', '.', env=env)
    _git(seed, 'commit', '--quiet', '-m', 'target', env=env)
    target = _git(seed, 'rev-parse', 'HEAD', env=env).stdout.strip()
    _git(seed, 'tag', 'v1.2.3', target, env=env)
    (seed / 'source.txt').write_text('snapshot\n')
    _git(seed, 'add', '.', env=env)
    _git(seed, 'commit', '--quiet', '-m', 'snapshot', env=env)
    snapshot = _git(seed, 'rev-parse', 'HEAD', env=env).stdout.strip()
    (seed / 'source.txt').write_text('later\n')
    _git(seed, 'add', '.', env=env)
    _git(seed, 'commit', '--quiet', '-m', 'later main progress', env=env)
    subprocess.run(['git', 'init', '--quiet', '--bare', str(origin)], env=env,
                   check=True)
    _git(seed, 'remote', 'add', 'origin', str(origin), env=env)
    _git(seed, 'push', '--quiet', 'origin', 'main', 'v1.2.3', env=env)
    candidate = tmp_path / 'candidate'
    candidate.mkdir()
    subprocess.run(['git', 'init', '--quiet', str(candidate)], env=env,
                   check=True)
    _git(candidate, 'remote', 'add', 'origin', 'file://' + str(origin), env=env)
    _git(candidate, 'fetch', '--no-tags', 'origin',
         '+refs/tags/v1.2.3:refs/tags/v1.2.3', env=env)
    _git(candidate, 'checkout', '--quiet', '--detach', 'v1.2.3', env=env)
    return env, candidate, target, snapshot


def _snapshot_fetch_script():
    import textwrap

    workflow = (ROOT / ".github/workflows/release-publish.yml").read_text()
    package = workflow.split("  package:\n", 1)[1].split("\n  authorize-publish:", 1)[0]
    assert "          fetch-depth: 0\n" in package
    step = package.split(
        "      - name: fetch fixed main snapshot history (PUB20)\n", 1)[1]
    return textwrap.dedent(
        step.split("        run: |\n", 1)[1].split(
            "      - uses: actions/checkout", 1)[0])


def test_package_fetches_acceptance_main_snapshot_descendant(tmp_path):
    env, candidate, target, snapshot = _publication_history(tmp_path)
    assert _git(candidate, 'cat-file', '-e', snapshot + '^{commit}',
                env=env, check=False).returncode != 0
    runner_temp = tmp_path / 'runner-temp'
    work = runner_temp / 'work'
    work.mkdir(parents=True)
    (work / 'build-request.json').write_text(json.dumps(
        {'source': {'main_snapshot_sha': snapshot}}))
    result = subprocess.run(['bash', '-c', _snapshot_fetch_script()],
                            cwd=candidate, capture_output=True, text=True,
                            timeout=30,
                            env={**env, 'GITHUB_WORKSPACE': str(candidate),
                                 'RUNNER_TEMP': str(runner_temp)})
    assert result.returncode == 0, result.stderr + result.stdout
    assert _git(candidate, 'merge-base', '--is-ancestor', target, snapshot,
                env=env, check=False).returncode == 0
    assert _git(candidate, 'merge-base', '--is-ancestor', snapshot,
                'refs/mcs-publish/main', env=env, check=False).returncode == 0


def test_package_rejects_snapshot_not_reachable_from_main(tmp_path):
    env, candidate, _target, snapshot = _publication_history(tmp_path)
    _git(candidate, 'checkout', '--quiet', '--detach', 'v1.2.3', env=env)
    (candidate / 'side.txt').write_text('side\n')
    _git(candidate, 'add', '.', env=env)
    _git(candidate, 'commit', '--quiet', '-m', 'side', env=env)
    side = _git(candidate, 'rev-parse', 'HEAD', env=env).stdout.strip()
    _git(candidate, 'checkout', '--quiet', '--detach', 'v1.2.3', env=env)
    runner_temp = tmp_path / 'runner-temp'
    work = runner_temp / 'work'
    work.mkdir(parents=True)
    (work / 'build-request.json').write_text(json.dumps(
        {'source': {'main_snapshot_sha': side}}))
    result = subprocess.run(['bash', '-c', _snapshot_fetch_script()],
                            cwd=candidate, capture_output=True, text=True,
                            timeout=30,
                            env={**env, 'GITHUB_WORKSPACE': str(candidate),
                                 'RUNNER_TEMP': str(runner_temp)})
    assert result.returncode != 0
    assert 'accepted main snapshot is not reachable from main' in result.stdout


def test_package_verifies_candidate_source_manifest_before_bundle_with_publisher_helper():
    workflow = (ROOT / ".github/workflows/release-publish.yml").read_text()
    package = workflow.split("  package:\n", 1)[1].split("\n  authorize-publish:", 1)[0]
    verify = "      - name: verify candidate source manifest (PUB20)\n"
    bundle = "      - name: create complete git bundle (PUB20)\n"
    assert verify in package and bundle in package
    assert package.index(verify) < package.index(bundle)
    step = package.split(verify, 1)[1].split(bundle, 1)[0]
    assert "cd \"$RUNNER_TEMP\"" in step
    assert "os.environ[\"BUILD_REQUEST\"]" in step
    assert "git rev-parse HEAD" in step
    assert "[ \"$ACTUAL\" != \"$EXPECTED\" ]" in step
    assert "exit 1" in step
    assert "publisher-src/mcs/ops/release_owner_source.py" in step
    assert "--check --repo \"$GITHUB_WORKSPACE\"" in step
    assert "publisher-src/mcs/ops/release_owner_source.py \\\n            --check" in step


def test_release_acceptance_collector_is_inside_trusted_publish_identify_job():
    publish = (ROOT / ".github/workflows/release-publish.yml").read_text()
    assert "workflows: [ci]" in publish
    assert not (ROOT / ".github/workflows/release-acceptance.yml").exists()
    identify = publish.split("  identify:\n", 1)[1].split("\n  package:", 1)[0]
    fetch = identify.split("      - name: fetch upstream hint and acceptance artifacts\n", 1)[1]
    fetch = fetch.split("      - name: resolve build request (PUB10)\n", 1)[0]
    assert "id-token: write" in identify
    assert "collect_release_acceptance.py" in fetch
    assert "--register" in fetch
    assert "check_release_publish_config.py" in fetch
    assert fetch.index("check_release_publish_config.py") < fetch.index("collect_release_acceptance.py")
    assert fetch.index("check_release_publish_config.py") < fetch.index("fetch_release_acceptance.py")
    assert "vars.MCS_RELEASE_POLICY_SHA256 || secrets.MCS_RELEASE_POLICY_SHA256" in fetch
    assert "vars.MCS_PUBLISH_API_BASE || secrets.MCS_PUBLISH_API_BASE" in fetch
    assert "UPSTREAM_RUN_ATTEMPT" in fetch
    assert "release-acceptance.yml" not in publish
    assert "fetch_release_acceptance.py" in publish
    assert "--pins deployment/release-publisher/pins.json" in publish


def test_central_publication_jobs_accept_variable_or_secret_configuration():
    publish = (ROOT / ".github/workflows/release-publish.yml").read_text()
    for name in ("MCS_PUBLISH_API_BASE", "MCS_PUBLISH_OIDC_AUDIENCE",
                 "MCS_RELEASE_POLICY_SHA256", "MCS_VERIFIER_CLOSURE_SHA256",
                 "MCS_PUBLISH_TOOLCHAIN_SHA256"):
        assert f"vars.{name} || secrets.{name}" in publish
        assert f"vars.{name} }}}}" not in publish
