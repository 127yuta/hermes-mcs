"""クラウドLLM・ローカルLLM・Jev・患者コンテキストが直近の窓で進んでいるかを、読取り専用で件数・時間と理由コードだけ診断する。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace

import artifact_content
import backlog_health
import cloud_backlog_codes
from cli_args import JapaneseArgumentParser, print_guidance
import cloud_send_admission
import mcs_queries
import mcs_util
import patient_context_refresh_state
import provider_registry
import cloud_circuit
import semantic_policy
import sql_deadline

# One deadline covers the whole command: every SQL statement, every log line and every stage.
READ_SECONDS = 10.0
# Each statement returns at most this many rows; more is a stopped reading, never a truncated count.
ROW_LIMIT = 5000
# Fetched rows are parsed in Python; the deadline is checked every this many rows and after the last.
PARSE_CHECK_ROWS = 500
VALUE_BYTES = 1024 * 1024
LOG_TAIL_BYTES = 8 * 1024 * 1024
WINDOW_MIN = (5, 1440)

PIPELINES = ("cloud_llm", "local_llm", "jev", "patient_context")
LABELS = {"cloud_llm": "クラウドLLM", "local_llm": "ローカルLLM", "jev": "Jev（意味解析）",
          "patient_context": "患者コンテキスト"}
# "disabled" is a pipeline the configuration keeps off on purpose; it is left out of the overall verdict.
# "degraded" is work that is done in the window but fails more often than it succeeds.
VERDICTS = {"progressing": "進んでいる", "drained": "残りなし", "stalled": "停滞", "degraded": "失敗が多い",
            "unknown": "未確定", "disabled": "設定で停止中"}
# A context worker that logged no pass for this long has stopped: it is above the longest gap a working
# one leaves. Between two passes a local lane runs at most one context pass (900 s), one extraction batch
# (900 s), one semantic turn (a 150 s lock wait, a start window of 300 s for a Jev-only drain or 600 s for
# the drain after an idle unnarrowed extraction turn, and one job of job_budget_seconds, at most 1260 s, plus 30 s) and
# one idle wait (300 s): about 4140 s. That is a guide, not a bound: an extraction
# lease runs to its deadline plus TIMEOUT + 30 s (extract_llm_runner). A cloud child passes at least every
# pass deadline (900 s) plus its longest wait (60 s). A lane waiting to save a carried result logs no pass
# meanwhile.
SILENT_S = 4800

# Pair each allowed code with an explanation based only on the observations behind its verdict.
_REASON_TEXT = {
    "remaining_decreased": "完了記録があり、残りが減りました。",
    "nothing_left": "診断対象に残っている処理はありません。",
    "no_completions": "この期間に完了記録がありません。",
    "not_decreasing": "完了記録はありますが、残りは減っていません。",
    "completions_only": "完了を確認しました。残りの件数は比較できません。",
    "too_few_observations": "残りの件数を比較できるだけの記録がありません。",
    "no_activity": f"患者コンテキストを作る処理を直近{SILENT_S // 60}分の記録で確認できません。",
    "remaining_not_counted": "作成結果がなく、残りも数えていないため進み具合を判断できません。",
    "outputs_written": "患者コンテキストの保存を確認しました。",
    "outputs_failing": "患者コンテキストの保存件数より失敗回数が多くなっています。",
    "retry_waiting_only": "残りはすべて再試行を待っています。",
    "sends_succeeding": "送信の成功を確認しました。",
    "sends_failing": "送信の成功件数より失敗件数が多くなっています。",
    "no_sends": "送信結果の記録がなく、処理が残っているかは分かりません。",
    "cloud_off": "外部AIへの送信を無効にしています。",
    "cloud_paused": "外部AIへの送信を一時停止しています。",
    "semantic_off": "現在の設定では意味解析や点検の実行対象がありません。",
    "context_off": "患者コンテキストの作成を無効にしています。",
    "config_unreadable": "設定を読み取れません。mcs setup check で確認してください。",
    "config_invalid": "設定に誤りがあります。mcs setup check で確認してください。",
    "read_deadline": "診断時間の上限に達しました。調べる期間を短くして再度確認してください。",
    "read_limit": "読み取り件数の上限に達しました。調べる期間を短くして再度確認してください。",
    "read_failed": "診断に必要な記録を読み取れませんでした。",
    "log_unavailable": "処理のログを読み取れませんでした。",
    "log_window_truncated": "判定に必要な期間のログがそろっていません。",
    "auth_error": "外部AIの認証に失敗しました。登録したキーを確認してください。",
    "payment_required": "外部AIの支払い条件を確認してください。",
    "account_suspected": "外部AIのアカウントが停止中の可能性があります。",
    "pricing_unverified": "外部AIの料金または使用量を確認できません。",
    "circuit_open": "失敗が続いたため一時停止しています。",
    "restore_paused": "復元後の重複送信を防ぐため停止しています。利用先の明細を確認してください。",
    "no_api_key": "外部AIのAPIキーを取得できません。登録状況を確認してください。",
}
REASONS = frozenset(_REASON_TEXT)
_ATTENTION = ("stalled", "degraded", "unknown")
_CLOUD_MODEL_PREFIXES = ("claude-", "gpt-")
# The fixed codes a context pass record may carry (cloud_backlog_codes._context_pass_observation); any
# other value in the log is reported as "unclassified", so no free text reaches the report.
_PASS_CODES = cloud_backlog_codes._CONTEXT_PASS_REASONS | cloud_send_admission.refusal_codes()
# "error": a pass that ended in an exception (a busy database) and is retried in seconds; it saved nothing,
# so it is counted with the passes that did no work, never as a failure
_PASS_STATUSES = frozenset({"complete", "deferred", "source_changed", "error"})
TOP_CODES = 3
# Where a context pass spent its time (cloud_backlog_codes._context_pass_observation): the selection
# scan, the work up to the save stage and the save under the run lock, in milliseconds.
_PASS_TIMES = ("scan_ms", "work_ms", "save_ms")
_LANES = ("A", "B", "C")
# The per-pass waiting counters the same record keeps, each counting patients a pass passed over.
_WAIT_KEYS = ("wait_no_eligible_sources", "wait_no_due_lane", "wait_generation_quota",
              "wait_readiness_unverified", "wait_dependency_incomplete", "wait_patient_busy",
              "wait_other_role", "wait_cloud_worker", "wait_paid_history")


class _Stopped(Exception):
    """The reading stopped at the deadline or a row limit; its reason is the only argument."""


def judge_series(points, completions):
    """Judge one pipeline from its remaining-count observations (oldest first) and its completions.

    A count that falls with no completion was deferred or withdrawn, not worked off."""
    if not points or len(points) < 2 and points[-1] != 0:
        return "unknown", "too_few_observations"
    first, last = points[0], points[-1]
    if last == 0:
        return "drained", "nothing_left"
    if completions == 0:
        return "stalled", "no_completions"
    if last < first:
        return "progressing", "remaining_decreased"
    return "stalled", "not_decreasing"


def judge_jev(points, done, due, waiting, stop_reason, excluded=0):
    """Jev from the drain passes' due counts (``points``), the window's completions and the queue now.

    A pass's ``left`` counts only jobs due at its end, so a pass that defers every job records 0;
    only an empty queue (``due`` and ``waiting`` both 0) is drained. ``excluded`` jobs (deferred for a
    reason) are left out of the queue now but may be in a recorded ``left``, which then only bounds the
    scoped jobs from above: a scoped queue at or past the first record did not fall, and below it the
    window's completions alone decide."""
    if stop_reason:
        return "stalled", stop_reason
    if due == 0 and waiting == 0:
        return "drained", "nothing_left"
    if done == 0:
        return "stalled", "no_completions"
    if due == 0:
        return "progressing", "retry_waiting_only"
    if excluded and points and due < points[0]:
        return "progressing", "completions_only"
    return judge_series([*points, due], done)


