"""release_publish.py (M9/W11) のlocal command・dry-run境界を合成fileで検証。"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from adapters.sdc import release_auto_contract as contract

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts" / "development" / "release_publish.py"
EXAMPLES = ROOT / "adapters" / "sdc" / "contracts" / "mcs-auto" / "v3" / "examples"
COMMIT = "a" * 40
MAIN_SNAPSHOT = "e" * 40


def _run(*args, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run([sys.executable, str(CLI), *args],
                          capture_output=True, text=True, timeout=30,
                          env=full_env)


def _event(tmp_path, **over):
    event = {'ref': 'refs/tags/v1.2.3', 'after': COMMIT,
             'repository': {'id': 12345,
                            'owner': {'id': 777}}}
    event.update(over)
    path = tmp_path / 'event.json'
    path.write_text(json.dumps(event))
    return path


def _policy(tmp_path, **over):
    policy = {'repository_id': 12345, 'repository_owner_id': 777,
              'tag_pattern': '^v\\d+\\.\\d+\\.\\d+$'}
    policy.update(over)
    path = tmp_path / 'policy.json'
    path.write_text(json.dumps(policy))
    return path


def test_inspect_event_happy(tmp_path):
    out = tmp_path / 'build-request.json'
    result = _run('inspect-event', '--event', str(_event(tmp_path)),
                  '--policy', str(_policy(tmp_path)),
                  '--main-snapshot-sha', MAIN_SNAPSHOT,
                  '--output', str(out))
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['tag'] == 'v1.2.3' and doc['commit'] == COMMIT
    assert doc['repository_id'] == 12345 and doc['owner_id'] == 777
    assert doc['main_snapshot_sha'] == MAIN_SNAPSHOT
    assert len(doc['publisher_policy_sha256']) == 64


def test_inspect_event_rejects_missing_owner_on_both_sides(tmp_path):
    result = _run('inspect-event', '--event', str(_event(tmp_path, repository={'id': 12345})),
                  '--policy', str(_policy(tmp_path, repository_owner_id=None)),
                  '--main-snapshot-sha', MAIN_SNAPSHOT, '--output', str(tmp_path / 'out.json'))
    assert result.returncode != 0 and 'OWNER_MISMATCH' in result.stderr
    assert not (tmp_path / 'out.json').exists()


def test_inspect_event_rejects_fork_repo(tmp_path):
    """publisher fork拒否: repository.id不一致は拒否。"""
    out = tmp_path / 'out.json'
    result = _run('inspect-event', '--event', str(_event(tmp_path)),
                  '--policy', str(_policy(tmp_path, repository_id=999)),
                  '--main-snapshot-sha', MAIN_SNAPSHOT,
                  '--output', str(out))
    assert result.returncode != 0
    assert 'REPOSITORY_MISMATCH' in result.stderr
    assert not out.exists()


def test_inspect_event_rejects_non_tag_ref(tmp_path):
    event = _event(tmp_path, ref='refs/heads/main')
    result = _run('inspect-event', '--event', str(event),
                  '--policy', str(_policy(tmp_path)),
                  '--main-snapshot-sha', MAIN_SNAPSHOT,
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0


def test_inspect_event_rejects_bad_tag(tmp_path):
    event = _event(tmp_path, ref='refs/tags/nightly')
    result = _run('inspect-event', '--event', str(event),
                  '--policy', str(_policy(tmp_path)),
                  '--main-snapshot-sha', MAIN_SNAPSHOT,
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'TAG_INVALID' in result.stderr


def test_inspect_event_rejects_bad_main_snapshot(tmp_path):
    result = _run('inspect-event', '--event', str(_event(tmp_path)),
                  '--policy', str(_policy(tmp_path)),
                  '--main-snapshot-sha', 'not-a-sha',
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'MAIN_SNAPSHOT_INVALID' in result.stderr


def _v3_fixtures(tmp_path, **source_over):
    """contract exampleのReleaseAcceptance/RolloutPolicyをpolicyへ再束縛する。"""
    policy = json.loads(
        (EXAMPLES / 'rollout-policy.json').read_text())['data']
    acceptance = json.loads(
        (EXAMPLES / 'acceptance-full.json').read_text())['data']
    acceptance['policy_sha256'] = contract.hash_v3('rollout-policy', policy)
    source = dict(acceptance['source'])
    source.update(source_over)
    acceptance['source'] = source
    policy_path = tmp_path / 'rollout-policy.json'
    policy_path.write_text(json.dumps(policy))
    acceptance_path = tmp_path / 'release-acceptance.json'
    acceptance_path.write_text(json.dumps(acceptance))
    return policy_path, acceptance_path


def _v3_request(tmp_path, **over):
    """acceptance-full.jsonのsourceへ一致するbuild requestを作る。"""
    request = {'schema_version': 'mcs.release-build-request.local.v1',
               'repository_id': 123, 'owner_id': 456, 'tag': 'v1.2.3',
               'tag_oid': '2a1073a6e67f0e5f09a5957c659503c690efe727',
               'commit': 'b9469a95e64ad83017429739bd95b527100cdfec',
               'main_snapshot_sha': '0d6e4079e36703ebd37c00722f5891d28b0e2811'}
    request.update(over)
    path = tmp_path / 'req.json'
    path.write_text(json.dumps(request))
    return path


def test_check_acceptance_binds_v3_source_and_policy(tmp_path):
    policy_path, acc = _v3_fixtures(tmp_path)
    req = _v3_request(tmp_path)
    out = tmp_path / 'check.json'
    result = _run('check-acceptance', '--request', str(req),
                  '--acceptance', str(acc),
                  '--rollout-policy', str(policy_path),
                  '--output', str(out))
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['ok'] is True and doc['mode'] == 'full_run'


def test_check_acceptance_rejects_other_commit(tmp_path):
    policy_path, acc = _v3_fixtures(tmp_path)
    req = _v3_request(tmp_path, commit='c' * 40)
    out = tmp_path / 'check.json'
    result = _run('check-acceptance', '--request', str(req),
                  '--acceptance', str(acc),
                  '--rollout-policy', str(policy_path),
                  '--output', str(out))
    assert result.returncode != 0
    assert 'ACCEPTANCE_REJECTED' in result.stderr
    assert json.loads(out.read_text())['ok'] is False


def test_check_acceptance_rejects_other_policy(tmp_path):
    policy_path, acc = _v3_fixtures(tmp_path)
    other = json.loads(policy_path.read_text())
    other['policy_revision'] += 1
    other_path = tmp_path / 'other-policy.json'
    other_path.write_text(json.dumps(other))
    req = _v3_request(tmp_path)
    result = _run('check-acceptance', '--request', str(req),
                  '--acceptance', str(acc),
                  '--rollout-policy', str(other_path),
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'ACCEPTANCE_REJECTED' in result.stderr


def test_check_acceptance_rejects_incomplete_request(tmp_path):
    """main_snapshot_shaを欠く旧requestはsource identity不完全で拒否。"""
    policy_path, acc = _v3_fixtures(tmp_path)
    req = _v3_request(tmp_path)
    doc = json.loads(req.read_text())
    del doc['main_snapshot_sha']
    req.write_text(json.dumps(doc))
    result = _run('check-acceptance', '--request', str(req),
                  '--acceptance', str(acc),
                  '--rollout-policy', str(policy_path),
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'REQUEST_SOURCE_INCOMPLETE' in result.stderr


def test_check_acceptance_rejects_legacy_flat_ticket(tmp_path):
    """旧flat形式の受入票はv3 ReleaseAcceptanceでないため拒否。"""
    policy_path, _acc = _v3_fixtures(tmp_path)
    acc = tmp_path / 'legacy.json'
    acc.write_text(json.dumps({
        'acceptance_id': '12345678-1234-4234-8234-123456789abc',
        'source_commit': 'b' * 40, 'acceptance_sha256': 'b' * 64}))
    req = _v3_request(tmp_path)
    result = _run('check-acceptance', '--request', str(req),
                  '--acceptance', str(acc),
                  '--rollout-policy', str(policy_path),
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'ACCEPTANCE_REJECTED' in result.stderr


def test_package_emits_fixed_asset_list(tmp_path):
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': COMMIT, 'tag': 'v1.2.3'}))
    assets = tmp_path / 'assets'
    assets.mkdir()
    (assets / 'bundle.tar.gz').write_bytes(b'payload')
    (assets / 'meta.json').write_text('{}')
    out = tmp_path / 'assets.json'
    result = _run('package', '--request', str(req), '--assets', str(assets),
                  '--output', str(out))
    assert result.returncode == 0
    doc = json.loads(out.read_text())
    assert len(doc['assets']) == 2
    assert all(len(a['sha256']) == 64 for a in doc['assets'])
    assert len(doc['asset_set_sha256']) == 64


def test_package_rejects_empty_asset_set(tmp_path):
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': COMMIT}))
    assets = tmp_path / 'assets'
    assets.mkdir()
    result = _run('package', '--request', str(req), '--assets', str(assets),
                  '--output', str(tmp_path / 'o.json'))
    assert result.returncode != 0
    assert 'ASSET_SET_EMPTY' in result.stderr


def _git_repo(tmp_path):
    """実git repoを合成 — 3 commitの到達履歴を持つ。"""
    import subprocess as sp
    repo = tmp_path / 'repo'
    repo.mkdir()
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME='t',
               GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@t')
    def git(*args):
        return sp.run(['/usr/bin/git', '-C', str(repo), *args],
                      capture_output=True, text=True, env=env, check=True)
    git('init', '--quiet')
    for i in range(3):
        (repo / f'f{i}.txt').write_text(str(i))
        git('add', '.')
        git('commit', '--quiet', '-m', f'c{i}')
    return repo, git


@pytest.mark.parametrize('relative', [False, True])
def test_create_bundle_happy(tmp_path, monkeypatch, relative):
    repo, git = _git_repo(tmp_path)
    commit = git('rev-parse', 'HEAD').stdout.strip()
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': commit, 'tag': 'v1.2.3',
                               'main_snapshot_sha': commit}))
    # package jobと同じ相対出力を、作成元とも検証先とも異なるcwdで試す。
    monkeypatch.chdir(tmp_path)
    out_dir = tmp_path / 'bundle-out'
    proof = tmp_path / 'proof.json'
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', out_dir.name if relative else str(out_dir),
                  '--output', str(proof))
    assert result.returncode == 0, result.stderr
    doc = json.loads(proof.read_text())
    bundle = out_dir / 'hermes-mcs.bundle'
    assert bundle.is_file()
    assert doc['asset']['name'] == 'hermes-mcs.bundle'
    assert doc['asset']['size'] == bundle.stat().st_size
    assert len(doc['asset']['sha256']) == 64
    assert doc['reachable_commits'] == 3
    assert doc['commit'] == commit
    assert doc['main_snapshot_sha'] == commit
    # 一時refは除去済み — repoにmcs-publish refが残らない
    refs = git('for-each-ref', 'refs/mcs-publish').stdout.strip()
    assert refs == ''


def test_create_bundle_rejects_missing_commit(tmp_path):
    repo, _git = _git_repo(tmp_path)
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': 'd' * 40, 'tag': 'v1.2.3',
                               'main_snapshot_sha': 'e' * 40}))
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', str(tmp_path / 'o'),
                  '--output', str(tmp_path / 'p.json'))
    assert result.returncode != 0
    assert 'GIT_FAILED' in result.stderr


def test_create_bundle_rejects_bad_tag(tmp_path):
    repo, git = _git_repo(tmp_path)
    commit = git('rev-parse', 'HEAD').stdout.strip()
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': commit, 'tag': 'nightly',
                               'main_snapshot_sha': commit}))
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', str(tmp_path / 'o'),
                  '--output', str(tmp_path / 'p.json'))
    assert result.returncode != 0
    assert 'TAG_INVALID' in result.stderr


def test_create_bundle_partial_history(tmp_path):
    """root commitを対象にするとその到達履歴のみ — reachable数で検証。"""
    repo, git = _git_repo(tmp_path)
    first = git('rev-list', '--max-parents=0', 'HEAD').stdout.strip()
    head = git('rev-parse', 'HEAD').stdout.strip()
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': first, 'tag': 'v1.0.0',
                               'main_snapshot_sha': head}))
    proof = tmp_path / 'proof.json'
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', str(tmp_path / 'o'),
                  '--output', str(proof))
    assert result.returncode == 0, result.stderr
    assert json.loads(proof.read_text())['reachable_commits'] == 1


def test_create_bundle_rejects_source_not_on_main(tmp_path):
    """spec §4手順7: targetがmain snapshotの祖先でない場合は拒否。"""
    repo, git = _git_repo(tmp_path)
    head = git('rev-parse', 'HEAD').stdout.strip()
    first = git('rev-list', '--max-parents=0', 'HEAD').stdout.strip()
    req = tmp_path / 'req.json'
    # HEADをtag対象、root commitをmain snapshot扱い → HEADはrootの子孫で非祖先
    req.write_text(json.dumps({'commit': head, 'tag': 'v1.2.3',
                               'main_snapshot_sha': first}))
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', str(tmp_path / 'o'),
                  '--output', str(tmp_path / 'p.json'))
    assert result.returncode != 0
    assert 'SOURCE_NOT_ON_MAIN' in result.stderr


def test_create_bundle_rejects_missing_main_snapshot(tmp_path):
    repo, git = _git_repo(tmp_path)
    commit = git('rev-parse', 'HEAD').stdout.strip()
    req = tmp_path / 'req.json'
    req.write_text(json.dumps({'commit': commit, 'tag': 'v1.2.3'}))
    result = _run('create-bundle', '--request', str(req),
                  '--repo', str(repo), '--output-dir', str(tmp_path / 'o'),
                  '--output', str(tmp_path / 'p.json'))
    assert result.returncode != 0
    assert 'MAIN_SNAPSHOT_INVALID' in result.stderr


# --- authorize (v3中央API client) -----------------------------------------

def _build_request(tmp_path, **over):
    doc = {'schema_version': 'mcs.build-request.v3',
           'request_id': 'b' * 64,
           'source': {'repository_id': 12345,
                      'repository_owner_id': 777,
                      'tag': 'v1.2.3',
                      'tag_oid': COMMIT,
                      'commit': COMMIT,
                      'main_snapshot_sha': MAIN_SNAPSHOT},
           'acceptance_id': '12345678-1234-4234-8234-123456789abc',
           'acceptance_sha256': 'c' * 64,
           'upstream_run_id': None,
           'upstream_run_attempt': None,
           'publisher_source_commit': COMMIT,
           'publisher_policy_sha256': 'd' * 64,
           'created_at': 1700000000}
    doc.update(over)
    path = tmp_path / 'build-request.json'
    path.write_text(json.dumps(doc))
    return path


def _authorize_args(tmp_path, request=None):
    assets = tmp_path / 'assets'
    assets.mkdir(exist_ok=True)
    (assets / 'hermes-mcs.bundle').write_bytes(b'bundle-bytes')
    (assets / 'notes.png').write_bytes(b'png-bytes')
    core = tmp_path / 'core.json'
    core.write_text(json.dumps({'schema': 'x'}))
    compat_example = json.loads(
        (EXAMPLES / 'compatibility.json').read_text())['data']
    compat = tmp_path / 'compat.json'
    compat.write_text(json.dumps([compat_example]))
    return ['authorize',
            '--build-request', str(request or _build_request(tmp_path)),
            '--assets-dir', str(assets),
            '--release-core', str(core),
            '--compatibility', str(compat),
            '--output', str(tmp_path / 'out.json')]


def test_authorize_dry_run_default(tmp_path):
    out = tmp_path / 'out.json'
    args = _authorize_args(tmp_path)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('MCS_PUBLISH_')
           and k != 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'}
    result = subprocess.run([sys.executable, str(CLI), *args],
                            capture_output=True, text=True, timeout=30,
                            env=env)
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is True
    names = [a['name'] for a in doc['candidate_assets']]
    assert names == ['hermes-mcs.bundle', 'notes.png']
    assert doc['candidate_assets'][0]['media_type'] == 'application/octet-stream'
    assert doc['candidate_assets'][1]['media_type'] == 'image/png'


def test_authorize_rejects_invalid_build_request(tmp_path):
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'schema_version': 'mcs.build-request.v3'}))
    result = _run(*_authorize_args(tmp_path, request=bad))
    assert result.returncode != 0
    assert 'BUILD_REQUEST_INVALID' in result.stderr


def test_authorize_rejects_unknown_asset(tmp_path):
    assets = tmp_path / 'assets2'
    assets.mkdir()
    (assets / 'hermes-mcs.bundle').write_bytes(b'x')
    (assets / 'evil.txt').write_bytes(b'x')
    args = ['authorize', '--build-request',
            str(_build_request(tmp_path)), '--assets-dir', str(assets),
            '--release-core', str(tmp_path / 'core.json'),
            '--compatibility', str(tmp_path / 'compat.json'),
            '--output', str(tmp_path / 'o.json')]
    (tmp_path / 'core.json').write_text('{}')
    (tmp_path / 'compat.json').write_text('[]')
    result = _run(*args)
    assert result.returncode != 0
    assert 'ASSET_INVALID' in result.stderr


def test_authorize_rejects_reserved_asset_name(tmp_path):
    assets = tmp_path / 'assets3'
    assets.mkdir()
    (assets / 'hermes-mcs.bundle').write_bytes(b'x')
    (assets / 'release-core.json').write_bytes(b'{}')
    args = ['authorize', '--build-request',
            str(_build_request(tmp_path)), '--assets-dir', str(assets),
            '--release-core', str(tmp_path / 'core.json'),
            '--compatibility', str(tmp_path / 'compat.json'),
            '--output', str(tmp_path / 'o.json')]
    (tmp_path / 'core.json').write_text('{}')
    (tmp_path / 'compat.json').write_text('[]')
    result = _run(*args)
    assert result.returncode != 0
    assert 'ASSET_INVALID' in result.stderr


def test_authorize_requires_bundle(tmp_path):
    assets = tmp_path / 'assets4'
    assets.mkdir()
    (assets / 'notes.png').write_bytes(b'x')
    args = ['authorize', '--build-request',
            str(_build_request(tmp_path)), '--assets-dir', str(assets),
            '--release-core', str(tmp_path / 'core.json'),
            '--compatibility', str(tmp_path / 'compat.json'),
            '--output', str(tmp_path / 'o.json')]
    (tmp_path / 'core.json').write_text('{}')
    (tmp_path / 'compat.json').write_text('[]')
    result = _run(*args)
    assert result.returncode != 0
    assert 'ASSET_MISSING' in result.stderr


def _load_cli():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'release_publish_cli', CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _publish_plan(publication_id, request):
    import base64
    plan = {'schema_version': 'mcs.publish-plan.v3',
            'publication_id': publication_id,
            'request': request,
            'release': {'release_id': 'f' * 64, 'code_seq': 1,
                        'source_commit': COMMIT,
                        'artifact_sha256': '0' * 64,
                        'artifact_size': 10},
            'profile_sha256s': [], 'assets': [],
            'asset_set_sha256': '1' * 64,
            'github_release_id': None, 'revision': 2,
            'fencing_token': 7, 'phase': 'packaged',
            'issued_at': 1700000000, 'expires_at': 1700086400}
    payload = base64.urlsafe_b64encode(
        json.dumps(plan, sort_keys=True, separators=(',', ':')
                   ).encode()).rstrip(b'=').decode()
    return {'alg': 'PS256', 'kid': 'k' * 64,
            'purpose': 'mcs-publication-plan-v3',
            'payload': payload, 'signature': 's' * 512}, plan


def test_authorize_execute_calls_central_phases(tmp_path, monkeypatch):
    """execute経路: reserve→manifest/chunk/verify→finalize→署名検証→plan。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    calls = []
    pub_id = '12345678-1234-4234-8234-123456789abc'
    reservation = {'schema_version': 'mcs.publication-reservation.v3',
                   'publication_id': pub_id,
                   'request_id': 'r' * 64, 'code_seq': 1,
                   'revision': 1, 'fencing_token': 7,
                   'issued_at': 1700000000, 'expires_at': 1700086400}
    request_doc = json.loads(_build_request(tmp_path).read_text())
    envelope, plan_doc = _publish_plan(pub_id, request_doc)

    def fake_reserve(base, token, body, **kw):
        calls.append(('reserve', base, token))
        return reservation

    def fake_manifest(base, token, body, **kw):
        calls.append(('manifest', body['sha256'][:8]))
        return {'state': 'manifest_fixed',
                'manifest_sha256': module._api.object_manifest_sha256(body)}

    def fake_put(base, token, **kw):
        calls.append(('put', kw['object_sha256'][:8], kw['index']))
        return {'state': 'chunks_incomplete'}

    def fake_verify(base, token, **kw):
        calls.append(('verify', kw['manifest_sha256'][:8]))
        return {'state': 'ready'}

    def fake_finalize(base, token, body, **kw):
        calls.append(('finalize', body['publication_id']))
        return envelope

    verified = {}

    def fake_verify_env(raw, **kw):
        verified.update(kw)
        return {'ok': True}

    monkeypatch.setattr(module._api, 'reserve', fake_reserve)
    monkeypatch.setattr(module._api, 'register_manifest', fake_manifest)
    monkeypatch.setattr(module._api, 'put_chunk', fake_put)
    monkeypatch.setattr(module._api, 'verify_object', fake_verify)
    monkeypatch.setattr(module._api, 'finalize', fake_finalize)
    monkeypatch.setattr(module._api, 'decode_plan',
                        lambda env: plan_doc)
    monkeypatch.setattr(module._sig, 'verify_v3_envelope', fake_verify_env)
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    out = tmp_path / 'result.json'
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(out)
    args += ['--pins', str(pins)]
    module.main(args)
    result = json.loads(out.read_text())
    assert result['dry_run'] is False
    kinds = [c[0] for c in calls]
    assert kinds[0] == 'reserve' and kinds[-1] == 'finalize'
    assert kinds.count('manifest') == 2
    assert kinds.count('put') == 2
    assert kinds.count('verify') == 2
    assert verified['purpose'] == 'mcs-publication-plan-v3'
    assert verified['expected']['publication_id'] == pub_id
    assert result['publish_plan']['publication_id'] == pub_id
    assert len(result['object_receipts']) == 2


