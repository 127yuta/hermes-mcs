"""Cross-patient search_all reads OCR attachment text by the kind the pipeline actually writes."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

import attachment_ocr
import care_search
import local_chat_view
import sql_deadline
from mcs_util import search_fold


@pytest.fixture(autouse=True)
def enabled_ocr(monkeypatch):
    monkeypatch.setattr(local_chat_view, "_settings", lambda: ({"attachment_ocr": {"enabled": True}}, "synthetic"))
    monkeypatch.setattr(attachment_ocr, "config_error", lambda _cfg: None)


@pytest.fixture
def view():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE patients(project_id INTEGER PRIMARY KEY, patient_name TEXT,
                              is_archived INTEGER DEFAULT 0, fetch_state TEXT, fetch_reason TEXT, history_floor INTEGER);
        CREATE TABLE messages(project_id INTEGER, message_id INTEGER, sender_name TEXT,
                              posted_at TEXT, posted_at_ts INTEGER, body_text TEXT, body_state TEXT,
                              parent_id INTEGER);
        CREATE TABLE artifacts(artifact_id INTEGER PRIMARY KEY, kind TEXT, project_id INTEGER,
                               message_id INTEGER, content TEXT, meta TEXT, created_at REAL);
        CREATE TABLE attachments(attachment_id INTEGER PRIMARY KEY, message_id INTEGER,
                                 bytes INTEGER, sha256 TEXT, state TEXT);
        INSERT INTO patients VALUES(1, '合成 患者', 0, 'complete', NULL, -1);
        INSERT INTO messages VALUES(1, 10, '合成 職員', '2026-01-01 10:00', 100, '合成の本文', 'full', NULL);
        INSERT INTO attachments VALUES(11, 10, 1000, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'downloaded');
    """)
    yield SimpleNamespace(db=db, meta={"generated_at": "2026-01-01"})
    db.close()


def _artifact_content(text, *, sha256="a" * 64, input_bytes=1000, state="complete", extra=None):
    pages = [{"page": 1, "engine": "yomitoku", "text": text, "text_hash": attachment_ocr._hash(text)}]
    doc = {
        "schema": attachment_ocr.SCHEMA,
        "runtime_contract": attachment_ocr.RUNTIME_CONTRACT,
        "attachment_id": 11,
        "input_sha256": sha256,
        "input_bytes": input_bytes,
        "state": state,
        "engine": "yomitoku",
        "engine_version": attachment_ocr.ENGINE_VERSION,
        "pages": pages,
        "text_hash": attachment_ocr._hash(json.dumps(pages, ensure_ascii=False, sort_keys=True)),
    }
    if state not in ("complete", "empty"):
        doc.pop("pages")
        doc["reason"] = "synthetic_failure"
    doc.update(extra or {})
    return json.dumps(doc, ensure_ascii=False)


def _add_ocr_artifact(db, text, artifact_id=7, **currency):
    db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
               (artifact_id, attachment_ocr.KIND, 1, 10, _artifact_content(text, **currency),
                json.dumps({"attachment_id": 11}), 1000.0 + artifact_id))
    db.commit()