def _by_failures(done, failed, reasons):
    """Work done in the window that fails more often than it succeeds is degraded."""
    return ("degraded", reasons[1]) if failed > done else ("progressing", reasons[0])


def judge_context(outputs, failures, silent):
    """Patient context from its outputs and failed passes in the window, and whether its workers went
    ``silent`` (True: no pass for SILENT_S; False: one passed since; None: the log does not reach back).

    Nothing records how much is left, so without an output it is never drained: only a silence is
    certain. A silence decides first: an output saved before it does not make a silent worker live."""
    if silent:
        return "stalled", "no_activity"
    if outputs:
        return _by_failures(outputs, failures, ("outputs_written", "outputs_failing"))
    if silent is None:
        return "unknown", "log_window_truncated"
    return "unknown", "remaining_not_counted"


def judge_cloud(succeeded, failed):
    """A sending route by its sends in the window. Nothing records what it has left to send, so a
    window without a send is never idle."""
    if not succeeded and not failed:
        return "unknown", "no_sends"
    if not succeeded:
        return "stalled", "no_completions"
    return _by_failures(succeeded, failed, ("sends_succeeding", "sends_failing"))


def _row(verdict, reason, *, points=None, completions=None, failures=None, codes=None):
    assert verdict in VERDICTS and reason in REASONS
    return {"verdict": verdict, "reason": reason,
            "remaining_first": points[0] if points else None,
            "remaining_last": points[-1] if points else None,
            "observations": len(points) if points is not None else None,
            "completions": completions, "failures": failures,
            # the most frequent fixed codes of the window's passes that did no work, as [code, passes]
            "codes": sorted(codes.items(), key=lambda item: (-item[1], item[0]))[:TOP_CODES]
            if codes is not None else None}