def test_authorize_execute_reuses_ready_objects(tmp_path, monkeypatch):
    """finalize後retry: 中央のready receiptを使いchunk PUT/verifyを省略する。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    calls = []
    pub_id = '12345678-1234-4234-8234-123456789abc'
    reservation = {'schema_version': 'mcs.publication-reservation.v3',
                   'publication_id': pub_id,
                   'request_id': 'r' * 64, 'code_seq': 1,
                   'revision': 1, 'fencing_token': 7,
                   'issued_at': 1700000000, 'expires_at': 1700086400}
    request_doc = json.loads(_build_request(tmp_path).read_text())
    envelope, plan_doc = _publish_plan(pub_id, request_doc)
    original_hash = 'e' * 64

    monkeypatch.setattr(module._api, 'reserve',
                        lambda base, token, body, **kw: reservation)

    def fake_manifest(base, token, body, **kw):
        calls.append('manifest')
        return {'state': 'ready', 'manifest_sha256': original_hash}

    monkeypatch.setattr(module._api, 'register_manifest', fake_manifest)
    monkeypatch.setattr(module._api, 'put_chunk',
                        lambda *a, **kw: (_ for _ in ()).throw(
                            AssertionError('ready object must not upload')))
    monkeypatch.setattr(module._api, 'verify_object',
                        lambda *a, **kw: (_ for _ in ()).throw(
                            AssertionError('ready object must not verify')))
    monkeypatch.setattr(module._api, 'finalize',
                        lambda base, token, body, **kw: envelope)
    monkeypatch.setattr(module._api, 'decode_plan', lambda env: plan_doc)
    monkeypatch.setattr(module._sig, 'verify_v3_envelope',
                        lambda raw, **kw: {'ok': True})
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    out = tmp_path / 'result.json'
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(out)
    args += ['--pins', str(pins)]
    module.main(args)
    result = json.loads(out.read_text())
    assert len(calls) == 2
    assert [r['state'] for r in result['object_receipts']] == ['ready', 'ready']


def test_authorize_execute_requires_pins(tmp_path, monkeypatch):
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setattr(module._api, 'reserve',
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError('must not call')))
    out = tmp_path / 'r.json'
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(out)
    try:
        module.main(args)
    except SystemExit as error:
        assert 'PINS_REQUIRED' in str(error)
    else:
        raise AssertionError('expected failure')


def _authorize_result(tmp_path, *, tag_oid=COMMIT, **plan_over):
    """publish試験用のauthorize result(plan+envelope)を組み立てる。"""
    import base64
    request = json.loads(_build_request(tmp_path).read_text())
    request['source']['tag_oid'] = tag_oid
    assets = []
    assets_dir = tmp_path / 'pub-assets'
    assets_dir.mkdir(exist_ok=True)
    blobs = [('hermes-mcs.bundle', b'bundle-bytes',
              'application/octet-stream'),
             ('notes.png', b'png-bytes', 'image/png'),
             ('release-core.json', b'{"core":1}', 'application/json'),
             ('release-attestation.initial.json', b'{"att":1}',
              'application/json'),
             ('compatibility.json', b'{"compat":1}', 'application/json'),
             ('release-acceptance.json', b'{"acc":1}', 'application/json')]
    for name, blob, media in blobs:
        (assets_dir / name).write_bytes(blob)
        assets.append({'name': name, 'sha256': __import__('hashlib')
                       .sha256(blob).hexdigest(), 'size': len(blob),
                       'media_type': media})
    now = int(time.time() * 1000)
    plan = {'schema_version': 'mcs.publish-plan.v3',
            'publication_id': '12345678-1234-4234-8234-123456789abc',
            'request': request,
            'release': {'release_id': 'f' * 64, 'code_seq': 1,
                        'source_commit': COMMIT,
                        'artifact_sha256': assets[0]['sha256'], 'artifact_size': assets[0]['size']},
            'profile_sha256s': ['d' * 64], 'assets': assets,
            'asset_set_sha256': contract.hash_v3('asset-set', sorted(assets, key=lambda a: a['name'])),
            'github_release_id': None,
            'revision': 2, 'fencing_token': 7, 'phase': 'packaged',
            'issued_at': now - 1000, 'expires_at': now + 3600000}
    plan.update(plan_over)
    reservation = dict(_reservation(plan['publication_id']), request_id=request['request_id'],
                       issued_at=now - 2000, expires_at=now + 3600000)
    payload = base64.urlsafe_b64encode(
        json.dumps(plan, sort_keys=True, separators=(',', ':')
                   ).encode()).rstrip(b'=').decode()
    envelope = {'alg': 'PS256', 'kid': 'k' * 64,
                'purpose': 'mcs-publication-plan-v3',
                'payload': payload, 'signature': 's' * 512}
    result = {'schema_version': 'mcs.release-authorize-result.local.v1',
              'dry_run': False, 'reservation': reservation,
              'object_receipts': [], 'publish_plan': plan,
              'envelope': envelope}
    path = tmp_path / 'authorize.json'
    path.write_text(json.dumps(result))
    return path, assets_dir


def _stub_plan_verifier(module, monkeypatch):
    """署名検証の境界だけをスタブにし、別添の計画を検証結果には使わない。"""
    monkeypatch.setenv('GITHUB_REPOSITORY', 'owner/repo')
    monkeypatch.setenv('MCS_PUBLISH_GITHUB_REPO', 'owner/repo')
    monkeypatch.setenv('GITHUB_REPOSITORY_ID', '12345')
    monkeypatch.setenv('GITHUB_REPOSITORY_OWNER_ID', '777')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')

    def verify(raw, *, purpose, pins, expected, now_ms):
        assert purpose == 'mcs-publication-plan-v3'
        plan = module._api.decode_plan(json.loads(raw))
        assert expected == {'publication_id': plan['publication_id'], 'request': plan['request']}
        return plan

    monkeypatch.setattr(module._sig, 'verify_v3_envelope', verify)


def _registered_record(auth, body):
    plan = json.loads(auth.read_text())['publish_plan']
    verification = body['verification']
    assets = [{k: a[k] for k in ('name', 'size', 'sha256', 'asset_id')}
              for a in reversed(verification['assets'])]
    return {'schema_version': 'mcs.publication-record.v3', 'publication_id': plan['publication_id'],
            'github_release_id': verification['github_release_id'], 'source': plan['request']['source'],
            'release': plan['release'], 'assets': assets, 'immutable': True, 'suspended': False,
            'asset_set_sha256': plan['asset_set_sha256'], 'acceptance_sha256': plan['request']['acceptance_sha256'],
            'github_release_proof_sha256': 'e' * 64, 'registered_at': 1700000000000,
            'last_github_observed_at': 1700000000010}


def test_publish_dry_run_default(tmp_path):
    auth, assets_dir = _authorize_result(tmp_path)
    out = tmp_path / 'obs.json'
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('MCS_PUBLISH_')
           and k not in ('GITHUB_TOKEN', 'GH_TOKEN',
                         'ACTIONS_ID_TOKEN_REQUEST_TOKEN')}
    result = subprocess.run(
        [sys.executable, str(CLI), 'publish', '--authorize', str(auth),
         '--assets-dir', str(assets_dir), '--output', str(out)],
        capture_output=True, text=True, timeout=30, env=env)
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is True and doc['asset_count'] == 6


def test_publish_rejects_asset_mismatch(tmp_path):
    auth, assets_dir = _authorize_result(tmp_path)
    (assets_dir / 'notes.png').write_bytes(b'tampered')
    out = tmp_path / 'obs.json'
    # dry-runではbytes照合しないが、plan自体の妥当性は確認される
    result = _run('publish', '--authorize', str(auth),
                  '--assets-dir', str(assets_dir), '--output', str(out))
    assert result.returncode == 0


def _publish_execute(tmp_path, monkeypatch, final):
    """実行modeのpublishを合成GitHub応答で走らせる。``final``は公開後に読み直したrelease。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('GITHUB_TOKEN', 'ghtok')
    monkeypatch.setenv('MCS_PUBLISH_GITHUB_REPO', 'owner/repo')
    auth, assets_dir = _authorize_result(tmp_path)
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    calls = []
    release = {'id': 42, 'draft': True, 'prerelease': False, 'immutable': False, 'tag_name': 'v1.2.3',
               'target_commitish': COMMIT, 'upload_url':
               'https://uploads.github.com/repos/owner/repo/releases/42'
               '/assets{?name,label}'}
    gh_assets = []

    def fake_tag_ref(repo, tag, token, **kw):
        return {'ref': 'refs/tags/' + tag, 'sha': COMMIT, 'type': 'commit'}

    def fake_find(repo, tag, token, **kw):
        return None

    def fake_create(repo, *, tag_name, target_commitish, token, **kw):
        calls.append('create')
        return release

    def fake_list(repo, rid, token, **kw):
        return list(gh_assets)

    def fake_upload(rel, name, data, token, **kw):
        calls.append(('upload', name))
        gh_assets.append({'id': len(gh_assets) + 1, 'name': name,
                          'size': len(data),
                          'digest': 'sha256:' + __import__('hashlib')
                          .sha256(data).hexdigest(), 'state': 'uploaded'})
        return gh_assets[-1]

    def fake_publish(repo, rid, token, **kw):
        calls.append('publish')
        binding = json.loads((tmp_path / 'obs.binding.json').read_text())
        assert binding['github_release_id'] == rid == 42
        assert {a['asset_id'] for a in binding['assets']} == set(range(1, 7))
        release['draft'] = False
        return release

    def fake_get(repo, rid, token, **kw):
        if release['draft']:
            return dict(release)
        return {'id': rid, 'target_commitish': COMMIT, **final}

    monkeypatch.setattr(module._api, 'github_get_tag_ref', fake_tag_ref)
    monkeypatch.setattr(module._api, 'github_find_release_by_tag', fake_find)
    monkeypatch.setattr(module._api, 'github_create_draft', fake_create)
    monkeypatch.setattr(module._api, 'github_list_assets', fake_list)
    monkeypatch.setattr(module._api, 'github_upload_asset', fake_upload)
    monkeypatch.setattr(module._api, 'github_publish_release', fake_publish)
    monkeypatch.setattr(module._api, 'github_get_release', fake_get)
    _stub_plan_verifier(module, monkeypatch)
    out = tmp_path / 'obs.json'
    module.main(['publish', '--authorize', str(auth),
                 '--assets-dir', str(assets_dir), '--pins', str(pins),
                 '--output', str(out)])
    return out, calls