def test_a_term_written_only_in_an_ocr_attachment_is_found(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    result = local_chat_view.search_all(view, None, "OCRだけの語句")
    assert [hit["source"] for hit in result["items"]] == ["attachment_ocr"]
    hit = result["items"][0]
    assert hit["artifact_id"] == 7 and hit["page"] == 1 and hit["patient_name"] == "合成 患者"


def test_chat_body_hits_are_unaffected(view):
    result = local_chat_view.search_all(view, None, "合成の本文")
    assert [hit["source"] for hit in result["items"]] == ["chat"]


def test_grouped_search_keeps_ocr_offsets_and_ranks_before_truncating(view):
    _add_ocr_artifact(view.db, "添付だけの合成の本文")
    view.db.executescript("""
        INSERT INTO messages VALUES(1, 21, '', '', 202, '別の合成の本文もある', 'full', NULL);
        INSERT INTO messages VALUES(1, 22, '', '', 203, '合成の本文', 'deleted', NULL);
        INSERT INTO patients VALUES(2, '合成 失効', 0, 'complete', 'access_revoked', -1);
        INSERT INTO messages VALUES(2, 30, '', '', 204, '合成の本文', 'full', NULL);
    """)
    results = care_search.Results("合成の本文", limit=1)
    local_chat_view.search_all(view, {1, 2}, results.query.text, ranked=results)
    data = results.response()
    assert [(item["source"], item["message_id"]) for item in data["items"]] == [("chat", 10), ("attachment_ocr", 10)]
    assert data["items"][1]["source_span"] == [5, 10]
    assert data["items"][1]["match_text"] == "合成の本文"
    assert data["items"][1]["artifact_id"] == 7 and data["items"][1]["page"] == 1
    assert data["groups"] == [{"source": "chat", "count": 2, "more": True},
                              {"source": "attachment_ocr", "count": 1, "more": False}]


def test_grouped_search_never_resurrects_superseded_ocr(view):
    _add_ocr_artifact(view.db, "古い合成記録")
    _add_ocr_artifact(view.db, "", artifact_id=8, state="failed")
    results = care_search.Results("古い合成記録", group="attachment_ocr")
    read = local_chat_view.search_all(view, None, results.query.text, ranked=results)
    assert results.response()["items"] == []
    assert read["coverage"]["ocr_pending"] == 1


def test_search_all_stops_after_one_extra_match_and_folds_only_visible_rows(view, monkeypatch):
    view.db.executescript("""
        INSERT INTO patients VALUES(2, '合成 範囲外', 0, 'complete', NULL, -1);
        INSERT INTO patients VALUES(3, '合成 失効', 0, 'complete', 'access_revoked', -1);
        INSERT INTO messages VALUES(2, 25, '', '', 205, '範囲外', 'full', NULL);
        INSERT INTO messages VALUES(3, 24, '', '', 204, '失効', 'full', NULL);
        INSERT INTO messages VALUES(1, 23, '', '', 203, '削除', 'deleted', NULL);
        INSERT INTO messages VALUES(1, 22, '', '', 202, '資料　ＡＢＣ１２３とﾊﾟﾀｰﾝ', 'full', NULL);
        INSERT INTO messages VALUES(1, 21, '', '', 202, '資料 ABC123とパターン', 'full', NULL);
        INSERT INTO messages VALUES(1, 30, '', '', NULL, '時刻不明 ABC123とパターン', 'full', NULL);
    """)
    checked = []
    check = local_chat_view._contains_search_terms

    def record(text, terms):
        checked.append(text)
        return check(text, terms)

    monkeypatch.setattr(local_chat_view, "_contains_search_terms", record)
    result = local_chat_view.search_all(view, {1, 3}, "abc１２３ パターン abc123", limit=1)
    assert checked == ["資料　ＡＢＣ１２３とﾊﾟﾀｰﾝ", "資料 ABC123とパターン"]
    assert result["truncated"] and [r["message_id"] for r in result["items"]] == [22]
    assert result["items"][0]["match_text"] == "ＡＢＣ１２３"
    all_hits = local_chat_view.search_all(view, {1, 3}, "パターン", limit=3)
    assert [r["message_id"] for r in all_hits["items"]] == [22, 21, 30]
    assert not all_hits["truncated"]
    # A legacy sentinel and NULL share the same final position, ordered by message ID.
    view.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=21", (-(2**63),))
    tied = local_chat_view.search_all(view, {1, 3}, "パターン", limit=2)
    assert [r["message_id"] for r in tied["items"]] == [22, 30]
    assert tied["truncated"]


def test_search_preprocessing_agrees_with_original_nfkc_and_casefold():
    text = "　".join(chr(cp) for cp in range(0xFF01, 0xFF5F)) + "Ａ\u030a ﾊﾟ カ\u3099 ㎎ ① ß"
    expected = search_fold(text)
    assert local_chat_view._contains_search_terms(text, [expected])
    assert not local_chat_view._contains_search_terms(text, [expected + "!"])
    assert not local_chat_view._contains_search_terms(b"not text", ["text"])


def test_archived_or_forbidden_patients_stay_out(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    view.db.execute("UPDATE patients SET is_archived=1")
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []


def test_a_replaced_attachment_stale_artifact_is_not_searched(view):
    # The attachment was replaced: the stored artifact's input hash no longer matches the
    # attachment the message carries now, so search must not contradict the reader.
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=7, sha256="b" * 64)
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    view.db.execute("DELETE FROM artifacts")
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=8, input_bytes=999)
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    # The current artifact still searches.
    view.db.execute("DELETE FROM artifacts")
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=9)
    assert len(local_chat_view.search_all(view, None, "OCRだけの語句")["items"]) == 1