class _Ledger:
    """Bounded statements on one read-only connection; a stop is raised, never returned as zero."""

    def __init__(self, db, deadline, clock):
        self.db, self.deadline, self.clock = db, deadline, clock

    def check(self):
        if self.clock() >= self.deadline:
            raise _Stopped("read_deadline")

    def step(self, read):
        """One reading as ``(value, None)``, or ``(None, reason)`` when it stopped or failed."""
        try:
            self.check()
            return read(), None
        except _Stopped as stopped:
            return None, stopped.args[0]
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorname", None) == "SQLITE_INTERRUPT" or self.clock() >= self.deadline:
                return None, "read_deadline"
            return None, "read_failed"
        except (sqlite3.Error, ValueError, TypeError):
            return None, "read_failed"

    def rows(self, sql, params):
        self.check()
        rows = self.db.execute(sql, params).fetchmany(ROW_LIMIT + 1)
        if len(rows) > ROW_LIMIT:
            raise _Stopped("read_limit")
        return rows

    def each(self, rows):
        """The rows for Python-side work, under the same deadline."""
        for index, row in enumerate(rows):
            if index % PARSE_CHECK_ROWS == 0:
                self.check()
            yield row
        self.check()

    def window(self, columns, kind, start):
        # kind + created_at is idx_artifacts_kind_created; no JSON is evaluated in SQL
        return self.rows(f"SELECT {columns} FROM artifacts WHERE kind=? AND created_at>=? ORDER BY created_at",
                         (kind, start))

    def jev_stop_reason(self, now):
        self.check()
        state = cloud_circuit._circuit_state(SimpleNamespace(db=self.db), now)
        if not cloud_circuit._circuit_is_open(state, now):
            return None
        return "payment_required" if state["failure_class"] == "http_402" else "circuit_open"


def _json_object(raw):
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _read_log(path, since, deadline, clock):
    """Records with a finite ts from ``since`` on, from the log's bounded tail, and the ts of the first
    line read. A tail cut at the byte limit, or a log rotated since (maintenance rotates it past 5 MiB),
    begins later than ``since``; then the records do not cover the time from ``since``."""
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path)
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        offset = max(0, size - LOG_TAIL_BYTES)
        handle.seek(offset)
        lines = handle.read(LOG_TAIL_BYTES).split(b"\n")
    if offset:
        lines = lines[1:]  # the first line is cut by the tail
    records, first_ts = [], None
    for index, line in enumerate(lines):
        if index % 1000 == 0 and clock() >= deadline:
            raise _Stopped("read_deadline")
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        ts = record.get("ts") if isinstance(record, dict) else None
        if type(ts) not in (int, float) or not math.isfinite(ts):
            continue
        first_ts = ts if first_ts is None else first_ts
        if ts >= since:
            records.append(record)
    return records, first_ts


def _extract_points(records):
    """Real pending counts from the local lanes: ``left`` or a just-refreshed ``left_estimate``.

    An older estimate is the last count minus this process's own completions, so it falls with every
    completion and would pass a stalled backlog; it is never used."""
    points = []
    for record in records:
        if "lane" not in record or "turn" not in record:
            continue
        left = _count(record.get("left"))
        if left is None and record.get("left_estimate_age_s") == 0:
            left = _count(record.get("left_estimate"))
        if left is not None:
            points.append(left)
    return points


