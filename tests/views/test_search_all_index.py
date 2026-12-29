"""The snapshot's optional trigram index changes the cost of a cross-patient search, never its answer.

The comparison and cost tests do not import the index module: the comparison also holds on code without
an index, and the cost test fails there on its budget."""
import json
import random
import shutil
import sqlite3
from contextlib import closing
from time import monotonic

import pytest

import attachment_ocr
import care_search
import ledger
import local_chat_view
import snapshots
import sql_deadline
from mcs_view import View
from test_search_all_ocr import _artifact_content

INDEX_TABLES = ("search_text_fts", "search_name_keys", "search_text_index")
POSTS = 10_400
RARE = "希少語ゾルピデム"
EDGE_BODIES = (
    f"{RARE}を減量", f"{RARE} 山田さくらへ連絡", "希少 語ゾル\nピデムを改行で分割", "ﾊﾞｲﾀﾙ測定済み", "ハ\u3099イタル測定済み",
    "かか\u3099み込みの姿勢", "\u1112\u1161\u11ab글 합성", "👨\u200d👩\u200d👧家族と面談🙂🙂🙂", '"引用" AND "句" OR NOT NEAR(語 句)',
    "a*b^c {x}: -y +z", "前半の語\0後半の語句", "ＡＢＣ１２３　全角", "İstanbul ﬁle ẞtraße ㍉ ①②③", "SpO2-96% 7-3-1", "％％％ーーー〜〜〜",
    "合成職員三と相談", "々々々 𠮷野家 \U00020bb7\U00020bb7\U00020bb7",
)
QUERIES = (
    RARE, f"{RARE} 減量", f"減量 {RARE}", "体温", "体温 希少語", "体温と服薬の記録", "合成投稿7-3", "山田さくら", "やまださくら",
    f"山田さくら {RARE}", "合成職員三", f"合成職員三 {RARE}", "職員三 体温", "ﾊﾞｲﾀﾙ測定", "バイタル測定", "ハ\u3099イタル", "\u3099イタル測定",
    "かがみ込み", "한글합성", "🙂🙂🙂", "👨\u200d👩\u200d👧", "家族と面談🙂", '"引用"', '"引用" AND', "OR NOT NEAR(語", "near(語句)", "a*b^c", "{x}:-y",
    "後半の語句", "半の語\0後半", "語\0後半の語句 希少語", "abc123全角", "ISTANBUL", "i\u0307stanbul", "file", "strasse", "ミリ123", "spo2-96%",
    "7-3-1", "%%%ーーー", "ーーー", "々々々", "𠮷野家", "同時刻の投稿", "時刻なしの投稿", "未取得の断片", "閲覧終了の部屋", "どこにもない語句",
    "OCRだけの語句", f"{RARE}を減量" + "と経過の確認" * 30,
)


def _populate(path):
    store = ledger.Ledger(str(path))
    try:
        rows = []

        def post(body, *, pid=None, sender="合成職員一", at=True, state="full"):
            mid = len(rows) + 1
            stamp = 1_700_000_000 + mid * 60 if at is True else at
            rows.append((mid, pid or 1 + mid % 40, sender, stamp, body, state, f"{mid:064x}"))

        for i in range(POSTS):
            post(f"合成投稿{i % 97}-{i}。体温と服薬の記録。", sender="合成職員" + "一二三"[i % 3] if i % 50 else None)
        for body in EDGE_BODIES:
            for pid in (2, 3, 30):
                post(body, pid=pid)
        for i in range(8):
            post(f"同時刻の投稿{i}", at=1_700_000_000)
            post(f"時刻なしの投稿{i}", at=None)
        post("未取得の断片", pid=2, state="snippet")
        post("", pid=2, state="full")
        post(None, pid=5, state="full")
        post(None, pid=5, state="deleted")
        post("状態不明", pid=30, state=None)
        post(None, pid=40, state="snippet")
        post(f"閲覧終了の部屋 {RARE}", pid=40)
        with store.db:
            store.db.executemany(
                "INSERT INTO patients(project_id,project_type,patient_name,fetch_state,is_archived,created_at) "
                "VALUES(?,'medical',?,'complete',?,0)",
                [(pid, "山田 サクラ" if pid == 5 else f"合成 患者{pid:04d}", int(pid == 40)) for pid in range(1, 41)])
            store.db.executemany(
                "INSERT INTO messages(message_id,project_id,sender_name,posted_at_ts,body_text,body_state,"
                "content_hash,first_seen,updated_seen) VALUES(?,?,?,?,?,?,?,0,0)", rows)
            store.db.execute(
                "INSERT INTO attachments(attachment_id,message_id,file_id,name,bytes,sha256,state,created_at) "
                "VALUES(11,10,'f','合成.pdf',1000,?,'downloaded',0)", ("a" * 64,))
            store.db.execute(
                "INSERT INTO artifacts(kind,project_id,message_id,content,model,meta,created_at) VALUES(?,?,10,?,'',?,0)",
                (attachment_ocr.KIND, rows[9][1], _artifact_content("合成 OCRだけの語句のページ"), '{"attachment_id": 11}'))
    finally:
        store.close()


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    """(source ledger, snapshot from the real publication child processes)."""
    root = tmp_path_factory.mktemp("search-index")
    source = root / "source.db"
    _populate(source)
    snapshot = snapshots.publish_snapshot(str(source), str(root / "public"))
    assert snapshot, snapshots.last_failure()
    return source, snapshot


