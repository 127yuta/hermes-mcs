"""Chat progress across the extraction reader's 64-row boundary, on synthetic data."""
from contextlib import closing
from unittest.mock import patch

import pytest

import extract_llm as llm
import extraction_progress
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_view as chat
import mcs_view


def _insert_posts(store, total):
    """Fifty roots and newer replies, with an empty root and reply that need attention."""
    with store.db as db:
        db.execute("INSERT INTO patients(project_id,patient_name,project_type) VALUES(1,'合成 試験','medical')")
        db.executemany("INSERT INTO messages(message_id,project_id,parent_id,sender_id,sender_name,posted_at_ts,"
                       "body_text,body_state,content_hash) VALUES(?,1,?,7,'合成 職員',?,?,'full',?)",
                       [(mid, mid - 50 if mid > 50 else None, 1780000000 + mid,
                         "" if mid in (1, 51) else "合成 記録", f"{mid:064x}") for mid in range(1, total + 1)])


@pytest.mark.parametrize("total,sizes", [(64, [64]), (65, [64, 1]), (80, [64, 16])])
def test_feed_progress_matches_individual_posts_across_batches(tmp_path, total, sizes):
    path = str(tmp_path / "feed.db")
    with closing(ledger.Ledger(path)) as store:
        _insert_posts(store, total)
    snapshot = ledger.publish_snapshot(path, str(tmp_path / "snapshots"))
    with closing(mcs_view.View(snapshot)) as view, patch.object(chat, "_settings", return_value=({}, "synthetic")):
        with (patch.object(llm, "progress_for_messages", wraps=llm.progress_for_messages) as batches,
              patch.object(llm, "progress_for_message", wraps=llm.progress_for_message) as single):
            page = chat.chats(view, None)
        rows = page["items"] + page["replies"]
        assert [len(call.args[1]) for call in batches.call_args_list] == sizes
        assert [row["message_id"] for call in batches.call_args_list for row in call.args[1]] == [
            row["message_id"] for row in rows]
        single.assert_not_called()
        shown = {row["message_id"]: row["summary_state"] for row in rows}
        assert shown[1] == shown[51] == "attention"
        assert shown == {mid: chat.read(view, None, "evidence", 1, message_id=mid)["message"]["summary_state"]
                         for mid in range(1, total + 1)}


def test_invalid_second_batch_discards_only_its_model_group(tmp_path):
    with closing(ledger.Ledger(str(tmp_path / "feed.db"))) as store:
        _insert_posts(store, 67)
        other = "synthetic-other-model"
        for mid in (2, 66):
            store.artifact_add(llm.KIND, "{}", project_id=1, message_id=mid, model=other,
                               meta={VERSION_KEY: CURRENT_VERSION, "actual_model": other, "hash": f"{mid:064x}"})
        rows = [dict(row) for row in store.db.execute("SELECT * FROM messages ORDER BY message_id")]
        # Only the last row of the default model fails the real batch reader's input validation.
        rows[-1]["unsupported"] = object()
        with (patch.object(llm, "progress_for_messages", wraps=llm.progress_for_messages) as batches,
              patch.object(llm, "progress_for_message", wraps=llm.progress_for_message) as single):
            result = extraction_progress.message_progresses(store.db, rows, cfg={})
        model = llm.resolved_model({})
        assert [(call.kwargs["model"], len(call.args[1])) for call in batches.call_args_list] == [
            (model, 64), (model, 1), (other, 2)]
        single.assert_not_called()
        assert {mid for mid, value in result.items() if value is None} == set(range(1, 68)) - {2, 66}
        for mid in (2, 66):
            assert result[mid] == extraction_progress.message_progress(store.db, rows[mid - 1], cfg={})