def _context_passes(records, start, now, reaches_back):
    """The context passes of both workers (a cloud child logs an ``event``, a local lane a
    ``patient_context`` record; extract_llm_resident._context_role): the fixed codes of the window's
    passes that did no work, by worker, the window's failed passes, and whether every worker went silent
    (judge_context). A resting worker repeats the reason of the pass before it, so a code counts passes,
    not patients. A unit that failed is logged ``failed`` once, by the pass that saved its failure with a
    wait before its retry (patient_context_refresh._unit_result), on whichever lane it ran; its saved row
    is replaced by the next attempt, so only the log keeps every failure. ``timing`` keeps the window's
    pass times, scan interruptions and waiting counters (_timing_summary)."""
    last, failures, codes = None, 0, {"cloud": Counter(), "local": Counter()}
    timing = {"passes": 0, "scan_interrupts": 0, "times": {key: [] for key in _PASS_TIMES},
              "lanes": {lane: {key: [] for key in _PASS_TIMES} for lane in _LANES}, "waits": Counter()}
    for record in records:
        if record.get("event") == "patient_context_pass":
            worker, observed = "cloud", record
        elif isinstance(record.get("patient_context"), dict):
            worker, observed = "local", record["patient_context"]
        else:
            continue
        last = record["ts"] if last is None else max(last, record["ts"])
        status = observed.get("status")
        if record["ts"] < start:
            continue
        _add_timing(timing, observed)
        failures += status == "failed"
        if status in ("progressed", "failed") or observed.get("done") == 1:
            continue
        # the refusal that kept a unit from the cloud names it best; a pass without a reason, its status;
        # an exception's reason is its type name, so the pass counts as "error"
        code = status if status == "error" else observed.get("cloud_refusal") or observed.get("reason") or status
        codes[worker][code if type(code) is str and code in _PASS_CODES | _PASS_STATUSES else "unclassified"] += 1
    silent = False if last is not None and now - last <= SILENT_S else True if reaches_back else None
    return {"codes": codes, "failures": failures, "silent": silent, "timing": timing}


def _add_timing(timing, observed):
    """Add one pass of the window: every pass counts, a worked one too (its work and save times)."""
    timing["passes"] += 1
    timing["scan_interrupts"] += _count(observed.get("scan_interrupts")) or 0
    lane = observed.get("lane")
    for key in _PASS_TIMES:
        value = _count(observed.get(key))
        if value is None:
            continue
        timing["times"][key].append(value)
        if type(lane) is str and lane in _LANES:
            timing["lanes"][lane][key].append(value)
    for key in _WAIT_KEYS:
        timing["waits"][key] += _count(observed.get(key)) or 0


def _quantiles(values):
    """``n``, the median, the 95th percentile (nearest rank) and the largest value; None without samples."""
    if not values:
        return None
    ordered = sorted(values)

    def rank(share):
        return ordered[max(0, math.ceil(share * len(ordered)) - 1)]
    return {"n": len(ordered), "p50": rank(0.5), "p95": rank(0.95), "max": ordered[-1]}


def _timing_summary(timing):
    """Counts and milliseconds only: the window's passes, their scan interruptions, each time's
    quantiles overall and by lane, and the waiting counters summed over the passes (patient-passes)."""
    return {"passes": timing["passes"], "scan_interrupts": timing["scan_interrupts"],
            **{key: _quantiles(timing["times"][key]) for key in _PASS_TIMES},
            "lanes": {lane: {key: _quantiles(values[key]) for key in ("work_ms", "save_ms")}
                      for lane, values in timing["lanes"].items() if values["work_ms"] or values["save_ms"]},
            "waits": {key: timing["waits"][key] for key in _WAIT_KEYS if timing["waits"][key]}}


def _context_outputs(ledger, start):
    """Work saved in the window (patient_context_refresh_save) by any worker, counted as outputs.

    An output is a successful unit: an overview (lane A), a scanned source unit's chunks (lane B, counted
    once per unit) and an audited scan checkpoint (lane C). The progress row and a scan row are also
    written for a claim, a failure or a hold, and a later hold of the same source replaces lane B's
    checkpoint, so neither is read as one. A scan row with a failure, a hold or a quality state (refused
    or held by the quality check) is no output; failures are counted from the log (_context_passes)."""
    state = patient_context_refresh_state
    outputs = len(ledger.window("meta", state.KIND, start))
    units = set()
    for (raw_meta,) in ledger.each(ledger.window("meta", state.CHUNK, start)):
        units.add((_json_object(raw_meta) or {}).get("unit_key"))
    # a scan row carries its facts: only its flags are read, on the rows the kind and time index select
    flag = "CASE WHEN json_valid(content) AND json_type(content)='object' THEN json_extract(content,'$.{}') END"
    for audited, failure, held, quality in ledger.each(ledger.rows(
            "SELECT " + ", ".join(flag.format(key) for key in ("audited", "failure", "held", "quality_state"))
            + " FROM artifacts WHERE kind=? AND created_at>=? ORDER BY created_at", (state.SCAN, start))):
        outputs += audited == 1 and not failure and not held and quality is None
    return outputs + len(units)