@pytest.fixture(autouse=True)
def unhurried_search(monkeypatch):
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({"attachment_ocr": {"enabled": True}}, "synthetic"))
    monkeypatch.setattr(attachment_ocr, "config_error", lambda _cfg: None)
    monkeypatch.setattr(local_chat_view, "SEARCH_ALL_SECONDS", 600)
    monkeypatch.setattr(local_chat_view, "SEARCH_ALL_COVERAGE_SECONDS", 600)


def _tampered(snapshot, path, script):
    shutil.copyfile(snapshot, path)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(script)
    return path


def _without_index(snapshot, path):
    return _tampered(snapshot, path, "DROP INDEX IF EXISTS search_unavailable_body;" +
                     "".join(f"DROP TABLE IF EXISTS {table};" for table in INDEX_TABLES))


def _answers(path, queries=QUERIES, scopes=(None, frozenset({2, 5, 30, 40}), frozenset()), limits=(2, 50)):
    """Every response of one snapshot: newest-first by query, scope and page size, and ranked."""
    answers = {}
    with closing(View(path)) as view:
        for query in queries:
            for scope in scopes:
                for limit in limits:
                    found = local_chat_view.search_all(view, scope, query, limit=limit)
                    answers[query, scope, limit] = json.dumps(found, ensure_ascii=False)
                try:
                    ranked = care_search.Results(query, group="chat", limit=limits[-1])
                except ValueError as error:      # the ranked search refuses NUL
                    answers[query, scope, "ranked"] = str(error)
                    continue
                found = local_chat_view.search_all(view, scope, query, ranked=ranked)
                answers[query, scope, "ranked"] = json.dumps([found, ranked.response()], ensure_ascii=False)
    return answers


def test_search_answers_do_not_depend_on_the_index(published, tmp_path):
    plain = _without_index(published[1], tmp_path / "plain.db")
    with_index, without = _answers(published[1]), _answers(plain)
    assert [key for key in without if with_index[key] != without[key]] == []
    # The corpus really exercises the paths it names.
    assert '"items": []' not in without["OCRだけの語句", None, 50]
    assert '"items": []' not in without["後半の語句", None, 50]
    assert '"truncated": true' in without["同時刻の投稿", None, 2]


def test_coverage_only_counts_unavailable_bodies_in_visible_rooms(published):
    with closing(View(published[1])) as view:
        for scope, count in ((None, 3), ({2, 40}, 1), ({5, 30}, 2), ({40}, 0), (set(), 0)):
            result = local_chat_view.search_all(view, scope, "どこにもない語句")
            assert result["coverage"]["body_unavailable"] == count


def test_a_rare_word_reads_only_a_few_posts(published, monkeypatch):
    """Work, not time: the scan folds every post and takes over 100,000 SQLite steps here."""
    folded, steps = [], []
    fold = care_search.search_fold
    monkeypatch.setattr(care_search, "search_fold", lambda text: folded.append(1) or fold(text))
    # search_all installs its own progress handler, so the steps are counted inside it.
    monkeypatch.setattr(sql_deadline, "stop_at", lambda db, *_a, **_k: db.set_progress_handler(
        lambda: steps.append(1) and None, 100))
    with closing(View(published[1])) as view:
        for ranked in (None, care_search.Results(RARE, group="chat", limit=50)):
            folded.clear()
            steps.clear()
            answer = local_chat_view.search_all(view, None, RARE, ranked=ranked)
            assert answer["coverage"]["body_unavailable"] == 3
            assert len(folded) < 200
            assert len(steps) * 100 < 20_000


def test_the_original_ledger_gets_no_index(published):
    query = "SELECT count(*) FROM sqlite_master WHERE name LIKE 'search\\_%' ESCAPE '\\'"
    with closing(sqlite3.connect(published[0])) as source, closing(sqlite3.connect(published[1])) as snapshot:
        assert source.execute(query).fetchone()[0] == 0
        assert snapshot.execute(query).fetchone()[0] >= 3


def _candidates(path, terms, **options):
    import search_text_index
    with closing(sqlite3.connect(path)) as db:
        return search_text_index.candidate_ids(db, terms, **options)