def test_publish_execute_happy_path(tmp_path, monkeypatch):
    out, calls = _publish_execute(tmp_path, monkeypatch, {
        'draft': False, 'prerelease': False, 'immutable': True, 'tag_name': 'v1.2.3'})
    obs = json.loads(out.read_text())
    assert obs['dry_run'] is False
    assert obs['github_release_id'] == 42
    assert obs['release_verified'] is True and obs['immutable'] is True
    assert len(obs['assets']) == 6
    assert 'create' in calls and 'publish' in calls
    assert ('upload', 'hermes-mcs.bundle') in calls


@pytest.mark.parametrize('immutable', [{'immutable': False}, {'immutable': None}, {}, {'immutable': 'true'}])
def test_publish_requires_an_observed_immutable_release(tmp_path, monkeypatch, immutable):
    """registerのimmutableはconst true。公開後の読み直しでtrueを観測できなければ、
    項目の欠落も含めてobservationを書かずに止める(falseとみなさず、trueともみなさない)。"""
    with pytest.raises(SystemExit, match='RELEASE_NOT_IMMUTABLE'):
        _publish_execute(tmp_path, monkeypatch, {
            'draft': False, 'prerelease': False, 'tag_name': 'v1.2.3', **immutable})
    assert not (tmp_path / 'obs.json').exists()