def test_search_coverage_names_unsearched_material(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    result = local_chat_view.search_all(view, None, "合成")
    assert result["coverage"] == {"range_complete": True, "rooms_incomplete": 0,
                                  "body_unavailable": 0, "ocr_pending": 0}
    view.db.execute("INSERT INTO messages VALUES(1, 20, '合成 職員', '2026-01-01 10:01', 101, NULL, 'partial', NULL)")
    view.db.execute("INSERT INTO messages VALUES(1, 21, '合成 職員', '2026-01-01 10:02', 102, '', 'full', NULL)")
    view.db.execute("INSERT INTO attachments VALUES(12, 10, 1000, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'downloaded')")
    view.db.execute("UPDATE patients SET fetch_state='incomplete', history_floor=20")
    result = local_chat_view.search_all(view, None, "合成")
    assert result["coverage"] == {"range_complete": False, "rooms_incomplete": 1,
                                  "body_unavailable": 1, "ocr_pending": 1}


def test_a_term_matching_only_the_json_keys_returns_no_page(view):
    _add_ocr_artifact(view.db, "合成の普通の本文")
    # "pages"/"state"/"schema" hit the artifact JSON keys, never the OCR text itself.
    for term in ("pages", "state", "schema"):
        assert local_chat_view.search_all(view, None, term)["items"] == [], term


def test_excerpt_positions_track_the_display_text_after_folding(view):
    # Folding strips whitespace: the match position in the folded string is not a position in
    # the display string. The excerpt must still contain the term it advertises.
    wide = "a " * 150 + "薬剤"
    excerpt = local_chat_view._excerpt(wide, ["薬剤"])["excerpt"]
    assert "薬剤" in excerpt
    long_text = "　".join(["先頭"] * 120) + "薬剤"
    excerpt = local_chat_view._excerpt(long_text, ["薬剤"])["excerpt"]
    assert "薬剤" in excerpt


@pytest.mark.parametrize("spelling", ["ｶﾞｲﾄﾞ", "カ\u3099イト\u3099"])
def test_combining_marks_keep_the_matched_spelling_in_chat_and_ocr_excerpts(view, spelling):
    text = "前" * 200 + spelling + "後" * 200
    view.db.execute("UPDATE messages SET body_text=?", (text,))
    _add_ocr_artifact(view.db, text)
    hits = local_chat_view.search_all(view, None, "ガイド")["items"]
    assert [hit["source"] for hit in hits] == ["chat", "attachment_ocr"]
    for hit in hits:
        assert hit["source_span"] == [200, 200 + len(spelling)]
        assert hit["match_text"] == spelling
        assert spelling in hit["excerpt"]
        assert len(hit["excerpt"].strip("…")) == 160


def test_a_withdrawn_attachment_text_is_not_searched(view):
    # The reader (attachment_ocr.current) keeps text only while the attachment is downloaded or
    # pruned; a withdrawn attachment's old OCR text must not come back through search.
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    view.db.execute("UPDATE attachments SET state='withdrawn'")
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    view.db.execute("UPDATE attachments SET state='pruned'")
    assert len(local_chat_view.search_all(view, None, "OCRだけの語句")["items"]) == 1


def test_an_older_complete_artifact_behind_a_newer_failure_is_not_searched(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ", artifact_id=7)
    _add_ocr_artifact(view.db, "", artifact_id=8, state="failed")
    assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []


@pytest.mark.parametrize("damage", [
    None, {"pages": ["broken"]}, {"pages": []}, {"state": []}, {"engine": "other"},
    {"engine_version": "other"}, {"text_hash": "b" * 64}, {"attachment_id": 99},
])
def test_unreadable_latest_ocr_preserves_chat_and_counts_the_attachment_once(view, damage):
    _add_ocr_artifact(view.db, "合成の本文", artifact_id=7)
    _add_ocr_artifact(view.db, "合成の本文", artifact_id=8, extra=damage)
    if damage is None:
        view.db.execute("UPDATE artifacts SET content='{' WHERE artifact_id=8")
    result = local_chat_view.search_all(view, {1}, "合成の本文")
    assert [item["source"] for item in result["items"]] == ["chat"]
    assert result["coverage"]["ocr_pending"] == 1
    assert result["coverage"]["range_complete"] is False
    outside = local_chat_view.search_all(view, {2}, "合成の本文")
    assert outside["items"] == [] and outside["coverage"]["ocr_pending"] == 0


def test_unreadable_matches_do_not_displace_a_valid_match_at_the_limit(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句", artifact_id=7)
    view.db.execute("INSERT INTO attachments VALUES(12, 10, 1000, ?, 'pruned')", ("a" * 64,))
    view.db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                    (8, attachment_ocr.KIND, 1, 10,
                     _artifact_content("合成 OCRだけの語句", extra={"attachment_id": 12, "engine": "other"}),
                     json.dumps({"attachment_id": 12}), 1008.0))
    result = local_chat_view.search_all(view, None, "OCRだけの語句", limit=1)
    assert [item["artifact_id"] for item in result["items"]] == [7]
    assert result["truncated"] is False and result["coverage"]["ocr_pending"] == 1


def test_verified_empty_ocr_counts_as_searched(view):
    _add_ocr_artifact(view.db, "", state="empty")
    result = local_chat_view.search_all(view, None, "OCRだけの語句")
    assert result["items"] == [] and result["coverage"]["range_complete"] is True


def test_matches_only_in_artifact_metadata_do_not_use_up_the_candidate_limit(view):
    # 51+ newer artifacts on other messages whose hash holds "120" but whose text does not, and
    # one older artifact whose page text holds it: the text match must still be returned.
    for n in range(60):
        mid, aid = 1000 + n, 2000 + n
        view.db.execute("INSERT INTO messages VALUES(1, ?, '合成 職員', '2026-01-02 10:00', ?, '', 'full', NULL)",
                        (mid, 500 + n))
        view.db.execute("INSERT INTO attachments VALUES(?, ?, 1000, ?, 'downloaded')", (aid, mid, "a" * 64))
        view.db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)",
                        (3000 + n, attachment_ocr.KIND, 1, mid,
                         _artifact_content("合成の別の本文", extra={"attachment_id": aid, "note": "120"}),
                         json.dumps({"attachment_id": aid}), 2000.0))
    _add_ocr_artifact(view.db, "合成 用量120の記載", artifact_id=7)
    items = local_chat_view.search_all(view, None, "120")["items"]
    assert [hit["artifact_id"] for hit in items] == [7]


