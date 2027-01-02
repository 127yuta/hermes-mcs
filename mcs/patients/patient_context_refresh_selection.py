"""Select the next patient context unit by a fair, bounded scan under the selection and patient locks."""
from contextlib import ExitStack
import json
import os
import re
import sqlite3
import time
from mcs_util import safe_error_code, valid_hash
import patient_context_edit as edit
import patient_context_plan as context_plan
import patient_context_migration as migration
import patient_context_schedule as context_schedule
import patient_context_scan_limits
import patient_context_quota as context_quota
import patient_context_refresh_state
import patient_context_room_links
import patient_context_quality_receipts
import patient_context_refresh_sources
import patient_context_refresh_readiness
import writer_lock
from patient_context_refresh_state import acquire_run_lock


def _scan_key(role):
    return "patient_scan_local" if role in ("local", "local_takeover") else "patient_scan"


def _idle_scan_key(key):
    return key + "_idle"


def _same_turn(latest, observed, scan_keys):
    """Only the regular and idle read cursors may advance without consuming a lane."""
    if latest[1] != observed[1]:
        return False
    cursors = set(scan_keys).union(_idle_scan_key(key) for key in scan_keys)
    return ({k: v for k, v in latest[0].items() if k not in cursors}
            == {k: v for k, v in observed[0].items() if k not in cursors})


def _same_scan(latest, expected, key):
    """Permit a peer's lane claim, preserving its turn and any idle hint it cleared."""
    if latest == expected:
        return True
    current, before = latest[0], expected[0]
    prior = before.get("units", 0)
    if (latest[1] != expected[1] or not context_schedule._integer(prior)
            or not context_schedule._integer(current.get("units"), minimum=prior + 1)
            or not context_schedule._integer(current.get("cursor"))):
        return False
    # A claim never adds or updates a hint. Even a cleared hint must not
    # be reintroduced by a stale writer targeting that very hint.
    merged = {**before, "cursor": current["cursor"], "units": current["units"]}
    for role in ("local", "cloud"):
        hint = _idle_scan_key(_scan_key(role))
        if key != hint and hint not in current:
            merged.pop(hint, None)
    return merged == current


def _advance_patient_scan(ledger, expected, bookmark, deadline, admit, *, observed_out=None,
                          key="patient_scan"):
    import extract_llm

    def _mark(reason):
        if observed_out is not None:
            observed_out['scan_refusal'] = reason

    # Admission may start external commands (the memory check): here it runs before the write lock is taken.
    if patient_context_refresh_state.time.monotonic() + patient_context_refresh_state.COMMIT_MARGIN >= deadline:
        _mark('deadline')
        return None
    if not admit():
        _mark('admission')
        return None
    with patient_context_refresh_sources._scan_writer_wait(ledger.db, deadline):
        try:
            ledger.db.execute('BEGIN IMMEDIATE')
            if patient_context_refresh_state.time.monotonic() + patient_context_refresh_state.COMMIT_MARGIN >= deadline:
                refusal = 'deadline'
            elif not extract_llm._writer_current(full=True):
                refusal = 'writer_generation'
            else:
                latest = patient_context_refresh_state._latest(ledger.db, patient_context_refresh_state.PROGRESS, 0)
                refusal = None if _same_scan(latest, expected, key) else 'bookmark_cas'
            if refusal is not None:
                _mark(refusal)
                ledger.db.rollback()
                return None
            # Written over the live row: a peer's claim keeps the lane turn it took and the hint it
            # cleared, and the other role family's bookmark is kept as it is.
            content, meta = latest
            content = {**content, key: bookmark}
            patient_context_refresh_state._replace(ledger, patient_context_refresh_state.PROGRESS, 0, content, meta)
            if not extract_llm._writer_current(full=True):
                _mark('writer_generation')
                ledger.db.rollback()
                return None
            ledger.db.commit()
            return content, patient_context_refresh_state._artifact_meta(patient_context_refresh_state.PROGRESS, meta, None)
        except sqlite3.Error as exc:
            ledger.db.rollback()
            # An exhausted writer wait is lock contention, not a read failure.
            if _locked_sqlite(exc):
                return None
            raise
        except BaseException:
            ledger.db.rollback()
            raise


_SQLITE_ERROR_NAME = re.compile(r'SQLITE_[A-Z_]{1,40}')


def _sqlite_error_name(exc):
    """The standard SQLite error name of a failed scan read, or ``unclassified``; never its text."""
    name = getattr(exc, 'sqlite_errorname', None)
    return name if type(name) is str and _SQLITE_ERROR_NAME.fullmatch(name) else 'unclassified'


def _scan_covered(db, seen):
    return db.execute('SELECT 1 FROM patients WHERE project_id>0 AND project_id NOT IN '
                      '(SELECT value FROM json_each(?)) ORDER BY project_id LIMIT 1',
                      (json.dumps(sorted(seen)),)).fetchone() is None


def _generation_input(snapshot, *, facts_sig):
    # A cloud route generates without the local model; a local one counts a
    # model change as a new generation against the quota.
    route = snapshot['route']
    producer = route['provider'] if route['provider'] else {'local_model': route['local_model']}
    return patient_context_refresh_state._digest([
        "patient_context_generation_v1", snapshot['source_sig'],
        facts_sig, snapshot['contract'], producer])


def _quality_inputs(db, pid, cfg, snapshot, workday_id):
    """Read facts and all QA input keys when a prior failure needs to be compared."""
    if not patient_context_quality_receipts._summary_quality_failure_recorded(db, pid):
        return None
    owns_read = not db.in_transaction
    if owns_read:
        db.execute("BEGIN")
    try:
        return patient_context_refresh_sources._summary_quality_input_keys(db, pid, cfg, snapshot, workday_id)
    finally:
        if owns_read:
            db.rollback()


def _can_reuse_overview(db, pid, cfg, snapshot, old, meta, facts_sig, *, scan_sig=None):
    """Prove reuse independently in the selection read and again on the claimed input."""
    return (bool(old) and patient_context_refresh_readiness._overview_input_matches(db, pid, cfg, meta, snapshot)
            and patient_context_refresh_readiness._overview_route_consistent(db, pid, cfg, meta)
            and patient_context_refresh_readiness._snapshot_reuse_route(cfg, meta, snapshot) is not None
            and patient_context_refresh_sources._reusable_summary(
                db, pid, old, meta, snapshot, facts_sig, scan_sig=scan_sig))