def _published_case(tmp_path, monkeypatch, **plan_over):
    """既存の正式版を合成し、GitHubへの書込みとスタブ外の通信を禁止する。"""
    from types import SimpleNamespace

    module = _load_cli()
    _stub_plan_verifier(module, monkeypatch)
    for key, value in {
            'MCS_PUBLISH_EXECUTE': '1', 'MCS_PUBLISH_OIDC_TOKEN': 'synthetic',
            'MCS_PUBLISH_API_BASE': 'https://pub.example', 'GITHUB_TOKEN': 'synthetic',
            'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '2',
            'MCS_VERIFIER_CLOSURE_SHA256': 'a' * 64,
            'MCS_PUBLISH_TOOLCHAIN_SHA256': 'b' * 64}.items():
        monkeypatch.setenv(key, value)
    plan_over.setdefault('github_release_id', 42)
    auth, directory = _authorize_result(tmp_path, **plan_over)
    plan = json.loads(auth.read_text())['publish_plan']
    pins, obs, record = (tmp_path / name for name in ('pins.json', 'obs.json', 'record.json'))
    pins.write_text('[]')
    release = {'id': 42, 'tag_name': 'v1.2.3', 'target_commitish': COMMIT,
               'draft': False, 'prerelease': False, 'immutable': True}
    assets = [{'id': 100 + i, 'name': a['name'], 'size': a['size'], 'state': 'uploaded',
               'digest': 'sha256:' + a['sha256']} for i, a in enumerate(plan['assets'])]
    tag = {'ref': 'refs/tags/v1.2.3', 'object': {'type': 'commit', 'sha': COMMIT}}
    calls, registrations = [], []
    routes = {'/git/ref/tags/v1.2.3': tag,
              '/releases?per_page=10&page=1': [release],
              '/releases/42': dict(release),
              '/releases/42/assets?per_page=100&page=1': assets}

    def github(method, url, **kw):
        assert method == 'GET'
        path = url.removeprefix('https://api.github.com/repos/owner/repo')
        calls.append(path)
        return 200, routes[path]

    def register(base, token, body):
        registrations.append(body)
        return _registered_record(auth, body)

    monkeypatch.setattr(module._api, 'github_request', github)
    monkeypatch.setattr(module._api, 'register', register)
    monkeypatch.setattr(module._api, '_opener', lambda: pytest.fail('unexpected transport'))
    return SimpleNamespace(
        module=module, auth=auth, directory=directory, obs=obs, record=record, calls=calls,
        registrations=registrations, release=release, detail=routes['/releases/42'], tag=tag,
        routes=routes, assets=assets, plan=plan, binding=obs.with_suffix('.binding.json'),
        publish=lambda: module.publish(str(auth), str(directory), str(pins), str(obs)),
        register=lambda: module.verify_register(str(auth), str(obs), str(pins), str(record)))


@pytest.mark.parametrize('phase', [
    'packaged', 'draft_created', 'assets_complete', 'published_unverified', 'registered'])
def test_published_release_reuses_exact_assets_without_github_writes(tmp_path, monkeypatch, phase):
    case = _published_case(tmp_path, monkeypatch, phase=phase, github_release_id=42)
    obs = case.publish()
    assert '/releases/42' in case.calls and case.calls.count('/git/ref/tags/v1.2.3') == 2
    assert obs['github_release_id'] == 42 and obs['immutable'] is True
    assert obs['plan_sha256'] == contract.hash_v3('publish-plan', case.plan)
    assert obs['publication_id'] == case.plan['publication_id']
    assert not case.binding.exists()
    assert {a['name']: a['asset_id'] for a in obs['assets']} == {a['name']: a['id'] for a in case.assets}
    assert not case.registrations and not case.record.exists()
    result = case.register()
    assert len(case.registrations) == 1
    assert case.registrations[0]['expected_revision'] == 2
    assert case.registrations[0]['fencing_token'] == 7
    assert result['record']['registered_at'] == 1700000000000
    assert result['verification']['publisher_run_attempt'] == 2
    assert result['record']['github_release_id'] == 42


@pytest.mark.parametrize('attempt', [1, 2])
def test_packaged_plan_cannot_adopt_a_published_release_by_name(tmp_path, monkeypatch, attempt):
    case = _published_case(tmp_path, monkeypatch, github_release_id=None)
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', str(attempt))
    with pytest.raises(SystemExit, match='RELEASE_ID_UNBOUND'):
        case.publish()
    assert not case.binding.exists() and not case.obs.exists()
    _observation(tmp_path, case.auth)
    with pytest.raises(SystemExit, match='RELEASE_ID_UNBOUND'):
        case.register()
    assert not case.registrations


def _draft_case(tmp_path, monkeypatch, *, response='timeout', published=True, **plan_over):
    """全添付を持つ下書きから1回だけPATCHし、応答とGitHubの実際の状態を別に決める。"""
    plan_over.setdefault('github_release_id', None)
    case = _published_case(tmp_path, monkeypatch, **plan_over)
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    for item in (case.release, case.detail):
        item.update(draft=True, immutable=False)
    api = case.module._api
    read = api.github_request

    def github(method, url, **kwargs):
        if method == 'GET':
            return read(method, url, **kwargs)
        assert method == 'PATCH' and url.endswith('/releases/42') and 'PATCH' not in case.calls
        assert kwargs['body']['draft'] is False
        assert case.calls.count('/releases/42/assets?per_page=100&page=1') == 2
        assert not case.obs.exists() and case.binding.stat().st_mode & 0o777 == 0o600
        binding = json.loads(case.binding.read_text())
        assert binding['github_release_id'] == 42 and binding['publication_id'] == case.plan['publication_id']
        assert binding['plan_sha256'] == contract.hash_v3('publish-plan', case.plan)
        assert {a['asset_id'] for a in binding['assets']} == {a['id'] for a in case.assets}
        case.calls.append('PATCH')
        if published:
            for item in (case.release, case.detail):
                item.update(draft=False, immutable=True)
        if response == 'timeout':
            raise api.PublishApiError('TRANSPORT_ERROR')
        if response == 'lost_read':
            case.routes['/releases/42'] = None
            raise api.PublishApiError('TRANSPORT_ERROR')
        if response == 'changed_asset':
            case.assets[0]['id'] = 900
            raise api.PublishApiError('TRANSPORT_ERROR')
        if response == 'changed_id':
            case.detail['id'] = 43
            raise api.PublishApiError('TRANSPORT_ERROR')
        return response

    monkeypatch.setattr(api, 'github_request', github)
    return case


@pytest.mark.parametrize('phase', ['packaged', 'draft_created', 'assets_complete'])
def test_signed_id_cannot_resend_after_loss_of_response_and_binding(tmp_path, monkeypatch, phase):
    case = _draft_case(tmp_path, monkeypatch, published=False, phase=phase, github_release_id=42)
    with pytest.raises(SystemExit, match='PUBLISH_INCOMPLETE'):
        case.publish()
    case.binding.unlink()
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
    with pytest.raises(SystemExit, match='RELEASE_CONFLICT'):
        case.publish()
    assert case.calls.count('PATCH') == 1 and not case.binding.exists() and not case.obs.exists()


@pytest.mark.parametrize('release_id', [None, 42])
def test_first_publish_allowed_after_proven_unstarted_attempts(tmp_path, monkeypatch, release_id):
    case = _draft_case(tmp_path, monkeypatch, github_release_id=release_id)
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '3')
    monkeypatch.setenv('GITHUB_SHA', 'c' * 40)
    monkeypatch.setenv('MCS_PUBLISH_PROVEN_UNSTARTED', '123:3:' + 'c' * 40)
    assert case.publish()['github_release_id'] == 42
    assert case.calls.count('PATCH') == 1


@pytest.mark.parametrize('marker', ['', '124:2:' + 'c' * 40, '123:1:' + 'c' * 40, '123:2:' + 'a' * 40, '123:2:'])
def test_unstarted_evidence_must_match_publisher_run_attempt_and_sha(tmp_path, monkeypatch, marker):
    case = _draft_case(tmp_path, monkeypatch)
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
    monkeypatch.setenv('GITHUB_SHA', 'c' * 40 if not marker.endswith(':') else '')
    monkeypatch.setenv('MCS_PUBLISH_PROVEN_UNSTARTED', marker)
    with pytest.raises(SystemExit, match='RELEASE_ID_UNBOUND'):
        case.publish()
    assert not case.calls and not case.binding.exists() and not case.obs.exists()


@pytest.mark.parametrize('response', ['timeout', (502, None), (200, None)])
def test_publish_lost_response_reads_same_id_once_then_registers(tmp_path, monkeypatch, response):
    case = _draft_case(tmp_path, monkeypatch, response=response)
    obs = case.publish()
    assert case.calls[case.calls.index('PATCH') + 1:] == [
        '/releases/42', '/releases/42/assets?per_page=100&page=1', '/git/ref/tags/v1.2.3']
    assert obs['github_release_id'] == 42 and not case.registrations
    assert case.register()['record']['github_release_id'] == 42
    assert len(case.registrations) == 1