def test_revoked_access_reasons_stay_out(view):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    for reason in ("permission_denied", "access_revoked", "forbidden"):
        view.db.execute("UPDATE patients SET fetch_reason=?", (reason,))
        assert local_chat_view.search_all(view, None, "OCRだけの語句")["items"] == []
    view.db.execute("UPDATE patients SET fetch_reason=NULL")
    assert len(local_chat_view.search_all(view, None, "OCRだけの語句")["items"]) == 1


@pytest.mark.parametrize(("cfg", "error", "reason"), [
    ({"attachment_ocr": {"enabled": False}}, None, "disabled"),
    ({"attachment_ocr": {"enabled": True}}, "synthetic_error", "settings"),
    (None, None, "settings"),
    ({"attachment_ocr": {"enabled": True}}, None, "unavailable"),
])
def test_ocr_disabled_or_broken_configuration_is_not_searched(view, monkeypatch, cfg, error, reason):
    _add_ocr_artifact(view.db, "合成 OCRだけの語句を含むページ")
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (cfg, "synthetic"))
    monkeypatch.setattr(attachment_ocr, "config_error", lambda _cfg: error)
    if reason == "unavailable":
        view.db.execute("DROP TABLE artifacts")
    result = local_chat_view.search_all(view, None, "OCRだけの語句")
    assert result["items"] == []
    assert result["coverage"]["range_complete"] is False
    assert result["coverage"]["ocr_skipped"] == reason
    assert result["coverage"]["ocr_pending"] is None
    assert [hit["source"] for hit in local_chat_view.search_all(view, None, "合成")["items"]] == ["chat"]


def _interrupting_progress(monkeypatch, interrupt_call):
    now = [1000.0]
    monkeypatch.setattr(local_chat_view.time, "monotonic", lambda: now[0])
    calls = []

    def stop_at(db, deadline, *, steps, clock):
        calls.append(deadline)
        if len(calls) != interrupt_call:
            db.set_progress_handler(lambda: 0, 1)
            return
        checks = []

        def progress():
            checks.append(1)
            if len(checks) >= 3:
                now[0] = max(now[0], deadline + 1)
            return int(clock() >= deadline)

        db.set_progress_handler(progress, 1)

    monkeypatch.setattr(sql_deadline, "stop_at", stop_at)


def test_an_interrupted_scan_is_not_reported_as_a_zero_match(view, monkeypatch):
    _interrupting_progress(monkeypatch, 1)
    result = local_chat_view.search_all(view, None, "合成")
    assert result["items"] == []
    assert result["truncated"] is True and result["scan_interrupted"] is True
    assert result["coverage"]["scan_interrupted"] is True
    assert result["coverage"]["range_complete"] is False


def test_ocr_validation_outlasting_the_deadline_interrupts_even_the_last_row(view, monkeypatch):
    _add_ocr_artifact(view.db, "合成")
    now = [1000.0]
    current = attachment_ocr.current

    def slow_read(*args):
        document = current(*args)
        now[0] += local_chat_view.SEARCH_ALL_SECONDS + 1
        return document

    monkeypatch.setattr(local_chat_view.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(attachment_ocr, "current", slow_read)
    result = local_chat_view.search_all(view, None, "合成")
    assert result["items"] == [] and result["scan_interrupted"] is True
    assert result["coverage"]["range_complete"] is False


def test_a_completed_scan_keeps_verified_hits_when_coverage_passes_the_deadline(view, monkeypatch):
    _interrupting_progress(monkeypatch, 2)
    result = local_chat_view.search_all(view, None, "合成の本文")
    assert [hit["source"] for hit in result["items"]] == ["chat"]
    assert result.get("scan_interrupted") is not True
    assert result["coverage"]["scan_interrupted"] is True
    assert result["coverage"]["range_complete"] is False