def _cloud(ledger, cfg, start, passes, log_stop):
    if cfg is None:
        return _row("unknown", "config_unreadable")
    state, stop = ledger.step(lambda: backlog_health.cloud_route_state(ledger.db, cfg))
    if stop:
        return _row("unknown", stop)
    if state is not None:
        return _row(*{"off": ("disabled", "cloud_off"), "paused": ("disabled", "cloud_paused"),
                      "config_invalid": ("unknown", "config_invalid")}.get(state, ("stalled", state)))
    stopped, stop = ledger.step(lambda: backlog_health.cloud_provider_stops(ledger.db, cfg))
    if stop:
        return _row("unknown", stop)

    def read():
        succeeded = failed = not_sent = 0
        for (raw,) in ledger.each(ledger.window("meta", "cloud_usage_result", start)):
            http = (_json_object(raw) or {}).get("http_class")
            if http == "http_200":
                succeeded += 1
            elif http == "not_sent":
                not_sent += 1
            else:
                failed += 1
        return succeeded, failed, not_sent
    value, stop = ledger.step(read)
    if stop:
        return _row("unknown", stop)
    succeeded, failed, not_sent = value
    # what the child's passes did instead of sending, and the reservations that were never sent
    codes = None if log_stop else Counter(passes["codes"]["cloud"])
    if not_sent:
        codes = (codes or Counter()) + Counter(not_sent=not_sent)
    return {**_row(*judge_cloud(succeeded, failed), completions=succeeded, failures=failed, codes=codes),
            # the providers stopped while another one still sends; they never decide the verdict
            **({"stopped_providers": stopped} if stopped else {})}


def _local(ledger, start, records, log_stop):
    def read():
        # a failed extraction is stored with the same kind and model, marked by meta.error
        # (extract_llm_errors._fail_tx; extract_llm_progress reads it the same way)
        done = failed = 0
        for model, raw in ledger.each(ledger.window("model, meta", "extract_llm", start)):
            if str(model or "").lower().startswith(_CLOUD_MODEL_PREFIXES):
                continue
            if (_json_object(raw) or {}).get("error"):
                failed += 1
            else:
                done += 1
        return done, failed
    value, stop = ledger.step(read)
    if stop or log_stop:
        return _row("unknown", stop or log_stop)
    completions, failures = value
    points = _extract_points(records)
    return _row(*judge_series(points, completions), points=points, completions=completions, failures=failures)


def _jev(ledger, cfg, start, now):
    if cfg is None:
        return _row("unknown", "config_unreadable")
    scfg, errors = semantic_policy.runtime_config(cfg)
    if errors:
        return _row("unknown", "config_invalid")
    kinds = semantic_policy.drain_kinds(scfg)
    if not kinds:
        return _row("disabled", "semantic_off")

    def read():
        points, done, local_done = [], 0, 0
        for (raw,) in ledger.each(ledger.window("content", "semantic_drain_run", start)):
            run = _json_object(artifact_content.text(raw)) or {}
            completed = _count(run.get("done")) or 0
            done += completed
            local = _count(run.get("local_judge_done"))
            if local is not None and local <= completed:
                local_done += local
            left = _count(run.get("left"))  # None: a scoped drain that did not count the backlog
            if left is not None:
                points.append(left)
        # mcs_queries.paused, read once for every patient: the latest control row decides, and a patient
        # without one is never paused. The planner may walk a patient's whole history by project_id for
        # the per-patient query, so the control rows are read by kind.
        latest = {}
        for project_id, content in ledger.each(ledger.rows(
                "SELECT project_id, content FROM artifacts INDEXED BY idx_artifacts_lookup "
                "WHERE kind=? ORDER BY artifact_id", (mcs_queries.SEMANTIC_CONTROL_KIND,))):
            latest[project_id] = content
        paused = {pid for pid, content in latest.items() if content != "running"}
        due = waiting = excluded = 0
        # the drain's own left query (semantic_drain.run_due), split into due and waiting, per patient;
        # without ANALYZE statistics the planner may take the unique (kind, project_id, message_id)
        # index for the GROUP BY and walk finished jobs too, so the pending index is named
        for project_id, pending, now_due in ledger.each(ledger.rows(
                f"SELECT project_id, count(*), COALESCE(SUM(next_try<=?),0) FROM fetch_jobs "
                f"INDEXED BY idx_fetch_jobs_pending_due "
                f"WHERE kind IN ({','.join('?' * len(kinds))}) AND state='pending' GROUP BY project_id",
                (now, *kinds))):
            # the drain defers these with no attempt limit, so they never leave the queue on their own
            if (scfg["project_ids"] is not None and project_id not in scfg["project_ids"]
                    or project_id in paused):
                excluded += pending
                continue
            due, waiting = due + now_due, waiting + pending - now_due
        return points, done, due, waiting, excluded, ledger.jev_stop_reason(now), local_done
    value, stop = ledger.step(read)
    if stop:
        return _row("unknown", stop)
    points, done, due, waiting, excluded, reason, local_done = value
    # A Jev stop remains visible. Allow only measured local work under a
    # locally capable policy to move the verdict back to the queue test.
    local_path = local_done and (semantic_policy.local_judge(scfg) or scfg.get("_fallback_model"))
    verdict = judge_jev(points, done, due, waiting, None if local_path else reason, excluded)
    row = _row(*verdict, points=[*points, due], completions=done)
    if local_done:
        row["local_judge_done"] = local_done
        if reason:
            row["jev_stop"] = reason
    return row