def test_candidates_hold_every_post_that_contains_the_terms(published):
    """Random pieces of real bodies, including pieces cut inside emoji, marks and symbols."""
    import search_text_index
    rng = random.Random(20261226)
    with closing(sqlite3.connect(published[1])) as db:
        posts = {mid: care_search.body_key(body) for mid, body in db.execute(
            f"SELECT message_id, body_text FROM messages m WHERE {search_text_index.SEARCHABLE_POST_SQL}")}
        keys = [care_search.body_key(body) for body in EDGE_BODIES]
        used = 0
        for _ in range(400):
            terms = []
            for key in rng.choices(keys, k=rng.randint(1, 2)):
                start = rng.randrange(len(key))
                terms.append(key[start:start + rng.randint(1, 12)])
            found = search_text_index.candidate_ids(db, terms)
            if found is not None:
                used += 1
                assert {mid for mid, key in posts.items() if all(t in key for t in terms)} <= set(found), terms
    assert used > 50


def test_terms_the_index_cannot_check_are_scanned(published):
    snapshot = published[1]
    assert _candidates(snapshot, [RARE])
    for term in ("体温", "🙂🙂🙂", '"引用"', "a*b^c", "%%%", "\u3099イタ", "後半の語句\0"):
        assert _candidates(snapshot, [term]) is None, term
    # A usable word still narrows beside an unusable one.
    assert _candidates(snapshot, ["体温", "どこにもない語句"]) == []


def test_a_word_a_name_can_satisfy_never_narrows_the_ranked_search(published):
    snapshot = published[1]
    assert _candidates(snapshot, ["山田さくら"]) is not None
    assert _candidates(snapshot, ["山田さくら"], names=True) is None      # written サクラ in the patient list
    assert _candidates(snapshot, ["職員三と相談"], names=True) is not None
    assert _candidates(snapshot, ["合成職員三"], names=True) is None
    assert _candidates(snapshot, ["合成職員三", RARE], names=True) == _candidates(snapshot, [RARE])


def test_name_lookup_is_limited_to_the_authorized_scope(published):
    snapshot = published[1]
    # Patient 6 is named 患者0006 in the published snapshot, but no post body holds that term.
    assert _candidates(snapshot, ["患者0006"], names=True) is None
    assert _candidates(snapshot, ["患者0006"], names=True, name_scope={6}) is None
    assert _candidates(snapshot, ["患者0006"], names=True, name_scope={2, 3}) == []
    # A visible sender name still disables narrowing; a name outside the scope does not.
    assert _candidates(snapshot, ["合成職員三"], names=True, name_scope={1, 2}) is None
    assert _candidates(snapshot, ["合成職員三"], names=True, name_scope=set()) is not None


@pytest.mark.parametrize("script", [
    "".join(f"DROP TABLE {table};" for table in INDEX_TABLES),
    "DROP TABLE search_text_fts;",
    "DELETE FROM search_text_index;",
    "UPDATE search_text_index SET generation_id='other';",
    "UPDATE snapshot_meta SET generation_id='newer';",
    "UPDATE search_text_index SET fold='other';",
    "UPDATE search_text_index SET format=format+1;",
    "UPDATE search_text_fts_data SET block=x'00';",
    "UPDATE search_text_fts_data SET block=x'00' WHERE id=10;",
    "UPDATE search_text_fts_data SET block=x'00' WHERE id>10;",
    "DELETE FROM search_text_fts_data;",
], ids=["absent", "no-fts", "no-marker", "generation", "restored", "fold", "format", "corrupt", "corrupt-root", "corrupt-pages", "emptied"])
def test_an_unusable_index_falls_back_to_the_scan(published, tmp_path, script):
    broken = _tampered(published[1], tmp_path / "broken.db", script)
    assert _candidates(broken, [RARE]) is None
    plain = _tampered(_without_index(published[1], tmp_path / "plain.db"), tmp_path / "same.db",
                      script if "snapshot_meta" in script else "")
    few = {"queries": (RARE, f"山田さくら {RARE}"), "scopes": (None,), "limits": (2,)}
    assert _answers(broken, **few) == _answers(plain, **few)


def test_missing_name_keys_scan_only_the_ranked_search(published, tmp_path):
    broken = _tampered(published[1], tmp_path / "broken.db", "DROP TABLE search_name_keys;")
    assert _candidates(broken, [RARE]) is not None
    assert _candidates(broken, [RARE], names=True) is None


def test_too_many_candidates_are_scanned(published, monkeypatch):
    import search_text_index
    found = _candidates(published[1], [RARE])
    monkeypatch.setattr(search_text_index, "MAX_CANDIDATES", len(found))
    assert _candidates(published[1], [RARE]) == found
    monkeypatch.setattr(search_text_index, "MAX_CANDIDATES", len(found) - 1)
    assert _candidates(published[1], [RARE]) is None
    assert _candidates(published[1], ["体温と服薬の記録"]) is None


