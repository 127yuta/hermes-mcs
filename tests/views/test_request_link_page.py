"""Request pages only decode links for returned rows, once per source room."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ledger
import mcs_view
import request_loops
import snapshots


class RequestLinkPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        source, snapshot = (Path(tmp.name) / name for name in ("ledger.db", "snapshot.db"))
        with closing(ledger.Ledger(str(source))) as store:
            with store.db as db:
                db.executemany("INSERT INTO patients(project_id,patient_name,project_type,karte_id,fetch_state) "
                               "VALUES(?,'合成',?,71,'complete')", [(11, "medical"), (22, "patient")])
                db.executemany("INSERT INTO messages(message_id,project_id,body_state,content_hash) "
                               "VALUES(?,?,'full','h')", [(11, 11), (22, 22)])
                db.executemany("INSERT INTO requests(request_id,project_id,source_message_id,source_hash,title,"
                               "status,revision,created_at,updated_at) VALUES(?,?,?,'h','合成依頼',?,3,1,1)",
                               [(rid, pid, pid, "done" if rid == 4 else "open")
                                for rid, pid in enumerate((11, 22, 11, 22, 11, 11), 1)])
                db.executemany("INSERT INTO artifacts(kind,project_id,content,model,meta,created_at) "
                               "VALUES('request_loop_link',?,?,'human','{}',1)", [
                    (11, '{"request_id":1,"loop_artifact_id":10}'),
                    (22, '{"request_id":2,"loop_artifact_id":20}'),
                    (22, '{"request_id":4,"loop_artifact_id":40,"status":"open","revision":1,"title":"旧"}'),
                    (11, '{"request_id":5,"loop_artifact_id":50}'),
                    (11, '{"request_id":6,"loop_artifact_id":60}'),
                    (11, '{"request_id":"05","loop_artifact_id":51}'),
                    (11, '{"request_id":5,"loop_artifact_id":50}'),
                    (11, '{"request_id":5,"request_id":6,"loop_artifact_id":52}'),
                    (11, '{"request_id":4,"loop_artifact_id":41}'),  # wrong room
                    (22, '{"request_id":5,"loop_artifact_id":53}'),
                    (11, '{"request_id":5,"loop_artifact_id":54'),
                ])
            snapshots._prepare_snapshot(str(source), str(snapshot), None)
        cls.view = mcs_view.View(str(snapshot))
        cls.addClassCleanup(cls.view.close)

    def _page(self, expected, *, paired=True, **options):
        trace = []
        db = self.view.db
        db.set_trace_callback(trace.append)
        try:
            with patch.object(request_loops, "loads_dict", wraps=request_loops.loads_dict) as decode:
                page = self.view.read("requests", project=11, channel_projects=(11, 22) if paired else (),
                                      **options)
        finally:
            db.set_trace_callback(None)
        rows = page["items"]
        self.assertEqual([row["request_id"] for row in rows], expected)
        self.assertEqual(sum("request_loop_link" in sql for sql in trace), len({row["project_id"] for row in rows}))
        self.assertEqual(decode.call_count, sum(len(row["loop_links"]) for row in rows))
        for row in rows:
            self.assertEqual(row["loop_links"], request_loops.loop_links(
                db, row["project_id"], request_id=row["request_id"]))
        return page

    def test_joined_request_owns_each_link_in_artifact_order(self):
        with patch.object(self.view, "_loop_links", wraps=self.view._loop_links) as single:
            page = self._page([6, 5, 4, 3], limit=4)
        single.assert_called_once_with(22, request_id=4)
        self.assertEqual([[item["link"]["loop_artifact_id"] for item in row["loop_links"]]
                          for row in page["items"]], [[60], [52, 50, 51, 50], [40], []])
        current, = page["items"][2]["loop_links"]
        self.assertEqual((current["status"], current["revision"], current["title"]), ("done", 3, "合成依頼"))
        self.assertIsNone(self._page([2, 1], cursor=page["next_cursor"])["next_cursor"])

    def test_only_returned_rooms_and_requests_are_read(self):
        self._page([6, 5], limit=2)  # the lookahead belongs to room 22
        self._page([6, 5, 4, 3, 2], limit=5)
        self._page([6, 5, 3, 2], limit=4, status="open")
        self._page([4], request_id=4)
        self._page([], request_id=4, paired=False)
        self._page([], status="cancelled")

    def test_request_set_intersects_existing_loop_and_request_filters(self):
        db = self.view.db
        legacy = request_loops.loop_links(db, 11, request_id=5, loop_id=50)
        self.assertEqual(len(legacy), 2)
        pairs = request_loops._link_items(db, 11, 5, 50, {50, 51}, request_ids=[5, 5, 6])
        self.assertEqual(list(pairs), [(50, item) for item in legacy])
        self.assertEqual(list(request_loops._link_items(db, 11, 5, 50, {51}, request_ids=[5])), [])
        self.assertEqual(list(request_loops._link_items(db, 11, 5, 50, {50}, request_ids=[6])), [])
        self.assertEqual(list(request_loops._link_items(db, 11, 5, 60, {60}, request_ids=[5, 6])), [])
        self.assertEqual(list(request_loops._link_items(db, 11, None, None, request_ids=[])), [])