# Per active patient: the latest saved overview and the first post after it (the oldest post it does
# not reflect yet); a patient never summarized counts from its first post. Only counts and seconds
# leave _freshness, never a project ID.
_FRESHNESS_SQL = (
    "SELECT pid, made IS NULL, (SELECT MIN(m.posted_at_ts) FROM messages m "
    "WHERE m.project_id=pid AND (made IS NULL OR m.posted_at_ts>made)) FROM ("
    "SELECT p.project_id AS pid, (SELECT MAX(a.created_at) FROM artifacts a "
    "WHERE a.kind IN (?,?) AND a.project_id=p.project_id) AS made "
    "FROM patients p WHERE p.project_id>0 AND COALESCE(p.is_archived,0)=0)")


def _group(waits):
    stale = [wait for wait in waits if wait is not None]
    return {"patients": len(waits), "stale": len(stale),
            "rate": round(len(stale) / len(waits), 3) if waits else None,
            "longest_wait_s": max(stale) if stale else None}


def _freshness(ledger, home, now):
    """The context's freshness by group, read-only: the set the context's order puts first
    (homecare_visit_priority.priority_projects: a near planned visit or an open follow-up item) and
    every other active patient. A patient is stale while a post is newer than its latest overview; its
    wait is the age of the oldest such post. This is an approximation from stored rows, not the
    readiness states: a patient whose new posts give no usable input stays stale. Without a readable
    home-care ledger there is no first group (``priority_state`` says why) and every patient is in the
    second."""
    import homecare_visit_priority

    # the same set the context's order reads (patient_context_refresh_selection._priority_projects)
    priority, state = homecare_visit_priority.priority_projects(
        home, now, ledger.db, prepare=lambda db: sql_deadline.stop_at(db, ledger.deadline, clock=ledger.clock))
    ledger.check()
    first, other, never = [], [], 0
    kinds = (patient_context_refresh_state.KIND, patient_context_refresh_state.LEGACY_KIND)
    for pid, unmade, oldest in ledger.each(ledger.rows(_FRESHNESS_SQL, kinds)):
        wait = None if oldest is None else max(0, int(now - oldest))
        never += wait is not None and unmade == 1
        (first if priority is not None and pid in priority else other).append(wait)
    everyone = first + other
    return {"priority_state": state, "priority": _group(first) if priority is not None else None,
            "other": _group(other), "never_made": never,
            "oldest_wait_s": _group(everyone)["longest_wait_s"]}


def _context(ledger, cfg, start, passes, log_stop):
    if cfg is None:
        return _row("unknown", "config_unreadable")
    if not patient_context_refresh_state.options(cfg)["enabled"]:
        return _row("disabled", "context_off")
    if log_stop:
        return _row("unknown", log_stop)
    outputs, stop = ledger.step(lambda: _context_outputs(ledger, start))
    if stop:
        return _row("unknown", stop)
    failures = passes["failures"]
    return _row(*judge_context(outputs, failures, passes["silent"]), completions=outputs, failures=failures,
                codes=passes["codes"]["cloud"] + passes["codes"]["local"])