def test_one_search_asks_for_a_bounded_number_of_trigrams():
    import search_text_index
    run = "".join(chr(0x4e00 + i) for i in range(400))
    windows = search_text_index._trigrams(run, search_text_index.MAX_TRIGRAMS)
    assert len(windows) == search_text_index.MAX_TRIGRAMS
    assert all(window in run for window in windows)
    assert windows[0] == run[:3] and windows[-1] == run[-3:]
    assert len(search_text_index._trigrams(run, 1)) == 1
    assert search_text_index._trigrams(run, 0) == []
    assert len(search_text_index._required_runs([run[i:i + 3] for i in range(50)])) == search_text_index.MAX_TERMS


def _prepare(source, path, deadline=None, before=()):
    import search_text_index
    snapshots._prepare_snapshot(str(source), str(path), deadline, [*before, search_text_index.build])
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        state = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='search_text_index'").fetchone():
            state = db.execute("SELECT state FROM search_text_index WHERE singleton=1").fetchone()
        tables = [table for table in INDEX_TABLES if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()]
        coverage_index = db.execute("SELECT 1 FROM sqlite_master WHERE type='index' "
                                    "AND name='search_unavailable_body'").fetchone()
        assert bool(coverage_index) == bool(state and state[0] == "built")
        return (state[0] if state else None), tables


def test_a_failed_or_late_build_still_prepares_the_snapshot(published, tmp_path, monkeypatch):
    import search_text_index
    source = published[0]

    def broken(*_):
        raise RuntimeError("synthetic")

    assert _prepare(source, tmp_path / "next-step.db", before=[broken]) == ("built", list(INDEX_TABLES))
    # 40 s cannot hold the verification floor and the tail, so the optional work is not started.
    assert _prepare(source, tmp_path / "short-window.db", monotonic() + 40) == (
        "skipped_window", ["search_text_index"])
    with monkeypatch.context() as patch:
        patch.setattr(search_text_index, "BUILD_LIMIT_S", 0.0)
        assert _prepare(source, tmp_path / "slow.db") == ("skipped_window", ["search_text_index"])
    with monkeypatch.context() as patch:
        clock = {"t": 100.0}
        original_key = search_text_index.body_key

        def slow_key(text):
            clock["t"] += search_text_index.BUILD_LIMIT_S + 1
            return original_key(text)

        patch.setattr(search_text_index, "monotonic", lambda: clock["t"])
        patch.setattr(search_text_index, "body_key", slow_key)
        assert _prepare(source, tmp_path / "stopped.db") == ("stopped", ["search_text_index"])
    with monkeypatch.context() as patch:
        patch.setattr(search_text_index, "patient_name_key", broken)     # after the posts were indexed
        assert _prepare(source, tmp_path / "failed.db") == ("failed", ["search_text_index"])
    search_text_index._fold_id.cache_clear()


def test_the_index_never_takes_the_time_to_verify_the_grown_copy(published, tmp_path, monkeypatch):
    """The verification budget follows the final file, which is larger than the copy the build started from."""
    import search_text_index
    source = published[0]
    monkeypatch.setattr(snapshots, "SNAPSHOT_VERIFY_RATE_BPS", 32 * 1024)      # makes the small growth count
    monkeypatch.setattr(search_text_index, "monotonic", lambda: 1000.0)        # the build itself costs no time
    monkeypatch.setattr(snapshots, "monotonic", lambda: 0.0)

    def budget(path):
        return snapshots.snapshot_verify_timeout_s(str(path))

    plain, indexed = tmp_path / "plain.db", tmp_path / "indexed.db"
    snapshots._prepare_snapshot(str(source), str(plain), None)
    assert _prepare(source, indexed)[0] == "built"
    before, after = budget(plain), budget(indexed)
    assert before + 2 < after < snapshots.SNAPSHOT_VERIFY_TIMEOUT_S + snapshots.SNAPSHOT_VERIFY_EXTRA_MAX_S
    outcomes = []
    for number, room in enumerate((before + 1, (before + after) / 2, after - 0.5, after + 0.5)):
        path = tmp_path / f"edge-{number}.db"
        state, tables = _prepare(source, path, 1000.0 + room + snapshots.SNAPSHOT_WORK_TAIL_S)
        outcomes.append(state)
        assert room >= budget(path), state
        if state != "built":
            assert tables == ["search_text_index"]
            assert budget(path) < before + 0.5                                 # nothing of the index stays in the file
    assert outcomes == ["stopped", "stopped", "stopped", "built"]


def test_a_small_ledger_is_published_without_an_index(tmp_path):
    source = tmp_path / "small.db"
    ledger.Ledger(str(source)).close()
    assert _prepare(source, tmp_path / "small-snapshot.db") == ("skipped_small", ["search_text_index"])
