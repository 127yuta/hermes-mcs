"""v3 runtime proof / activation (M6/W10): APPLIED→CANDIDATE_READY→ACTIVATING→VERIFIED。

quarantine起動・native PID/birth・loaded source・heartbeatの観測は全てdeps注入。
HEAD/PID自己申告だけでは証明にしない(SEM22/23)。証拠に不確実性があれば
APPLIED_UNVERIFIED/UNKNOWNを保持しコードを戻さない。

deps契約（操作は冪等。動作確認はGとUを保持し、ほかのロックを解放して進める）:
- quarantine_launch(active, receipt_id): receipt_idで冪等起動/再装着。
  成功時のみreturn、失敗は例外。起動だけでなく観測probeを可能にする責務。
- probe_runtime(active) -> {'boot_id','loaded_source_sha256','services':{sid:obs}}
- service_desires() -> {service_id: 'resident'|'timer'|'disabled'}
- loaded_source_expect(active) -> 起動source検証済みの期待loaded sha256
- heartbeat_observations(active) -> [{'service_id','heartbeat_at'}]
- release_update_fence(generation): 自分の更新fenceを冪等解放
- measure_source_manifest() -> 認証済みtarget観測のsource manifest sha256
"""
import hashlib
import json

import release_auto_health as health
from release_auto_owner import OwnerError, _det_uuid, _nonce, _mutate
from adapters.sdc import release_auto_contract as contract
from adapters.sdc import release_auto_state as auto_state

LOCK_SET = ('G', 'U')  # DEV40: 別更新排除のためG/Uのみ保持、Q/R/C/A/M/Oは解放
HEARTBEAT_MIN_INTERVAL_MS = 5000
DOC_BYTES = 256 * 1024

_RESIDENT_REQUIRED = ('process_instance_id', 'pid', 'birth_witness',
                      'loaded_source_sha256')


def _service_proof(raw, service_id, desired_kind, proof_id, now_ms):
    """deps観測をServiceProofへ写し、desired kindごとの必須証拠を検査する。"""
    if not isinstance(raw, dict):
        raise OwnerError('SERVICE_PROOF_MISSING')
    state_name = raw.get('state')
    proof = {'service_id': service_id, 'desired_kind': desired_kind,
             'proof_id': proof_id,
             'process_instance_id': raw.get('process_instance_id'),
             'pid': raw.get('pid'),
             'birth_witness': raw.get('birth_witness'),
             'loaded_source_sha256': raw.get('loaded_source_sha256'),
             'state': state_name, 'observed_at': now_ms,
             'previous_heartbeat_at': raw.get('previous_heartbeat_at')}
    if desired_kind == 'resident':
        if (state_name != 'running'
                or any(proof[k] is None for k in _RESIDENT_REQUIRED)
                or proof['previous_heartbeat_at'] is None):
            raise OwnerError('SERVICE_PROOF_INSUFFICIENT')
    elif desired_kind == 'timer':
        if state_name != 'armed':
            raise OwnerError('SERVICE_PROOF_INSUFFICIENT')
    elif desired_kind == 'disabled':
        if state_name != 'stopped':
            raise OwnerError('SERVICE_PROOF_INSUFFICIENT')
    else:
        raise OwnerError('SERVICE_PROOF_INSUFFICIENT')
    return contract.parse_typed(json.dumps(proof).encode(), 'ServiceProof')


def _proof_identity(owner, active):
    """Fields that have to name this operation both before and after activation."""
    return {
        'proof_id': _det_uuid('runtime-proof|' + active['operation_id']),
        'operation_id': active['operation_id'],
        'release': active['target'],
        'profile_sha256': owner['profile']['profile_sha256'],
        'control_closure_sha256': active['private_witness']['public']['control_closure_sha256'],
        'runtime_generation': active['candidate_generation'],
        'startup_nonce': active['startup_nonce'],
        'activation_receipt_id': active['activation_receipt_id'],
    }


