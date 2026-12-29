"""Narrow the cross-patient post search with an optional trigram index inside the published snapshot.

The index only proposes a superset of the posts that can match. ``local_chat_view._search_all``
still decides every match on the original text, and scans as before whenever ``candidate_ids``
answers None. The original ledger never has these tables: each publication builds them again.
"""
from contextlib import suppress
from functools import lru_cache
import hashlib
import json
import math
import re
import sqlite3
from time import monotonic
import unicodedata

from care_search import body_key
from patient_name_search import patient_name_key
from snapshot_access import snapshot_meta, table_exists

# The rows the cross-patient search reads (alias ``m``). Building and reading share one condition.
SEARCHABLE_POST_SQL = "m.body_state = 'full' AND m.body_text IS NOT NULL AND m.body_text != ''"
# An empty full body has been read. A NULL body or an unknown state leaves a gap.
UNAVAILABLE_BODY_SQL = "body_state IS NOT 'deleted' AND (body_state IS NOT 'full' OR body_text IS NULL)"

# Raise when the tables, the tokenizer or the text given to it changes.
_FORMAT = 2
_TABLES = ("search_text_fts", "search_name_keys", "search_text_index")
# A scan of fewer posts ends in tens of milliseconds, so small ledgers publish without an index.
MIN_POSTS = 10_000
# Optional work must not use up the copy window: a slow build is dropped and the snapshot still publishes.
BUILD_LIMIT_S = 30.0
_BATCH = 500

# More candidates than this and the scan answers instead. The newest-first scan stops at its page
# limit, so the more posts match, the cheaper it is compared with reading and sorting candidates.
MAX_CANDIDATES = 2000
# SQLite cannot be interrupted inside one MATCH step, and its cost grows with the number of trigrams.
MAX_TRIGRAMS = 16
MAX_TERMS = 8
# Letters that no fold joins, splits or drops: ASCII letters and digits, kana, ー, 々 and basic kanji.
_SAFE_RUN = re.compile("[0-9a-zぁ-ゖァ-ヺー々\u3400-\u4dbf\u4e00-\u9fff]{3,}")
# Entries every sound index answers, written first and last. A damaged FTS5 index can report no error
# and no rows. The pair catches wholesale loss and damage near the ends of the index; it cannot prove
# every internal leaf is intact. Post IDs are positive and no safe run holds these letters.
_SENTINEL = "\x01\x02\x03"
_SENTINEL_IDS = (-1, -2)
_FOLD_PROBE = "ＡＢｃ　１２ ﾊﾞｲﾀﾙ ｶﾞ が ㍉ ① ẞ ß İ ﬁ Å 각 ㎎／ｄＬ〜～ー−"
_BUILD_STATES = {"built", "skipped_small", "skipped_window", "stopped", "failed"}


class _BuildStopped(Exception):
    pass


@lru_cache(maxsize=1)
def _fold_id():
    """Identify the comparison key, so that a changed fold or Unicode version never reads an old index."""
    parts = (unicodedata.unidata_version, body_key(_FOLD_PROBE), patient_name_key(_FOLD_PROBE))
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _build_stop(dst, deadline, limit):
    """Latest time the build may still run: its own limit, or earlier so that the copy at its present
    size keeps the whole verification and publication time. The verification budget grows with the
    index, and the file on disk does not show pages still in the WAL or the open transaction."""
    if deadline is None:
        return limit
    from snapshots import SNAPSHOT_WORK_TAIL_S, verify_timeout_for_size
    size = dst.execute("PRAGMA page_count").fetchone()[0] * dst.execute("PRAGMA page_size").fetchone()[0]
    return min(limit, deadline - verify_timeout_for_size(size) - SNAPSHOT_WORK_TAIL_S)


def _insert_state(dst, state, generation_id, started, *, marker_format=0, fold=""):
    """Write one bounded build outcome. format 0 is never a usable index marker."""
    dst.execute("DROP TABLE IF EXISTS search_text_index")
    dst.execute("CREATE TABLE search_text_index(singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                "format INTEGER NOT NULL,fold TEXT NOT NULL,generation_id TEXT NOT NULL,"
                "state TEXT NOT NULL,elapsed_s REAL)")
    dst.execute("INSERT INTO search_text_index(singleton,format,fold,generation_id,state,elapsed_s) "
                "VALUES(1,?,?,?,?,?)",
                (marker_format, fold, generation_id, state, round(monotonic() - started, 3)))