def diagnose(home, window_min, cfg, *, now=None, clock=time.monotonic, seconds=READ_SECONDS, steps=1000):
    """The report for one window: fixed verdicts, reason codes and counts only.

    ``cfg`` is the configuration as the services read it, or None when it could not be read."""
    now = time.time() if now is None else now
    start = now - window_min * 60
    deadline = clock() + seconds
    data = Path(home) / "data"
    try:
        # the tail from the window start, or SILENT_S back when the window is shorter
        records, first_ts = _read_log(data / "mcs.log", min(start, now - SILENT_S), deadline, clock)
        log_stop = "log_window_truncated" if first_ts is None or first_ts > start else None
    except _Stopped as stopped:
        records, first_ts, log_stop = [], None, stopped.args[0]
    except (OSError, ValueError):
        records, first_ts, log_stop = [], None, "log_unavailable"
    passes = _context_passes(records, start, now, first_ts is not None and first_ts <= now - SILENT_S)
    records = [record for record in records if record["ts"] >= start]
    path = data / "ledger.db"
    pipelines, freshness = {}, None
    try:
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(path)
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    except (OSError, sqlite3.Error):
        pipelines = {name: _row("unknown", "read_failed") for name in PIPELINES}
    else:
        try:
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, VALUE_BYTES)
            db.row_factory = sqlite3.Row
            sql_deadline.stop_at(db, deadline, steps=steps, clock=clock)
            ledger = _Ledger(db, deadline, clock)
            pipelines = {"cloud_llm": _cloud(ledger, cfg, start, passes, log_stop),
                         "local_llm": _local(ledger, start, records, log_stop),
                         "jev": _jev(ledger, cfg, start, now),
                         "patient_context": _context(ledger, cfg, start, passes, log_stop)}
            if pipelines["patient_context"]["verdict"] != "disabled" and cfg is not None:
                # after the verdicts, so a slow freshness read never takes their time
                value, stop = ledger.step(lambda: _freshness(ledger, home, now))
                freshness = {"stop": stop} if stop else value
        finally:
            sql_deadline.release(db)
            db.close()
    verdicts = {row["verdict"] for row in pipelines.values()}
    overall = next((verdict for verdict in _ATTENTION if verdict in verdicts), "ok")
    # The context passes' times are reported beside the verdicts and never decide them; a log that
    # does not cover the window gives none (not zero).
    timing = None if log_stop else _timing_summary(passes["timing"])
    return {"window_min": window_min, "overall": overall, "pipelines": pipelines, "context_timing": timing,
            "context_freshness": freshness}


_PRIORITY = (*_ATTENTION, "progressing", "drained", "disabled")
_OVERALL = {
    "ok": "設定で止めたものを除き、すべて進んでいるか、残りがありません",
    "stalled": "停滞している処理があります",
    "degraded": "失敗の多い処理があります",
    "unknown": "確かめられない処理があります（正常とは扱いません）",
}


def _lines(report, *, terminal=False):
    yield f"処理の進み具合（直近{report['window_min']:g}分、読取り専用）"
    yield "総合: " + _OVERALL[report["overall"]]
    for name, row in sorted(report["pipelines"].items(), key=lambda item: _PRIORITY.index(item[1]["verdict"])):
        verdict, reason = row["verdict"], row["reason"]
        label = "意味解析と抽出結果の確認" if row.get("local_judge_done") else LABELS[name]
        yield f"  {label}: {VERDICTS[verdict]}（{reason}）"
        yield "    " + _REASON_TEXT[reason]
        if row.get("jev_stop") and row["jev_stop"] != reason:
            yield f"    Jevは停止中です（{row['jev_stop']}）。" + _REASON_TEXT[row["jev_stop"]]
        if row.get("stopped_providers"):
            yield "    縮退: 一部の利用先が停止中で、残りの利用先へ送信します（" + "、".join(
                f"{provider_registry.display_name(provider, provider)}: {code}"
                for provider, code in sorted(row["stopped_providers"].items())) + "）"
        counts = []
        # A Jev sample counts due work only. The current queue also excludes paused and
        # out-of-scope jobs that an earlier observation may have included.
        if name == "jev" and row["observations"]:
            if row["observations"] > 1:
                counts.append(f"初回の記録{row['remaining_first']}件")
            counts.append(f"現在の実行対象{row['remaining_last']}件（再試行待ちを除く）")
        elif row["observations"] == 1:
            counts.append(f"残り{row['remaining_last']}件（観測1回）")
        elif row["observations"]:
            counts.append(f"残り {row['remaining_first']}→{row['remaining_last']}件（観測{row['observations']}回）")
        if row["completions"] is not None:
            counts.append(f"完了{row['completions']}件")
        if row.get("local_judge_done"):
            counts.append(f"うちローカル判定で完了{row['local_judge_done']}件")
        if row["failures"] is not None:
            counts.append(f"失敗{row['failures']}件")
        if counts:
            yield "    " + "、".join(counts)
        if row["codes"]:
            title = "    作業しなかった回の理由"
            if terminal:
                yield title
                for code, count in row["codes"]:
                    yield f"{count}回  {code}"
            else:
                yield title + " " + "・".join(f"{code} {count}回" for code, count in row["codes"])
    if "context_timing" in report:
        yield from _timing_lines(report["context_timing"])
    if report.get("context_freshness") is not None:
        yield from _freshness_lines(report["context_freshness"])
    if report["overall"] != "ok":
        yield "調べる期間を分単位で変える例"
        yield "  mcs doctor pipelines --window-min 30"