def _bound_runtime_proof(owner, active):
    proof = active.get('runtime_proof')
    if proof is None:
        raise OwnerError('RUNTIME_PROOF_MISSING')
    proof = contract.parse_document(json.dumps(proof).encode(), 'RuntimeProof',
                                    max_bytes=DOC_BYTES)
    if any(proof[key] != value for key, value in _proof_identity(owner, active).items()):
        raise OwnerError('RUNTIME_PROOF_MISMATCH')
    return proof


def _previous_services(desires, proof):
    """Require the same set and kind on both sides, with one proof per service."""
    if not isinstance(desires, dict) or (not desires and proof is None):
        raise OwnerError('SERVICE_SET_UNKNOWN')
    if proof is None:
        return {}
    services = proof['services']
    recorded = {svc['service_id']: svc for svc in services}
    if (len(recorded) != len(services)
            or {sid: svc['desired_kind'] for sid, svc in recorded.items()} != desires):
        raise OwnerError('SERVICE_SET_MISMATCH')
    return recorded


def _observe_services(deps, active, previous=None):
    """Collect or recheck every desired service and the source it actually loaded."""
    desires = deps.service_desires()
    recorded = _previous_services(desires, previous)
    probe = deps.probe_runtime(active)
    if not isinstance(probe, dict):
        raise OwnerError('RUNTIME_PROBE_MISSING')
    raw_services = probe.get('services')
    if not isinstance(raw_services, dict):
        raise OwnerError('RUNTIME_PROBE_INSUFFICIENT')
    if raw_services.keys() - desires.keys():
        raise OwnerError('SERVICE_SET_MISMATCH')
    services = []
    for sid in sorted(desires):
        proof_id = _det_uuid('service-proof|' + sid + '|' + active['operation_id'])
        observed = _service_proof(raw_services.get(sid), sid, desires[sid], proof_id, deps.now_ms())
        if sid in recorded:
            prior = recorded[sid]
            replaced = (desires[sid] == 'resident'
                        and any(prior[key] != observed[key] for key in _RESIDENT_REQUIRED))
            if prior['proof_id'] != proof_id or replaced:
                raise OwnerError('SERVICE_PROOF_MISMATCH')
        services.append(observed)
    boot_id = probe.get('boot_id')
    loaded = probe.get('loaded_source_sha256')
    if not (isinstance(boot_id, str) and len(boot_id) == 64
            and isinstance(loaded, str) and len(loaded) == 64):
        raise OwnerError('RUNTIME_PROBE_INSUFFICIENT')
    if previous is not None and boot_id != previous['boot_id']:
        raise OwnerError('RUNTIME_PROOF_MISMATCH')
    # The independent source measurement is required even when every
    # individual observation agrees with the other services.
    if (loaded != deps.loaded_source_expect(active)
            or any(s['desired_kind'] == 'resident' and s['loaded_source_sha256'] != loaded
                   for s in services)):
        raise OwnerError('LOADED_SOURCE_MISMATCH')
    return boot_id, services


def _runtime_proof(deps, owner, active):
    boot_id, services = _observe_services(deps, active)
    proof = {'schema_version': 'mcs.runtime-proof.v3', **_proof_identity(owner, active),
             'boot_id': boot_id, 'services': services, 'observed_at': deps.now_ms()}
    return contract.parse_document(json.dumps(proof).encode(), 'RuntimeProof',
                                   max_bytes=DOC_BYTES)


