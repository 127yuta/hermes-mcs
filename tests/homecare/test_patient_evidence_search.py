"""#1582: per-source keysets, scope and original reads over entirely synthetic publications."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence_search_kit import AT, TERM, TEXT, read, seed
import homecare_api
import homecare_links
import homecare_modules
import homecare_store
import homecare_testkit as kit
import local_chat_evidence
import local_chat_homecare
import local_chat_module_http
import local_chat_search
import mcs_local_chat
import pharmacy_evidence
import pharmacy_prescriptions


def clinic_rows(db, patient, source, start, end, position, *, detail):
    """One synthetic instruction row exposed by a second occupation, with no pharmacy tables read."""
    key = ("2026-12-12", 42, 0)
    if position and (key != position if detail else key >= position):
        return
    yield key, {"version": "1", "recorded_at": AT}, [("指示", TEXT)]


class EvidenceSearch(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.server = seed(root)
        self.db = self.enterContext(closing(kit.connect(self.server.homecare)))

    def test_clinic_only_registry_searches_chat_and_declared_sources_without_pharmacy(self):
        received = []

        def rows(db, patient, source, start, end, position, *, detail, kind=None):
            received.append(kind)
            return clinic_rows(db, patient, source, start, end, position, detail=detail)

        clinic = homecare_modules.Module(
            "clinic", "合成診療",
            evidence_sources={"clinic.orders": homecare_modules.EvidenceSource("診療指示", rows, ("kind",))})
        registry = homecare_modules.Registry([clinic], bundled=[clinic])
        self.server.homecare_registry = registry

        chat = read(self.server, "chat")
        self.assertEqual([row["id"] for row in chat["items"]], [8, 7])
        orders = read(self.server, "clinic.orders")
        self.assertEqual(orders["state"], "ok")
        item, = orders["items"]
        self.assertEqual((item["id"], item["field"]), (42, "指示"))
        detail, = read(self.server, "clinic.orders", detail=item["detail"])["items"]
        self.assertEqual(detail["original"], [{"label": "指示", "text": TEXT}])
        read(self.server, "clinic.orders", kind="instruction")
        self.assertEqual(received, [None, None, "instruction"])
        with self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
            read(self.server, "clinic.orders", unknown="x")
        with self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
            read(self.server, "chat", kind="instruction")

        with patch.object(local_chat_homecare, "directory_snapshot", side_effect=AssertionError):
            for source in ("records", "prescriptions"):
                with self.subTest(source=source), self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
                    read(self.server, source)
        disabled = homecare_modules.Registry([], bundled=[kit.REGISTRY.bundled[1]])
        with patch.object(local_chat_module_http, "import_module", side_effect=AssertionError):
            self.assertIsNone(local_chat_module_http.raw_post("api/hc/pharmacy/prescription.scan", registry))
            self.assertIsNone(local_chat_module_http.raw_post("api/hc/pharmacy/prescription.scan", disabled))
            local_chat_module_http.signed_out(registry, self.server.actor)

    def test_invalid_filters_reach_the_search_route_as_a_fixed_code(self):
        self.assertIn("bad_search_filter", mcs_local_chat.MCS_ERRORS)
        for source, options in (("records", {"from": "2026-02-29"}), ("unknown", {})):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
                read(self.server, source, **options)

    def test_problem_stays_in_its_own_reader_and_is_not_a_search_source(self):
        params = {"patient": self.server.patient}
        problem, = homecare_api.read(self.db, "pharmacy/problems", params, registry=kit.REGISTRY)["items"]
        self.assertEqual(problem["title"], "合成の課題")
        detail = homecare_api.read(self.db, "pharmacy/problem", {**params, "id": problem["problem_id"]},
                                   registry=kit.REGISTRY)
        self.assertEqual(detail["problem"]["assessment"], TEXT)
        with patch.object(local_chat_homecare, "directory_snapshot", side_effect=AssertionError):
            for options in ({}, {"cursor": "old"}, {"detail": "old"}):
                with self.subTest(options=options), self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
                    read(self.server, "problems", **options)
            for source in ("documents", "audio", "suggestions", "contacts"):
                with self.subTest(source=source), self.assertRaisesRegex(ValueError, "^bad_search_filter$"):
                    read(self.server, source)

    def test_search_does_not_read_excluded_fields_even_for_counts(self):
        connect = homecare_store.connect_readonly
        reads = set()

        def observe(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                reads.add((table, column))
            return sqlite3.SQLITE_OK

        def tracked(path):
            db = connect(path)
            db.set_authorizer(observe)
            return db

        with patch.object(homecare_store, "connect_readonly", tracked):
            for source in ("records", "prescriptions", "chat"):
                page = read(self.server, source, q="合成の課題")
                self.assertEqual(page["items"], [])
                self.assertIsNone(page["next_cursor"])
        tables = {table for table, _ in reads}
        self.assertTrue({"pharmacy_visit_records", "pharmacy_prescription_lines"} <= tables)
        self.assertFalse(tables & {"pharmacy_problems", "documents", "visit_audio", "visit_transcripts",
                                   "visit_transcript_segments", "suggestions", "patient_keypersons"})
        self.assertFalse({column for table, column in reads if table == "patients"} &
                         {"phone", "contact_phone", "contact_note", "keyperson_name", "keyperson_phone"})

    def test_all_pages_exact_same_time_and_detail_read(self):
        for source, expected in (("records", [(i, 0) for i in (3, 2, 1)]),
                                 ("prescriptions", [(1, 2), (1, 1)]),
                                 ("chat", [(i, 0) for i in range(8, 0, -1)])):
            with self.subTest(source=source):
                keys, options = [], {}
                while True:
                    page = read(self.server, source, limit=1, **options)
                    self.assertEqual(page["state"], "partial" if source == "chat" else "ok")
                    self.assertNotIn("対象外", json.dumps(page, ensure_ascii=False))
                    item, = page["items"]
                    self.assertNotIn("original", item)
                    self.assertIn("合成薬A", item["excerpt"])
                    self.assertIn("0.5mg", item["excerpt"])
                    keys.append((item["id"], item["line"]))
                    detail, = read(self.server, source, detail=item["detail"])["items"]
                    self.assertEqual(item["version"], detail["version"])
                    original = next(field["text"] for field in detail["original"] if field["label"] == item["field"])
                    self.assertEqual(original[slice(*item["source_span"])], item["match_text"])
                    if source != "prescriptions":
                        self.assertIn(TEXT, original)
                    self.assertNotIn("対象外", repr(detail))
                    if page["next_cursor"] is None:
                        break
                    self.assertLess(len(keys), len(expected))
                    options = {"cursor": page["next_cursor"]}
                self.assertEqual(keys, expected)
        self.assertFalse(read(self.server, "records", q="合成薬A 05mg")["items"])
        self.assertFalse(read(self.server, "records", q="合成薬B")["items"])
        self.assertFalse(read(self.server, "chat", q="対象外")["items"])
        self.assertFalse(read(self.server, "chat", **{"from": "2026-12-13"})["items"])
        self.assertEqual(read(self.server, "chat", **{"from": "2026-12-12", "to": "2026-12-12"})["items"][0]["id"], 8)

    def test_generation_reader_and_patient_bound_before_unsealing(self):
        server = self.server
        first = read(server, "chat")
        self.assertEqual(mcs_local_chat.read_subject("search-all", "group=patient_evidence", first),
                         (None, [11], True))
        cursor = first["next_cursor"]
        token = first["items"][0]["detail"]
        for change in ({"patient": server.other}, {"q": "合成薬"}, {"to": "2026-12-30"}, {"cursor": token}):
            with self.assertRaises(ValueError):
                read(server, "chat", **{"cursor": cursor, **change})
        with self.assertRaises(ValueError):
            read(server, "chat", detail=cursor)
        other_actor = kit.staff(self.db, server.actor)["staff_id"]
        with self.assertRaises(ValueError):
            read(server, "chat", actor=other_actor, detail=token)
        homecare_links.unlink(self.db, server.patient, 11, actor=server.actor)
        homecare_links.link(self.db, server.patient, 11, actor=server.actor)
        with self.assertRaisesRegex(ValueError, "cursor_scope_or_generation_changed"):
            read(server, "chat", detail=token)
        homecare_links.unlink(self.db, server.patient, 11, actor=server.actor)
        homecare_links.link(self.db, server.patient, 33, actor=server.actor, kind="facility_group")
        self.assertEqual(read(server, "chat")["state"], "missing")
        self.assertEqual(read(server, "chat")["items"], [])

    def test_empty_and_changed_scope_reject_prior_cursors_before_reading_text(self):
        server = self.server
        self.assertIsNone(server.allowed)
        for source in ("records", "chat", "prescriptions"):
            with self.subTest(source=source):
                first = read(server, source, limit=1)
                self.assertTrue(first["next_cursor"])
                options = {"cursor": first["next_cursor"], "limit": 1}
                with patch.object(local_chat_evidence, "_page", side_effect=AssertionError):
                    with self.assertRaisesRegex(ValueError, "bad_scope"):
                        read(server, source, patients=set(), **options)
                    server.allowed = set()
                    with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                        read(server, source)
                    with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                        read(server, source, **options)
                    # The patient is still visible, but the permitted population changed.
                    server.allowed = {11}
                    with self.assertRaisesRegex(ValueError, "cursor_scope_or_generation_changed"):
                        read(server, source, **options)
                new, = read(server, source, limit=1)["items"]
                self.assertEqual(new["id"], first["items"][0]["id"])
                self.assertNotEqual(new["detail"], first["items"][0]["detail"])
                server.allowed = None

    def test_publication_and_ledger_content_fail_independently(self):
        server = self.server
        with patch.object(pharmacy_evidence, "rows", side_effect=sqlite3.OperationalError("interrupted")):
            with self.assertRaises(sqlite3.OperationalError):
                read(server, "records")
            self.assertEqual([row["id"] for row in read(server, "chat")["items"]], [8, 7])
        with patch.object(local_chat_evidence, "_posts", side_effect=sqlite3.OperationalError("interrupted")):
            with self.assertRaises(sqlite3.OperationalError):
                read(server, "chat")
            self.assertEqual([row["id"] for row in read(server, "records")["items"]], [3, 2])

    def test_revoke_during_read_drops_the_payload(self):
        server = self.server
        server.allowed = {11}
        scan = local_chat_evidence._page

        def revoke(*args):
            result = scan(*args)
            homecare_links.unlink(self.db, server.patient, 11, actor=server.actor)
            return result

        with patch.object(local_chat_evidence, "_page", revoke):
            with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                read(server, "records")

    def test_void_draft_scope_partial_and_bad_input(self):
        server = self.server
        row = read(server, "prescriptions")["items"][0]
        pharmacy_prescriptions.void(self.db, row["id"], "entry_error", "", expected_version=row["version"], actor=server.actor)
        self.assertEqual(read(server, "prescriptions")["items"], [])
        with self.assertRaisesRegex(ValueError, "cursor_scope_or_generation_changed"):
            read(server, "prescriptions", detail=row["detail"])
        server.snapshot = None
        self.assertEqual(read(server, "chat")["state"], "missing")
        self.assertTrue(read(server, "records")["items"])
        with patch.object(local_chat_homecare, "care_event_reader", side_effect=AssertionError):
            self.assertFalse(read(server, "records", q="対象外")["items"])
        for change in ({"q": "　 "}, {"q": "薬" * 501}, {"limit": 101}, {"limit": 0},
                       {"from": "2024-01-01"}, {"from": "2026-12-32"}, {"scope": "mine"},
                       {"patients": {server.other}}, {"patient": 0}, {"actor": 999}):
            with self.assertRaises(ValueError):
                read(server, "records", **change)
        server.allowed = {22}
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            read(server, "records")
        server.allowed = None
        server.tailnet_host = "synthetic.invalid"
        with self.assertRaisesRegex(ValueError, "actor_required"):
            read(server, "records", user={"staff_id": 999})
        server.read_only = True
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            read(server, "records", user={"staff_id": server.actor})
        with self.assertRaises(ValueError):
            local_chat_search.grouped(server, "group=patient_evidence&q=leaked", [TERM], user=None,
                                      projects=None, patients=None)
