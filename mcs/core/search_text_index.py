"""Narrow the cross-patient post search with an optional trigram index inside the published snapshot.

The index only proposes a superset of the posts that can match. ``local_chat_view._search_all``
still decides every match on the original text, and scans as before whenever ``candidate_ids``
answers None. The original ledger never has these tables: each publication builds them again.
"""
from functools import lru_cache
import hashlib
import re
import sqlite3
from time import monotonic
import unicodedata

from care_search import body_key
from patient_name_search import patient_name_key
from snapshot_access import snapshot_meta, table_exists

# The rows the cross-patient search reads (alias ``m``). Building and reading share one condition.
SEARCHABLE_POST_SQL = "m.body_state = 'full' AND m.body_text IS NOT NULL AND m.body_text != ''"

# Raise when the tables, the tokenizer or the text given to it changes.
_FORMAT = 1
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
# and no rows. Post IDs are positive and no safe run holds these letters, so no search meets them.
_SENTINEL = "\x01\x02\x03"
_SENTINEL_IDS = (-1, -2)
_FOLD_PROBE = "ＡＢｃ　１２ ﾊﾞｲﾀﾙ ｶﾞ が ㍉ ① ẞ ß İ ﬁ Å 각 ㎎／ｄＬ〜～ー−"


class _BuildStopped(Exception):
    pass


@lru_cache(maxsize=1)
def _fold_id():
    """Identify the comparison key, so that a changed fold or Unicode version never reads an old index."""
    parts = (unicodedata.unidata_version, body_key(_FOLD_PROBE), patient_name_key(_FOLD_PROBE))
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _build_deadline(dst, deadline):
    """Leave the verification and publication of the snapshot their whole time."""
    from snapshots import snapshot_work_deadline
    limit = monotonic() + BUILD_LIMIT_S
    if deadline is None:
        return limit
    return min(limit, snapshot_work_deadline(deadline, dst.execute("PRAGMA database_list").fetchone()[2]))


def build(dst: sqlite3.Connection, deadline: float | None) -> bool:
    """Index the searchable posts of an unpublished snapshot copy in one transaction.

    An error or the time limit leaves the copy without a usable index. The marker row is written
    last and names the generation it belongs to."""
    stop = _build_deadline(dst, deadline)

    def check_time():
        if monotonic() >= stop:
            raise _BuildStopped

    dst.execute("BEGIN")
    try:
        for table in _TABLES:
            dst.execute(f"DROP TABLE IF EXISTS {table}")
        if dst.execute("SELECT count(*) FROM messages").fetchone()[0] < MIN_POSTS:
            dst.commit()
            return False
        check_time()
        # Exact code points, no positions and no stored text: a match only means "may contain".
        dst.execute("CREATE VIRTUAL TABLE search_text_fts USING fts5("
                    "body_key, tokenize='trigram case_sensitive 1', content='', detail=none, columnsize=0)")
        dst.execute("CREATE TABLE search_name_keys(name_key TEXT PRIMARY KEY) WITHOUT ROWID")
        dst.execute("CREATE TABLE search_text_index(singleton INTEGER PRIMARY KEY CHECK(singleton=1),"
                    "format INTEGER NOT NULL,fold TEXT NOT NULL,generation_id TEXT NOT NULL)")
        add_entry = "INSERT INTO search_text_fts(rowid,body_key) VALUES(?,?)"
        dst.execute(add_entry, (_SENTINEL_IDS[0], _SENTINEL))
        names = {row[0] for row in dst.execute("SELECT patient_name FROM patients")}
        posts = dst.execute("SELECT m.message_id, m.sender_name, m.body_text FROM messages m "
                            f"WHERE {SEARCHABLE_POST_SQL} ORDER BY m.message_id")
        try:
            while rows := posts.fetchmany(_BATCH):
                check_time()
                names.update(row[1] for row in rows)
                # The tokenizer may stop at NUL. No safe run crosses one, so a space keeps the rest.
                dst.executemany(add_entry, [(row[0], body_key(row[2]).replace("\0", " ")) for row in rows])
        finally:
            posts.close()
        dst.execute(add_entry, (_SENTINEL_IDS[1], _SENTINEL))
        dst.executemany("INSERT OR IGNORE INTO search_name_keys(name_key) VALUES(?)",
                        [(patient_name_key(name),) for name in names if isinstance(name, str) and name])
        dst.execute("INSERT INTO search_text_index(singleton,format,fold,generation_id) VALUES(1,?,?,?)",
                    (_FORMAT, _fold_id(), snapshot_meta(dst)["generation_id"]))
        check_time()
        dst.commit()
        return True
    except _BuildStopped:
        dst.rollback()
        return False
    except BaseException:
        dst.rollback()
        raise


def _trigrams(run, limit):
    """At most ``limit`` distinct windows, spread over the run. Fewer only widen the superset."""
    windows = list(dict.fromkeys(run[i:i + 3] for i in range(len(run) - 2)))
    if len(windows) <= limit:
        return windows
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


def candidate_ids(db, terms, *, names=False):
    """IDs of all posts that can match every term, or None when the caller must scan.

    ``names`` is for a search where a patient or sender name can satisfy a term by itself: a term
    found in any such name says nothing about the post text and is not used."""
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
            runs = [(run, term) for run, term in runs if db.execute(
                "SELECT 1 FROM search_name_keys WHERE instr(name_key,?) LIMIT 1",
                (patient_name_key(term),)).fetchone() is None]
            if not runs:
                return None
        if sorted(_matching(db, [_SENTINEL], 3)) != sorted(_SENTINEL_IDS):
            return None
        windows = dict.fromkeys(w for run, _ in runs for w in _trigrams(run, MAX_TRIGRAMS // len(runs)))
        found = _matching(db, windows, MAX_CANDIDATES + 1)
    except sqlite3.Error:
        return None
    return None if len(found) > MAX_CANDIDATES else found