def _collect_service_proofs(store, deps, owner, active):
    """APPLIED: startup_nonce耐久化→quarantine launch→service proof収集。"""
    if active['startup_nonce'] is None:
        nonce = _nonce()

        def set_nonce(new):
            a = new['active']
            if (a is None or a['operation_id'] != active['operation_id']
                    or a['phase'] != 'APPLIED' or a['startup_nonce'] is not None):
                raise OwnerError('PHASE_MISMATCH')
            a['startup_nonce'] = nonce

        _mutate(store, set_nonce)
        active = auto_state.load(store)['active']
    # receipt_idはoperation決定論的: launch成功→receipt永続化前のcrashで
    # retryしてもdepsが同一receipt_idで冪等起動/再装着できる(二重起動防止)。
    receipt_id = _det_uuid('activation-receipt|' + active['operation_id'])
    deps.quarantine_launch(active, receipt_id)

    def set_receipt(new):
        a = new['active']
        if (a is None or a['operation_id'] != active['operation_id']
                or a['phase'] != 'APPLIED'):
            raise OwnerError('PHASE_MISMATCH')
        a['activation_receipt_id'] = receipt_id

    _mutate(store, set_receipt)
    active = auto_state.load(store)['active']
    proof = _runtime_proof(deps, owner, active)

    def ready(new):
        a = new['active']
        if (a is None or a['operation_id'] != active['operation_id']
                or a['phase'] != 'APPLIED'):
            raise OwnerError('PHASE_MISMATCH')
        a['phase'] = 'CANDIDATE_READY'
        a['runtime_proof'] = proof

    _mutate(store, ready)
    clear = getattr(deps, 'clear_stopped_services', None)
    if callable(clear):
        clear()
    return {'phase': 'CANDIDATE_READY'}


def _begin_activation(store, deps, owner, active):
    """CANDIDATE_READY: proof再検証→ACTIVATINGへ。同operation/generationでintent耐久化。"""
    proof = _bound_runtime_proof(owner, active)
    _observe_services(deps, active, proof)

    def activating(new):
        a = new['active']
        if (a is None or a['operation_id'] != active['operation_id']
                or a['phase'] != 'CANDIDATE_READY'):
            raise OwnerError('PHASE_MISMATCH')
        a['phase'] = 'ACTIVATING'

    # ACTIVATINGを先に耐久化してからfence解放: 逆順だと解放済み・未遷移の
    # 隙間に別更新が割込み得る。解放失敗時は次tickの_complete_verifiedが
    # 冪等に再試行する(deps.release_update_fenceは冪等必須)。
    _mutate(store, activating)
    deps.release_update_fence(active['candidate_generation'])
    return {'phase': 'ACTIVATING'}


def _heartbeat_ok(deps, active, proof):
    """fresh heartbeat 2回(間隔>=5秒)をresident serviceごとに要求する。"""
    observations = deps.heartbeat_observations(active)
    if not isinstance(observations, list):
        raise OwnerError('HEARTBEAT_MISSING')
    by_service = {}
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        sid = obs.get('service_id')
        at = obs.get('heartbeat_at')
        if isinstance(sid, str) and isinstance(at, int):
            by_service.setdefault(sid, []).append(at)
    for svc in proof['services']:
        if svc['desired_kind'] != 'resident':
            continue
        times = sorted(by_service.get(svc['service_id'], []))
        if len(times) < 2 or times[-1] - times[-2] < HEARTBEAT_MIN_INTERVAL_MS:
            raise OwnerError('HEARTBEAT_INSUFFICIENT')


def _verified_outcome(store, deps, owner, active, spent):
    seq = sum(1 for e in owner['outbox']
              if e['operation_id'] == active['operation_id']) + 1
    report_id = _det_uuid(f'outcome|{active["operation_id"]}|{seq}')
    outcome = {'schema_version': 'mcs.outcome.v3', 'report_id': report_id,
               'request_nonce': hashlib.sha256(
                   ('outcome-nonce|' + report_id).encode()).hexdigest(),
               'report_sequence': seq, 'scope': owner['scope'],
               'operation_id': active['operation_id'],
               'grant_id': spent['grant_id'],
               'attempt_key': active['attempt_key'],
               'target': active['target'],
               'installed': active['target'],
               'verified_installed': active['target'],
               'state': 'verified', 'readiness': 'ready',
               'runtime_generation': active['candidate_generation'],
               'started_at': spent['started_at'],
               'observed_at': deps.now_ms(),
               'verified_at': deps.now_ms(),
               'local_proof_id': active['runtime_proof']['proof_id'],
               'error_code': 'NONE', 'rollout': active['rollout']}
    outcome = contract.parse_typed(json.dumps(outcome).encode(), 'Outcome')
    # ACKのoutcome_sha256は中央がcanonicalAuto hashで返す(SEM27) — 送信bytesを
    # canonical形に揃え、保存sha256と中央hashを一致させる。
    raw = contract.canonical_typed(outcome, 'Outcome')
    return outcome, raw