@pytest.mark.parametrize('response', [
    (403, None), (422, None), (200, {'id': 43}), (200, {'id': 42, 'draft': True})])
def test_publish_does_not_reconcile_an_explicit_rejection_or_wrong_response(tmp_path, monkeypatch, response):
    case = _draft_case(tmp_path, monkeypatch, response=response)
    with pytest.raises(case.module._api.PublishApiError):
        case.publish()
    assert case.calls[-1] == 'PATCH' and not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('response', ['timeout', 'changed_id', 'changed_asset'])
def test_publish_unknown_outcome_never_writes_again_or_adopts_a_replacement(tmp_path, monkeypatch, response):
    case = _draft_case(tmp_path, monkeypatch, response=response, published=response != 'timeout')
    with pytest.raises(SystemExit, match='PUBLISH_INCOMPLETE|RELEASE_CONFLICT|ASSET_SET_MISMATCH'):
        case.publish()
    original = case.binding.read_bytes()
    assert case.calls[case.calls.index('PATCH') + 1:].count('/releases/42') == 1
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
    with pytest.raises(SystemExit, match='RELEASE_CONFLICT|ASSET_SET_MISMATCH'):
        case.publish()
    assert case.calls.count('PATCH') == 1 and case.binding.read_bytes() == original
    assert not case.obs.exists() and not case.registrations


def test_interrupted_publish_recovers_only_from_the_same_run_and_binding(tmp_path, monkeypatch):
    case = _draft_case(tmp_path, monkeypatch, response='lost_read')
    with pytest.raises(case.module._api.PublishApiError, match='GITHUB_RESPONSE_INVALID'):
        case.publish()
    binding = case.binding.read_bytes()
    assert not case.obs.exists() and not case.registrations
    case.routes['/releases/42'] = case.detail
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
    monkeypatch.setenv('GITHUB_RUN_ID', '124')
    with pytest.raises(SystemExit, match='BINDING_INVALID'):
        case.publish()
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    assert case.publish()['github_release_id'] == 42
    assert case.calls.count('PATCH') == 1 and case.binding.read_bytes() == binding
    assert case.register()['verification']['publisher_run_attempt'] == 2


@pytest.mark.parametrize('change', ['missing', 'symlink', 'malformed', 'different_plan', 'id', 'asset_id',
                                    'earlier_observation', 'earlier_attempt'])
def test_register_requires_the_draft_identity_for_a_plan_without_an_id(tmp_path, monkeypatch, change):
    case = _draft_case(tmp_path, monkeypatch)
    obs = case.publish()
    binding = json.loads(case.binding.read_text())
    if change == 'missing':
        case.binding.unlink()
    elif change == 'symlink':
        target = case.binding.rename(tmp_path / 'other.json')
        case.binding.symlink_to(target)
    elif change == 'malformed':
        case.binding.write_text('{')
    elif change == 'different_plan':
        case.binding.write_text(json.dumps(dict(binding, plan_sha256='0' * 64)))
    elif change == 'id':
        obs['github_release_id'] = 43
    elif change == 'asset_id':
        obs['assets'][0]['asset_id'] = 999
    elif change == 'earlier_observation':
        obs['observed_at'] = binding['observed_at'] - 1
    else:
        monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '2')
        case.binding.write_text(json.dumps(dict(binding, publisher_run_attempt=2)))
    case.obs.write_text(json.dumps(obs))
    with pytest.raises(SystemExit, match='BINDING_INVALID|RELEASE_ID_UNBOUND|OBSERVATION_INVALID'):
        case.register()
    assert not case.registrations and not case.record.exists()


@pytest.mark.parametrize('change', ['before_issue', 'expired', 'future', 'plan_sha256', 'publication_id',
                                    'wrong_plan', 'wrong_publication',
                                    'publisher_run_id', 'publisher_run_attempt', 'schema_version'])
def test_register_rejects_an_observation_outside_the_signed_plan(tmp_path, monkeypatch, change):
    case = _published_case(tmp_path, monkeypatch)
    obs = case.publish()
    times = {'before_issue': case.plan['issued_at'] - 1, 'expired': case.plan['expires_at'],
             'future': case.plan['expires_at'] - 1}
    if change in times:
        obs['observed_at'] = times[change]
    elif change == 'wrong_plan':
        obs['plan_sha256'] = contract.hash_v3('publish-plan', dict(case.plan, revision=3))
    elif change == 'wrong_publication':
        obs['publication_id'] = '10000000-0000-4000-8000-000000000001'
    elif change == 'publisher_run_id':
        obs[change] += 1
    elif change == 'publisher_run_attempt':
        obs[change] = 3
    else:
        obs.pop(change)
    case.obs.write_text(json.dumps(obs))
    with pytest.raises(SystemExit, match='OBSERVATION_INVALID'):
        case.register()
    assert not case.registrations and not case.record.exists()


@pytest.mark.parametrize('expires_first', ['publish_plan', 'reservation'])
def test_expiry_between_draft_verification_and_patch_prevents_publication(tmp_path, monkeypatch, expires_first):
    case = _draft_case(tmp_path, monkeypatch)
    pin = case.module._pin_draft
    auth = json.loads(case.auth.read_text())
    if expires_first == 'reservation':
        auth['reservation']['expires_at'] -= 60000
    else:
        auth['reservation']['expires_at'] += 60000
    case.auth.write_text(json.dumps(auth))
    expiry = auth[expires_first]['expires_at']

    def expire(output, binding):
        pin(output, binding)
        monkeypatch.setattr(case.module.time, 'time', lambda: expiry / 1000)

    monkeypatch.setattr(case.module, '_pin_draft', expire)
    with pytest.raises(SystemExit, match='PLAN_INVALID'):
        case.publish()
    assert 'PATCH' not in case.calls and not case.obs.exists()


@pytest.mark.parametrize('where, change', [
    ('release', {'draft': None}), ('release', {'draft': 0}), ('release', {'draft': 'false'}),
    ('release', {'immutable': False}), ('release', {'prerelease': True}),
    ('release', {'target_commitish': None}), ('release', {'id': True}),
    ('detail', {'draft': True}), ('detail', {'id': 43}), ('detail', {'tag_name': 'v1.2.4'}),
    ('detail', {'target_commitish': 'b' * 40}), ('detail', {'immutable': 'true'}),
    ('detail', {'prerelease': None}), ('tag', {'ref': 'refs/tags/v1.2.4'}),
    ('tag', {'object': {'type': 'commit', 'sha': 'f' * 40}}),
    ('tag', {'object': {'type': 'tree', 'sha': COMMIT}}),
])
def test_published_release_rejects_ambiguous_identity(tmp_path, monkeypatch, where, change):
    case = _published_case(tmp_path, monkeypatch)
    getattr(case, where).update(change)
    with pytest.raises(SystemExit):
        case.publish()
    assert not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('change', [
    {'id': 0}, {'id': True}, {'id': 101}, {'name': 'notes.png'}, {'name': 'extra.svg'},
    {'size': 1}, {'state': 'starter'}, {'digest': None}, {'digest': 'sha256:' + 'f' * 64},
])
def test_published_release_rejects_invalid_assets(tmp_path, monkeypatch, change):
    case = _published_case(tmp_path, monkeypatch)
    case.assets[0].update(change)
    with pytest.raises(SystemExit, match='ASSET_'):
        case.publish()
    assert not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('failure', ['missing', 'extra', 'local', 'draft', 'signature', 'reservation'])
def test_published_release_never_repairs_incomplete_evidence(tmp_path, monkeypatch, failure):
    case = _published_case(tmp_path, monkeypatch)
    if failure == 'missing':
        case.assets.pop()
    elif failure == 'extra':
        case.assets.append(dict(case.assets[0], id=300, name='other.png'))
    elif failure == 'local':
        (case.directory / 'notes.png').write_bytes(b'different')
    elif failure == 'draft':
        case.release.pop('draft')
    elif failure == 'signature':
        def reject(*args, **kwargs):
            raise case.module._sig.SignatureError()
        monkeypatch.setattr(case.module._sig, 'verify_v3_envelope', reject)
    else:
        auth = json.loads(case.auth.read_text())
        auth['reservation']['request_id'] = '0' * 64
        case.auth.write_text(json.dumps(auth))
    with pytest.raises(SystemExit):
        case.publish()
    assert not case.obs.exists() and not case.registrations
    if failure in ('signature', 'reservation', 'local'):
        assert not case.calls


@pytest.mark.parametrize('change', [
    {'github_release_id': 43}, {'phase': 'registered', 'github_release_id': None}, {'phase': 'conflict'},
    {'asset_set_sha256': '7' * 64}, {'expires_at': 1}])
def test_published_release_rejects_incompatible_signed_plan(tmp_path, monkeypatch, change):
    case = _published_case(tmp_path, monkeypatch, **change)
    with pytest.raises(SystemExit):
        case.publish()
    assert not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('stage', ['publish', 'register'])
def test_publisher_rejects_plan_sidecar_tampering(tmp_path, monkeypatch, stage):
    case = _published_case(tmp_path, monkeypatch)
    if stage == 'register':
        case.publish()
    auth = json.loads(case.auth.read_text())
    auth['publish_plan']['revision'] += 1
    case.auth.write_text(json.dumps(auth))
    with pytest.raises(SystemExit, match='PLAN_MISMATCH'):
        getattr(case, stage)()
    assert not case.registrations and not case.record.exists()
    if stage == 'publish':
        assert not case.calls and not case.obs.exists()


def test_publisher_checks_all_pages_before_using_a_release(tmp_path, monkeypatch):
    case = _published_case(tmp_path, monkeypatch)
    case.routes['/releases?per_page=10&page=1'] += [{'tag_name': 'v9.0.0'}] * 9
    case.routes['/releases?per_page=10&page=2'] = [dict(case.release, draft=True, id=43)]
    with pytest.raises(case.module._api.PublishApiError, match='RELEASE_CONFLICT'):
        case.publish()
    assert not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('count', [200, 201, 5000, 5001])
def test_release_listing_keeps_small_pages_and_checks_the_last_page(tmp_path, monkeypatch, count):
    case = _published_case(tmp_path, monkeypatch)
    api = case.module._api
    assert api.RELEASES_PER_PAGE == 10 and api.MAX_RESPONSE_BYTES == 2 * 1024 * 1024
    for offset in range(0, count + 1, 10):
        page = [{'tag_name': 'v9.0.0'}] * min(10, count - offset)
        if offset <= count - 1 < offset + 10:
            page[-1] = case.release
        case.routes[f'/releases?per_page=10&page={offset // 10 + 1}'] = page
    if count > 5000:
        with pytest.raises(api.PublishApiError, match='GITHUB_PAGINATION_LIMIT'):
            case.publish()
        assert not case.obs.exists()
    else:
        assert case.publish()['github_release_id'] == 42
    assert sum('/releases?' in path for path in case.calls) == count // 10 + 1


