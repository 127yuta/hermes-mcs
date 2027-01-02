"""Per-state patient context counts from the last stored outcomes, without patients or source text.

The counts here are the *last stored outcome* of each patient's progress,
history scans and published context, not a recomputation of the live
`_inference_coverage` state (that needs the per-patient scan, which the
worker stores as work counts with their time and the doctor reads back).
Every active patient lands in exactly one partition bucket, so a malformed, missing or unverifiable record never reads as done
by subtraction. Display constants are dependency-free; SQL helpers import
the artifact kinds lazily so the notify views stay light.

Dependency loss is split in two. A *pending gap* is what
`inference_dependency_loss.read` reports as incomplete (an unresolved gap, an
unreadable proof or an uncaptured revision) and is a problem. A *retained loss
record* is a permanent negative-use barrier that does not block the patient by
itself; it is counted for display only, with releasability unclassified.
"""
import json
from functools import lru_cache
import sqlite3

from inference_version import CURRENT_VERSION, current_meta_pred
import patient_context_migration as migration
from stats_math import finite_number

# Every status `_inference_coverage` can return (drift-tested against its source).
COVERAGE_STATES = (
    "out_of_scope", "off", "dependency_gap", "attachment_extraction_pending",
    "cloud_extraction_pending", "held", "failed", "quality_unknown", "quality_held",
    "unacquired", "incomplete", "acquisition_incomplete", "scan_pending", "audit_pending",
    "summary_pending", "excluded", "empty", "complete")

# Factual wording only: no next-step promise that the scheduler does not guarantee for every code.
STATUS_JA = {
    "out_of_scope": "患者コンテキストの作成対象外です",
    "off": "患者コンテキストの作成は無効です",
    "dependency_gap": "変更前の根拠が不足しています",
    "attachment_extraction_pending": "添付の解析が未完了",
    "cloud_extraction_pending": "クラウド解析が未完了",
    "held": "解析を保留している資料があります",
    "failed": "解析に失敗した資料があります",
    "quality_unknown": "要約の照合結果を確認できません",
    "quality_held": "要約の照合を保留しています",
    "unacquired": "原文の取得完了を未確認",
    "incomplete": "本文が未取得・不完全な投稿があります",
    "acquisition_incomplete": "返信を含む全履歴の取得完了は未確認",
    "scan_pending": "原文の解析待ち",
    "audit_pending": "原文の根拠照合待ち",
    "summary_pending": "患者コンテキストの更新待ち",
    "excluded": "解析対象の投稿はすべて削除済みです",
    "empty": "解析対象の投稿はありません",
    "complete": "解析完了",
}

UNKNOWN_STATUS_JA = "解析状況を確認できません"

# One primary bucket per active patient, in precedence order; the sum is patients_total.
PARTITION = ("invalid", "held", "failed", "dependency_gap", "published", "in_progress", "no_record")

QUALITY_STATES = ("pending", "deferred", "held", "failed", "unavailable", "unknown", "budget", "disabled")

BASIS = "last_stored_outcome"

_QUALITY_HELD = "quality_held"


def status_text(state):
    """Japanese wording of one coverage status; an unknown value is shown, never dropped."""
    return STATUS_JA.get(state, UNKNOWN_STATUS_JA) if isinstance(state, str) else UNKNOWN_STATUS_JA


@lru_cache(maxsize=1)
def _context_codes():
    from error_codes import KNOWN_ERROR_CODES
    return frozenset(code for code in KNOWN_ERROR_CODES if code.startswith("patient_context_"))


def reason_code(value):
    """Collapse a stored failure to a registered patient-context code (legacy nightly_* mapped), else other."""
    if type(value) is not str:
        return "other"
    if value.startswith("nightly_"):
        value = "patient_context_" + value[len("nightly_"):]
    return value if value in _context_codes() else "other"


def _allowed_code(value):
    return value in (_QUALITY_HELD, "other") or reason_code(value) == value