def _record_state(dst, state, generation_id, started):
    """Best-effort outcome recording: it must never replace the build's own result."""
    with suppress(BaseException):
        with dst:
            _insert_state(dst, state, generation_id, started)


def build_state(db: sqlite3.Connection) -> dict:
    """The bounded outcome recorded in a published snapshot, for publication timing only."""
    if not table_exists(db, "search_text_index"):
        return {"state": "absent"}
    try:
        row = db.execute(
            "SELECT state,elapsed_s FROM search_text_index WHERE singleton=1").fetchone()
    except sqlite3.Error:
        return {"state": "unreadable"}
    if row is None or row[0] not in _BUILD_STATES:
        return {"state": "absent"}
    found = {"state": row[0]}
    if type(row[1]) in (int, float) and math.isfinite(row[1]) and row[1] >= 0:
        found["elapsed_s"] = round(row[1], 3)
    return found


def build(dst: sqlite3.Connection, deadline: float | None) -> bool:
    """Index the searchable posts of an unpublished snapshot copy in one transaction.

    An error or the time limit leaves the copy without a usable index. The marker row is written
    last and names the generation it belongs to. Non-built markers use format 0 and only record why."""
    started = monotonic()
    limit = started + BUILD_LIMIT_S
    try:
        generation_id = snapshot_meta(dst)["generation_id"]
    except BaseException:
        _record_state(dst, "failed", "", started)
        raise
    if not isinstance(generation_id, str) or not generation_id:
        _record_state(dst, "failed", "", started)
        raise sqlite3.DatabaseError("snapshot_generation")
    if monotonic() >= _build_stop(dst, deadline, limit):
        _record_state(dst, "skipped_window", generation_id, started)
        return False

    def check_time():
        if monotonic() >= _build_stop(dst, deadline, limit):
            raise _BuildStopped

    outcome = None
    recorded = False
    dst.execute("BEGIN")
    try:
        for table in _TABLES:
            dst.execute(f"DROP TABLE IF EXISTS {table}")
        if dst.execute("SELECT count(*) FROM messages").fetchone()[0] < MIN_POSTS:
            _insert_state(dst, "skipped_small", generation_id, started)
            dst.commit()
            outcome, recorded = "skipped_small", True
            return False
        check_time()
        # Exact code points, no positions and no stored text: a match only means "may contain".
        dst.execute("CREATE VIRTUAL TABLE search_text_fts USING fts5("
                    "body_key, tokenize='trigram case_sensitive 1', content='', detail=none, columnsize=0)")
        dst.execute("CREATE TABLE search_name_keys(project_id INTEGER NOT NULL,name_key TEXT NOT NULL,"
                    "PRIMARY KEY(project_id,name_key)) WITHOUT ROWID")
        add_entry = "INSERT INTO search_text_fts(rowid,body_key) VALUES(?,?)"
        dst.execute(add_entry, (_SENTINEL_IDS[0], _SENTINEL))
        names = {(row[0], row[1]) for row in dst.execute("SELECT project_id,patient_name FROM patients")
                 if type(row[0]) is int and row[0] > 0 and isinstance(row[1], str) and row[1]}
        posts = dst.execute("SELECT m.message_id, m.project_id, m.sender_name, m.body_text FROM messages m "
                            f"WHERE {SEARCHABLE_POST_SQL} ORDER BY m.message_id")
        try:
            while rows := posts.fetchmany(_BATCH):
                check_time()
                names.update((row[1], row[2]) for row in rows
                             if type(row[1]) is int and row[1] > 0 and isinstance(row[2], str) and row[2])
                # The tokenizer may stop at NUL. No safe run crosses one, so a space keeps the rest.
                dst.executemany(add_entry, [(row[0], body_key(row[3]).replace("\0", " ")) for row in rows])
        finally:
            posts.close()
        dst.execute(add_entry, (_SENTINEL_IDS[1], _SENTINEL))
        keyed = set()
        for project_id, name in names:
            key = patient_name_key(name)
            if key:
                keyed.add((project_id, key))
        dst.executemany("INSERT OR IGNORE INTO search_name_keys(project_id,name_key) VALUES(?,?)", sorted(keyed))
        check_time()
        # The coverage count runs even for a search that found no matching posts.
        dst.execute("CREATE INDEX IF NOT EXISTS search_unavailable_body ON messages(project_id) "
                    f"WHERE {UNAVAILABLE_BODY_SQL}")
        _insert_state(dst, "built", generation_id, started, marker_format=_FORMAT, fold=_fold_id())
        check_time()
        dst.commit()
        outcome, recorded = "built", True
        return True
    except _BuildStopped:
        dst.rollback()
        outcome = "stopped"
        return False
    except BaseException:
        dst.rollback()
        outcome = "failed"
        raise
    finally:
        if outcome in _BUILD_STATES - {"built"} and not recorded:
            _record_state(dst, outcome, generation_id, started)