def _generation_plan(db, pid, cfg, snapshot, now, *, cohort=False):
    """Observe quota for the same hydrated input used by the overview caller.

    ``cohort`` says this overview covers every source the patient may use now. Such an
    overview, after local work replaced paid cloud scans (progress ``rebuild_summary``),
    skips the generation interval once, like the first full one after a partial one."""
    hydrated = patient_context_refresh_sources._snapshot(
        db, pid, cfg, route=snapshot['route'], source_keys=snapshot.get('source_scope'))
    if hydrated['source_sig'] != snapshot['source_sig']:
        raise ValueError('patient_context_source_changed')
    # Resume the paid overview's own slot even if auto now prefers another provider.
    import cloud_inference
    try:
        hydrated = patient_context_refresh_sources._overview_request(db, pid, cfg, hydrated)
    except cloud_inference.CloudFallback:
        raise ValueError('patient_context_generation_unverified') from None
    workday_id, _ = patient_context_refresh_state.workday_window(now)
    read_changes = db.total_changes if db.in_transaction else None
    inputs = _quality_inputs(db, pid, cfg, hydrated, workday_id)
    if inputs is not None:
        facts, _, _, quality_input_key = inputs
    else:
        facts, _ = patient_context_refresh_sources._all_facts(db, pid, hydrated, workday_id, cfg=cfg)
        quality_input_key = None
    old, meta = patient_context_refresh_state._latest(db, patient_context_refresh_state.KIND, pid)
    facts_sig = patient_context_refresh_state._facts_sig(facts)
    same = _can_reuse_overview(db, pid, cfg, hydrated, old, meta, facts_sig)
    quality_snapshot = patient_context_refresh_readiness._overview_quality_snapshot(cfg, meta, hydrated, same)
    # Pinning a published route makes a shallow copy. Only an identical scope,
    # signature and route in this same unmodified read can share the QA keys.
    if quality_snapshot is not hydrated and not (
            db.in_transaction and read_changes == db.total_changes and quality_snapshot == hydrated):
        pinned = _quality_inputs(db, pid, cfg, quality_snapshot, workday_id)
        if pinned is not None:
            quality_input_key = pinned[3]
    quality = patient_context_quality_receipts._summary_quality_required(db, pid, quality_snapshot, quality_input_key)
    key = _generation_input(hydrated, facts_sig=facts_sig)
    partial = patient_context_refresh_sources._partial_overview(meta)
    catchup = False
    if partial and not meta.get('prior_full_publication') and patient_context_refresh_sources._full_coverage(snapshot):
        scans = patient_context_refresh_sources._current_scans(
            db, pid, snapshot['sources'], snapshot['route'], cfg=cfg)
        full = all(patient_context_refresh_sources._scan_usable(scans.get(context_plan.source_key(source), {}))
                   for source in snapshot['sources'] if context_plan.source_usable(source))
        taken = db.execute("SELECT json_extract(content,'$.catchup_generation') FROM artifacts WHERE kind=? "
            "AND project_id=? AND CASE WHEN json_valid(content) THEN json_extract(content,'$.catchup_generation') "
            "IS NOT NULL ELSE 0 END ORDER BY artifact_id DESC LIMIT 1", (patient_context_refresh_state.PROGRESS, pid)).fetchone()
        if taken is not None and not valid_hash(taken[0]):
            raise ValueError('patient_context_generation_unverified')
        catchup = bool(full and (taken is None or taken[0] == key))
    progress, _ = patient_context_refresh_state._latest(db, patient_context_refresh_state.PROGRESS, pid)
    rebuilt = cohort and progress.get('rebuild_summary') is True
    if rebuilt and not catchup:
        # Arming the flag dropped any earlier binding, so this one names the rebuild's overview.
        taken = progress.get('catchup_generation')
        if taken is not None and not valid_hash(taken):
            raise ValueError('patient_context_generation_unverified')
        catchup = taken is None or taken == key
    restore_pass = snapshot.get('_restore_summary_pass')
    return {'input_key': key, 'catchup': catchup, 'rebuilt': rebuilt, 'restore_pass': restore_pass,
            'quality_input_key': quality_input_key, 'quality_required': quality,
            'needed': restore_pass is None and (bool(facts) and not same or quality)}


_WAIT_COUNTER_KEYS = (
    'wait_no_eligible_sources', 'wait_no_due_lane', 'wait_generation_quota',
    'wait_readiness_unverified', 'wait_dependency_incomplete',
    'wait_other_role', 'wait_patient_busy', 'wait_cloud_worker', 'wait_paid_history',
)
# Patients of the other worker role, and patients passed over while their unit waits for a
# context child or are paced after a paid-history conflict, do not use the pass's candidate budget, up to this many.
_ROLE_SKIP_LIMIT = patient_context_scan_limits.ROLE_SKIP_LIMIT
# Waiting patients dominate a backlog pass. The scan may look past enough of them
# to reach a progressable patient, while the read deadline remains the hard stop.
_CANDIDATE_LIMIT = patient_context_scan_limits.CANDIDATE_LIMIT
_SCAN_COUNTER_KEYS = _WAIT_COUNTER_KEYS + ('skip_patient_invalid',)
_DENIAL_KEYS = ('generation_reason', 'unverified_records')
_GENERATION_UNVERIFIED = 'patient_context_generation_unverified'




def _note_generation_denial(observed_out, quota):
    """Keep one generation-quota denial per pass; an unreadable record outranks other reasons.

    The record count always belongs to the reason kept, never a mix of patients."""
    reason = quota.get('reason')
    if reason is None:
        return
    records = quota.get('unverified_records', 0)
    held = observed_out.get('generation_reason')
    if held is None or (reason == _GENERATION_UNVERIFIED and held != _GENERATION_UNVERIFIED):
        observed_out['generation_reason'], observed_out['unverified_records'] = reason, records
    elif held == reason:
        observed_out['unverified_records'] = max(observed_out['unverified_records'], records)


