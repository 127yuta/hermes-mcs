"""Compare complete synthetic chat pages with the original COALESCE ordering."""
import ledger
import local_chat_view
import mcs_view


class _ReferenceView(mcs_view.View):
    def _chat_time_index(self, room_count):
        return False


def test_first_chat_order_and_scope(tmp_path):
    path = str(tmp_path / "ledger.db")
    store = ledger.Ledger(path)
    try:
        with store.db:
            store.db.executemany("INSERT INTO patients(project_id,is_archived) VALUES(?,?)",
                                 [(i, int(i == 8)) for i in range(1, 9)])
            store.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=7")
            store.db.executemany(
                "INSERT INTO messages(message_id,project_id,parent_id,posted_at_ts,body_state) VALUES(?,?,?,?,?)",
                ((i, i % 8 + 1, i - 8 if i % 3 == 0 else None,
                  (None, -(2**63), 42, 42, None)[i % 5], "deleted" if i % 17 == 0 else "full")
                 for i in range(1, 961)))
            store.db.execute("UPDATE messages SET posted_at_ts='bad' WHERE message_id=1")
        snapshot = ledger.publish_snapshot(path, str(tmp_path / "snapshots"))
    finally:
        store.close()

    reference = _ReferenceView(snapshot)
    view = mcs_view.View(snapshot)
    try:
        for allowed in (None, {1}, {1, 2}, {1, 2, 3, 4}, {1, 2, 3, 4, 5}, {7, 8}, {99}):
            statements = []
            view.db.set_trace_callback(statements.append)
            page = local_chat_view.chats(view, allowed)
            view.db.set_trace_callback(None)
            assert page == local_chat_view.chats(reference, allowed)
            queries = [s for s in statements if "SELECT m.message_id,m.project_id,m.parent_id,m.sender_id," in s
                       and "LEFT JOIN patients p" in s and "ORDER BY" in s]
            if allowed is None:
                assert sum("FROM sqlite_master WHERE type='index'" in s for s in statements) == 1
                assert len(queries) == 2
                assert all("ORDER BY m.posted_at_ts DESC" in s for s in queries)
            elif allowed == {1, 2, 3, 4, 5}:
                assert len(queries) == 2 and all("ORDER BY m.posted_at_ts DESC" in s for s in queries)
            elif allowed in ({1, 2}, {1, 2, 3, 4}):
                assert queries and all("ORDER BY COALESCE" in s for s in queries)
                metadata = [s for s in statements if " FROM message_metadata " in s]
                assert len(metadata) == 2 and all("message_id IN (" in s for s in metadata)
            for field, arg in (("next_cursor", "cursor"), ("replies_next_cursor", "replies_cursor")):
                if page[field]:
                    kwargs = {arg: page[field]}
                    assert local_chat_view.chats(view, allowed, **kwargs) == local_chat_view.chats(
                        reference, allowed, **kwargs)
        for kind in ("timeline", "replies"):
            for since, until in ((None, None), (0, 42), (None, 0)):
                args = (kind, 1, 50, None, None, None, since, until)
                assert view._messages(*args, chat_page=True) == reference._messages(*args, chat_page=True)
    finally:
        view.close()
        reference.close()