def _complete_verified(store, deps, owner, active):
    """ACTIVATING: fence再確認→heartbeat観測→service/source再照合→VERIFIED原子確定。"""
    # _begin_activationのfence解放がcrashで未完了の場合に備え冪等に再試行
    deps.release_update_fence(active['candidate_generation'])
    proof = _bound_runtime_proof(owner, active)
    _heartbeat_ok(deps, active, proof)
    _observe_services(deps, active, proof)
    spent = next((s for s in owner['spent']
                  if s['operation_id'] == active['operation_id']), None)
    if spent is None:
        raise OwnerError('SPENT_MISSING')
    outcome, raw = _verified_outcome(store, deps, owner, active, spent)
    outcome_sha = hashlib.sha256(raw).hexdigest()
    # VERIFIEDのproof_sha256はruntime proofへの決定論的束縛(03_CONTRACTS file表)
    proof_sha = contract.hash_v3('runtime-proof', active['runtime_proof'])
    terminal = {'schema_version': 'mcs.terminal-record.v3',
                'operation_id': active['operation_id'],
                'attempt_key': active['attempt_key'], 'state': 'VERIFIED',
                'outcome_sha256': outcome_sha, 'proof_sha256': proof_sha,
                'terminal_at': deps.now_ms()}
    terminal = contract.parse_document(json.dumps(terminal).encode(),
                                       'TerminalRecord', max_bytes=DOC_BYTES)
    manifest_sha = deps.measure_source_manifest()
    if not (isinstance(manifest_sha, str) and len(manifest_sha) == 64):
        raise OwnerError('MANIFEST_UNVERIFIED')
    # health bindingはfinalize前に耐久化する(proofはfinalizeで消えるため)。
    # health側の失敗でVERIFIED確定を阻害しない — 観測系はfail-openせず
    # binding無し=報告なしの保守側へ倒す。
    try:
        health.record_verified_binding(store, active, spent, owner['scope'])
    except Exception:
        pass
    owner = auto_state.load(store)
    auto_state.finalize_verified(
        store, terminal, outcome_raw=raw.decode('utf-8'),
        source_manifest_sha256=manifest_sha,
        expected_execution_revision=owner['execution_revision'])
    auto_state.retire_intent(store, operation_id=active['operation_id'],
                             terminal_record=terminal)
    return {'phase': 'VERIFIED'}


def advance_runtime(store, deps):
    """APPLIED以降の観測的前進。CANDIDATE_READY/ACTIVATING/VERIFIEDまで。

    STARTED以前・UNKNOWNは触らない(観測的復旧の領域)。
    """
    before = auto_state.load(store)
    active = before['active']
    steps = {
        'APPLIED': _collect_service_proofs,
        'CANDIDATE_READY': _begin_activation,
        'ACTIVATING': _complete_verified,
    }
    if active is None or active['phase'] not in steps:
        return {'action': 'observe_only'}
    if deps.local_revoke() or deps.holds():
        return {'action': 'hold', 'phase': active['phase']}
    with deps.acquire_locks(LOCK_SET):
        owner = auto_state.load(store)
        # Another tick can advance, retire or replace the operation while
        # we wait. Never run the next step on the strength of the old read.
        if (owner['execution_revision'] != before['execution_revision']
                or owner['active'] != active):
            return {'action': 'observe_only'}
        if deps.local_revoke() or deps.holds():
            return {'action': 'hold', 'phase': active['phase']}
        if active['private_witness'] is None or active['candidate_generation'] is None:
            raise OwnerError('RUNTIME_PROOF_MISSING')
        try:
            return steps[active['phase']](store, deps, owner, owner['active'])
        except contract.ContractError as error:
            # The owner reports coded holds, including malformed observations.
            raise OwnerError(error.code) from error