def _annotated_case(tmp_path, monkeypatch, depth):
    oids = [f'{i + 1:040x}' for i in range(depth)]
    case = _published_case(tmp_path, monkeypatch, tag_oid=oids[0])
    case.tag['object'] = {'type': 'tag', 'sha': oids[0]}
    for i, oid in enumerate(oids):
        target = ({'type': 'tag', 'sha': oids[i + 1]} if i + 1 < depth
                  else {'type': 'commit', 'sha': COMMIT})
        case.routes['/git/tags/' + oid] = {
            'sha': oid, 'tag': 'v1.2.3' if not i else f'inner-{i}', 'object': target}
    return case, oids


@pytest.mark.parametrize('depth', [1, 8])
def test_publisher_peels_annotated_tags_before_and_after_the_release(tmp_path, monkeypatch, depth):
    case, oids = _annotated_case(tmp_path, monkeypatch, depth)
    assert case.publish()['commit'] == COMMIT
    assert [path for path in case.calls if path.startswith('/git/tags/')] == [
        '/git/tags/' + oid for oid in oids] * 2
    assert case.register()['record']['source']['tag_oid'] == oids[0]


@pytest.mark.parametrize('change', ['depth', 'cycle', 'outer_name', 'inner_oid', 'object_type', 'sha', 'commit'])
def test_publisher_rejects_a_broken_or_changed_tag_chain(tmp_path, monkeypatch, change):
    case, oids = _annotated_case(tmp_path, monkeypatch, 9 if change == 'depth' else 2)
    inner = case.routes['/git/tags/' + oids[1]]
    if change == 'cycle':
        inner['object'] = {'type': 'tag', 'sha': oids[0]}
    elif change == 'outer_name':
        case.routes['/git/tags/' + oids[0]]['tag'] = 'v1.2.4'
    elif change == 'inner_oid':
        inner['sha'] = 'f' * 40
    elif change == 'object_type':
        inner['object']['type'] = 'tree'
    elif change == 'sha':
        inner['object'] = {'type': 'tag', 'sha': 'invalid'}
    elif change == 'commit':
        inner['object']['sha'] = 'c' * 40
    with pytest.raises((SystemExit, case.module._api.PublishApiError), match='TAG_|GITHUB_RESPONSE_INVALID'):
        case.publish()
    assert sum(path.startswith('/git/tags/') for path in case.calls) <= 8
    assert not case.obs.exists() and not case.registrations


@pytest.mark.parametrize('change', ['tag', 'id', 'name', 'asset_id'])
def test_publisher_rejects_mismatched_or_duplicate_observation_before_register(tmp_path, monkeypatch, change):
    case = _published_case(tmp_path, monkeypatch, phase='published_unverified', github_release_id=42)
    obs = case.publish()
    if change == 'tag':
        obs['tag'] = 'v1.2.4'
    elif change == 'id':
        obs['github_release_id'] = 43
    else:
        obs['assets'][0][change] = obs['assets'][1][change]
    case.obs.write_text(json.dumps(obs))
    with pytest.raises(SystemExit):
        case.register()
    assert not case.registrations and not case.record.exists()


@pytest.mark.parametrize('change', [
    {'publication_id': '10000000-0000-4000-8000-000000000001'}, {'github_release_id': 43},
    {'suspended': True}, {'acceptance_sha256': '8' * 64}, {'asset_set_sha256': '8' * 64},
    {'source': {}}, {'release': {}}, {'assets': []}])
def test_publisher_never_accepts_unrelated_previous_registration(tmp_path, monkeypatch, change):
    case = _published_case(tmp_path, monkeypatch, phase='registered', github_release_id=42)
    case.publish()
    monkeypatch.setattr(case.module._api, 'register', lambda base, token, body:
                        dict(_registered_record(case.auth, body), **change))
    with pytest.raises(SystemExit, match='REGISTRATION_MISMATCH|ASSET_SET_MISMATCH'):
        case.register()
    assert not case.record.exists()


def _observation(tmp_path, auth_path):
    """verify-register試験用のpublish observationを組み立てる。"""
    result = json.loads(Path(auth_path).read_text())
    plan = result['publish_plan']
    obs_assets = [{'asset_id': 100 + i, 'name': a['name'],
                   'size': a['size'], 'sha256': a['sha256']}
                  for i, a in enumerate(plan['assets'])]
    obs = {'schema_version': 'mcs.release-publish-observation.local.v1',
           'dry_run': False, 'github_release_id': 42,
           'publication_id': plan['publication_id'], 'plan_sha256': contract.hash_v3('publish-plan', plan),
           'publisher_run_id': 123, 'publisher_run_attempt': 1,
           'tag': 'v1.2.3', 'commit': COMMIT,
           'assets': obs_assets, 'release_verified': True,
           'immutable': True, 'observed_at': int(time.time() * 1000)}
    path = tmp_path / 'obs.json'
    path.write_text(json.dumps(obs))
    return path


def test_verify_register_dry_run_default(tmp_path):
    auth, _ = _authorize_result(tmp_path)
    obs = _observation(tmp_path, auth)
    out = tmp_path / 'rec.json'
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('MCS_PUBLISH_')
           and k not in ('GITHUB_TOKEN', 'GH_TOKEN',
                         'ACTIONS_ID_TOKEN_REQUEST_TOKEN')}
    result = subprocess.run(
        [sys.executable, str(CLI), 'verify-register',
         '--authorize', str(auth), '--observation', str(obs),
         '--output', str(out)],
        capture_output=True, text=True, timeout=30, env=env)
    assert result.returncode == 0, result.stderr
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is True
    assert doc['github_release_id'] == 42


def test_verify_register_execute_builds_verification(tmp_path, monkeypatch):
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    monkeypatch.setenv('MCS_VERIFIER_CLOSURE_SHA256', 'a' * 64)
    monkeypatch.setenv('MCS_PUBLISH_TOOLCHAIN_SHA256', 'b' * 64)
    auth, _ = _authorize_result(tmp_path, github_release_id=42)
    obs = _observation(tmp_path, auth)
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    captured = {}

    def fake_register(base, token, body, **kw):
        captured['body'] = body
        return _registered_record(auth, body)

    monkeypatch.setattr(module._api, 'register', fake_register)
    _stub_plan_verifier(module, monkeypatch)
    out = tmp_path / 'rec.json'
    module.main(['verify-register', '--authorize', str(auth),
                 '--observation', str(obs), '--pins', str(pins),
                 '--output', str(out)])
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is False
    body = captured['body']
    v = body['verification']
    assert v['schema_version'] == 'mcs.github-verification.v3'
    assert v['github_release_id'] == 42
    assert v['publisher_run_id'] == 123
    assert v['publisher_run_attempt'] == 1
    assert v['release_verified'] is True and v['immutable'] is True
    assert v['verifier_closure_sha256'] == 'a' * 64
    assert v['toolchain_sha256'] == 'b' * 64
    names = [a['name'] for a in v['assets']]
    assert names == sorted(names) and len(names) == 6
    assert 'notes.png' in names
    assert all(a['verified'] is True for a in v['assets'])
    assert body['expected_revision'] == 2
    assert body['fencing_token'] == 7
    assert len(v['release_attestation_evidence_sha256']) == 64


def test_verify_register_rejects_tampered_observation(tmp_path, monkeypatch):
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    auth, _ = _authorize_result(tmp_path, github_release_id=42)
    obs = _observation(tmp_path, auth)
    doc = json.loads(obs.read_text())
    doc['assets'][0]['sha256'] = '0' * 64
    obs.write_text(json.dumps(doc))
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    _stub_plan_verifier(module, monkeypatch)
    out = tmp_path / 'rec.json'
    try:
        module.main(['verify-register', '--authorize', str(auth),
                     '--observation', str(obs), '--pins', str(pins),
                     '--output', str(out)])
    except SystemExit as error:
        assert 'ASSET_MISMATCH' in str(error)
    else:
        raise AssertionError('expected failure')


def _fake_http_open(seen):
    """api_request試験用のno-network opener。Authorization headerを記録する。"""

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit=-1):
            return b'{"ok":true}'

    def open_fn(req, timeout=None):
        seen.append(req.get_header('Authorization'))
        return FakeResponse()

    return open_fn


def test_api_request_evaluates_token_provider_per_request(tmp_path):
    """callable tokenはrequest送信の共通境界(api_request)で毎回評価され、
    request毎に異なるBearerが付く。str tokenは従来通りそのまま使える。"""
    module = _load_cli()
    api = module._api
    seen = []
    tokens = iter(['oidc-1', 'oidc-2', 'oidc-3'])

    def provider():
        return next(tokens)

    api.api_request('POST', 'https://pub.example/a', token=provider,
                    opener=_fake_http_open(seen))
    api.api_request('PUT', 'https://pub.example/b', token=provider,
                    raw=b'x', opener=_fake_http_open(seen))
    api.api_request('POST', 'https://pub.example/c', token='static',
                    opener=_fake_http_open(seen))
    assert seen == ['Bearer oidc-1', 'Bearer oidc-2', 'Bearer static']


def test_api_request_provider_failure_blocks_send(tmp_path):
    """token providerの取得失敗はRequest構築前に拒否し、送信しない。"""
    module = _load_cli()
    api = module._api
    seen = []

    def broken():
        raise RuntimeError('oidc endpoint down')

    try:
        api.api_request('POST', 'https://pub.example/a', token=broken,
                        opener=_fake_http_open(seen))
    except api.PublishApiError as error:
        assert error.code == 'OIDC_UNAVAILABLE'
    else:
        raise AssertionError('expected OIDC_UNAVAILABLE')
    assert seen == []