def latest_current_pred(a="a", b="b", kinds=None):
    """Current-version row that is the newest current row of its kind, patient and source key.

    Membership in each (kind, patient, source key) group's maximum, computed
    once over the active patients' current rows. A per-candidate NOT EXISTS
    walked every newer artifact of the patient regardless of kind (and, under
    a same-kind index hint, every same-kind row), which put the bounded health
    read over its budget on large ledgers."""
    if kinds is None:
        import patient_context_refresh_state as state
        kinds = (state.SCAN,)
    key = f"CASE WHEN json_valid({b}.meta) THEN json_extract({b}.meta,'$.source_key') END"
    return (current_meta_pred(f"{a}.meta", target=CURRENT_VERSION)
            + f" AND ({a}.kind, {a}.artifact_id) IN (SELECT {b}.kind, MAX({b}.artifact_id) "
            f"FROM patients bp CROSS JOIN artifacts {b} ON {b}.project_id=bp.project_id "
            "WHERE COALESCE(bp.is_archived,0)=0 "
            f"AND {b}.kind IN ({','.join('?' for _ in kinds)}) AND "
            + current_meta_pred(f"{b}.meta", target=CURRENT_VERSION)
            + f" GROUP BY {b}.kind, {b}.project_id, {key})")


def _object(column):
    return f"CASE WHEN json_valid({column}) THEN json_type({column})='object' ELSE 0 END"


def _field(column, path, fn="json_extract"):
    return f"CASE WHEN {_object(column)} THEN {fn}({column},'$.{path}') END"


def _quality(value):
    state = value.partition(":")[0] if type(value) is str and value else None
    return None if state is None else state if state in QUALITY_STATES else "other"


# A stored chat body usable by the planner. Bind sql_trim_whitespace() for str.strip() parity.
_USABLE_BODY = "(body_state IS NULL OR body_state='full') AND typeof(body_text)='text' AND trim(body_text,?)<>''"


def _message_binding(db, pid, mid):
    """Check usability and bind the same message revision in a single read."""
    import inference_dependency_loss as dependency_loss
    from mcs_util import sql_trim_whitespace
    try:
        row = db.execute("SELECT " + dependency_loss.SOURCE_BINDING_COLUMNS
                         + " FROM messages m WHERE m.project_id=? AND m.message_id=? AND " + _USABLE_BODY,
                         (pid, mid, sql_trim_whitespace())).fetchone()
    except sqlite3.OperationalError as error:
        if not dependency_loss.retryable_batch_read_error(error):
            raise
        # Low SQLite limits or a snapshot without revisions: preserve the ordered checks.
        from patient_context_plan import source_usable
        with dependency_loss._message_snapshot(db):
            row = db.execute("SELECT body_state, body_text FROM messages WHERE project_id=? AND message_id=?",
                             (pid, mid)).fetchone()
            if row is None or not source_usable({"body_state": row[0], "body_text": row[1]}):
                return None
            return dependency_loss.source_binding(db, pid, mid)
    return dependency_loss.source_binding_from_columns(row) if row is not None else None


def _source_current(db, pid, key, binding):
    """True only when the scanned source still exists, is usable and (if bound) is the same occurrence.

    A malformed original-source key raises ValueError, which the caller counts as an unreadable row."""
    import inference_dependency_loss as dependency_loss
    from mcs_util import positive
    if isinstance(key, str):
        actual = dependency_loss.source_binding(db, pid, 0, source_key=key)
    else:
        if not positive(key):
            raise ValueError("original_source_key_invalid")
        actual = _message_binding(db, pid, key)
    if actual is None:
        return False
    # A legacy row without a stored binding keeps its stored outcome (never upgraded to healthy).
    return not isinstance(binding, str) or actual == binding


def _empty():
    return {"basis": BASIS, "patients_total": 0, "partition": dict.fromkeys(PARTITION, 0),
            "summary_failed": {"patients": 0, "codes": {}},
            "summary_held": {"patients": 0, "codes": {}},
            "summary_quality": dict.fromkeys((*QUALITY_STATES, "other"), 0),
            "scan_failed": {"patients": 0, "sources": 0, "codes": {}},
            "scan_held": {"patients": 0, "sources": 0, "codes": {}},
            "scan_quality": dict.fromkeys((*QUALITY_STATES, "other"), 0),
            "dependency_gap": {"patients": 0},
            "dependency_loss": {"patients": 0, "releasability": "unclassified"},
            "invalid_rows": 0}


