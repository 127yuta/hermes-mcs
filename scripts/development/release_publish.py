#!/usr/bin/env python3
"""v3 publisher内部CLI (M9/W11): identify/package/authorize/publish/verify-register。

全commandはpath引数のみを取り、任意URL・秘密値をstdoutへ出さない。
外部変更を伴うcommand(reserve/publish/verify-register)は既定でdry-run —
検証済みrequestを出力するだけで中央/GitHubを変更しない。実実行は
MCS_PUBLISH_EXECUTE=1 と OIDC workflow環境が揃った固定CIからのみ。
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'mcs'))
import _mcs_path  # noqa: E402,F401 — shared flat module roots
import release_publish_api as _api  # noqa: E402
import sdc_support_signatures as _sig  # noqa: E402
from adapters.sdc import release_auto_contract as _contract  # noqa: E402
from adapters.sdc.protocol import strict_json  # noqa: E402

TAG_RE = re.compile(r'^v\d+\.\d+\.\d+$')
COMMIT_RE = re.compile(r'^[0-9a-f]{40}$')


def _load(path):
    with open(path, 'rb') as f:
        return json.loads(f.read())


def _dump(path, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2,
                     sort_keys=True).encode() + b'\n'
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def _require(ok, code):
    if not ok:
        raise SystemExit('release_publish: ' + code)


# --- inspect-event ---------------------------------------------------------

def inspect_event(event_path, policy_path, main_snapshot_sha, output):
    """GitHub event+固定policyを照合し、build対象のsource identityを出力。

    fork拒否: repository.id/owner.idがpolicyの固定値と一致しない限り拒否。
    tagはvX.Y.Zのみ。GETのみ・外部変更なし。
    main_snapshot_shaはspec §4手順7の読取り時main SHA。実workflowはAPIで
    取得して本CLIへ明示入力する(event payloadには含まれない)。
    """
    event = _load(event_path)
    policy = _load(policy_path)
    _require(isinstance(main_snapshot_sha, str)
             and COMMIT_RE.fullmatch(main_snapshot_sha),
             'MAIN_SNAPSHOT_INVALID')
    repo = event.get('repository') or {}
    owner = repo.get('owner') or {}
    _require(type(policy.get('repository_id')) is int and type(repo.get('id')) is int
             and repo['id'] == policy['repository_id'],
             'REPOSITORY_MISMATCH')
    _require(type(policy.get('repository_owner_id')) is int and type(owner.get('id')) is int
             and owner['id'] == policy['repository_owner_id'],
             'OWNER_MISMATCH')
    tag = commit = tag_oid = None
    if event.get('ref', '').startswith('refs/tags/'):
        tag = event['ref'][len('refs/tags/'):]
        tag_oid = event.get('after') or event.get('head_commit', {}).get('id')
        commit = tag_oid
    elif event.get('release', {}).get('tag_name'):
        rel = event['release']
        tag = rel['tag_name']
        commit = rel.get('target_commitish')
    _require(tag and TAG_RE.fullmatch(tag), 'TAG_INVALID')
    _require(isinstance(commit, str) and COMMIT_RE.fullmatch(commit),
             'COMMIT_INVALID')
    _require(isinstance(tag_oid, str) and COMMIT_RE.fullmatch(tag_oid or ''),
             'TAG_OID_INVALID')
    request = {'schema_version': 'mcs.release-build-request.local.v1',
               'repository_id': repo['id'], 'owner_id': owner['id'],
               'tag': tag, 'tag_oid': tag_oid, 'commit': commit,
               'main_snapshot_sha': main_snapshot_sha,
               'publisher_policy_sha256': _sha256_file(policy_path),
               'event': 'push' if event.get('ref') else 'release'}
    _dump(output, request)
    return request


# --- check-acceptance ------------------------------------------------------

def check_acceptance(request_path, acceptance_path, rollout_policy_path,
                     output):
    """v3 ReleaseAcceptanceをSEM04–06で検査し、requestのsource identityと
    rollout policyへ束縛する。release-acceptance.json assetはschemaの
    ReleaseAcceptance文書でなければならない(旧flat形式は拒否)。"""
    request = _load(request_path)
    ticket = _load(acceptance_path)
    policy = _load(rollout_policy_path)
    expected_source = {
        'repository_id': request.get('repository_id'),
        'repository_owner_id': request.get('owner_id'),
        'tag': request.get('tag'),
        'tag_oid': request.get('tag_oid'),
        'commit': request.get('commit'),
        'main_snapshot_sha': request.get('main_snapshot_sha'),
    }
    reasons = []
    if any(value is None for value in expected_source.values()):
        reasons.append('REQUEST_SOURCE_INCOMPLETE')
    else:
        try:
            _contract.validate_acceptance(
                ticket, expected_source=expected_source, policy=policy)
        except _contract.ContractError as error:
            reasons.append(error.code)
        except Exception:
            reasons.append('ACCEPTANCE_UNREADABLE')
    result = {'schema_version': 'mcs.release-acceptance-check.local.v1',
              'ok': not reasons, 'reasons': reasons,
              'commit': request.get('commit'), 'tag': request.get('tag'),
              'acceptance_id': (ticket.get('acceptance_id')
                                if isinstance(ticket, dict) else None),
              'mode': (ticket.get('mode')
                       if isinstance(ticket, dict) else None)}
    _dump(output, result)
    if reasons:
        raise SystemExit('release_publish: ACCEPTANCE_REJECTED:'
                         + ','.join(reasons))
    return result


# --- package ---------------------------------------------------------------

def _request_source(request):
    """flat local形式とcontract BuildRequest(source.*)を正規化する。"""
    source = request.get('source')
    if isinstance(source, dict):
        return (source.get('commit'), source.get('tag'),
                source.get('main_snapshot_sha'))
    return (request.get('commit'), request.get('tag'),
            request.get('main_snapshot_sha'))


def _check_request_schema(request):
    """v3 BuildRequestはschema検査する。flat local形式は対象外。"""
    if request.get('schema_version') != 'mcs.build-request.v3':
        return
    try:
        _contract.parse_document(
            json.dumps(request, ensure_ascii=False).encode(),
            'BuildRequest', max_bytes=65536)
    except Exception:
        raise SystemExit('release_publish: REQUEST_INVALID') from None


def package(request_path, assets_dir, output):
    """固定asset集合をローカルで計測しasset-list.jsonを出力。外部変更なし。"""
    request = _load(request_path)
    _check_request_schema(request)
    commit, tag, _snapshot = _request_source(request)
    _require(COMMIT_RE.fullmatch(str(commit or '')),
             'REQUEST_INVALID')
    entries = []
    for name in sorted(os.listdir(assets_dir)):
        path = os.path.join(assets_dir, name)
        if not os.path.isfile(path) or name.startswith('.'):
            continue
        entries.append({'name': name, 'size': os.path.getsize(path),
                        'sha256': _sha256_file(path)})
    _require(entries, 'ASSET_SET_EMPTY')
    asset_set_sha = hashlib.sha256(
        json.dumps(entries, sort_keys=True).encode()).hexdigest()
    result = {'schema_version': 'mcs.release-asset-list.local.v1',
              'commit': commit, 'tag': tag,
              'assets': entries, 'asset_set_sha256': asset_set_sha}
    _dump(output, result)
    return result


# --- create-bundle -----------------------------------------------------------

_BUNDLE_REF_PREFIX = 'refs/mcs-publish/'
_BUNDLE_NAME = 'hermes-mcs.bundle'


def _git(*args, timeout_s=120):
    from release_auto_git import Git
    result = Git().run(list(args), timeout_s=timeout_s)
    if result.get('rc') != 0:
        raise SystemExit('release_publish: GIT_FAILED:' + args[0])
    return result


def _bundle_header(path):
    """PUB20: bundle headerを自前走査 — v2・prerequisite無し・単一ref必須。"""
    with open(path, 'rb') as f:
        if f.readline(64) != b'# v2 git bundle\n':
            raise SystemExit('release_publish: BUNDLE_HEADER')
        refs = []
        while True:
            line = f.readline(4097)
            if not line.endswith(b'\n') or len(line) > 4096:
                raise SystemExit('release_publish: BUNDLE_HEADER')
            if line == b'\n':
                break
            if line.startswith(b'-'):
                raise SystemExit('release_publish: BUNDLE_PREREQUISITE')
            if not re.fullmatch(rb'[0-9a-f]{40} [!-~]+\n', line):
                raise SystemExit('release_publish: BUNDLE_HEADER')
            refs.append(line[41:-1].decode('ascii'))
    return refs


def create_bundle(request_path, repo, output_dir, output):
    """PUB20: 対象commit到達履歴のみの完全git bundle v2を作成・検証する。

    --all/pseudo-commit/prerequisite/thin packを作らない。隔離clone内で
    一時refを立ててbundle化し、検証後にrefを除去する。candidateの
    build/install/importは行わない(git plumbingのみ)。
    """
    request = _load(request_path)
    _check_request_schema(request)
    commit, tag, main_snapshot = _request_source(request)
    _require(isinstance(commit, str) and COMMIT_RE.fullmatch(commit),
             'REQUEST_INVALID')
    _require(isinstance(tag, str) and TAG_RE.fullmatch(tag), 'TAG_INVALID')
    ref = _BUNDLE_REF_PREFIX + tag
    _git('-C', repo, 'rev-parse', '--verify',
         '--quiet', commit + '^{commit}')
    expected = int(_git('-C', repo, 'rev-list', '--count',
                        commit).get('stdout', '0').strip() or '0')
    _require(expected > 0, 'COMMIT_INVALID')
    # spec §4手順7: 読取り時main SHAに対しtargetが祖先であることを隔離検証。
    # main_snapshot_shaはidentify必須項目。object不在・非祖先はfail-closed。
    _require(isinstance(main_snapshot, str)
             and COMMIT_RE.fullmatch(main_snapshot),
             'MAIN_SNAPSHOT_INVALID')
    _git('-C', repo, 'rev-parse', '--verify', '--quiet',
         main_snapshot + '^{commit}')
    from release_auto_git import Git
    probe = Git().run(['-C', repo, 'merge-base', '--is-ancestor',
                       commit, main_snapshot], timeout_s=30)
    if probe.get('rc') == 1:
        raise SystemExit('release_publish: SOURCE_NOT_ON_MAIN')
    _require(probe.get('rc') == 0, 'GIT_FAILED:merge-base')
    # 作成元と隔離検証先で git -C の基準が変わっても同じファイルを使う。
    output_dir = os.path.abspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    bundle_path = os.path.join(output_dir, _BUNDLE_NAME)
    try:
        _git('-C', repo, 'update-ref', ref, commit)
        _git('-C', repo, 'bundle', 'create', bundle_path, ref,
             timeout_s=600)
    finally:
        _git('-C', repo, 'update-ref', '-d', ref)
    refs = _bundle_header(bundle_path)
    _require(refs == [ref], 'BUNDLE_REFS')
    heads = _git('-C', repo, 'bundle', 'list-heads',
                 bundle_path).get('stdout', '')
    _require(re.fullmatch(r'[0-9a-f]{40} ' + re.escape(ref) + r'\n',
                          heads) is not None, 'BUNDLE_HEADS')
    # 独立repoでのverify + reachable集合の一致(疑似commit/部分履歴を排除)
    with tempfile.TemporaryDirectory(prefix='mcs-publish-verify-') as tmp:
        _git('init', '--quiet', tmp)
        _git('-C', tmp, 'bundle', 'verify', bundle_path)
        # 自分が作ったlocal bundle fileからのfetchのみfile transportを許可。
        # protocol.allow=neverの他protocol(http/ssh/git)は引き続き遮断。
        _git('-c', 'protocol.file.allow=always', '-C', tmp, 'fetch',
             '--quiet', bundle_path, ref + ':refs/mcs-publish/verify')
        got = int(_git('-C', tmp, 'rev-list', '--count',
                       'refs/mcs-publish/verify').get(
                           'stdout', '0').strip() or '0')
        _require(got == expected, 'BUNDLE_HISTORY_MISMATCH')
    result = {'schema_version': 'mcs.release-bundle-proof.local.v1',
              'asset': {'name': _BUNDLE_NAME,
                        'size': os.path.getsize(bundle_path),
                        'sha256': _sha256_file(bundle_path)},
              'commit': commit, 'tag': tag, 'ref': ref,
              'main_snapshot_sha': main_snapshot,
              'reachable_commits': expected}
    _dump(output, result)
    return result


# --- publish / verify-register (dry-run既定) ---------------------------------

def _external_guard():
    """外部変更commandの実実行条件。満たさなければdry-run計画のみ出力。"""
    return (os.environ.get('MCS_PUBLISH_EXECUTE') == '1'
            and bool(os.environ.get('ACTIONS_ID_TOKEN_REQUEST_TOKEN')
                     or os.environ.get('MCS_PUBLISH_OIDC_TOKEN')))


def _authorization(path):
    result = strict_json(Path(path).read_bytes())
    _require(type(result) is dict and type(result.get('publish_plan')) is dict
             and type(result.get('envelope')) is dict, 'AUTHORIZE_RESULT_INVALID')
    plan = result['publish_plan']
    _require(type(plan.get('request')) is dict, 'PLAN_INVALID')
    return result, plan


def _publication_time(result, *, since=0):
    """長い一覧取得やuploadの後も、計画と予約の両方が有効な間だけ進める。"""
    now = int(time.time() * 1000)
    plan, reservation = result['publish_plan'], result['reservation']
    _require(max(since, plan['issued_at'], reservation['issued_at']) <= now
             < min(plan['expires_at'], reservation['expires_at']), 'PLAN_INVALID')
    return now


def _verified_assets(result, pins_path):
    """署名済みの計画全体を、引き継いだ計画と中央の予約に照合する。"""
    _require(pins_path, 'PINS_REQUIRED')
    plan = result['publish_plan']
    request = plan['request']
    reservation = result.get('reservation')
    _require(result.get('dry_run') is False and type(reservation) is dict,
             'AUTHORIZE_RESULT_INVALID')
    signed = _verify_plan_envelope(result['envelope'], pins_path,
                                   reservation.get('publication_id'), request)
    try:
        same = (_contract.canonical_typed(signed, 'PublishPlan')
                == _contract.canonical_typed(plan, 'PublishPlan'))
        _contract.canonical_typed(reservation, 'PublicationReservation')
    except _contract.ContractError:
        _require(False, 'PLAN_INVALID')
    _require(same and reservation['publication_id'] == plan['publication_id']
             and reservation['request_id'] == request['request_id']
             and reservation['code_seq'] == plan['release']['code_seq']
             and reservation['fencing_token'] == plan['fencing_token']
             and reservation['revision'] <= plan['revision'], 'PLAN_MISMATCH')
    _publication_time(result)
    _require(plan['phase'] in ('packaged', 'draft_created', 'assets_complete',
                               'published_unverified', 'registered')
             and (plan['phase'] == 'packaged' or plan['github_release_id'] is not None),
             'PLAN_INVALID')
    source = request['source']
    _require(source['repository_id'] == _env_positive('GITHUB_REPOSITORY_ID')
             and source['repository_owner_id'] == _env_positive('GITHUB_REPOSITORY_OWNER_ID')
             and _api.github_repo_slug() == os.environ.get('GITHUB_REPOSITORY'),
             'REPOSITORY_MISMATCH')
    specs = {a['name']: a for a in plan['assets']}
    _require(len({n.casefold() for n in specs}) == len(plan['assets'])
             and _REGISTER_ASSET_NAMES <= specs.keys()
             and _contract.hash_v3('asset-set', [specs[n] for n in sorted(specs)])
             == plan['asset_set_sha256'], 'ASSET_SET_MISMATCH')
    bundle = specs[_BUNDLE_NAME]
    _require(plan['release']['source_commit'] == source['commit']
             and plan['release']['artifact_size'] == bundle['size']
             and plan['release']['artifact_sha256'] == bundle['sha256'],
             'PLAN_MISMATCH')
    return specs


def _check_tag(repo, source, token):
    ref = _api.github_get_tag_ref(repo, source['tag'], token)
    _require(ref is not None, 'TAG_MISSING')
    _require(ref.get('ref') == 'refs/tags/' + source['tag'], 'TAG_MISMATCH')
    _require(ref['type'] in ('tag', 'commit'), 'TAG_TYPE_INVALID')
    _require(ref['sha'] == source['tag_oid'], 'TAG_OID_MISMATCH')
    peeled = (_api.github_get_tag(repo, ref['sha'], token, expected_tag=source['tag'])
              if ref['type'] == 'tag' else ref['sha'])
    _require(peeled == source['commit'], 'TAG_COMMIT_MISMATCH')


def _check_release(release, source, expected_id, *, draft):
    """一覧とID指定の応答を同じ条件で検査する。不明な状態から書き込まない。"""
    _require(type(release) is dict and type(release.get('id')) is int
             and 1 <= release['id'] <= _contract.MAX_SAFE_INTEGER
             and (expected_id is None or release['id'] == expected_id)
             and release.get('tag_name') == source['tag']
             and release.get('target_commitish') == source['commit'],
             'RELEASE_CONFLICT')
    _require(release.get('draft') is draft and release.get('prerelease') is False,
             'PUBLISH_INCOMPLETE')
    if draft:
        _require(release.get('immutable') is False and release.get('published_at') is None,
                 'RELEASE_CONFLICT')
    else:
        _require(release.get('immutable') is True, 'RELEASE_NOT_IMMUTABLE')


def _check_assets(assets, specs, *, partial=False):
    """公開資産の名前とIDを一意に保ち、下書きへの追加前だけ不足を許す。"""
    _require(type(assets) is list, 'ASSET_SET_MISMATCH')
    by_name = {}
    ids = set()
    for asset in assets:
        _require(type(asset) is dict, 'ASSET_SET_MISMATCH')
        name = asset.get('name')
        _require(type(name) is str and name in specs and name not in by_name,
                 'ASSET_SET_MISMATCH')
        asset_id = asset.get('asset_id')
        _require(type(asset_id) is int and 1 <= asset_id <= _contract.MAX_SAFE_INTEGER
                 and asset_id not in ids, 'ASSET_ID_INVALID')
        ids.add(asset_id)
        spec = specs[name]
        _require(type(asset.get('size')) is int and asset['size'] == spec['size']
                 and asset.get('sha256') == spec['sha256'], 'ASSET_MISMATCH:' + name)
        by_name[name] = asset
    _require(partial or by_name.keys() == specs.keys(), 'ASSET_SET_MISMATCH')
    return by_name


def _github_assets(repo, release_id, token, specs, *, partial=False):
    assets = []
    for item in _api.github_list_assets(repo, release_id, token):
        _require(type(item) is dict and item.get('state') == 'uploaded',
                 'ASSET_INCOMPLETE')
        digest = item.get('digest')
        _require(type(digest) is str and digest.startswith('sha256:'),
                 'ASSET_DIGEST_INVALID')
        assets.append({'asset_id': item.get('id'), 'name': item.get('name'),
                       'size': item.get('size'), 'sha256': digest[len('sha256:'):]})
    return _check_assets(assets, specs, partial=partial)


_BINDING = 'mcs.release-publish-binding.local.v1'
_OBSERVATION = 'mcs.release-publish-observation.local.v1'


def _publish_identity(plan):
    return {'publication_id': plan['publication_id'],
            'plan_sha256': _contract.hash_v3('publish-plan', plan),
            'publisher_run_id': _env_positive('GITHUB_RUN_ID')}


def _first_publish_step(run, attempt):
    """再試行では全先行回で公開処理が未開始だったことを同じ実行の直前ステップで検証する。"""
    if attempt == 1:
        return True
    publisher_sha = os.environ.get('GITHUB_SHA', '')
    return bool(re.fullmatch('[a-f0-9]{40}', publisher_sha)
                and os.environ.get('MCS_PUBLISH_PROVEN_UNSTARTED') == f'{run}:{attempt}:{publisher_sha}')


def _check_evidence(doc, result, specs, *, schema):
    """公開前の固定記録と公開後の観測を、同じ計画・予約・workflow runに束縛する。"""
    plan = result['publish_plan']
    error = 'BINDING_INVALID' if schema == _BINDING else 'OBSERVATION_INVALID'
    _require(type(doc) is dict and doc.get('schema_version') == schema
             and type(doc.get('publisher_run_id')) is int
             and all(doc.get(k) == v for k, v in _publish_identity(plan).items())
             and type(doc.get('publisher_run_attempt')) is int
             and 1 <= doc['publisher_run_attempt'] <= _env_positive('GITHUB_RUN_ATTEMPT')
             and type(doc.get('github_release_id')) is int
             and 1 <= doc['github_release_id'] <= _contract.MAX_SAFE_INTEGER
             and plan['github_release_id'] in (None, doc['github_release_id'])
             and type(doc.get('observed_at')) is int
             and max(plan['issued_at'], result['reservation']['issued_at'])
             <= doc['observed_at'] <= _publication_time(result), error)
    return _check_assets(doc.get('assets'), specs)


def _read_binding(output, result, specs):
    """信頼済みpublish jobの専用記録だけを読む。壊れた記録を未作成扱いしない。"""
    path = Path(output).with_suffix('.binding.json')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                     and not info.st_mode & 0o022 and info.st_nlink == 1
                     and 0 < info.st_size <= 16384, 'BINDING_INVALID')
            raw = f.read(16385)
            _require(len(raw) == info.st_size, 'BINDING_INVALID')
            binding = strict_json(raw)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError):
        _require(False, 'BINDING_INVALID')
    return binding, _check_evidence(binding, result, specs, schema=_BINDING)


def _pin_draft(output, binding):
    """PATCH前に排他作成し、同じ出力先で別IDや別の計画に差し替えない。"""
    path = Path(output).with_suffix('.binding.json')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(json.dumps(binding, sort_keys=True, separators=(',', ':')).encode())
            f.flush()
            os.fsync(fd)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        _require(False, 'BINDING_NOT_SAVED')


def _publish_once(repo, release_id, token):
    """AT020: 結果が不明なPATCHだけは成功時と同じく1回のID指定GETで確認する。"""
    try:
        _api.github_publish_release(repo, release_id, token)
    except _api.PublishApiError as error:
        if error.status is not None:
            if not 500 <= error.status < 600:
                raise
        elif error.code not in ('TRANSPORT_ERROR', 'GITHUB_PUBLISH_RESPONSE_MISSING'):
            raise
    return _api.github_get_release(repo, release_id, token)


def publish(authorize_path, assets_dir, pins_path, output):
    """同一の署名済み計画を公開する。既に公開済みなら読取り照合だけを行う。"""
    result, plan = _authorization(authorize_path)
    source = plan['request'].get('source')
    _require(type(source) is dict, 'PLAN_INVALID')
    tag = source.get('tag')
    commit = source.get('commit')
    plan_assets = plan.get('assets')
    _require(type(plan_assets) is list and plan_assets, 'PLAN_INVALID')
    if not _external_guard():
        obs = {'schema_version': _OBSERVATION,
               'dry_run': True, 'tag': tag, 'commit': commit,
               'asset_count': len(plan_assets),
               'note': 'github publish requires MCS_PUBLISH_EXECUTE=1'
                       ' + GITHUB_TOKEN'}
        _dump(output, obs)
        return obs
    specs = _verified_assets(result, pins_path)
    identity = _publish_identity(plan)
    attempt = _env_positive('GITHUB_RUN_ATTEMPT')
    binding, complete = _read_binding(output, result, specs)
    pinned_id = binding['github_release_id'] if binding else plan['github_release_id']
    # 先行attemptのrunnerが消失した場合も、一覧から公開前のIDを推測しない。
    can_start = _first_publish_step(identity['publisher_run_id'], attempt)
    _require(pinned_id is not None or can_start, 'RELEASE_ID_UNBOUND')
    gh_token = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    _require(gh_token, 'GITHUB_TOKEN_MISSING')
    repo = _api.github_repo_slug()
    root = Path(assets_dir)
    _require(root.is_dir(), 'ASSETS_DIR_INVALID')
    _require({p.name for p in root.iterdir()} == specs.keys(), 'ASSET_SET_MISMATCH')
    local = {}
    for name, spec in specs.items():
        path = root / name
        _require(path.is_file() and not path.is_symlink(), 'ASSET_MISSING:' + name)
        data = path.read_bytes()
        _require(hashlib.sha256(data).hexdigest() == spec['sha256']
                 and len(data) == spec['size'], 'ASSET_MISMATCH:' + name)
        local[name] = data
    _check_tag(repo, source, gh_token)
    release = _api.github_find_release_by_tag(repo, tag, gh_token)
    if release is None:
        _require(pinned_id is None and plan['phase'] == 'packaged', 'RELEASE_CONFLICT')
        _publication_time(result)
        release = _api.github_create_draft(
            repo, tag_name=tag, target_commitish=commit, token=gh_token)
        draft = True
    else:
        draft = release.get('draft')
        _require(type(draft) is bool, 'RELEASE_CONFLICT')
        _require(draft or pinned_id is not None, 'RELEASE_ID_UNBOUND')
        _check_release(release, source, pinned_id, draft=draft)
        pinned_id = release['id']
        release = _api.github_get_release(repo, pinned_id, gh_token)
    _check_release(release, source, pinned_id, draft=draft)
    release_id = release['id']
    if draft:
        # A signed ID identifies the release but does not prove an earlier PATCH was never sent.
        _require(can_start and binding is None and plan['phase'] not in ('published_unverified', 'registered'),
                 'RELEASE_CONFLICT')
        present = _github_assets(repo, release_id, gh_token, specs, partial=True)
        for name in sorted(specs.keys() - present.keys()):
            _publication_time(result)
            _api.github_upload_asset(release, name, local[name], gh_token)
        complete = _github_assets(repo, release_id, gh_token, specs)
        _check_tag(repo, source, gh_token)
        _check_release(_api.github_get_release(repo, release_id, gh_token),
                       source, release_id, draft=True)
        binding = {'schema_version': _BINDING, **identity, 'publisher_run_attempt': attempt,
                   'github_release_id': release_id, 'observed_at': _publication_time(result),
                   'assets': [complete[name] for name in sorted(complete)]}
        _pin_draft(output, binding)
        _publication_time(result, since=binding['observed_at'])
        release = _publish_once(repo, release_id, gh_token)
        _check_release(release, source, release_id, draft=False)
    # 公開直後の応答を失った場合も、同じIDから再取得した全資産だけを
    # 後続の公式検証・再ダウンロード・中央登録へ渡す。ここでは登録しない。
    observed = _github_assets(repo, release_id, gh_token, specs)
    if binding:
        _require(observed == complete, 'ASSET_SET_MISMATCH')
    _check_tag(repo, source, gh_token)
    obs = {'schema_version': _OBSERVATION, **identity, 'publisher_run_attempt': attempt,
           'dry_run': False, 'github_release_id': release_id,
           'tag': tag, 'commit': commit,
           'assets': [observed[name] for name in sorted(observed)],
           'release_verified': True, 'immutable': release['immutable'],
           'observed_at': _publication_time(result, since=binding['observed_at'] if binding else 0)}
    _dump(output, obs)
    return obs


_REGISTER_ASSET_NAMES = frozenset({
    'release-core.json', 'release-attestation.initial.json',
    'compatibility.json', 'release-acceptance.json',
    'hermes-mcs.bundle'})
_SHA_RE = re.compile(r'^[0-9a-f]{64}$')


def _env_sha256(name):
    value = os.environ.get(name)
    _require(isinstance(value, str) and _SHA_RE.fullmatch(value),
             'ENV_INVALID:' + name)
    return value


def _env_positive(name):
    value = os.environ.get(name)
    try:
        number = int(value)
    except (TypeError, ValueError):
        _require(False, 'ENV_INVALID:' + name)
    _require(1 <= number <= _contract.MAX_SAFE_INTEGER, 'ENV_INVALID:' + name)
    return number


def verify_register(authorize_path, observation_path, pins_path, output):
    """verify-register job: GitHub観測をGithubVerificationへ束縛し中央登録。

    中央はcallerのbooleanを信用せずGitHub APIからRelease/asset/tagを
    独立再照合する。verification.sourceはacceptance.sourceとcanonical
    一致が必要なためplan.request.sourceをそのまま使う。
    """
    result, plan = _authorization(authorize_path)
    request = plan['request']
    pub_id = plan.get('publication_id')
    obs = strict_json(Path(observation_path).read_bytes())
    _require(type(obs) is dict, 'OBSERVATION_INVALID')
    if not _external_guard():
        record = {'schema_version':
                  'mcs.release-publication-record.local.v1',
                  'dry_run': True, 'publication_id': pub_id,
                  'github_release_id': obs.get('github_release_id'),
                  'note': 'central register requires MCS_PUBLISH_EXECUTE=1'
                          ' + OIDC'}
        _dump(output, record)
        return record
    specs = _verified_assets(result, pins_path)
    observed = _check_evidence(obs, result, specs, schema=_OBSERVATION)
    binding, complete = _read_binding(observation_path, result, specs)
    _require(obs.get('dry_run') is False
             and obs.get('release_verified') is True
             and obs.get('immutable') is True
             and obs.get('tag') == request['source']['tag']
             and obs.get('commit') == request['source']['commit'],
             'OBSERVATION_INVALID')
    if binding:
        _require(obs['github_release_id'] == binding['github_release_id']
                 and binding['observed_at'] <= obs['observed_at']
                 and binding['publisher_run_attempt'] <= obs['publisher_run_attempt']
                 and observed == complete, 'OBSERVATION_INVALID')
    else:
        _require(plan['github_release_id'] is not None, 'RELEASE_ID_UNBOUND')
    vassets = [{'asset_id': observed[name]['asset_id'], 'name': name,
                'sha256': specs[name]['sha256'], 'size': specs[name]['size'],
                'verified': True} for name in sorted(specs)]
    evidence = {'publication_id': pub_id, 'plan_sha256': obs['plan_sha256'],
                'publisher_run_id': obs['publisher_run_id'],
                'publisher_run_attempt': obs['publisher_run_attempt'],
                'github_release_id': obs['github_release_id'],
                'tag': obs.get('tag'), 'commit': obs.get('commit'),
                'assets': obs.get('assets'),
                'observed_at': obs.get('observed_at')}
    evidence_sha = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, sort_keys=True,
                   separators=(',', ':')).encode()).hexdigest()
    verification = {'schema_version': 'mcs.github-verification.v3',
                    'publication_id': pub_id,
                    'github_release_id': obs['github_release_id'],
                    'source': request['source'],
                    'publisher_run_id': _env_positive('GITHUB_RUN_ID'),
                    'publisher_run_attempt':
                        _env_positive('GITHUB_RUN_ATTEMPT'),
                    'verifier_closure_sha256':
                        _env_sha256('MCS_VERIFIER_CLOSURE_SHA256'),
                    'toolchain_sha256':
                        _env_sha256('MCS_PUBLISH_TOOLCHAIN_SHA256'),
                    'release_attestation_evidence_sha256': evidence_sha,
                    'release_verified': obs['release_verified'], 'immutable': obs['immutable'],
                    'assets': vassets,
                    'observed_at': obs['observed_at']}
    reg_req = _api.register_request(
        publication_id=pub_id,
        expected_revision=plan.get('revision'),
        fencing_token=plan.get('fencing_token'),
        verification=verification)
    token = _publisher_token_provider()
    base = _api.api_base()
    _publication_time(result, since=obs['observed_at'])
    record = _api.register(base, token, reg_req)
    # 再試行では過去の登録が返ることもある。現在の計画と観測に一致する
    # 中央の記録だけを採用し、登録時刻や当時の証拠を作り直さない。
    _require(record.get('publication_id') == pub_id
             and record.get('github_release_id') == obs['github_release_id']
             and record.get('source') == request['source']
             and record.get('release') == plan['release']
             and record.get('acceptance_sha256') == request['acceptance_sha256']
             and record.get('asset_set_sha256') == plan['asset_set_sha256']
             and record.get('immutable') is True and record.get('suspended') is False
             and _check_assets(record.get('assets'), specs) == observed,
             'REGISTRATION_MISMATCH')
    result_doc = {'schema_version': 'mcs.release-publication-record.local.v1',
                  'dry_run': False, 'record': record,
                  'verification': verification}
    _dump(output, result_doc)
    return result_doc


# --- authorize (spec §3.2 authorize-publish job): reserve→upload→finalize ---

BUNDLE_ASSET = 'hermes-mcs.bundle'
_CANDIDATE_MEDIA = {'.png': 'image/png', '.svg': 'image/svg+xml'}
_RESERVED_ASSET_NAMES = frozenset({
    'release-core.json', 'release-attestation.initial.json',
    'compatibility.json', 'release-acceptance.json'})


def _candidate_assets(assets_dir):
    """candidate asset(bundle+説明画像)を名前順で読み、media typeを検査する。"""
    root = Path(assets_dir)
    _require(root.is_dir(), 'ASSETS_DIR_INVALID')
    out = []
    for path in sorted(root.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        _require(name not in _RESERVED_ASSET_NAMES, 'ASSET_INVALID:' + name)
        if name == BUNDLE_ASSET:
            media = 'application/octet-stream'
        else:
            media = _CANDIDATE_MEDIA.get(path.suffix.lower())
            _require(media is not None, 'ASSET_INVALID:' + name)
        data = path.read_bytes()
        out.append({'name': name, 'media_type': media,
                    'sha256': hashlib.sha256(data).hexdigest(),
                    'size': len(data), 'data': data})
    _require(any(a['name'] == BUNDLE_ASSET for a in out), 'ASSET_MISSING')
    return out


def _publisher_token_provider(*, fresh_only=False):
    """中央API request毎に評価するOIDC token providerを返す。

    返り値はapi_request境界で各HTTP request直前に呼ばれる。OIDC JWTは
    request毎にfresh取得が必要 — 同一JWT(同一jti)の複数request流用は
    中央recordJtiが409 OIDC_REPLAYで拒否する。

    MCS_PUBLISH_OIDC_TOKEN は明示overrideで、単発request(verify-register
    のregister等)にのみ使う。fresh_only=Trueの複数request経路(authorize)
    ではstatic値を参照せず常にOIDC endpointから毎回取得する — env static
    だけではfreshを満たせないため、endpoint未設定なら最初のrequest送信前に
    OIDC_UNAVAILABLEで拒否される。
    """
    if not fresh_only:
        static = os.environ.get('MCS_PUBLISH_OIDC_TOKEN')
        if static:
            return lambda: static
    return _api.oidc_token


def _verify_plan_envelope(envelope, pins_path, publication_id, request):
    """finalize応答envelopeを署名・payload・expected束縛で検証する。"""
    _require(type(envelope) is dict, 'PLAN_SIGNATURE_INVALID')
    envelope_raw = json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                              separators=(',', ':')).encode()
    try:
        return _sig.verify_v3_envelope(
            envelope_raw, purpose='mcs-publication-plan-v3',
            pins=_load(pins_path),
            expected={'publication_id': publication_id,
                      'request': request},
            now_ms=int(time.time() * 1000))
    except Exception:
        _require(False, 'PLAN_SIGNATURE_INVALID')


def authorize(build_request_path, assets_dir, release_core_path,
              compatibility_path, pins_path, output):
    """authorize-publish: 中央reserve→object固定→finalize→署名PublishPlan検証。

    全phaseは中央側で冪等(request hash/fencing)なため、失敗時は同じ引数で
    再実行すればよい。dry-run既定ではnetworkへ出ない。
    """
    request = _load(build_request_path)
    try:
        _contract.parse_document(
            json.dumps(request, ensure_ascii=False).encode(),
            'BuildRequest', max_bytes=1048576)
    except Exception:
        _require(False, 'BUILD_REQUEST_INVALID')
    assets = _candidate_assets(assets_dir)
    core_text = Path(release_core_path).read_text(encoding='utf-8')
    try:
        json.loads(core_text)
    except Exception:
        _require(False, 'RELEASE_CORE_INVALID')
    compat = _load(compatibility_path)
    _require(type(compat) is list and all(type(x) is dict for x in compat),
             'COMPATIBILITY_INVALID')
    candidates = [{k: a[k] for k in ('name', 'media_type', 'sha256', 'size')}
                  for a in assets]
    if not _external_guard():
        plan = {'schema_version': 'mcs.release-authorize-plan.local.v1',
                'dry_run': True, 'build_request': request,
                'candidate_assets': candidates,
                'note': 'central authorize requires MCS_PUBLISH_EXECUTE=1 + OIDC'}
        _dump(output, plan)
        return plan
    _require(pins_path, 'PINS_REQUIRED')
    # authorizeはreserve/manifest/chunk/verify/finalizeの複数requestを送る
    # ためfresh provider必須 — static overrideの同一JWT流用を残さない。
    token = _publisher_token_provider(fresh_only=True)
    base = _api.api_base()
    reservation = _api.reserve(base, token, request)
    pub_id = reservation['publication_id']
    revision = reservation['revision']
    fencing = reservation['fencing_token']
    receipts = []
    for asset in assets:
        manifest_req, chunks = _api.object_manifest_request(
            request_id=str(uuid.uuid4()), publication_id=pub_id,
            expected_revision=revision, fencing_token=fencing,
            data=asset['data'], content_type=asset['media_type'])
        manifest_receipt = _api.register_manifest(base, token, manifest_req)
        # retryではrequest_idが変わるが、中央は同bytesの既存objectを返す。
        # chunk PUT/verifyのmanifest hashは中央に保存された正本へ合わせ、
        # ready済みobjectの再upload自体は省く(finalize後のrecoveryを通す)。
        msha = manifest_receipt['manifest_sha256']
        receipt = manifest_receipt
        if receipt.get('state') != 'ready':
            for chunk in chunks:
                _api.put_chunk(base, token, publication_id=pub_id,
                               object_sha256=asset['sha256'],
                               index=chunk['index'], manifest_sha256=msha,
                               fencing_token=fencing,
                               request_id=str(uuid.uuid4()),
                               data=chunk['data'])
            receipt = _api.verify_object(
                base, token, request_id=str(uuid.uuid4()),
                publication_id=pub_id, expected_revision=revision,
                fencing_token=fencing, manifest_sha256=msha)
        _require(receipt.get('state') == 'ready', 'OBJECT_NOT_READY')
        receipts.append({'name': asset['name'], 'sha256': asset['sha256'],
                         'size': asset['size'], 'state': receipt['state']})
    fin_req = _api.finalize_request(
        publication_id=pub_id, expected_revision=revision,
        fencing_token=fencing, release_core_json=core_text,
        compatibility_payloads=compat, candidate_assets=candidates)
    envelope = _api.finalize(base, token, fin_req)
    _verify_plan_envelope(envelope, pins_path, pub_id, request)
    plan = _api.decode_plan(envelope)
    _require(plan.get('publication_id') == pub_id, 'PLAN_MISMATCH')
    # finalize応答は署名済みhash/sizeだけを運び、中央生成metadata bytesは
    # 別途asset read APIから同じ束縛で取得してpublish job artifactへ引き継ぐ。
    candidate_names = {a['name'] for a in assets}
    for spec in plan.get('assets', []):
        name = spec.get('name')
        if name in candidate_names:
            continue
        _require(name in _RESERVED_ASSET_NAMES, 'ASSET_MISSING:' + str(name))
        data = _api.read_publication_asset(
            base, token, request_id=str(uuid.uuid4()), publication_id=pub_id,
            expected_revision=plan.get('revision'),
            fencing_token=plan.get('fencing_token'), asset_name=name,
            sha256=spec.get('sha256'), size=spec.get('size'))
        path = Path(assets_dir) / name
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_bytes(data)
        os.replace(tmp, path)
    result = {'schema_version': 'mcs.release-authorize-result.local.v1',
              'dry_run': False, 'reservation': reservation,
              'object_receipts': receipts, 'publish_plan': plan,
              'envelope': envelope}
    _dump(output, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog='release_publish')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('inspect-event')
    p.add_argument('--event', required=True)
    p.add_argument('--policy', required=True)
    p.add_argument('--main-snapshot-sha', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('check-acceptance')
    p.add_argument('--request', required=True)
    p.add_argument('--acceptance', required=True)
    p.add_argument('--rollout-policy', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('package')
    p.add_argument('--request', required=True)
    p.add_argument('--assets', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('create-bundle')
    p.add_argument('--request', required=True)
    p.add_argument('--repo', required=True)
    p.add_argument('--output-dir', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('publish')
    p.add_argument('--authorize', required=True)
    p.add_argument('--assets-dir', required=True)
    p.add_argument('--pins')
    p.add_argument('--output', required=True)
    p = sub.add_parser('verify-register')
    p.add_argument('--authorize', required=True)
    p.add_argument('--observation', required=True)
    p.add_argument('--pins')
    p.add_argument('--output', required=True)
    p = sub.add_parser('authorize')
    p.add_argument('--build-request', required=True)
    p.add_argument('--assets-dir', required=True)
    p.add_argument('--release-core', required=True)
    p.add_argument('--compatibility', required=True)
    p.add_argument('--pins')
    p.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    handlers = {
        'inspect-event': lambda a: inspect_event(
            a.event, a.policy, a.main_snapshot_sha, a.output),
        'check-acceptance': lambda a: check_acceptance(
            a.request, a.acceptance, a.rollout_policy, a.output),
        'package': lambda a: package(a.request, a.assets, a.output),
        'create-bundle': lambda a: create_bundle(
            a.request, a.repo, a.output_dir, a.output),
        'publish': lambda a: publish(
            a.authorize, a.assets_dir, a.pins, a.output),
        'verify-register': lambda a: verify_register(
            a.authorize, a.observation, a.pins, a.output),
        'authorize': lambda a: authorize(
            a.build_request, a.assets_dir, a.release_core,
            a.compatibility, a.pins, a.output),
    }
    handlers[args.command](args)
    return 0


if __name__ == '__main__':
    sys.exit(main())