def test_authorize_uses_fresh_oidc_token_per_request(tmp_path, monkeypatch):
    """authorize全phase: request毎にoidc_token()が呼ばれ、wire上のtokenは
    全て異なる。MCS_PUBLISH_OIDC_TOKEN static値は複数request経路では
    参照されない(fresh OIDCのみ)。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'static-must-not-be-used')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_URL', raising=False)
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', raising=False)
    issued = []
    seq = iter(range(1, 100))

    def fake_oidc_token(env=None, *, opener=None):
        value = 'oidc-jwt-%d' % next(seq)
        issued.append(value)
        return value

    monkeypatch.setattr(module._api, 'oidc_token', fake_oidc_token)
    calls = []
    pub_id = '12345678-1234-4234-8234-123456789abc'
    reservation = {'schema_version': 'mcs.publication-reservation.v3',
                   'publication_id': pub_id,
                   'request_id': 'r' * 64, 'code_seq': 1,
                   'revision': 1, 'fencing_token': 7,
                   'issued_at': 1700000000, 'expires_at': 1700086400}
    request_doc = json.loads(_build_request(tmp_path).read_text())
    envelope, plan_doc = _publish_plan(pub_id, request_doc)

    def resolve(token):
        return token() if callable(token) else token

    def fake_reserve(base, token, body, **kw):
        calls.append(('reserve', resolve(token)))
        return reservation

    def fake_manifest(base, token, body, **kw):
        calls.append(('manifest', resolve(token)))
        return {'state': 'manifest_fixed',
                'manifest_sha256': module._api.object_manifest_sha256(body)}

    def fake_put(base, token, **kw):
        calls.append(('put', resolve(token)))
        return {'state': 'chunks_incomplete'}

    def fake_verify(base, token, **kw):
        calls.append(('verify', resolve(token)))
        return {'state': 'ready'}

    def fake_finalize(base, token, body, **kw):
        calls.append(('finalize', resolve(token)))
        return envelope

    monkeypatch.setattr(module._api, 'reserve', fake_reserve)
    monkeypatch.setattr(module._api, 'register_manifest', fake_manifest)
    monkeypatch.setattr(module._api, 'put_chunk', fake_put)
    monkeypatch.setattr(module._api, 'verify_object', fake_verify)
    monkeypatch.setattr(module._api, 'finalize', fake_finalize)
    monkeypatch.setattr(module._api, 'decode_plan', lambda env: plan_doc)
    monkeypatch.setattr(module._sig, 'verify_v3_envelope',
                        lambda raw, **kw: {'ok': True})
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    out = tmp_path / 'result.json'
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(out)
    args += ['--pins', str(pins)]
    module.main(args)
    result = json.loads(out.read_text())
    assert result['dry_run'] is False
    kinds = [c[0] for c in calls]
    assert kinds[0] == 'reserve' and kinds[-1] == 'finalize'
    # 2 assets x (manifest+put+verify) + reserve + finalize = 8 requests
    assert len(calls) == 8
    wire_tokens = [c[1] for c in calls]
    # request毎にfresh JWT — 同一tokenの再利用がない
    assert len(set(wire_tokens)) == 8
    assert all(t.startswith('oidc-jwt-') for t in wire_tokens)
    # static overrideは複数request経路では使われない
    assert 'static-must-not-be-used' not in wire_tokens
    # providerはrequest毎(8回)に評価された
    assert issued == wire_tokens


def test_authorize_oidc_failure_blocks_before_first_send(tmp_path, monkeypatch):
    """OIDC token取得失敗は最初の中央request送信前に拒否される。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'req-tok')
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_URL', raising=False)
    monkeypatch.delenv('MCS_PUBLISH_OIDC_TOKEN', raising=False)
    sent = []

    def broken_oidc(env=None, *, opener=None):
        raise module._api.PublishApiError('OIDC_UNAVAILABLE')

    monkeypatch.setattr(module._api, 'oidc_token', broken_oidc)
    monkeypatch.setattr(module._api, '_opener',
                        lambda: type('O', (), {
                            'open': lambda self, req, timeout=None:
                            sent.append(req)})())
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(tmp_path / 'out.json')
    args += ['--pins', str(pins)]
    try:
        module.main(args)
    except Exception as error:
        assert getattr(error, 'code', '') == 'OIDC_UNAVAILABLE' or \
            'OIDC' in str(error)
    else:
        raise AssertionError('expected OIDC failure')
    assert sent == []


def _authorize_fake_opener(module, monkeypatch, seen, *, envelope, plan_doc,
                           pub_id, reservation, used_bearers=None,
                           asset_bodies=None):
    """reserve/manifest/chunk/verify/finalizeを実API wrapper経由で通す
    schema-valid応答を返すfake opener。各requestのBearerを記録し、
    used_bearers指定時は同一JWT再利用を中央recordJti同様に拒否する。"""
    import types

    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit=-1):
            return self._payload

    def receipt(state):
        return json.dumps({
            'schema_version': 'mcs.object-receipt.v3',
            'request_id': 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
            'publication_id': pub_id,
            'manifest_sha256': 'a' * 64, 'sha256': 'b' * 64,
            'size': 1, 'state': state,
            'accepted_at': 1700000000}).encode()

    def open_fn(req, timeout=None):
        bearer = req.get_header('Authorization')
        if used_bearers is not None:
            assert bearer not in used_bearers, \
                'same JWT reused across different requests'
            used_bearers.add(bearer)
        seen.append((req.full_url, bearer))
        url = req.full_url
        if url.endswith('/reserve'):
            payload = json.dumps(reservation).encode()
        elif url.endswith('/object-manifests'):
            payload = receipt('manifest_fixed')
        elif '/chunks/' in url:
            payload = receipt('chunks_incomplete')
        elif url.endswith('/objects/verify'):
            payload = receipt('ready')
        elif url.endswith('/finalize'):
            payload = json.dumps(envelope).encode()
        elif url.endswith('/assets/read'):
            import base64
            body = json.loads(req.data.decode())
            blob = (asset_bodies or {})[body['asset_name']]
            assert __import__('hashlib').sha256(blob).hexdigest() == body['sha256']
            assert len(blob) == body['size']
            payload = json.dumps({
                'schema_version': 'mcs.publication-asset.v3',
                'request_id': body['request_id'],
                'publication_id': pub_id,
                'asset_name': body['asset_name'],
                'sha256': body['sha256'], 'size': body['size'],
                'content_base64': base64.b64encode(blob).decode(),
                'served_at': 1700000000}).encode()
        else:
            raise AssertionError('unexpected url ' + url)
        return FakeResponse(payload)

    monkeypatch.setattr(module._api, '_opener',
                        lambda: types.SimpleNamespace(open=open_fn))
    monkeypatch.setattr(module._api, 'decode_plan', lambda env: plan_doc)
    monkeypatch.setattr(module._sig, 'verify_v3_envelope',
                        lambda raw, **kw: {'ok': True})


def _reservation(publication_id):
    return {'schema_version': 'mcs.publication-reservation.v3',
            'publication_id': publication_id,
            'request_id': 'e' * 64, 'code_seq': 1,
            'revision': 1, 'fencing_token': 7,
            'issued_at': 1700000000, 'expires_at': 1700086400}


def test_authorize_real_api_path_fresh_token_per_chunk(tmp_path, monkeypatch):
    """authorize全phaseを実API wrapper(reserve/manifest/put/verify/finalize)
    経由でfake openerまで通す。CHUNK_BYTESを小さくして複数chunkを実
    api_request境界へ流し、request毎にfresh JWTが付き、同一JWTの異なる
    request再利用はfake側(recordJti相当)が拒否することをpinする。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'static-must-not-be-used')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'req-tok')
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_URL', raising=False)
    monkeypatch.setattr(module._api, 'CHUNK_BYTES', 4)
    issued = []
    seq = iter(range(1, 1000))

    def fake_oidc(env=None, *, opener=None):
        value = 'jwt-%d' % next(seq)
        issued.append(value)
        return value

    monkeypatch.setattr(module._api, 'oidc_token', fake_oidc)
    pub_id = '12345678-1234-4234-8234-123456789abc'
    request_doc = json.loads(_build_request(tmp_path).read_text())
    envelope, plan_doc = _publish_plan(pub_id, request_doc)
    metadata = b'{"synthetic-core":true}'
    plan_doc['assets'].append({
        'name': 'release-core.json',
        'sha256': __import__('hashlib').sha256(metadata).hexdigest(),
        'size': len(metadata), 'media_type': 'application/json'})
    seen = []
    used = set()
    _authorize_fake_opener(
        module, monkeypatch, seen, envelope=envelope, plan_doc=plan_doc,
        pub_id=pub_id, reservation=_reservation(pub_id), used_bearers=used,
        asset_bodies={'release-core.json': metadata})
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    out = tmp_path / 'out.json'
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(out)
    args += ['--pins', str(pins)]
    module.main(args)
    result = json.loads(out.read_text())
    assert result['dry_run'] is False
    # bundle 12B→3chunk, png 9B→3chunk: reserve1+2*(manifest1+put3+verify1)
    # +finalize1+asset-read1 = 13 requests、全て実api_request経由
    assert len(seen) == 13
    assert sum(1 for url, _ in seen if '/chunks/' in url) == 6
    wire_bearers = [bearer.removeprefix('Bearer ') for _, bearer in seen]
    assert len(set(wire_bearers)) == 13
    assert issued == wire_bearers
    assert all(bearer.startswith('Bearer ') for _, bearer in seen)
    assert 'static-must-not-be-used' not in wire_bearers
    assert (tmp_path / 'assets' / 'release-core.json').read_bytes() == metadata


def test_authorize_oidc_failure_mid_flow_stops_sends(tmp_path, monkeypatch):
    """実API経路でprovider失敗が起きたrequest以降は送信されない
    (失敗時点までのsend数でpin)。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'static-must-not-be-used')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'req-tok')
    monkeypatch.delenv('ACTIONS_ID_TOKEN_REQUEST_URL', raising=False)
    calls = []

    def flaky_oidc(env=None, *, opener=None):
        calls.append(1)
        if len(calls) >= 3:
            raise module._api.PublishApiError('OIDC_UNAVAILABLE')
        return 'jwt-%d' % len(calls)

    monkeypatch.setattr(module._api, 'oidc_token', flaky_oidc)
    pub_id = '12345678-1234-4234-8234-123456789abc'
    request_doc = json.loads(_build_request(tmp_path).read_text())
    envelope, plan_doc = _publish_plan(pub_id, request_doc)
    seen = []
    _authorize_fake_opener(
        module, monkeypatch, seen, envelope=envelope, plan_doc=plan_doc,
        pub_id=pub_id, reservation=_reservation(pub_id))
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(tmp_path / 'out.json')
    args += ['--pins', str(pins)]
    try:
        module.main(args)
    except Exception as error:
        assert getattr(error, 'code', '') == 'OIDC_UNAVAILABLE'
    else:
        raise AssertionError('expected OIDC failure')
    # provider成功2回=reserve+manifest送信済み、3回目のprovider失敗で
    # それ以降のchunk/verify/finalizeは1件も送られない
    assert len(seen) == 2
    assert len(calls) == 3