_TIME_LABELS = {"scan_ms": "走査", "work_ms": "作業", "save_ms": "保存"}


def _quantile_text(stats):
    if stats is None:
        return "記録なし"
    return f"中央{stats['p50']}ms・p95 {stats['p95']}ms・最大{stats['max']}ms（{stats['n']}回）"


def _timing_lines(timing):
    """The context passes' times; a window the log does not cover is shown as not read, never as 0."""
    if timing is None:
        yield "患者コンテキストの処理時間: 未取得（期間のログがそろっていません）"
        return
    yield (f"患者コンテキストの処理時間: 記録{timing['passes']}回、"
           f"走査の中断{timing['scan_interrupts']}回")
    for key in _PASS_TIMES:
        yield f"    {_TIME_LABELS[key]} {_quantile_text(timing[key])}"
    for lane, values in sorted(timing["lanes"].items()):
        yield (f"    レーン{lane} 作業 {_quantile_text(values['work_ms'])}、"
               f"保存 {_quantile_text(values['save_ms'])}")
    if timing["waits"]:
        yield "    待たせた患者（延べ） " + "・".join(f"{key} {count}" for key, count in timing["waits"].items())


_PRIORITY_STATE = {"missing": "在宅台帳がありません", "unreadable": "在宅台帳を読み取れません"}


def _duration(seconds):
    if seconds is None:
        return "なし"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours}時間{minutes}分" if hours else f"{minutes}分"


def _freshness_lines(freshness):
    """Counts and durations only; a group that could not be read is shown as not read."""
    title = "患者コンテキストの更新状況（最新の作成より新しい投稿がある患者を未更新と数えます）"
    if "stop" in freshness:
        yield f"{title}: 未取得（{freshness['stop']}）"
        return
    yield title
    first = freshness["priority"]
    if first is None:
        yield f"    訪問2日以内・対応待ちの患者: 未取得（{_PRIORITY_STATE[freshness['priority_state']]}）"
    else:
        rate = "—" if first["rate"] is None else f"{first['rate'] * 100:.1f}%"
        yield (f"    訪問2日以内・対応待ちの患者: {first['patients']}人中 未更新{first['stale']}人（{rate}）、"
               f"最長待機 {_duration(first['longest_wait_s'])}")
    other = freshness["other"]
    yield (f"    それ以外の患者: {other['patients']}人中 未更新{other['stale']}人、"
           f"最長待機 {_duration(other['longest_wait_s'])}")
    yield (f"    全体の最古待機 {_duration(freshness['oldest_wait_s'])}"
           f"（一度も作成されていない患者{freshness['never_made']}人を含む）")


def _window(value):
    try:
        minutes = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("数値で指定してください") from None
    if not math.isfinite(minutes) or not WINDOW_MIN[0] <= minutes <= WINDOW_MIN[1]:
        raise argparse.ArgumentTypeError(f"{WINDOW_MIN[0]}〜{WINDOW_MIN[1]}分で指定してください")
    return minutes


def main(argv=None) -> int:
    parser = JapaneseArgumentParser(
        prog="mcs doctor pipelines",
        description="外部AI・ローカルAI・Jev・患者コンテキストの処理状況を診断します。"
                    "読取り専用で、本番処理を止めずに最長10秒で確認します。")
    parser.add_argument("--window-min", type=_window, default=60.0,
                        help=f"診断する直近の分数（{WINDOW_MIN[0]}〜{WINDOW_MIN[1]}、既定60）")
    parser.add_argument("--json", action="store_true", help="結果を機械処理用のJSONで表示します")
    args = parser.parse_args(argv)
    cfg, state = mcs_util.config_read_state()
    # provider settings that could not be read close the paid routes in a synthesized view
    report = diagnose(mcs_util.HOME, args.window_min,
                      None if state == "unreadable" or cfg.get("provider_unavailable") else cfg)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print_guidance("\n".join(_lines(report, terminal=sys.stdout.isatty())))
    return 0 if report["overall"] == "ok" else 1