def _trigrams(run, limit):
    """At most ``limit`` distinct windows, spread over the run. Fewer only widen the superset."""
    if limit < 1:
        return []
    windows = list(dict.fromkeys(run[i:i + 3] for i in range(len(run) - 2)))
    if len(windows) <= limit or limit == 1:
        return windows[:limit]
    return [windows[i * (len(windows) - 1) // (limit - 1)] for i in range(limit)]


def _required_runs(terms):
    """(longest safe run, term) for each term the index can check, longest first."""
    runs = []
    for term in terms:
        found = [] if "\0" in term else _SAFE_RUN.findall(term)
        if found:
            runs.append((max(found, key=len), term))
    runs.sort(key=lambda item: len(item[0]), reverse=True)
    return runs[:MAX_TERMS]


def _matching(db, windows, limit):
    """Post IDs holding all windows. Each is one quoted token: detail=none has no phrases."""
    return [row[0] for row in db.execute(
        "SELECT rowid FROM search_text_fts WHERE search_text_fts MATCH ? LIMIT ?",
        (" AND ".join(f'"{window}"' for window in windows), limit))]


def _name_has_term(db, key, scope):
    """Whether any patient or sender name visible in ``scope`` contains the folded term."""
    if scope is None:
        return db.execute(
            "SELECT 1 FROM search_name_keys WHERE instr(name_key,?) LIMIT 1", (key,)).fetchone() is not None
    try:
        ids = list(scope)
    except TypeError:
        return True                     # fail toward the scan for a malformed internal scope
    if not all(type(project_id) is int and project_id > 0 for project_id in ids):
        return True
    return db.execute(
        "SELECT 1 FROM search_name_keys WHERE instr(name_key,?) "
        "AND project_id IN (SELECT value FROM json_each(?)) LIMIT 1",
        (key, json.dumps(ids))).fetchone() is not None


def candidate_ids(db, terms, *, names=False, name_scope=None):
    """IDs of all posts that can match every term, or None when the caller must scan.

    ``names`` is for a search where a patient or sender name can satisfy a term by itself: a term
    found in a visible such name says nothing about the post text and is not used. ``name_scope``
    is the authorized project set; None means the whole snapshot is visible."""
    runs = _required_runs(terms)
    if not runs:
        return None
    try:
        if not table_exists(db, "search_text_index"):
            return None
        marker = db.execute("SELECT format,fold,generation_id FROM search_text_index WHERE singleton=1").fetchone()
        meta = snapshot_meta(db)
        if (marker is None or not meta["published"]
                or tuple(marker) != (_FORMAT, _fold_id(), meta["generation_id"])):
            return None
        if names:
            runs = [(run, term) for run, term in runs
                    if not _name_has_term(db, patient_name_key(term), name_scope)]
            if not runs:
                return None
        if sorted(_matching(db, [_SENTINEL], 3)) != sorted(_SENTINEL_IDS):
            return None
        windows = dict.fromkeys(w for run, _ in runs for w in _trigrams(run, MAX_TRIGRAMS // len(runs)))
        if not windows:
            return None
        found = _matching(db, windows, MAX_CANDIDATES + 1)
    except sqlite3.Error:
        return None
    return None if len(found) > MAX_CANDIDATES else found