def _locked_sqlite(exc):
    """Whether ``exc`` is an exhausted lock wait (busy/locked), not a stored-state fault."""
    return getattr(exc, 'sqlite_errorcode', 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _raise_if_systemic(unreadable, scanned):
    """Re-raise when no scanned patient was readable and two or more failed alike.

    The same code from every patient points at configuration or code, not at
    one patient's stored rows, so the pass reports an error instead of skips."""
    if (len(unreadable) >= 2 and len(unreadable) == scanned
            and len({(type(exc), safe_error_code(exc)) for exc in unreadable}) == 1):
        raise unreadable[0]


def _priority_projects(ledger, now):
    """The patients the activity turns put first (patient_context_schedule.plan), read-only and never
    stored: homecare_visit_priority.priority_projects (a near planned visit or an open follow-up item,
    only where the home-care ledger is readable). Without the set, or when any read fails, it is None
    and the order stays as before. A worker reuses it for at most homecare_visit_priority.REUSE_S
    seconds, within the same site day."""
    clock = time.monotonic()  # the real clock: a test's faked one stays untouched by this cache
    cached = ledger.__dict__.get('_patient_context_priority')
    first_day, reuse = None, 300
    try:
        import homecare_visit_priority
        import mcs_util
        first_day, _ = homecare_visit_priority.site_dates(now)
        if cached is not None and clock < cached[0] and first_day == cached[1]:
            return cached[2]
        reuse = homecare_visit_priority.REUSE_S
        projects, _state = homecare_visit_priority.priority_projects(mcs_util.HOME, now, ledger.db)
    except Exception:  # noqa: BLE001 - an unreadable set keeps the plain order, never stops the scan
        projects = None
    ledger.__dict__['_patient_context_priority'] = (clock + reuse, first_day, projects)
    return projects


class _Selection:
    """One selection pass: its inputs, the scan bookmark it holds and the counters its stages share."""

    def __init__(self, ledger, cfg, now, deadline, admit, complete, *, observed_out, role, patient_lock_out,
                 prefer, passed_over, history_waits, yield_pid=None):
        self.ledger = ledger
        self.cfg = cfg
        self.now = now
        self.deadline = deadline
        self.admit = admit
        self.complete = complete
        self.observed_out = observed_out
        self.role = role
        self.patient_lock_out = patient_lock_out
        # Taken (set to None) by the first reservation.
        self.prefer = prefer
        self.yield_pid = yield_pid
        self.passed_over = passed_over
        self.history_waits = history_waits
        self.cloud_scan = patient_context_refresh_readiness._cloud_scan_for(ledger, cfg)
        # read before the selection lock: the patients the activity turns take first, or None
        self.priority = _priority_projects(ledger, now)
        self.scan_key = _scan_key(role)
        self.scanned, self.waiting, self.seen = 0, 0, set()
        self.scan_reads, self.scan_interrupts = 0, 0
        self.unreadable = []
        self.best, self.selected = {}, None
        self.rescan_fallback = None
        self.selecting_rescan = False
        self.migration_fallback = None
        self.selecting_migration = False
        self.first_fair_after = None
        self.fair_wrapped = False
        # The live PROGRESS row (content, meta) the scan bookmark was last read from or written to.
        self.rotation = None
        self.covered = False
        self.role_skips = 0

    def count(self, key):
        if self.observed_out is not None:
            self.observed_out[key] += 1

    def passed(self, pid):
        """Count a patient another role serves, or whose unit waits for a context child."""
        if self.role in ("local", "cloud") and self.cloud_scan(pid) != (self.role == "cloud"):
            self.count('wait_other_role')
            return True
        if pid in self.passed_over:
            self.count('wait_cloud_worker')
            self.waiting += 1
            return True
        if pid in self.history_waits:
            self.count('wait_paid_history')
            self.waiting += 1
            return True
        return False

    def persist(self, value, *, key=None):
        """Keep peer claims when saving this role's bookmark. A competing scan interrupts this one."""
        self.rotation = _advance_patient_scan(self.ledger, self.rotation, value, self.deadline, self.admit,
                                              observed_out=self.observed_out, key=key or self.scan_key)
        if self.rotation is None:
            raise patient_context_refresh_sources._ScanInterrupted('patient_context_scan_changed')


def _select_patient(ledger, cfg, now, deadline, admit, complete, *, observed_out=None, role="any",
                    patient_lock_out=None, prefer=None, passed_over=(), history_waits=(), yield_pid=None):
    """Advance a bounded scan before evaluating each patient's current evidence.

    ``role`` skips the patients another worker role serves, a patient another worker holds
    is skipped as busy, and a patient in ``passed_over`` (its unit waits for a context child)
    or in ``history_waits`` (paced after a paid-history conflict) is skipped as waiting. The selected
    patient's lock is appended to ``patient_lock_out`` as ``(pid, fd)``; without that list no
    lock outlives the selection. ``prefer`` is evaluated
    first, without moving the scan bookmark. After a bounded turn, ``yield_pid``
    is considered last among the ordinary candidates this scan actually reaches."""
    if observed_out is not None:
        observed_out.update(dict.fromkeys(_SCAN_COUNTER_KEYS, 0))
    sel = _Selection(ledger, cfg, now, deadline, admit, complete, observed_out=observed_out, role=role,
                     patient_lock_out=patient_lock_out, prefer=prefer, passed_over=passed_over,
                     history_waits=history_waits, yield_pid=yield_pid)
    try:
        with patient_context_room_links.reading():
            _scan_candidates(sel)
        _raise_if_systemic(sel.unreadable, sel.scanned)
    # scan_interrupts counts every early abort (contention, deadline or
    # read failure) — finite-slice completion keeps it at 0.
    except patient_context_refresh_sources._ScanInterrupted:
        sel.scan_interrupts += 1
        if observed_out is not None and 'scan_refusal' not in observed_out:
            observed_out['scan_refusal'] = 'scan_interrupted'
        sel.best, sel.selected, sel.covered = {}, None, False
    except sqlite3.Error as exc:
        sel.scan_interrupts += 1
        if observed_out is not None:
            observed_out['scan_refusal'] = 'scan_interrupted' if _locked_sqlite(exc) else 'read_sqlite'
            observed_out['scan_sqlite_error'] = _sqlite_error_name(exc)
        sel.best, sel.selected, sel.covered = {}, None, False
    except OSError:
        sel.scan_interrupts += 1
        if observed_out is not None:
            observed_out['scan_refusal'] = 'read_io'
        sel.best, sel.selected, sel.covered = {}, None, False
    except ValueError as exc:
        if exc.args == ('patient_scan_bookmark_invalid',):
            refusal = 'invalid_bookmark'
        elif exc.args == ('patient_scan_source_invalid',):
            refusal = 'invalid_source'
        else:
            raise
        sel.scan_interrupts += 1
        if observed_out is not None:
            observed_out['scan_refusal'] = refusal
        sel.best, sel.selected, sel.covered = {}, None, False
    if sel.selected is None and patient_lock_out:
        # An aborted pass keeps no patient.
        while patient_lock_out:
            _release_patient_lock(patient_lock_out.pop())
    return (sel.best, sel.selected, sel.rotation, sel.scanned, sel.waiting, sel.covered, sel.scan_reads,
            sel.scan_interrupts)


def _scan_candidates(sel):
    """Reserve and evaluate a bounded set of candidates, each reserved under the selection lock,
    until one is selected or the scan covers every patient."""
    def consider(reader, pid):
        outcome = _consider_patient(sel, reader, pid)
        if outcome == 'selected':
            sel.selected = pid
            # Peers may have claimed a different patient's lane during this read.
            sel.rotation = patient_context_refresh_state._latest(
                sel.ledger.db, patient_context_refresh_state.PROGRESS, 0)
        return outcome

    candidates = 0
    postponed = None
    while candidates < _CANDIDATE_LIMIT and not sel.covered and sel.role_skips < _ROLE_SKIP_LIMIT:
        fd, reason = _wait_selection_lock(sel.ledger.db, sel.deadline)
        if fd is None:
            if not candidates and not sel.role_skips:
                raise _SelectionUnavailable(reason)
            if sel.observed_out is not None:
                sel.observed_out['selection_refusal'] = reason
            sel.scan_interrupts += 1
            break
        with ExitStack() as scan:
            try:
                reader = scan.enter_context(patient_context_refresh_sources._candidate_reader(sel.ledger, sel.deadline))
                patient_context_refresh_sources._scan_check(reader.db)
                skipped_before = sel.role_skips
                preferred = sel.prefer is not None
                pid, spent = _reserve_candidate(sel, reader, _CANDIDATE_LIMIT - candidates)
            finally:
                os.close(fd)
            candidates += spent
            if pid is None and spent == 0 and sel.role_skips > skipped_before:
                continue   # a batch of other-role skips uses no candidate
            if pid is not None and pid == sel.yield_pid:
                # Already charged to the ordinary scan. Keep only its ID, never
                # a patient lock or a stale offer, while giving peers a turn.
                sel.seen.add(pid)
                postponed = pid
            elif pid is not None and pid not in sel.seen:
                outcome = consider(reader, pid)
                if outcome == 'selected':
                    break
                if preferred or outcome in ('skipped', 'other_role'):
                    continue
            if sel.role_skips < _ROLE_SKIP_LIMIT and _scan_covered(reader.db, sel.seen):
                sel.covered = True
    # A bounded slice alone cannot prove that the normal queue is idle.
    # Check the remembered patient afresh under its own lock.
    if sel.selected is not None or sel.best or sel.scan_interrupts:
        return
    if postponed is not None:
        with patient_context_refresh_sources._candidate_reader(sel.ledger, sel.deadline) as reader:
            if consider(reader, postponed) == 'selected':
                return
    rescan = sel.rescan_fallback is not None
    pid = sel.rescan_fallback if rescan else _idle_candidate(sel)
    if pid is None:
        return
    try:
        with patient_context_refresh_sources._candidate_reader(sel.ledger, sel.deadline) as reader:
            sel.selecting_rescan, sel.selecting_migration = rescan, not rescan
            consider(reader, pid)
    finally:
        sel.selecting_rescan = sel.selecting_migration = False


def _idle_candidate(sel):
    """Carry a single hint with the existing fair walk. It grants no patient or publication rights."""
    if sel.covered:
        return sel.migration_fallback
    if sel.rotation is None or sel.first_fair_after is None:
        return None
    rotation = sel.rotation[0]
    key = _idle_scan_key(sel.scan_key)
    previous = rotation.get(key)
    cursor = context_schedule._bookmark(rotation.get(sel.scan_key))
    pid, hint = context_schedule.idle_after_walk(
        previous, sel.role, sel.migration_fallback, sel.first_fair_after, cursor, sel.fair_wrapped)
    if hint != previous:
        fd, reason = _wait_selection_lock(sel.ledger.db, sel.deadline)
        if fd is None:
            raise _SelectionUnavailable(reason)
        try:
            sel.persist(hint, key=key)
        finally:
            os.close(fd)
    return pid


def _reserve_candidate(sel, reader, candidate_budget):
    """Reserve the next candidate from the live bookmark before reading its evidence."""
    sel.rotation = patient_context_refresh_state._latest(reader.db, patient_context_refresh_state.PROGRESS, 0)
    if sel.prefer is not None:
        pid, sel.prefer = sel.prefer, None
        return pid, 1
    bookmark = sel.rotation[0].get(sel.scan_key)
    if sel.first_fair_after is None:
        sel.first_fair_after = context_schedule._bookmark(bookmark)["fair_after"]
    yield_after = patient_context_refresh_state.time.monotonic() + 1.0
    entry_role_skips = sel.role_skips
    spent = 0
    while True:
        patient_context_refresh_sources._scan_check(reader.db)
        # Expensive activity ordering must not consume the fair turn's chance.
        reader.db.scan_until = min(sel.deadline - patient_context_refresh_state.COMMIT_MARGIN,
                                   patient_context_refresh_state.time.monotonic() + 1.0)
        try:
            plan = context_schedule.plan(reader.db, bookmark, sel.priority)
        except Exception:
            # A cancelled candidate query still uses its turn; retain the query error.
            try:
                sel.persist(context_schedule.advance_turn(bookmark))
            except Exception:
                pass
            raise
        finally:
            reader.db.scan_until = sel.deadline - patient_context_refresh_state.COMMIT_MARGIN
        bookmark, pid = plan['next'], plan['project_id']
        if pid is None and bookmark["turn"] == 0:
            sel.fair_wrapped = True
        if pid is not None and pid in sel.seen:
            spent += 1
            if spent >= candidate_budget or patient_context_refresh_state.time.monotonic() >= yield_after:
                sel.persist(bookmark)
                return None, spent
            continue
        if pid is None or not sel.passed(pid):
            sel.persist(bookmark)
            terminal_cost = 1 if pid is not None or sel.role_skips == entry_role_skips else 0
            return pid, spent + terminal_cost
        # Fold consecutive other-role patients into one bookmark write.
        sel.seen.add(pid)
        sel.role_skips += 1
        if sel.role_skips >= _ROLE_SKIP_LIMIT or _scan_covered(reader.db, sel.seen):
            sel.covered = sel.role_skips < _ROLE_SKIP_LIMIT
            sel.persist(bookmark)
            return None, spent
        if patient_context_refresh_state.time.monotonic() >= yield_after:
            sel.persist(bookmark)
            return None, spent


def _consider_patient(sel, reader, pid):
    """Evaluate one patient: ``selected``, ``checked`` (then test coverage), ``skipped`` or ``other_role``."""
    sel.seen.add(pid)
    if sel.passed(pid):
        return 'other_role'
    sel.scanned += 1
    lock = _patient_lock(reader.db, pid)
    if lock is None:
        # Another worker is on this patient (or its lock cannot be taken): not this pass's.
        sel.count('wait_patient_busy')
        sel.waiting += 1
        return 'checked'
    kept = False
    try:
        if _read_patient(sel, reader, pid) == 'skipped':
            return 'skipped'
        if sel.best:
            if sel.patient_lock_out is not None:
                sel.patient_lock_out.append((pid, lock))
                kept = True
            return 'selected'
        return 'checked'
    finally:
        if not kept:
            os.close(lock)


def _read_patient(sel, reader, pid):
    """Judge each lane scope of one locked patient into ``sel.best``; ``skipped`` when it has none to judge.

    Unreadable stored state undoes the patient's counters and empties ``sel.best``, and is counted
    as invalid when it lies in the patient's scope."""
    observed_out = sel.observed_out
    waiting_before = sel.waiting
    counters_before = ({key: observed_out[key] for key in _WAIT_COUNTER_KEYS}
                       if observed_out is not None else None)
    denial_before = ({key: observed_out.get(key) for key in _DENIAL_KEYS}
                     if observed_out is not None else None)
    whole = None
    try:
        published = patient_context_refresh_state._published_version(reader.db, pid)
        # One read of the patient's sources serves every snapshot of this candidate.
        read = patient_context_refresh_sources._read_sources(reader.db, pid, sel.cfg)
        whole = patient_context_refresh_sources._snapshot(reader.db, pid, sel.cfg, hydrate=False, read=read)
        keys = patient_context_refresh_readiness._eligible_source_keys(reader, pid, sel.cfg, whole,
                                                                       deadline=sel.deadline)
        if not keys and whole['sources']:
            sel.count('wait_no_eligible_sources')
            sel.waiting += 1
            return 'skipped'
        source_keys = list(keys) if keys else None
        observed = {}
        sel.scan_reads += 1
        heads = patient_context_refresh_state._overview_rows(reader.db, pid)
        overview = heads[0][1:] if heads else ({}, {})
        snapshot, progress, pending = patient_context_refresh_readiness._pending(
            reader.db, pid, sel.cfg, now=sel.now, cloud_scan=sel.cloud_scan(pid),
            source_keys=source_keys, observed_out=observed, read=read, overview=overview)
        if patient_context_refresh_state._out_of_scope(snapshot):
            return 'skipped'
        for scope in _lane_scopes(sel, reader, pid, snapshot, progress, pending, source_keys, observed, read, overview):
            if ('A' in scope[4] and scope[2]['A'] and _loses_publication(
                    reader.db, pid, sel.cfg, scope[0], heads, read=read)):
                scope[2]['A'] = False
            _judge_scope(sel, reader, pid, published, scope)
        if not sel.best and heads and not snapshot["unfinished"]:
            _offer_migration(sel, reader, pid, published, snapshot, progress, heads[0])
        if 'A' in sel.best:
            sel.best['A'][0]['_generation_plan']['publication_fence'] = patient_context_refresh_state._publication_fence(heads)
            shown = next((row[1:] for row in heads if row[2].get("published") is True), None)
            if shown is not None:
                _mark_ready_edit(sel, reader.db, pid, snapshot, observed["scans"], shown, whole)
    except (ValueError, TypeError, KeyError) as exc:
        # One patient's unreadable stored state skips only that patient;
        # SQLite, I/O and scan interruptions still abort the whole pass.
        sel.unreadable.append(exc)
        sel.best.clear()
        sel.waiting = waiting_before
        if observed_out is not None:
            observed_out.update(counters_before)
            for key, value in denial_before.items():
                if value is None:
                    observed_out.pop(key, None)
                else:
                    observed_out[key] = value
        if patient_context_refresh_readiness._unreadable_in_scope(reader.db, pid, sel.cfg, whole):
            sel.waiting += 1
            sel.count('skip_patient_invalid')
            if observed_out is not None:
                observed_out.setdefault('skip_patient_code', safe_error_code(exc))
    return None


def _loses_publication(db, pid, cfg, candidate, heads, *, read=None):
    """A narrower cohort can supersede a published one only after it actually expired."""
    if not heads or not candidate.get("source_coverage", {}).get("unreflected"):
        return False
    shown = next((row for row in heads if row[2].get("published") is True), None)
    if not shown:
        return False
    _, doc, meta = shown
    try:
        keys = patient_context_refresh_sources._source_scope(meta.get("source_scope"))
        if keys is None:
            # Publications from before explicit cohorts must prove their original scope.
            whole = patient_context_refresh_sources._snapshot(db, pid, cfg, hydrate=False, read=read)
            prior = patient_context_refresh_readiness._legacy_publication_snapshot(
                db, pid, cfg, doc, meta, whole, read=read) or whole
            keys = [context_plan.source_key(source) for source in prior["sources"]]
        if set(keys).issubset(candidate.get("source_scope") or ()):
            return False
    except (ValueError, TypeError):
        return False  # Invalid scopes cannot pass the publication reader.
    return patient_context_refresh_readiness.context_view_input(db, pid, cfg=cfg) is not None


def _summary_keys(snapshot, observed):
    """Keep only publishable scans and parents whose attachments can be signed as complete."""
    if not snapshot['sources']:
        return []
    pending_parents = observed["pending_parents"]
    scans = observed["scans"]
    dependencies = snapshot["dependencies"]
    if dependencies.get("review_unscoped"):
        return []
    reviewing = {origin["message_id"] for origin, _ in dependencies.get("chat_reviews", ())}
    reviewing.update(dependencies.get("review_excluded", ()))
    if not snapshot['attachment_coverage']['complete'] and not pending_parents:
        return []  # Invalid OCR settings cannot establish a complete parent.
    keys = []
    for source in snapshot['sources']:
        parent = source.get('parent_message_id') or source['message_id']
        if parent in pending_parents or parent in reviewing:
            continue
        key = context_plan.source_key(source)
        if not context_plan.source_usable(source) or patient_context_refresh_sources._scan_publishable(scans.get(key, {})):
            keys.append(key)
    return keys


def _corrections(db, pid, snapshot, shown, *, now, keys=None):
    """Pass only usable chat originals covered by this publication to the revision ledger."""
    try:
        covered = set(patient_context_refresh_sources._source_scope(shown[1].get("source_scope")) or ())
    except ValueError:
        return {}
    if keys is not None:
        covered.intersection_update(keys)
    current = {}
    for source in snapshot["sources"]:
        patient_context_refresh_sources._scan_check(db)
        mid = context_plan.source_key(source)
        if (mid in covered and source.get("project_id") == pid and source.get("source") == "chat"
                and source.get("message_id") == mid and context_plan.source_usable(source)
                and valid_hash(source.get("content_hash"))):
            current[mid] = source["content_hash"]
    return edit.corrections(db, pid, current, shown, now=now)


def _review_time(db, pid, snapshot, shown, *, now):
    if snapshot["route"]["provider"] or snapshot.get("_cloud_scan"):
        return None
    return edit.review_time(_corrections(db, pid, snapshot, shown, now=now), now=now,
                            day_end=patient_context_refresh_state.workday_window(now)[1])


def _edit_scope_ready(keys, shown, whole):
    """A new post awaiting extraction or scanning must not end an existing edit wait."""
    if len(keys) == len(whole["sources"]):
        return True
    try:
        prior = patient_context_refresh_sources._source_scope(shown[1].get("source_scope"))
    except ValueError:
        return False
    return bool(prior) and set(prior).issubset(keys)


def _mark_ready_edit(sel, db, pid, snapshot, scans, shown, whole):
    """Withdraw only A from this offer. Patient preference and lane rotation stay independent."""
    candidate = sel.best["A"][0]
    generation = candidate["_generation_plan"]
    quota = candidate.get("_generation_quota")
    if (not quota or not generation["needed"] or generation.get("migration") or generation.get("rebuilt")
            or not patient_context_refresh_state.options(sel.cfg)["publication"]
            or patient_context_refresh_readiness._publication_route(sel.cfg, shown[1]) is None):
        return
    if candidate is not snapshot and ("B" in sel.best or "C" in sel.best):
        # An older *finished* local overview can share the subset's key. It
        # has nothing in flight to recover. Never delay a paid or unfinished claim.
        if quota.get("resume") and (snapshot["route"]["provider"] or not context_quota.completed_input(
                db, pid, generation["input_key"], now=sel.now)):
            return
        if _ready_edit(db, pid, sel, snapshot, candidate, scans, shown):
            del sel.best["A"]
            return
    if (quota.get("resume") or quota.get("unverified_records") or generation["catchup"]
            or not patient_context_refresh_sources._full_coverage(whole)
            or not _edit_scope_ready(candidate.get("source_scope", ()), shown, whole)
            or candidate.get("source_failures") or candidate.get("_source_recheck")):
        return
    if quota.get("used") != context_quota.DAILY_LIMIT - 1:
        return
    wait = _review_time(db, pid, candidate, shown, now=sel.now)
    if wait:
        del sel.best["A"]
        if sel.observed_out is not None:
            at = wait["edit_review_at"]
            sel.observed_out["edit_review_at"] = min(sel.observed_out.get("edit_review_at", at), at)
            # Report the oldest last publication held up by an edit, never its patient or timestamp.
            marker = shown[1].get(migration.BINDING)
            published = marker.get("published_at") if isinstance(marker, dict) else None
            if (context_quota._time(published) and 0 < published <= sel.now
                    and marker.get("method") == migration.METHOD
                    and type(marker.get("project_id")) is int and marker["project_id"] == pid):
                sel.observed_out["edit_publication_age_s"] = max(
                    sel.observed_out.get("edit_publication_age_s", 0), int(sel.now - published))


def _ready_edit(db, pid, sel, snapshot, candidate, scans, shown):
    """An omitted, immediately actionable correction should be read before a partial A."""
    if not patient_context_refresh_sources._full_coverage(snapshot) or snapshot.get("_source_recheck"):
        return False
    omitted = set(snapshot["source_scope"]).difference(candidate["source_scope"])
    ready = set()
    for source in snapshot["sources"]:
        patient_context_refresh_sources._scan_check(db)
        key = context_plan.source_key(source)
        if key not in omitted or source.get("source") != "chat" or source.get("extraction_partial"):
            continue
        scan = scans.get(key, {})
        if (scan.get("failure") or scan.get("held") or scan.get("_quality_held") or scan.get("_quality_block")
                or key in snapshot.get("_cloud_waiting", ()) or source["body_length"] > context_plan.SCAN_CHUNK):
            continue
        if ("B" in sel.best and not scan or "C" in sel.best
                and patient_context_refresh_readiness._audit_due(snapshot, key, scan, sel.now, sel.cfg)):
            ready.add(key)
    return bool(ready and _corrections(db, pid, snapshot, shown, now=sel.now, keys=ready))


def edit_wait_for_patient(db, pid, cfg, *, now):
    """Read the local wait only if the overview is otherwise ready. Never claim a unit."""
    from types import SimpleNamespace
    from patient_read_scope import read_snapshot

    if (not all(patient_context_refresh_state.options(cfg).values())
            or patient_context_refresh_readiness._cloud_scan_for(SimpleNamespace(db=db), cfg)(pid)):
        return None
    with read_snapshot(db, "context_edit_wait", "patient_context_source_changed"):
        return _local_edit_wait(db, pid, cfg, now)


def _local_edit_wait(db, pid, cfg, now):
    from types import SimpleNamespace

    shown = patient_context_refresh_state._shown(db, pid)
    if (not shown[1].get("published")
            or patient_context_refresh_readiness._publication_route(cfg, shown[1]) is None):
        return None
    route = patient_context_refresh_state._route(cfg)
    read = patient_context_refresh_sources._read_sources(db, pid, cfg)
    whole = patient_context_refresh_sources._snapshot(db, pid, cfg, route=route, hydrate=False, read=read)
    if (not patient_context_refresh_sources._full_coverage(whole)
            or patient_context_refresh_state._out_of_scope(whole)):
        return None
    wait = _review_time(db, pid, whole, shown, now=now)
    if not wait:
        return None
    keys = list(patient_context_refresh_readiness._eligible_source_keys(
        SimpleNamespace(db=db), pid, cfg, whole, deadline=float("inf")))
    if not keys or not _edit_scope_ready(keys, shown, whole):
        return None
    observed = {}
    snapshot, progress, due = patient_context_refresh_readiness._pending(
        db, pid, cfg, now=now, route=route, estimate=True, source_keys=keys, read=read, observed_out=observed)
    if (not due["A"] or progress.get("rebuild_summary") or _summary_keys(snapshot, observed) != keys
            or snapshot.get("source_failures")):
        return None
    generation = _generation_plan(db, pid, cfg, snapshot, now, cohort=True)
    if not generation["needed"] or generation["catchup"]:
        return None
    quota = context_quota.inspect(db, pid, generation["input_key"], now=now, catchup=generation["catchup"])
    if (quota["allowed"] and not quota["resume"] and not quota["unverified_records"]
            and quota["used"] == context_quota.DAILY_LIMIT - 1):
        return wait
    return None


def _lane_scopes(sel, reader, pid, snapshot, progress, pending, source_keys, observed, read, overview):
    """The patient's lane scopes: B/C over its eligible sources, and A over the sources a summary may use.

    Each is ``(snapshot, progress, pending, source_keys, lanes)``; one scope serves all three
    lanes when both cover the same sources."""
    scopes = [(snapshot, progress, pending, source_keys, ('B', 'C'))]
    if snapshot.get("_chat_review"):
        # A ready displaced revision can affect another report. Resolve it before
        # spending a slot. A held one leaves the ordinary partial scope available.
        return [(snapshot, progress, pending, source_keys, ('B',))]
    # Same candidate, connection, read transaction, scope,
    # contract, cfg and estimate: reuse the stored read
    # _pending just made instead of reading it again.
    summary_keys = _summary_keys(snapshot, observed)
    if summary_keys or not snapshot['sources']:
        summary_keys = summary_keys or None
        if summary_keys == source_keys:
            scopes[0] = (snapshot, progress, pending, source_keys, ('A', 'B', 'C'))
        else:
            sel.scan_reads += 1
            summary_snapshot, summary_progress, summary_pending = patient_context_refresh_readiness._pending(
                reader.db, pid, sel.cfg, now=sel.now, cloud_scan=sel.cloud_scan(pid), source_keys=summary_keys,
                read=read, overview=overview)
            scopes.append((summary_snapshot, summary_progress, summary_pending, summary_keys, ('A',)))
    return scopes


def _empty_partial_overview(snapshot):
    """Only a complete observation may be checkpointed solely from empty or deleted sources."""
    return bool((snapshot.get('source_coverage', {}).get('unreflected') or not snapshot['acquisition']['complete'])
                and not any(context_plan.source_usable(source) for source in snapshot['sources']))


def _judge_scope(sel, reader, pid, published, scope):
    """Judge one lane scope: its due lanes, lane A's generation quota, then its readiness.

    A ready scope offers its lanes that are still due in ``sel.best``."""
    candidate, state, due, scope_keys, lanes = scope
    if 'A' in lanes and due['A'] and _empty_partial_overview(candidate):
        due['A'] = False
    rescan_pending = candidate.get("_rescan_pending") or {}
    rescan_offered = [lane for lane in lanes if lane in ("B", "C") and rescan_pending.get(lane)]
    if not any(due[lane] for lane in lanes) and not rescan_offered:
        sel.count('wait_no_due_lane')
        sel.waiting += int(candidate['unfinished'])
        return
    if 'A' in lanes and due['A']:
        quota = _generation_quota(sel, reader, pid, candidate, lanes)
        if not quota['allowed']:
            if sel.observed_out is not None:
                sel.observed_out['wait_generation_quota'] += 1
                _note_generation_denial(sel.observed_out, quota)
            due['A'] = False
            sel.waiting += 1
            if not any(due[lane] for lane in lanes) and not rescan_offered:
                return
    ready = _scope_readiness(sel, reader, pid, candidate, scope_keys, lanes)
    patient_context_refresh_sources._scan_check(reader.db)
    if not candidate['dependencies']['complete']:
        sel.count('wait_dependency_incomplete')
        due['A'] = False
    if not ready:
        sel.count('wait_readiness_unverified')
    sel.waiting += int(candidate['unfinished'] or not ready)
    if ready:
        ordinary = [lane for lane in lanes if due[lane]]
        if ordinary:
            sel.best.update({lane: (candidate, state, published) for lane in ordinary})
        else:
            offered = rescan_offered
            if sel.selecting_rescan:
                sel.best.update({lane: (candidate, state, published) for lane in offered})
            elif offered and sel.rescan_fallback is None:
                sel.rescan_fallback = pid


def _offer_migration(sel, reader, pid, published, snapshot, progress, head):
    """Choose at most one old, otherwise idle live publication. No archive or model reads here."""
    previous, doc, meta = head
    if (not all(patient_context_refresh_state.options(sel.cfg).values())
            or snapshot["scope"].get("is_archived") or progress.get("held") or progress.get("failure")
            or migration.phase(doc, meta, progress, now=sel.now, previous_id=previous)["state"] not in ("pending", "running")
            or not patient_context_refresh_sources._full_coverage(snapshot)
            or patient_context_refresh_readiness._publication_route(sel.cfg, meta) is None):
        return
    # Resuming this edition must not borrow the original publication's generation.
    # Its target key also stays stable across process and day boundaries.
    key = patient_context_refresh_state._digest([migration.METHOD, pid, previous,
        meta["source_sig"], doc.get("facts_sig"), snapshot["summary_contract"]])
    generate = bool(doc["facts"] and not meta.get("quality_audit_key") and not meta.get("provider"))
    if generate:
        quota = context_quota.inspect(reader.db, pid, key, now=sel.now)
        if not quota["allowed"]:
            sel.count("wait_generation_quota")
            sel.waiting += 1
            if sel.observed_out is not None:
                _note_generation_denial(sel.observed_out, quota)
            return
    if not sel.selecting_migration:
        if sel.migration_fallback is None:
            sel.migration_fallback = pid
        return
    if not _scope_readiness(sel, reader, pid, snapshot, snapshot.get("source_scope"), ("A",)):
        sel.count("wait_readiness_unverified")
        sel.waiting += 1
        return
    snapshot["_generation_plan"] = {
        "migration": "regenerate" if generate else "reproject", "previous_id": previous,
        "previous_sig": meta["source_sig"], "input_key": key, "catchup": False, "rebuilt": False,
        "needed": generate, "quality_required": bool(meta.get("quality_audit_key")),
        "verified_schedule": snapshot.get("_verified_schedule")}
    sel.best["A"] = snapshot, progress, published


def _generation_quota(sel, reader, pid, candidate, lanes):
    """Plan lane A's generation for the scope and inspect its quota; an unverifiable plan is not allowed.

    The plan (None when it could not be made) is kept on the candidate for the claim."""
    try:
        generation = _generation_plan(reader.db, pid, sel.cfg, candidate, sel.now,
                                      cohort=lanes != ('A',))
        quota = (context_quota.inspect(reader.db, pid, generation['input_key'],
            now=sel.now, catchup=generation['catchup']) if generation['needed'] else {'allowed': True})
    except ValueError as exc:
        generation, quota = None, {'allowed': False}
        if exc.args == (_GENERATION_UNVERIFIED,):
            quota['reason'] = _GENERATION_UNVERIFIED
    candidate['_generation_plan'] = generation
    candidate['_generation_quota'] = quota
    return quota


def _scope_readiness(sel, reader, pid, candidate, scope_keys, lanes):
    """Observe the scope's readiness and keep its proof on the candidate for the claim.

    The proof is bound to the writer connection's change count, and dropped when the
    observation itself wrote through that connection."""
    changes = sel.ledger.db.total_changes
    ready, proof, _ = patient_context_refresh_readiness._observe_readiness(reader, pid, sel.cfg,
        deadline=sel.deadline, complete=sel.complete, allow_dependency_repair=lanes != ('A',),
        source_keys=scope_keys)
    if sel.ledger.db.total_changes != changes:
        proof = None
    if proof is not None:
        proof['writer'] = sel.ledger.db
        proof['writer_changes'] = sel.ledger.db.total_changes
    candidate['_readiness_proof'] = proof
    return ready


def _lock_beside_db(db, name):
    """Path of a lock file beside the canonical database path, or None when it is unknown."""
    try:
        row = next((item for item in db.execute("PRAGMA database_list") if item[1] == "main"), None)
        path = row[2] if row is not None else ""
        return os.path.join(os.path.dirname(os.path.realpath(path)), name) if path else None
    except (sqlite3.Error, OSError, ValueError):
        return None


def _patient_lock(db, pid):
    """Non-blocking per-patient mutex beside the database; None when busy or unavailable.

    Patients share 64 lock files, so a busy lock may belong to another patient: a skip, never
    a wrong grant."""
    lock_path = _lock_beside_db(db, f".patient_context_patient_{pid % 64:02d}.lock")
    if lock_path is None:
        return None
    try:
        return acquire_run_lock(lock_path)
    except (OSError, sqlite3.Error):
        return None


def _release_patient_lock(entry):
    pid, fd = entry
    if fd is not None:
        os.close(fd)
    return pid, None


class _SelectionUnavailable(Exception):
    """The next bookmark could not be reserved by this pass."""


def _selection_lock(db):
    """Non-blocking per-database mutex for reserving the next patient scan turn.

    Returns ``(fd, None)`` while held or ``(None, reason)`` carrying a fixed
    code: ``patient_context_selection_busy`` when another worker holds the
    lock, ``patient_context_selection_unavailable`` when the database path
    or the lock file cannot be established. The lock file lives beside the
    canonical database path, is never unlinked and survives database swaps.
    """
    lock_path = _lock_beside_db(db, ".patient_context_selection.lock")
    if lock_path is None:
        return None, "patient_context_selection_unavailable"
    try:
        fd = acquire_run_lock(lock_path)
    except (OSError, sqlite3.Error):
        return None, "patient_context_selection_unavailable"
    return (fd, None) if fd is not None else (None, "patient_context_selection_busy")


# A peer holds the selection lock only while it reserves its next patient (a read, one ordering
# query of at most a second and one bookmark write), so a busy lock is usually free again within
# this wait. A pass that still finds it busy reports it and is paced by its caller.
SELECTION_WAIT_S = 2.0


def _wait_selection_lock(db, deadline):
    """``_selection_lock``, waited for up to ``SELECTION_WAIT_S`` while another worker holds it.

    A lock that cannot be established is not waited for; the wait stops ``COMMIT_MARGIN``
    before the unit deadline."""
    reason = [None]

    def acquire():
        fd, reason[0] = _selection_lock(db)
        return fd

    fd, _ = writer_lock.poll_run_lock(
        SELECTION_WAIT_S, acquire=acquire, clock=patient_context_refresh_state.time,
        deadline=deadline - patient_context_refresh_state.COMMIT_MARGIN,
        fence=lambda: reason[0] == "patient_context_selection_busy", fence_every_s=0)
    return fd, None if fd is not None else reason[0]