def _add(block, code, *, sources=False):
    block["codes"][code] = block["codes"].get(code, 0) + 1
    if sources:
        block["sources"] += 1


def _scope_valid(value):
    """True for a stored source_scope (JSON text or its parsed array) the readers accept
    (``patient_context_refresh_sources._source_scope``)."""
    import patient_context_refresh_sources as sources
    try:
        if isinstance(value, str):
            value = json.loads(value)
        return sources._source_scope(value) is not None
    except (ValueError, TypeError, RecursionError):
        return False


# The content fields ``_state_counts`` checks, read by one multi-path extract per row: a separate
# json_extract/json_type per field parsed a large stored result again for each of them. Only a
# progress row's source_scope is checked; on other kinds the last path is one an object never has,
# so a published overview's or a scan's scope is neither extracted nor decoded.
_CONTENT_PATHS = ("'$.failure','$.held','$.quality_state','$.complete','$.audited',"
                  "CASE WHEN a.kind=? THEN '$.source_scope' ELSE '$[0]' END")


def _content_fields(text):
    """``(failure, held, quality_state, complete, audited, source_scope)`` of one content object
    (``source_scope`` is None unless it was extracted, see ``_CONTENT_PATHS``); None when the content is not a JSON object or its fields cannot be read."""
    if text is None:
        return None
    try:
        # An integer past Python's conversion limit stays a number: it must not fail the whole count.
        return json.loads(text, parse_int=lambda digits: int(digits) if len(digits) <= 4300 else float(digits))
    except (ValueError, RecursionError):
        return None


def state_counts(db):
    """Count active patients per last stored outcome; any SQL error propagates (the caller shows unknown).

    Rows are read by column name, so the connection is switched to `sqlite3.Row`
    for the call and its own row factory is restored afterwards."""
    return _read_states(db)[0]