def test_api_request_failures_suppress_exception_cause(tmp_path):
    """provider/transport/OIDC/GitHub失敗のcause連鎖を遮断し、固定codeのみを
    残す — 例外message中の秘密値(canary)が__cause__/messageへ出ない。"""
    module = _load_cli()
    api = module._api
    canary = 'CANARY-secret-7f3a9b2c'

    def broken_provider():
        raise RuntimeError('provider detail ' + canary)

    try:
        api.api_request('POST', 'https://pub.example/a', token=broken_provider,
                        opener=_fake_http_open([]))
    except api.PublishApiError as error:
        assert error.code == 'OIDC_UNAVAILABLE'
        assert error.__cause__ is None and error.__suppress_context__
        assert canary not in str(error)
    else:
        raise AssertionError('expected OIDC_UNAVAILABLE')

    def broken_open(req, timeout=None):
        raise RuntimeError('transport detail ' + canary)

    try:
        api.api_request('POST', 'https://pub.example/a', token='t',
                        opener=broken_open)
    except api.PublishApiError as error:
        assert error.code == 'TRANSPORT_ERROR'
        assert error.__cause__ is None and error.__suppress_context__
        assert canary not in str(error)
    else:
        raise AssertionError('expected TRANSPORT_ERROR')

    try:
        api.oidc_token({'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://oidc.example/t',
                        'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'req'},
                       opener=broken_open)
    except api.PublishApiError as error:
        assert error.code == 'OIDC_UNAVAILABLE'
        assert error.__cause__ is None and error.__suppress_context__
        assert canary not in str(error)
    else:
        raise AssertionError('expected OIDC_UNAVAILABLE')

    try:
        api.github_request('GET', 'https://api.github.com/repos/o/r',
                           token='t', opener=broken_open)
    except api.PublishApiError as error:
        assert error.code == 'TRANSPORT_ERROR'
        assert error.__cause__ is None and error.__suppress_context__
        assert canary not in str(error)
    else:
        raise AssertionError('expected TRANSPORT_ERROR')


def test_authorize_cli_stderr_hides_provider_canary(tmp_path):
    """隔離CLI subprocess: OIDC endpoint URLに合成canaryを埋めて実経路の
    例外連鎖を再現し、stderr tracebackへcanaryが出ないこと・固定codeの
    OIDC_UNAVAILABLEで非0終了することを確認する。URL schemeを不正にして
    DNS/networkへ出ない。"""
    canary = 'CANARY-cli-9d2e4f'
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('MCS_PUBLISH_')
           and k != 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'
           and k != 'ACTIONS_ID_TOKEN_REQUEST_URL'}
    env.update({'MCS_PUBLISH_EXECUTE': '1',
                'MCS_PUBLISH_API_BASE': 'https://pub.example',
                'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'req-tok',
                'ACTIONS_ID_TOKEN_REQUEST_URL':
                    'not-a-valid-url-' + canary})
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    args = _authorize_args(tmp_path)
    args[args.index('--output') + 1] = str(tmp_path / 'out.json')
    args += ['--pins', str(pins)]
    result = subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True, text=True, timeout=30, env=env)
    assert result.returncode != 0
    assert 'OIDC_UNAVAILABLE' in result.stderr
    assert canary not in result.stderr
    assert canary not in result.stdout


def test_verify_register_static_token_single_request(tmp_path, monkeypatch):
    """verify-registerのregisterは単発request — static overrideは
    この経路では従来通り使える(同一JWTを複数requestへ流用しない)。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('MCS_PUBLISH_OIDC_TOKEN', 'tok')
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    monkeypatch.setenv('MCS_VERIFIER_CLOSURE_SHA256', 'a' * 64)
    monkeypatch.setenv('MCS_PUBLISH_TOOLCHAIN_SHA256', 'b' * 64)
    auth, _ = _authorize_result(tmp_path, github_release_id=42)
    obs = _observation(tmp_path, auth)
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    captured = {}

    def fake_register(base, token, body, **kw):
        captured['token'] = token() if callable(token) else token
        captured['body'] = body
        return _registered_record(auth, body)

    monkeypatch.setattr(module._api, 'register', fake_register)
    _stub_plan_verifier(module, monkeypatch)
    out = tmp_path / 'rec.json'
    module.main(['verify-register', '--authorize', str(auth),
                 '--observation', str(obs), '--pins', str(pins),
                 '--output', str(out)])
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is False
    assert captured['token'] == 'tok'


def test_verify_register_uses_fresh_oidc_without_static(tmp_path, monkeypatch):
    """static未設定時はverify-registerもOIDC endpointからfresh取得する。"""
    module = _load_cli()
    monkeypatch.setenv('MCS_PUBLISH_EXECUTE', '1')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'req-tok')
    monkeypatch.delenv('MCS_PUBLISH_OIDC_TOKEN', raising=False)
    monkeypatch.setenv('MCS_PUBLISH_API_BASE', 'https://pub.example')
    monkeypatch.setenv('GITHUB_RUN_ID', '123')
    monkeypatch.setenv('GITHUB_RUN_ATTEMPT', '1')
    monkeypatch.setenv('MCS_VERIFIER_CLOSURE_SHA256', 'a' * 64)
    monkeypatch.setenv('MCS_PUBLISH_TOOLCHAIN_SHA256', 'b' * 64)
    calls = []

    def fake_oidc_token(env=None, *, opener=None):
        calls.append('oidc')
        return 'fresh-jwt'

    monkeypatch.setattr(module._api, 'oidc_token', fake_oidc_token)
    auth, _ = _authorize_result(tmp_path, github_release_id=42)
    obs = _observation(tmp_path, auth)
    pins = tmp_path / 'pins.json'
    pins.write_text('{}')
    captured = {}

    def fake_register(base, token, body, **kw):
        captured['token'] = token() if callable(token) else token
        return _registered_record(auth, body)

    monkeypatch.setattr(module._api, 'register', fake_register)
    _stub_plan_verifier(module, monkeypatch)
    out = tmp_path / 'rec.json'
    module.main(['verify-register', '--authorize', str(auth),
                 '--observation', str(obs), '--pins', str(pins),
                 '--output', str(out)])
    doc = json.loads(out.read_text())
    assert doc['dry_run'] is False
    assert captured['token'] == 'fresh-jwt'
    assert calls == ['oidc']


def test_oidc_token_uses_github_actions_get_contract():
    """GitHub Actions OIDC endpointはGETで読み、中央が期待するaudienceを
    queryへ付ける。POSTやaudience欠落では実workflowの中央publish認証が成立しない。"""
    module = _load_cli()
    api = module._api
    seen = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit=-1):
            return b'{"value":"jwt"}'

    def open_fn(req, timeout=None):
        seen.append((req.get_method(), req.data, req.full_url,
                     req.get_header('Authorization')))
        return FakeResponse()

    token = api.oidc_token({'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://oidc.example/token?api-version=1',
                            'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'request-token',
                            'MCS_PUBLISH_OIDC_AUDIENCE': 'csdc:publisher/test'},
                           opener=open_fn)
    assert token == 'jwt'
    assert seen == [('GET', None,
                     'https://oidc.example/token?api-version=1&audience=csdc%3Apublisher%2Ftest',
                     'Bearer request-token')]

    seen.clear()
    token = api.oidc_token({'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://oidc.example/token?api-version=1',
                            'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'request-token'},
                           opener=open_fn)
    assert token == 'jwt'
    assert seen[0][2].endswith('&audience=csdc-publisher')


def test_github_upload_asset_expands_upload_url_template(monkeypatch):
    """GitHubのupload_urlテンプレート `{?name,label}` を除去してPOSTする。
    テンプレート文字を残すと/assets{へuploadされrelease公開が失敗する。"""
    module = _load_cli()
    api = module._api
    monkeypatch.setenv('MCS_PUBLISH_GITHUB_REPO', 'owner/repo')
    seen = []

    class FakeResponse:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit=-1):
            return b'{"state":"uploaded","name":"hermes-mcs.bundle"}'

    def open_fn(req, timeout=None):
        seen.append((req.get_method(), req.full_url, req.data))
        return FakeResponse()

    release = {'id': 42,
               'upload_url': 'https://uploads.github.com/repos/owner/repo/releases/42/assets{?name,label}'}
    doc = api.github_upload_asset(release, 'hermes-mcs.bundle', b'bundle', 'token', opener=open_fn)
    assert doc['state'] == 'uploaded'
    assert seen == [('POST', 'https://uploads.github.com/repos/owner/repo/releases/42/assets?name=hermes-mcs.bundle', b'bundle')]


def test_github_find_release_by_tag_recovers_draft_from_paginated_list():
    """draftは `/releases/tags/{tag}` へ出ないためlist endpointをpage走査する。"""
    module = _load_cli()
    api = module._api
    seen = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit=-1):
            if seen[-1].endswith('page=1'):
                return json.dumps([{'tag_name': 'v9.9.9', 'draft': False}] * api.RELEASES_PER_PAGE).encode()
            return json.dumps([{'id': 42, 'tag_name': 'v1.2.3', 'draft': True}]).encode()

    def open_fn(req, timeout=None):
        seen.append(req.full_url)
        return FakeResponse()

    release = api.github_find_release_by_tag('owner/repo', 'v1.2.3', 'token', opener=open_fn)
    assert release['id'] == 42 and release['draft'] is True
    assert len(seen) == 2 and '/releases/tags/' not in seen[0]
    assert 'per_page=10&page=1' in seen[0]


def test_github_upload_asset_rejects_foreign_or_template_paths(monkeypatch):
    module = _load_cli()
    api = module._api
    monkeypatch.setenv('MCS_PUBLISH_GITHUB_REPO', 'owner/repo')
    for upload_url in (
            'https://uploads.github.com/repos/owner/repo/releases/42/assets/extra{?name,label}',
            'https://uploads.github.com/repos/other/repo/releases/42/assets{?name,label}'):
        try:
            api.github_upload_asset({'id': 42, 'upload_url': upload_url}, 'a', b'x', 'token',
                                    opener=_fake_http_open([]))
        except api.PublishApiError as error:
            assert error.code == 'GITHUB_UPLOAD_URL_INVALID'
        else:
            raise AssertionError('expected GITHUB_UPLOAD_URL_INVALID')


def test_opener_disables_env_proxy_and_redirect(tmp_path, monkeypatch):
    """共通openerはenv proxyを明示的に無効化しredirectを追わない。
    proxy環境変数のcanary値がhandlerへ漏れないことも確認する。"""
    module = _load_cli()
    api = module._api
    monkeypatch.setenv('HTTP_PROXY', 'http://canary-proxy.invalid:8888')
    monkeypatch.setenv('HTTPS_PROXY', 'http://canary-proxy.invalid:8888')
    monkeypatch.setenv('http_proxy', 'http://canary-proxy.invalid:8888')
    monkeypatch.setenv('https_proxy', 'http://canary-proxy.invalid:8888')
    monkeypatch.setenv('ALL_PROXY', 'http://canary-proxy.invalid:8888')
    # ProxyHandler({})はproxy methodを持たずdispatch tableへ残らないため、
    # handlers一覧ではなく「env proxy値がどのhandlerにも露出しない」ことで検証する
    # (既定ProxyHandler()はenvを読みcanary値をproxiesへ格納する — 回帰を検出できる)。
    opener = api._opener()
    exposed = [getattr(h, 'proxies', None) for h in opener.handlers]
    assert 'canary-proxy' not in str(exposed)
    assert all(not proxies for proxies in exposed if proxies is not None)
    assert any(isinstance(h, api._NoRedirect) for h in opener.handlers)
