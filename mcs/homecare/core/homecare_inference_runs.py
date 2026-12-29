"""台帳の下書き依頼を職員と患者に結び、短時間だけメモリに保持する。"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import secrets
import sqlite3
import subprocess
import threading
import time

import homecare_auth
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_inference as inference
import homecare_inference_contract as contract
import homecare_links as links
import homecare_records as records
import homecare_store as store
import homecare_suggestions as suggestions
import local_llm
from mcs_util import HOME, load_config_checked, payload_hash, positive

DAILY = 200
CONCURRENT = 2
TTL = 600
JST = timezone(timedelta(hours=9))


@dataclass
class Run:
    actor: int
    patient: int
    code: str
    target: int
    revision: str
    request: int
    started: float
    state: str = "running"
    value: object = None
    expires: float = 0
    source: dict | None = None
    session: str = None
    reason: str = None
    completed: int = 0
    total: int = 0

    def answer(self, token):
        return {"state": self.state, "request": self.request, "run": token,
                **({"completed": self.completed, "total": self.total} if self.total else {}),
                **({"reason": self.reason} if self.reason else {})}


def _material(db, purpose, patient, target, allowed):
    ids = {"id": target}
    try:
        actual = purpose.subject(db, ids)
    except ValueError:
        actual = None
    if not positive(actual) or actual != patient:
        raise ValueError("project_not_allowed" if allowed is not None else "not_found")
    links.require_patient_scope(db, actual, allowed)
    material, versions = purpose.collect(db, ids)
    data = contract.project(purpose, material)
    return data, payload_hash([versions, data])


def daily_limit_reached(db, code):
    """Count today's requests in Japan for this purpose, including background jobs."""
    start = datetime.now(JST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return db.execute("SELECT count(*) FROM audit_events WHERE at>=? AND at<? AND kind='inference.request' "
                      "AND json_extract(after_json,'$.purpose')=?", (start, start + 86400, code)).fetchone()[0] >= DAILY


def prepare_background_inferences(cfg, root, deadline):
    """Run approved local jobs in declaration order. Never create or migrate a ledger."""
    import homecare_catalog

    root = Path(root)
    path = store.default_path(root)
    if path.is_symlink() or not path.is_file() or time.monotonic() >= deadline:
        return
    registry = homecare_catalog.registry(homecare_catalog.configured(cfg))
    jobs = [(code, purpose) for code, purpose in registry.inferences.items()
            if isinstance(purpose, contract.BackgroundPurpose)]
    if not jobs:
        return
    with closing(store.connect_readonly(path)) as reader:
        ready = [(code, purpose) for code, purpose in jobs
                 if contract.readiness(reader, registry, code, cfg, root=root) == "ready"]
    if not ready or time.monotonic() >= deadline:
        return
    # Check the file actually used by the jobs. It may have changed after the read-only check.
    with closing(store.connect(path, registry.modules, migrate=False, existing_only=True, timeout=1)) as db:
        active = (module.name for module in registry.modules)
        if not store.verified_migration_versions(db, registry.bundled, require_current=active):
            return
        for code, purpose in ready:
            if time.monotonic() >= deadline:
                return
            # A previous job may have used the whole window or outlived its approval.
            if contract.readiness(db, registry, code, cfg, root=root) == "ready" and time.monotonic() < deadline:
                purpose.prepare(db, registry, cfg, root, deadline)


def _recover(db):
    """他のサーバーで進行中の依頼と、同期の生成には触れない。"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='document_sessions'").fetchone():
        return
    rows = db.execute(
        "SELECT s.session_id,json_extract(a.after_json,'$.worker_pid') FROM document_sessions s "
        "JOIN audit_events a ON a.entity_id=s.document_id AND a.kind='inference.request' "
        "AND json_extract(a.after_json,'$.session_id')=s.session_id WHERE s.state='running'").fetchall()
    for session, pid in rows:
        if type(pid) is int and 0 < pid < 2**31:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pipeline.abandon(db, session, time.time())
            except PermissionError:
                pass


class Runs:
    """One server owns all live jobs. Cancellation never frees capacity before the worker exits."""

    def __init__(self, path, registry, *, root=HOME):
        self.path, self.registry, self.root = Path(path), registry, Path(root)
        self.lock = threading.Lock()
        self.jobs = {}
        self.closed = False
        self.timer = None
        if self.path.is_file() and self.path.resolve() == store.default_path(self.root).resolve():
            try:
                with closing(store.connect(self.path, registry.modules, migrate=False)) as db:
                    _recover(db)
            except (OSError, sqlite3.Error, RuntimeError):
                pass  # 通常の台帳の検証を起動前の後始末で妨げない。期限切れは begin でも処理する。

    def close(self):
        with self.lock:
            self.closed = True
            for job in self.jobs.values():
                if job.session and job.state == "running":
                    self._fail_session(job)
            self.jobs.clear()
            if self.timer:
                self.timer.cancel()

    def _expire(self):
        with self.lock:
            self.timer = None
            self._schedule()

    def _schedule(self):
        now = time.monotonic()
        for key, job in list(self.jobs.items()):
            if job.expires and job.expires <= now:
                del self.jobs[key]
        due = [j.expires for j in self.jobs.values() if j.expires]
        if due and not self.timer:
            self.timer = threading.Timer(min(due) - now, self._expire)
            self.timer.daemon = True
            self.timer.start()

    def _require_caller(self, db, code, actor, actor_context):
        blocker = getattr(self.registry.inferences.get(code), "caller_blocker", None)
        if blocker:
            reason = blocker(db, actor_context)
            if reason:
                raise ValueError(reason)
            if actor_context["staff_id"] != actor:
                raise ValueError("actor_required")

    def start(self, db, actor, patient, code, target, allowed, *, actor_context=None):
        self._require_caller(db, code, actor, actor_context)
        cfg = load_config_checked(wait=False)
        if any(getattr(d, "candidate_purpose", None) == code for d in self.registry.document_drafters.values()):
            return {"state": "unavailable"}  # 文書の検査を通す用途は document.suggest からだけ呼べる。
        if cfg is None or self.path.resolve() != store.default_path(self.root).resolve():
            return {"state": "unavailable"}
        with self.lock:
            if self.closed:
                return {"state": "unavailable"}
            with store.transaction(db):
                records.require_actor(db, actor)
                links.require_patient_scope(db, patient, allowed)
                if contract.readiness(db, self.registry, code, cfg, root=self.root) != "ready":
                    return {"state": "unavailable"}
                purpose = self.registry.inferences[code]
                data, revision = _material(db, purpose, patient, target, allowed)
                source = None
                if contract.uses_cloud(db, self.registry, code):
                    from homecare_inference_cloud import eligible_reference
                    source = eligible_reference(db, patient, target, revision, allowed, cfg)
                    if not source:
                        return {"state": "unavailable"}
                    try:
                        if purpose.cloud_read(db, patient, target) != data:
                            return {"state": "unavailable"}
                    except ValueError as error:
                        if isinstance(error, store.Conflict):
                            raise
                        return {"state": "unavailable"}
                active = [(key, j) for key, j in self.jobs.items() if not j.expires]
                for key, j in active:
                    if (j.actor, j.patient, j.code, j.target) == (actor, patient, code, target):
                        if j.state == "running" and j.revision == revision:
                            return j.answer(key)
                        return {"state": "busy"}
                if len(active) >= CONCURRENT:
                    return {"state": "busy"}
                if daily_limit_reached(db, code):
                    return {"state": "daily_limit"}
                store.audit(db, actor, "inference.request", target, None, {
                    "purpose": code, "fields": sorted(data), "contract": purpose.digest(),
                    "model": payload_hash((contract.resolve(db, self.registry, code, cfg, self.root)
                                           if source else local_llm.resolve(cfg))[1]),
                    "destination": "cloud" if source else "local"})
                request = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            return self._launch(db, Run(actor, patient, code, target, revision, request, time.monotonic(),
                                        source=source), (data, allowed), cfg)

    def suggest(self, db, actor, patient, code, target, allowed):
        cfg = load_config_checked(wait=False)
        if cfg is None or self.path.resolve() != store.default_path(self.root).resolve():
            return {"state": "unavailable"}
        with self.lock:
            if self.closed or contract.readiness(db, self.registry, code, cfg, root=self.root) != "ready":
                return {"state": "unavailable"}
            if sum(not j.expires for j in self.jobs.values()) >= CONCURRENT:
                return {"state": "busy"}
            purpose = self.registry.inferences[code]

            cloud = contract.uses_cloud(db, self.registry, code)

            class _CloudUnavailable(Exception):
                pass

            def check_cloud(materials):
                if not cloud:
                    return
                from homecare_inference_cloud import eligible_reference
                candidate_target = materials.get("candidate_target") if isinstance(materials, dict) else None
                if not positive(candidate_target):
                    raise _CloudUnavailable
                try:
                    data, revision = _material(db, purpose, patient, candidate_target, allowed)
                    source = eligible_reference(db, patient, candidate_target, revision, allowed, cfg)
                    if not source or purpose.cloud_read(db, patient, candidate_target) != data:
                        raise _CloudUnavailable
                except ValueError as error:
                    if isinstance(error, store.Conflict):
                        raise
                    raise _CloudUnavailable from None

            if cloud:
                from homecare_inference_cloud import eligible_room
                if not eligible_room(db, patient, allowed):
                    return {"state": "unavailable"}

            def record(session):
                nonlocal request
                if daily_limit_reached(db, code):
                    raise pipeline.CandidateUnavailable
                store.audit(db, actor, "inference.request", target, None, {
                    "purpose": code, "fields": sorted(purpose.fields), "contract": purpose.digest(),
                    "session_id": session, "worker_pid": os.getpid(), "destination": "cloud" if cloud else "local",
                    "model": payload_hash(contract.resolve(db, self.registry, code, cfg, self.root)[1])})
                request = db.execute("SELECT last_insert_rowid()").fetchone()[0]

            request = None
            try:
                work = pipeline.begin(db, self.registry, target, actor=actor, allowed=allowed,
                                      on_start=record, check=check_cloud)
            except _CloudUnavailable:
                return {"state": "unavailable"}
            except pipeline.CandidateUnavailable:
                return {"state": "daily_limit"}
            job = Run(actor, patient, code, target, "", request, time.monotonic(), session=work.session_id,
                      source={} if cloud else None)
            return self._launch(db, job, (work, allowed), cfg)

    def _launch(self, db, job, data, cfg):
        token = secrets.token_urlsafe(32)
        self.jobs[token] = job
        try:
            threading.Thread(target=self._work, args=(job, data, cfg), daemon=True).start()
        except RuntimeError:
            del self.jobs[token]
            if job.session:
                pipeline.abandon(db, job.session, time.time())
            self._record(db, job, "unavailable")
            return {"state": "unavailable"}
        return job.answer(token)

    def _fail_session(self, job):
        try:
            with closing(store.connect(self.path, self.registry.modules, migrate=False)) as db:
                pipeline.abandon(db, job.session, time.time())
        except (OSError, sqlite3.Error, ValueError):
            pass  # begin also retires expired sessions.

    @contextmanager
    def _spawn_guard(self, db, job, unchanged, latest):
        # Never queue behind a writer while holding the cancellation lock.
        # Retry only BEGIN, never a failed launch or COMMIT.
        timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
        until = min(latest, time.monotonic() + timeout / 1000)
        while True:
            with self.lock, ExitStack() as guard:
                if self.closed or job.state != "running":
                    raise inference.StaleRequest
                db.execute("PRAGMA busy_timeout=0")
                try:
                    guard.enter_context(store.transaction(db))
                except sqlite3.OperationalError as error:
                    if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                        raise
                finally:
                    db.execute(f"PRAGMA busy_timeout={timeout}")
                if db.in_transaction:
                    if not unchanged():
                        raise inference.StaleRequest
                    if time.monotonic() >= latest:
                        raise subprocess.TimeoutExpired("homecare_inference_worker", 0)
                    yield
                    return
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("homecare_inference_worker", 0)
            time.sleep(min(0.05, remaining))

    def _document(self, db, job, work, allowed, cfg):
        asked = False

        def active_session():
            return db.execute(
                "SELECT 1 FROM document_sessions WHERE session_id=? AND document_id=? AND actor_staff_id=? "
                "AND state='running' AND expires_at>=?", (job.session, job.target, job.actor, time.time())).fetchone() is not None

        def ask(material):
            nonlocal asked
            if asked:
                raise pipeline.CandidateUnavailable
            asked = True
            source = None
            if job.source is not None:
                from homecare_inference_cloud import eligible_reference
                purpose = self.registry.inferences[job.code]
                target = work.materials["candidate_target"]
                try:
                    data, revision = _material(db, purpose, job.patient, target, allowed)
                    source = eligible_reference(db, job.patient, target, revision, allowed, cfg)
                    if not source or data != material or purpose.cloud_read(db, job.patient, target) != data:
                        raise pipeline.CandidateUnavailable
                except ValueError as error:
                    if isinstance(error, store.Conflict):
                        raise
                    raise pipeline.CandidateUnavailable from None
            with self.lock:
                if self.closed or job.state != "running":
                    raise pipeline.CandidateUnavailable
            state, value = inference.ask(db, self.registry, job.code, material, cfg, root=self.root, source=source,
                                         spawn_guard=lambda latest: self._spawn_guard(db, job, active_session, latest))
            if state != "done":
                raise pipeline.CandidateUnavailable
            return value

        with homecare_auth.bounded("clinical_draft"):
            return pipeline.complete(db, self.registry, work, actor=job.actor, allowed=allowed, suggest=True, ask=ask)

    def _record(self, db, job, state, value=None, allowed=None):
        """結果の監査を残し、実際に確定した状態を返す。保存に失敗した結果は unavailable として記録する。"""
        elapsed = time.monotonic() - job.started
        with store.transaction(db):
            # 結果を残す用途だけが台帳へ保存する。監査の行には本文を入れない。
            persist = getattr(self.registry.inferences.get(job.code), "persist", None)
            if persist and state == "done" and not job.session:
                # 保存だけを取り消せるようにし、保存の失敗で監査の行まで失わない。
                db.execute("SAVEPOINT inference_persist")
                try:
                    # 最後の確認から保存までに資料が変わっていれば、古い資料の結果を最新として保存しない。
                    _, revision = _material(db, self.registry.inferences[job.code], job.patient, job.target, allowed)
                    if revision == job.revision:
                        persist(db, job.target, job.patient, value, actor=job.actor, since=time.time() - elapsed)
                    else:
                        state = "unavailable"
                except (sqlite3.Error, ValueError, TypeError):
                    db.execute("ROLLBACK TO inference_persist")
                    state = "unavailable"
                db.execute("RELEASE inference_persist")
            store.audit(db, job.actor, "inference.result", job.target, None, {
                "request": job.request, "state": state, "seconds": round(elapsed, 3)})
        return state

    def _infer(self, db, job, data, allowed, cfg):
        def unchanged():
            try:
                records.require_actor(db, job.actor)
                _, revision = _material(db, self.registry.inferences[job.code], job.patient, job.target, allowed)
            except ValueError:
                return False
            return revision == job.revision

        def checkpoint(completed, total):
            with self.lock:
                if self.closed or job.state != "running":
                    return False
                job.completed, job.total = completed, total
            if not unchanged():
                return False
            with self.lock:
                return not self.closed and job.state == "running"

        # 分割ごとの結果を台帳に残す用途は、途中で止まっても次の依頼で続きから進める。
        part_cache = getattr(self.registry.inferences[job.code], "part_cache", None)
        return inference.ask(db, self.registry, job.code, data, cfg, root=self.root,
                             source=job.source, checkpoint=checkpoint,
                             spawn_guard=lambda latest: self._spawn_guard(db, job, unchanged, latest),
                             cache=part_cache(db, job.target, job.patient) if part_cache else None)

    def _work(self, job, data, cfg):
        state, value, reason = "unavailable", None, None
        try:
            with closing(store.connect(self.path, self.registry.modules, migrate=False)) as db:
                if job.session:
                    if not self.closed and job.state == "running":
                        try:
                            value = self._document(db, job, *data, cfg)
                            state = "done"
                        except (pipeline.ContractError, store.Conflict) as error:
                            row = db.execute("SELECT state FROM document_sessions WHERE session_id=?",
                                             (job.session,)).fetchone()
                            state = row[0] if row else "failed"
                            if isinstance(error, pipeline.ContractError):
                                reason = error.code
                            elif str(error) in ("version_conflict", "document_not_editable"):
                                reason = str(error)
                else:
                    state, value = self._infer(db, job, *data, cfg)
        except Exception:
            # Never put exception text or fragments of the material in a log.
            if job.session:
                self._fail_session(job)
        with self.lock:
            if self.closed or job.state == "gone":
                state, value = "cancelled", None
            try:
                with closing(store.connect(self.path, self.registry.modules, migrate=False)) as db:
                    recorded = self._record(db, job, state, value,
                                            allowed=None if job.session else data[1])
                if recorded != state:
                    state, value = recorded, None
            except (OSError, sqlite3.Error, ValueError):
                state, value = "unavailable", None
            if self.closed:
                return
            if job.state != "gone":
                job.state, job.value, job.reason = state, value, reason
            job.expires = time.monotonic() + TTL
            self._schedule()

    def result(self, db, actor, patient, token, allowed, *, cancel=False, actor_context=None):
        records.require_actor(db, actor)
        links.require_patient_scope(db, patient, allowed)
        with self.lock:
            self._schedule()
            job = self.jobs.get(token)
            if not job or job.actor != actor or job.patient != patient or job.state == "gone":
                return {"state": "gone"}
            self._require_caller(db, job.code, actor, actor_context)
            if cancel:
                if job.session and job.state == "running":
                    pipeline.cancel(db, job.session, actor=actor)
                job.state, job.value = "gone", None
                return {"state": "gone"}
            if job.state != "done":
                return job.answer(token)
            try:
                if job.session:
                    current = documents.get(db, self.registry, job.target, allowed=allowed)
                    version = job.value["document"]["version"]
                    if current["version"] < version:  # 照会が開始した後で終了の書込みが確定した。
                        return {**job.answer(token), "state": "running"}
                    if not current["problems"] and current["version"] == version:
                        return {**job.answer(token), "value": job.value}
                    revision = None
                else:
                    _, revision = _material(db, self.registry.inferences[job.code], patient, job.target, allowed)
            except ValueError:
                revision = None
            if revision != job.revision:
                job.state, job.value = "stale", None
                return job.answer(token)
            return {**job.answer(token), "value": job.value}


def _decision_counts(db):
    counts = {}
    for code, outcome, count in db.execute(
            "SELECT d.key,f.value,count(*) FROM audit_events a,json_each(a.after_json,'$.inference_decisions') d,"
            "json_each(d.value,'$.fields') f WHERE a.kind IN ('visit_record.create','visit_record.update') "
            "AND f.value IN ('accepted','edited','rejected') GROUP BY d.key,f.value"):
        counts.setdefault(code, {})[outcome] = count
    return counts


def _suggestion_counts(db):
    """Count every candidate by kind, state and rejection reason. Never select who decided or which patient.

    A staff proposal carries free text as its kind, so all of them share one fixed heading."""
    counts = {}
    for kind, status, reason, count in db.execute(
            "SELECT CASE mechanism WHEN ? THEN ? ELSE kind END AS heading,status,decision_reason,count(*) "
            "FROM suggestions GROUP BY heading,status,decision_reason ORDER BY heading,status,decision_reason",
            (suggestions.MANUAL, suggestions.MANUAL)):
        row = counts.setdefault(kind, {})
        row[status] = row.get(status, 0) + count
        if status == "rejected":
            row.setdefault("reasons", {})[reason] = count
    return counts


def _unrestricted_admin(db, params, ctx):
    """Totals cover the whole office, so only an administrator outside any launch scope may read them."""
    if not params.get("actor") or ctx.allowed is not None:
        return False
    actor = records.record_id(params["actor"])
    staff = (ctx.actor_context or {}).get("staff_id")
    return staff in (None, actor) and records.actor_is_admin(db, actor)


def purposes(db, params, ctx):
    details = params.get("details") == "1"
    admin = details and _unrestricted_admin(db, params, ctx)
    # Rules can propose candidates without any inference purpose, so these totals do not depend on one.
    totals = {"suggestions": _suggestion_counts(db)} if admin else {}
    if not getattr(ctx, "inference_runs", None) or not ctx.registry.inferences:
        return {"purposes": [], **totals}
    cfg = load_config_checked(wait=False)
    root = ctx.inference_runs.root
    counts = _decision_counts(db) if admin else {}
    rows = []
    for code, purpose in ctx.registry.inferences.items():
        numbers = {}
        state = contract.readiness(db, ctx.registry, code, cfg, root=root,
                                   numbers=numbers if details else None) if cfg is not None else "unavailable"
        item = dict(code=code, label=purpose.label, state=state)
        if numbers:
            item["evaluation"] = numbers
        if code in counts:
            item["decisions"] = counts[code]
        rows.append(item)
    if details:
        import homecare_settings
        import homecare_transcription_engine as engine
        state = "off"
        if all(homecare_settings.value(db, ctx.registry, "core.audio." + key) is True
               for key in ("recording_enabled", "transcription_enabled")):
            state = contract.report_readiness(engine.CODE, engine.Protocol, root=root, resolve=lambda: (
                None, contract._report(Path(root) / "data/homecare_transcription/manifest.json")))
        rows.append(dict(code=engine.CODE, label="訪問会話の文字起こし", state=state))
    return {"purposes": rows, **totals}


def read(db, params, ctx):
    actor = records.record_id(params.get("actor"))
    patient = records.record_id(params.get("patient"))
    if not ctx.inference_runs:
        return {"state": "gone"}
    return ctx.inference_runs.result(db, actor, patient, params.get("run"), ctx.allowed,
                                     actor_context=ctx.actor_context)


def change(db, body, op, ctx):
    actor = body.get("actor")
    records.require_actor(db, actor)
    staff = (ctx.actor_context or {}).get("staff_id")
    if staff is not None and staff != actor:
        raise ValueError("actor_required")
    patient = records.record_id(body.get("patient"))
    if op == "inference.cancel":
        if not ctx.inference_runs or not isinstance(body.get("run"), str):
            return {"state": "gone"}
        return ctx.inference_runs.result(db, actor, patient, body["run"], ctx.allowed, cancel=True,
                                         actor_context=ctx.actor_context)
    if not ctx.inference_runs or not isinstance(body.get("purpose"), str):
        return {"state": "unavailable"}
    return ctx.inference_runs.start(db, actor, patient, body["purpose"], records.record_id(body.get("id")), ctx.allowed,
                                    actor_context=ctx.actor_context)