def _publication_sources(db, ids):
    """Only classify a published overview if its stored producer binding is coherent."""
    import patient_context_artifacts
    import provider_registry

    sources = {}
    if ids:
        for artifact_id, raw in db.execute("SELECT artifact_id, meta FROM artifacts "
                                           "WHERE artifact_id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)):
            try:
                value = patient_context_artifacts.provenance(json.loads(raw))
            except (ValueError, TypeError, RecursionError):
                continue
            if value and value["backend"] in provider_registry.INFERENCE_PROVIDERS:
                sources[artifact_id] = "local" if value["backend"] == "local" else "cloud"
    return sources


def chart_state_counts(db, charts):
    """Count each identified chart once, using the same last outcomes as the per-room diagnostic.

    A chart is published only when every room is published. Unreadable, held, failed or missing
    evidence takes precedence over partial publication. Room identifiers never leave this reader.
    """
    _, outcomes, published = _read_states(db)
    counts = dict.fromkeys((*PARTITION, "partial"), 0)
    complete = []
    for projects in charts:
        states = {outcomes[pid] for pid in projects}
        if not states:
            raise ValueError("empty_chart")
        bucket = next(key for key in PARTITION if key in states)
        if bucket == "published" and len(states) > 1:
            bucket = "partial"
        counts[bucket] += 1
        if bucket == "published":
            complete.append([published[pid][0] for pid in projects])
    producers = dict.fromkeys(("local", "cloud", "mixed", "unknown"), 0)
    sources = _publication_sources(db, [item for chart in complete for item in chart])
    for chart in complete:
        kinds = {sources.get(item) for item in chart}
        producer = "unknown" if None in kinds else "mixed" if len(kinds) > 1 else kinds.pop()
        producers[producer] += 1
    return {**counts, "producers": producers}


def _read_states(db):
    previous = db.row_factory
    db.row_factory = sqlite3.Row
    try:
        return _state_counts(db)
    finally:
        db.row_factory = previous


def _state_counts(db):
    import patient_context_refresh_state as state
    import inference_dependency_loss as dependency_loss
    result = _empty()
    active = {row[0] for row in db.execute(
        "SELECT project_id FROM patients WHERE COALESCE(is_archived,0)=0")}
    result["patients_total"] = len(active)
    invalid, recorded, loss, gap = set(), set(), set(), set()
    summary_failed, summary_held, scan_failed, scan_held = set(), set(), set(), set()
    published = {}
    rows = db.execute(
        "SELECT a.project_id, a.kind, a.message_id, a.artifact_id, "
        f"CASE WHEN {_object('a.content')} THEN json_extract(a.content,{_CONTENT_PATHS}) END, "
        + _field("a.meta", "source_key") + ", " + _field("a.meta", "source_key", "json_type") + ", "
        + _field("a.meta", "source_binding") + ", " + _field("a.meta", "published", "json_type") + ", "
        + _field("a.meta", "source_scope", "json_type") + ", " + _field("a.meta", "source_scope")
        + " FROM artifacts a JOIN patients p ON p.project_id=a.project_id "
        "WHERE a.kind IN (?,?,?,?) AND COALESCE(p.is_archived,0)=0 "
        "AND (a.kind=? OR a.message_id IS NULL) "
        "AND (a.kind!=? OR COALESCE(" + _field("a.meta", "invalidated") + ",0)=0) AND "
        + latest_current_pred(kinds=(state.PROGRESS, state.SCAN, state.KIND, state.LEGACY_KIND)),
        (state.PROGRESS, state.PROGRESS, state.SCAN, state.KIND, state.LEGACY_KIND, state.SCAN, state.SCAN,
         state.PROGRESS, state.SCAN, state.KIND, state.LEGACY_KIND))
    for (pid, kind, mid, artifact_id, fields, key, key_type, binding, published_type,
         scope_type, scope) in rows:
        recorded.add(pid)
        fields = _content_fields(fields)
        if fields is not None:
            failure, held, quality, complete, audited, progress_scope = fields
        if (fields is None or not isinstance(failure, (str, type(None)))
                or not isinstance(quality, (str, type(None)))
                or not all(isinstance(value, (bool, type(None))) for value in (held, complete, audited))):
            result["invalid_rows"] += 1
            invalid.add(pid)
            continue
        if kind in (state.KIND, state.LEGACY_KIND):
            if published_type not in (None, "null", "true", "false"):
                result["invalid_rows"] += 1
                invalid.add(pid)
                continue
            if published_type == "true" and scope_type not in (None, "null") and not (
                    scope_type == "array" and _scope_valid(scope)):
                # A publication whose scope the readers reject is never published; no scope or null means the whole patient.
                result["invalid_rows"] += 1
                invalid.add(pid)
                continue
            if artifact_id > published.get(pid, (-1, False))[0]:
                published[pid] = (artifact_id, published_type == "true")
            continue
        if kind == state.PROGRESS and progress_scope is not None and not (
                isinstance(progress_scope, list) and _scope_valid(progress_scope)):
            # The progress reader rejects this scope for the patient, so the row is never in-progress work.
            result["invalid_rows"] += 1
            invalid.add(pid)
            continue
        held = held is True
        quality = _quality(quality)
        if kind == state.PROGRESS:
            if held:
                summary_held.add(pid)
                _add(result["summary_held"], reason_code(failure) if failure else _QUALITY_HELD)
            elif failure:
                summary_failed.add(pid)
                _add(result["summary_failed"], reason_code(failure))
            if quality is not None:
                result["summary_quality"][quality] += 1
            continue
        if complete is True and audited is True and not failure:
            continue
        held = held or quality == "held"
        if not (held or failure or quality):
            continue
        if key_type not in ("integer", "text"):
            if key_type is not None or mid is None:
                result["invalid_rows"] += 1
                invalid.add(pid)
                continue
            key = mid
        try:
            current = _source_current(db, pid, key, binding)
        except (ValueError, TypeError, KeyError):
            result["invalid_rows"] += 1
            invalid.add(pid)
            continue
        if not current:
            continue  # superseded by a changed, deleted or emptied source: no stored outcome applies
        if quality is not None:
            result["scan_quality"][quality] += 1
        if held:
            scan_held.add(pid)
            _add(result["scan_held"], reason_code(failure) if failure else _QUALITY_HELD, sources=True)
        elif failure:
            scan_failed.add(pid)
            _add(result["scan_failed"], reason_code(failure), sources=True)
    with_records = set()
    for pid, ok, retained in db.execute(
            "SELECT a.project_id, " + _object("a.content") + ", "
            "COALESCE(" + _field("a.content", "coverage") + ",0) IS NOT 1 "
            "AND COALESCE(" + _field("a.content", "gap") + ",0) IS NOT 1 "
            "FROM artifacts a JOIN patients p ON p.project_id=a.project_id "
            "WHERE a.kind=? AND COALESCE(p.is_archived,0)=0", (dependency_loss.KIND,)):
        with_records.add(pid)
        if not ok:
            result["invalid_rows"] += 1
            invalid.add(pid)
        elif retained:
            loss.add(pid)
    # Pending gaps come from the dependency reader itself, so a gap resolved by an
    # audited coverage row is not a problem and an unreadable proof never reads as resolved.
    for pid in sorted(with_records - invalid):
        if not dependency_loss.read(db, pid)["complete"]:
            gap.add(pid)
    result["summary_failed"]["patients"] = len(summary_failed)
    result["summary_held"]["patients"] = len(summary_held)
    result["scan_failed"]["patients"] = len(scan_failed)
    result["scan_held"]["patients"] = len(scan_held)
    result["dependency_loss"]["patients"] = len(loss)
    result["dependency_gap"]["patients"] = len(gap)
    held_patients, failed_patients = summary_held | scan_held, summary_failed | scan_failed
    outcomes = {}
    for pid in active:
        bucket = ("invalid" if pid in invalid else "held" if pid in held_patients
                  else "failed" if pid in failed_patients else "dependency_gap" if pid in gap
                  else "published" if published.get(pid, (0, False))[1]
                  else "in_progress" if pid in recorded else "no_record")
        result["partition"][bucket] += 1
        outcomes[pid] = bucket
    return result, outcomes, published


def _count(value):
    return type(value) is int and value >= 0


def _codes(value):
    if not isinstance(value, dict) or not all(isinstance(code, str) and _allowed_code(code) and _count(n)
                                              for code, n in value.items()):
        return None
    return {code: value[code] for code in sorted(value)}


def sanitize(value):
    """Rebuild a state_counts result from fixed keys and counts only; any malformed part makes it None."""
    try:
        empty = _empty()
        out = {"basis": BASIS}
        if value["basis"] != BASIS or not _count(value["patients_total"]):
            return None
        out["patients_total"] = value["patients_total"]
        out["partition"] = {key: value["partition"][key] for key in PARTITION}
        for name in ("summary_quality", "scan_quality"):
            out[name] = {key: value[name][key] for key in empty[name]}
        for name, keys in (("summary_failed", ("patients",)), ("summary_held", ("patients",)),
                           ("scan_failed", ("patients", "sources")), ("scan_held", ("patients", "sources"))):
            codes = _codes(value[name]["codes"])
            if codes is None:
                return None
            out[name] = {**{key: value[name][key] for key in keys}, "codes": codes}
        out["dependency_gap"] = {"patients": value["dependency_gap"]["patients"]}
        out["dependency_loss"] = {"patients": value["dependency_loss"]["patients"], "releasability": "unclassified"}
        out["invalid_rows"] = value["invalid_rows"]
    except (KeyError, TypeError):
        return None
    numbers = [out["patients_total"], out["invalid_rows"], out["dependency_gap"]["patients"],
               out["dependency_loss"]["patients"],
               *out["partition"].values(), *out["summary_quality"].values(), *out["scan_quality"].values(),
               *(n for name in ("summary_failed", "summary_held", "scan_failed", "scan_held")
                 for key, n in out[name].items() if key != "codes")]
    if not all(_count(n) for n in numbers) or sum(out["partition"].values()) != out["patients_total"]:
        return None
    return out


def has_problem(states):
    """Held, failed, pending dependency gaps or unreadable records make the diagnostic a warning.

    Retained loss records alone are not a problem: their releasability is unclassified."""
    partition = states["partition"]
    return bool(partition["invalid"] or partition["held"] or partition["failed"]
                or partition["dependency_gap"] or states["invalid_rows"])


# The worker's own count of pending work (``patient_context_refresh.record_status``).
WORK_COUNTS = ("initial_pending", "delta_pending", "history_pending", "audit_pending",
               "failed", "complete", "invalid")
# The worker recounts every 30 minutes; a stored count older than this is shown as stale.
WORK_COUNTS_STALE_S = 7200
# A count stamped further than this past the reader's clock is unreadable, never fresh.
_WORK_COUNTS_SKEW_S = 300


def valid_work_count_time(computed_at, now):
    """The count's start must be readable on the current clock, allowing minor skew."""
    return finite_number(computed_at) and 0 <= computed_at <= now + _WORK_COUNTS_SKEW_S


def is_empty_work_report(report, created):
    """Accept only the worker's exact zero counts during setup, including pre-migration reports."""
    stamp = report.get("computed_at")
    if type(stamp) not in (int, float) or not 0 < stamp < 1e12 or not valid_work_count_time(stamp, created):
        return False
    counts = dict.fromkeys(WORK_COUNTS, 0)
    empty = {"computed_at": stamp, "patients": 0, "counts": counts, "archived": {"patients": 0, **counts}}
    if "migration" in report:
        empty["migration"] = migration.empty_counts()
    # JSON distinguishes zero from false and 0.0, unlike Python dictionary equality.
    return json.dumps(report, sort_keys=True) == json.dumps(empty, sort_keys=True)


def _validated_work_counts(raw, now):
    """Only a readable count with a credible start time can attest to a stored update."""
    try:
        value = json.loads(raw)
        counts = {key: value["counts"][key] for key in WORK_COUNTS}
        archived = {key: value["archived"][key] for key in ("patients", *WORK_COUNTS)}
        patients, computed_at = value["patients"], value["computed_at"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None
    if (not all(_count(n) for n in (*counts.values(), *archived.values(), patients))
            or not valid_work_count_time(computed_at, now)):
        return None
    return computed_at, patients, counts, archived, migration.recorded_counts(value.get("migration"), patients)


def recorded_work_counts(db, now):
    """Read the worker's last stored work-state counts, validated to fixed keys and counts.

    ``state`` is ``missing`` (no stored row yet), ``invalid`` (bad counts or a start
    time outside the allowed range, including clock skew), ``stale`` or ``fresh``. The counts, their
    ``age_s`` and the archived block are present only for the last two, so a missing
    or unreadable count never reads as zero. Any SQL error propagates (the caller
    shows unknown)."""
    return recorded_work_count_row(db, now)[0]


def recorded_work_counts_stored_at(db, now):
    """Return the valid stored work-counts row's ``created_at`` epoch seconds, or None."""
    return recorded_work_count_row(db, now)[1]


def recorded_work_count_row(db, now):
    """Return the validated count, storage time and row id from one read across replacements."""
    import patient_context_refresh_state as state
    empty = {"computed_at": None, "age_s": None, "patients": None, "counts": None, "archived": None}
    row = db.execute("SELECT content, CASE WHEN typeof(created_at) IN ('real','integer') THEN created_at END, artifact_id "
                     "FROM artifacts WHERE kind=? AND project_id=0 AND message_id IS NULL AND "
                     + current_meta_pred("meta", target=CURRENT_VERSION) + " ORDER BY artifact_id DESC LIMIT 1",
                     (state.WORK_COUNTS,)).fetchone()
    if row is None:
        return {"state": "missing", **empty}, None, None
    validated = _validated_work_counts(row[0], now)
    if validated is None:
        return {"state": "invalid", **empty}, None, None
    computed_at, patients, counts, archived, stages = validated
    age = max(0, int(now - computed_at))
    return ({"state": "stale" if age > WORK_COUNTS_STALE_S else "fresh", "computed_at": computed_at,
             **({"migration": stages} if stages is not None else {}),
             "age_s": age, "patients": patients, "counts": counts, "archived": archived}, _stored_time(row[1]), row[2])


def _stored_time(value):
    return value if finite_number(value) and value > 0 else None


def recorded_times(db, pid):
    """One patient's last ingest and newest stored overview and publication, as epoch seconds or None.

    Read-only and from stored rows only: ``ingested`` is the newest time the collector first stored a
    post of the patient (``first_seen``; ``updated_seen`` moves on every re-observation, so it is not
    an ingest), ``generated`` the newest stored overview row (published or not) and ``published`` the
    newest one marked published. ``analysis_ingested`` is the newest ``first_seen`` of a post an
    overview can read: a full (or legacy unmarked) body that is not blank, the condition of
    ``patient_context_plan.source_usable`` and ``_source_current``; only it tells whether posts were
    stored after the newest overview, since an empty or incomplete post never changes one. Any SQL
    error propagates."""
    import patient_context_refresh_state as state
    from mcs_util import sql_trim_whitespace
    # Keep bodies out of this query. Ordering first_seen with body_text in the
    # result used to sort every post's full text just to find one timestamp.
    row = db.execute(
        f"SELECT MAX(first_seen),MAX(CASE WHEN {_USABLE_BODY} THEN first_seen END) "
        "FROM messages WHERE project_id=?", (sql_trim_whitespace(), pid)).fetchone()
    times = {"ingested": _stored_time(row[0]), "analysis_ingested": _stored_time(row[1]),
             "generated": None, "published": None}
    query = ("SELECT artifact_id,created_at," + _field("meta", "published", "json_type")
             + " FROM artifacts WHERE kind IN (?,?) AND project_id=? AND message_id IS NULL AND "
             + current_meta_pred("meta", target=CURRENT_VERSION))
    params = (state.KIND, state.LEGACY_KIND, pid)
    heads = db.execute(query + " ORDER BY artifact_id DESC LIMIT 2", params).fetchall()
    if len(heads) == 2 and all(row[2] == "false" for row in heads):
        prior = state._prior_to_candidates(db, query, params, heads[-1][0])
        if prior and prior[2] == "true":
            heads.append(prior)
    for _, created_at, published in heads:
        # A missing timestamp on the newest row is not evidence that an older
        # overview is the newest one. The reader accepts a JSON true only.
        if _stored_time(created_at) is None or published not in (None, "null", "true", "false"):
            raise ValueError("patient_context_artifact_invalid")
        if times["generated"] is None:
            times["generated"] = created_at
        if published == "true" and times["published"] is None:
            times["published"] = created_at
    return times


def pause_state(db, project_id) -> bool | None:
    """Whether the patient is paused; an unreadable control state gives no estimate.

    ``mcs_queries.paused`` reads its row by column name: a connection without ``sqlite3.Row`` rows
    raises TypeError, and a Row without the column IndexError. The care board's snapshot reader
    (``LedgerReader``) sets Row; any other reader fails closed here instead of losing the status."""
    import mcs_queries
    try:
        return mcs_queries.paused(db, project_id)
    except (sqlite3.Error, TypeError, IndexError):
        return None


def freshness(db, pid, ev, *, now):
    """One room's text-free status. A quota boundary is not an appointment or an observation."""
    import patient_context_quota

    if ev.get("project_id", pid) != pid:
        raise ValueError("patient_context_scope_changed")
    inference = ev["coverage"].get("inference") or {}
    status = inference.get("status")
    if not isinstance(status, str) or status not in COVERAGE_STATES:
        status = "unknown"
    if status == "out_of_scope":
        return {"analysis": status, "publication": "unavailable",
                "next_generation": {"state": "stopped", "at": None}, "records_known": False,
                "new_input": None, "ingested": None, "generated": None, "published": None}
    if status == "off":
        upcoming = {"state": "stopped", "at": None}
    elif (paused := pause_state(db, pid)) is not False:
        upcoming = {"state": "paused" if paused else "unknown", "at": None}
    else:
        upcoming = patient_context_quota.next_generation(db, pid, now=now)
    try:
        times = recorded_times(db, pid)
    except (sqlite3.Error, ValueError):
        times = None
    after = None if times is None else times["analysis_ingested"] is not None and (
        times["generated"] is None or times["analysis_ingested"] > times["generated"])
    summary = inference.get("summary")
    publication = "unknown"
    if isinstance(summary, dict) and summary.get("current") is True and type(summary.get("published")) is bool:
        publication = "published" if summary["published"] else "unpublished"
    wait = inference.get("edit_wait")
    detail = {}
    if (status == "summary_pending" and upcoming["state"] == "open" and isinstance(wait, dict)
            and _stored_time(wait.get("last_edit_at")) and _stored_time(wait.get("edit_review_at"))
            and wait["last_edit_at"] <= now < wait["edit_review_at"] <= wait["last_edit_at"] + 60):
        detail["edit_wait"] = {key: wait[key] for key in ("last_edit_at", "edit_review_at")}
    return {**detail, "analysis": status, "publication": publication, "next_generation": upcoming, "records_known": times is not None,
            "new_input": after, **{key: (times or {}).get(key) for key in ("ingested", "generated", "published")}}


# The scan bookmarks of the two worker role families (patient_context_refresh_selection._scan_key).
_SCAN_BOOKMARKS = ("patient_scan", "patient_scan_local")


def _fair_ahead(db, bookmark, pid):
    """Active patients the fair turn visits before ``pid`` from ``bookmark`` (its walk is by project ID)."""
    after, upper = bookmark["fair_after"], bookmark["fair_upper"]

    def active(low, high):  # active patients with low < project_id <= high
        return db.execute("SELECT COUNT(*) FROM patients WHERE project_id>? AND project_id<=? "
                          "AND COALESCE(is_archived,0)=0", (low, high)).fetchone()[0]
    if upper is not None and after < pid <= upper:
        return active(after, pid - 1)
    # The walk ends its open cycle, if one is open, then starts again from the first patient.
    return (active(after, upper) if upper is not None else 0) + active(0, pid - 1)


def queue_position(db, pid):
    """At most how many active patients the fair turn reaches before this one, from the stored bookmarks.

    ``{"state": "known", "ahead_max": n}`` or ``{"state": "unknown", "ahead_max": None}``. Read-only:
    each worker role family's bookmark (turn/fair_after/fair_upper, patient_context_schedule) is only
    read, never moved. A patient is served by one family, which this read cannot tell, so the larger
    of the families' counts is given; every active patient the walk reaches first is counted, so it
    is an upper bound of the patients that can progress before it. It is the fair turn's order only:
    the activity turns may reach the patient sooner, so it is an order, not a time. A family without a
    stored bookmark walks from its default (the first patient), so it is always counted too. Unknown
    when the patient is not active or a stored bookmark cannot be read."""
    import patient_context_refresh_state as state
    import patient_context_schedule as schedule
    from mcs_util import strict_json
    unknown = {"state": "unknown", "ahead_max": None}
    try:
        if type(pid) is not int or not 0 < pid < 2**63 or db.execute(
                "SELECT 1 FROM patients WHERE project_id=? AND COALESCE(is_archived,0)=0", (pid,)).fetchone() is None:
            return unknown
        row = state._latest_row(db, state.PROGRESS, 0)
        content = {} if row is None else strict_json(row[0])
        if not isinstance(content, dict):
            return unknown
        # None (not stored) is the default bookmark: an upper bound must count that family's walk too.
        ahead = max(_fair_ahead(db, schedule._bookmark(content.get(key)), pid) for key in _SCAN_BOOKMARKS)
    except (sqlite3.Error, ValueError, TypeError, RecursionError):
        return unknown
    return {"state": "known", "ahead_max": ahead}
