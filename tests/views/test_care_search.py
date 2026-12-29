"""Synthetic end-to-end checks of the grouped search read. No HTTP server or platform services."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import Message
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote
import weakref

import care_search
import homecare_links
import homecare_messages
import homecare_notifications
import homecare_schedule
import homecare_store
import homecare_tasks
import homecare_testkit as kit
import homecare_visits
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_search
import local_chat_view
import mcs_local_chat as chat
import patient_context_view
import periodic_summary_view
import pharmacy_api
import pharmacy_cooperation
import pharmacy_coverages
import pharmacy_episodes
import pharmacy_prescriptions
import pharmacy_records_reports
from project_metadata_contract import ARTIFACT_KIND, normalize_rows
from rx_separate_testkit import create_separate
from rx_testkit import line


class RankingTest(unittest.TestCase):
    def test_long_excerpt_matches_original_spelling_across_blocks(self):
        for target, query in (("ﾊﾟﾀｰﾝ", "パターン"), ("カ\u3099イト\u3099", "ガイド"),
                              ("㍿Ａß", "会社ass"), ("朝" + " \t\n" * 500 + "夕", "朝夕")):
            with self.subTest(query=query):
                prefix = "𠮷" * (care_search._BLOCK_SIZE - 1)
                text = prefix + target + "と予定表" * 5000
                result = care_search.excerpt(text, care_search.Query(query).terms)
                self.assertEqual(result["source_span"], [len(prefix), len(prefix + target)])
                self.assertEqual(result["match_text"], " ".join(target.split()))
                self.assertIn(result["match_text"], result["excerpt"])
                self.assertLessEqual(len(result["excerpt"]), 162)
        self.assertEqual(care_search.excerpt(" \t" * 1000 + "朝　 夕" * 1000, ("なし",), width=5),
                         {"excerpt": "朝 夕朝 …"})
        # A pair of composing letters before the match must not shift the highlighted word.
        self.assertEqual(care_search.excerpt("가受け取り連絡" + "試" * 1000, ("連絡",))["source_span"], [6, 8])

    def test_ranked_search_releases_large_pages_and_skips_lower_ranked_excerpts(self):
        class Page(str):
            pass

        found = care_search.Results("訪問", group="attachment_ocr", limit=1)
        text = Page("記録" * 20000 + "訪問")
        ref = weakref.ref(text)
        with patch.object(care_search, "fold_map", wraps=care_search.fold_map) as mapped:
            found.add("attachment_ocr", text=text, at=5, page=2)
            del text
            self.assertIsNone(ref())
            self.assertTrue(mapped.called)
            self.assertLessEqual(max(len(call.args[0]) for call in mapped.call_args_list), care_search._BLOCK_SIZE)
            mapped.reset_mock()
            found.add("attachment_ocr", text="記録" * 20000 + "訪問", at=1, page=4)
            result = found.response()
            mapped.assert_not_called()
        self.assertEqual(result["items"][0]["page"], 2)
        self.assertEqual(result["items"][0]["source_span"], [40000, 40002])
        self.assertEqual(result["groups"][0]["count"], 2)
        self.assertEqual(found.response(), result)

    def test_strength_excerpt_survives_composed_characters_and_multiple_amounts(self):
        import drug_catalog

        for term, original in (("5mg/10mL", "５．００㎎"), ("1005mg", "1,005mg"), (".5mg", "０．５　ｍｇ")):
            matcher = care_search.Query(term, prepare=drug_catalog.prescription_text,
                                        locate=drug_catalog.prescription_span)
            for length in (250, 255, 8200):
                prefix = "試" * length + "가 ﾊﾟ 5mg/20mL 15mg 合成薬"
                found = care_search.Results(term, group="prescriptions", limit=1)
                found.add("prescriptions", text=prefix + original + "/10mL", matcher=matcher)
                hit, = found.response()["items"]
                self.assertEqual(hit["source_span"], [len(prefix), len(prefix) + len(original)])
                self.assertEqual(hit["match_text"], " ".join(original.split()))
                self.assertIn(hit["match_text"], hit["excerpt"])

    def test_score_then_date_then_input_order_or_explicit_latest(self):
        def order(newest):
            found = care_search.Results("Ａbc", limit=2, newest=newest)
            for title, date in (("ABCの続き", "2026-12-21"), ("ABC", "2026-12-20"),
                                ("先頭abc", "2026-12-23"), ("abc", "2026-12-20")):
                found.add("tasks", title=title, at=date)
            data = found.response()
            self.assertEqual(data["groups"], [{"source": "tasks", "count": 4, "more": True}])
            return [row["title"] for row in data["items"]]

        self.assertEqual(order(False), ["ABC", "abc"])
        self.assertEqual(order(True), ["先頭abc", "ABCの続き"])

    def test_identity_readings_and_exact_ids_are_distinct_from_post_text(self):
        self.assertIsNone(care_search.Query("２").match("架空", "", ids=(12,)))
        self.assertEqual(care_search.Query("１２").match("架空", "", ids=(12,))[1], "id")
        self.assertIsNone(care_search.Query("ひだり").match("", "ヒダリ"))
        query = care_search.Query("ひだり  てすと ひだり")
        self.assertIsNotNone(query.match("テスト　ヒダリ", "", identity=True))
        self.assertIsNone(query.match("テスト", "", identity=True))
        self.assertIsNotNone(care_search.Query("ﾊﾟﾀｰﾝ １２").match("", "資料１２とパターン"))
        self.assertIsNone(care_search.Query("架空 左").match_detail("左", "架空単位", "架空 左"))
        self.assertIsNone(care_search.Query("かくう ひだり").match_detail("かくう", "", "架空 左", "カクウヒダリ"))
        self.assertIsNotNone(care_search.Query("架空 左 測定").match_detail("測定", "架空単位", "架空 左"))

    def test_chat_scoring_reuses_names_per_search_and_only_copies_contenders(self):
        row = {"project_id": 1, "patient_name": "架空 患者", "sender_name": "ミホン",
               "body_text": "経過", "posted_at": None}
        with (patch.object(care_search, "patient_name_key", wraps=care_search.patient_name_key) as fold,
              patch.object(local_chat_view, "_search_hit_fields", wraps=local_chat_view._search_hit_fields) as copy):
            for _ in range(2):
                found = care_search.Results("みほん", group="chat", limit=1)
                fold.reset_mock()
                copy.reset_mock()
                for mid in range(100, 0, -1):
                    local_chat_view._rank_post(found, dict(row, message_id=mid, posted_at_ts=mid))
                self.assertEqual(fold.call_count, 2)
                self.assertEqual(copy.call_count, 1)
                self.assertEqual(found.response()["items"][0]["message_id"], 100)
                local_chat_view._rank_post(found, dict(row, message_id=101, posted_at_ts=0, body_text="みほん"))
                result = found.response()
                self.assertEqual(copy.call_count, 2)
                self.assertEqual(result["groups"], [{"source": "chat", "count": 101, "more": True}])
                self.assertEqual(result["items"][0]["message_id"], 101)
                self.assertEqual(result["items"][0]["reason"], "exact")


def _snapshot(directory, *, prepare=None):
    live = directory / "source.db"
    with closing(ledger.Ledger(str(live))) as store, store.db as db:
        for pid, mid, label in ((101, 111, "左"), (102, 112, "右"), (103, 113, "退室")):
            db.execute("INSERT INTO patients(project_id,patient_name,fetch_state) VALUES(?,?,'complete')",
                       (pid, "架空 " + label))
            db.execute("INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,"
                       "body_text,body_state,content_hash,first_seen) VALUES(?,?,7,'見本職員',1000,?,'full',?,1000)",
                       (mid, pid, label + "見本の投稿", "ab" * 32))
            db.execute("INSERT INTO requests(project_id,source_message_id,source_hash,title,status,revision,"
                       "created_at,updated_at) VALUES(?,?,?,?,'open',1,1000,1000)",
                       (pid, mid, "ab" * 32, label + "見本の依頼"))
            db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                       "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,3,1,1,1)",
                       (f"{mid:032x}", f"urgent:{mid}", "urgent", pid, mid))
            db.execute("INSERT INTO attachments(message_id,name,local_path) VALUES(?,?,?)",
                       (mid, label + "見本資料.pdf", "非公開の保管先"))
        db.execute("INSERT INTO attachments(message_id,file_id,name,state) "
                   "VALUES(111,'retired','旧見本資料.pdf','withdrawn')")
        db.execute("UPDATE patients SET fetch_reason='access_revoked' WHERE project_id=103")
        db.execute("UPDATE patients SET project_type='medical', karte_id=21 WHERE project_id=101")
        db.execute("INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,body_text,"
                   "body_state,content_hash,first_seen) VALUES(210,101,7,'見本職員',1011,'削除見本','deleted',?,1000)",
                   ("bc" * 32,))
        db.execute("INSERT INTO attachments(message_id,name) VALUES(210,'削除見本.pdf')")
        for mid, pid, state, label in ((211, 101, "full", "合成疾患甲"), (212, 102, "full", "合成疾患乙"),
                                        (213, 103, "full", "合成疾患丙"), (214, 101, "deleted", "合成疾患丁"),
                                        (215, 101, "full", "合成疾患戊")):
            body = "病名: " + label
            digest = f"{mid:064x}"
            db.execute("INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,body_text,"
                       "body_state,content_hash,first_seen) VALUES(?,?,7,'架空',1020,?,?,?,1000)",
                       (mid, pid, body, state, digest))
            store.artifact_add_tx(
                "extract_v1", json.dumps({"patient_context": local_chat_view.extract_context(body)}),
                project_id=pid, message_id=mid,
                meta={"hash": digest if mid != 215 else "ab" * 32, VERSION_KEY: CURRENT_VERSION})
        db.execute("UPDATE patients SET project_type='medical', karte_id=22 WHERE project_id=102")
        definition = {"lab_test_item": {"id": 55, "name": "合成測定", "unit": "架空単位"}}
        base = {"contract": "project-metadata/1", "scope": "karte", "entity_id": 21,
                "complete": True, "reason": None, "http_status": None, "attempted_at": 1000}
        pin = store.artifact_add_tx(ARTIFACT_KIND, json.dumps({
            **base, "dataset": "observation_items", "item_id": None,
            "rows": normalize_rows("observation_items", [definition]), "definition": None}), project_id=101)
        day = datetime(2026, 10, 7, tzinfo=timezone(timedelta(hours=9)))
        values = [{"observation_issued_at": (day - timedelta(hours=i)).isoformat(), "scalar": 70001 + i}
                  for i in range(407)]
        store.artifact_add_tx(ARTIFACT_KIND, json.dumps({
            **base, "dataset": "observation_values", "item_id": 55,
            "rows": normalize_rows("observation_values", values), "definition": definition,
            "definition_source": "observation_items", "definition_source_artifact_id": pin}), project_id=101)
        db.execute("UPDATE patients SET karte_summary_failed_at=8011 WHERE project_id=101")
        for project, karte, text in ((101, 21, "初回の連携文"), (101, 21, "最後に取得した連携文"),
                                     (102, 22, "前の連携文"), (102, 23, "別カルテの連携文")):
            store.artifact_add_tx("karte_summary", json.dumps({"comment": text, "empty": False}),
                                  project_id=project, meta={"karte_id": karte})
        for key, pid, mids, note, state in (
                ("shown", 101, [111], "有効なシグナル文", "open"),
                ("deleted", 101, [210, 111], "削除したシグナル文", "open"),
                ("foreign", 101, [112], "別ルームのシグナル文", "open"),
                ("revoked", 103, [113], "退室したシグナル文", "open"),
                ("closed", 102, [112], "旧シグナル文", "open"),
                ("closed", 102, [112], "解消済みシグナル文", "resolved")):
            store.artifact_add_tx("signal_v1", json.dumps({
                "project_id": pid, "state": state, "type": "request_overdue", "evidence": {"message_ids": mids},
                "detected_at": 1050, "note": note}), project_id=pid, meta={"key": key})
        if prepare:
            prepare(store)
    return ledger.publish_snapshot(str(live), str(directory / "snapshots"))


class SearchReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        cls.snapshot = _snapshot(root)
        cls.database = root / "homecare.db"
        with closing(kit.connect(cls.database)) as db:
            cls.actor = kit.first_staff(db, name="架空 管理")["staff_id"]
            sender = kit.staff(db, cls.actor, name="架空 担当")["staff_id"]
            cls.other = kit.staff(db, cls.actor, name="架空 第三者")["staff_id"]
            cls.events = [homecare_schedule.create(db, kit.REGISTRY, {
                "kind": next(iter(kit.REGISTRY.event_kinds)), "staff_id": staff, "title": "全社連絡会",
                "event_date": "2026-12-24", "all_day": True}, actor=cls.actor) for staff in (cls.actor, sender)]
            cls.left = kit.patient(db, cls.actor, name="架空 左", kana="カクウ ヒダリ", address="左見本町")["patient_id"]
            right = kit.patient(db, cls.actor, name="架空 右", kana="カクウ ミギ", address="右見本町")["patient_id"]
            cls.right = right
            visit = homecare_visits.create(db, kit.REGISTRY, {
                "patient_id": cls.left, "kind": "pharmacy.home_visit", "visit_date": "2026-12-24",
                "staff_id": cls.actor}, actor=cls.actor)
            with homecare_store.transaction(db):
                cls.record = pharmacy_records_reports.create_tx(db, {
                    "visit_id": visit["visit_id"], "patient_id": cls.left, "contact_physician": "合成の医師向け提案",
                    "contact_team": "合成の多職種向け連絡", "adverse_event": "unknown", "leftover_adjustment": "needed",
                }, actor=cls.actor)
            episode = pharmacy_episodes.create_episode(db, {"visit_id": visit["visit_id"], "accompanying": "unknown"},
                                                        actor=cls.actor)
            cls.work = pharmacy_episodes.create_work_item(db, {
                "episode_id": episode["episode_id"], "kind": "entry", "title": "合成の薬歴入力",
                "due_date": "2026-12-25", "assignee_staff_id": sender}, actor=cls.actor)
            for patient, project in ((cls.left, 101), (right, 102)):
                homecare_links.link(db, patient, project, actor=cls.actor, reason="合成試験")
            dm = homecare_messages.create(db, {"channel": "direct", "title": "個別の合成記録",
                                              "body": "見本の共有", "mentions": [sender]}, actor=cls.actor)
            cls.thread = dm["message_id"]
            homecare_messages.create(db, {"parent_id": cls.thread, "body": "見本の返信"}, actor=sender)
            homecare_messages.create(db, {"patient_id": cls.left, "channel": "patient",
                                          "body": "見本の診療連絡"}, actor=sender)
            task = homecare_tasks.create(db, {"patient_id": right, "title": "右見本", "checklist": ["右見本の手順"]},
                                         actor=sender)
            cls.comment = homecare_tasks.comment(db, task["task_id"], "右見本の追記", actor=cls.actor)
            pharmacy_prescriptions.create(db, {"patient_id": cls.left, "issued_on": "2026-11-08",
                                               "institution": "架空処方元",
                                               "lines": [line("合成薬A", days=7), line("合成薬B", days=7)]},
                                          actor=cls.actor)
            cls.coverage = pharmacy_coverages.create(db, {
                "patient_id": cls.left, "kind": "medical", "started_on": "2026-10-01",
                "confirmed_on": "2026-09-30", "confirmed_method": "card", "note": "照合用の保険",
            }, actor=cls.actor)
            cls.contact = pharmacy_cooperation.save_contact(db, {
                "patient_id": cls.left, "received_at": "合成日時", "caller_kind": "patient",
                "subject": "照合用の連絡", "response_kind": "advice",
            }, actor=cls.actor)
            cls.incident = pharmacy_cooperation.save_incident(db, {
                "patient_id": cls.left, "occurred_at": "合成日時", "incident_kind": "near_miss",
                "scene": "mcs", "summary": "照合用の報告",
            }, actor=cls.actor)
            pharmacy_cooperation.save_enrollment(db, {"patient_id": cls.left, "status": "preparing"}, actor=cls.actor)
            cls.case = pharmacy_cooperation.create_case(db, {"patient_id": cls.left, "reason": "照合用の代行"},
                                                       actor=cls.actor)
            with db:
                db.execute("BEGIN")
                for pid, mid, title in ((101, 111, "左見本"), (101, 210, "削除見本"), (103, 113, "退室見本")):
                    homecare_notifications.emit_tx(
                        db, recipients=[cls.actor], category="mcs_post", title=title + "通知",
                        entity_type="mcs_message", entity_id=mid, project_id=pid, mcs_message_id=mid,
                        dedupe_key=f"synthetic-{mid}")

    def setUp(self):
        self.server = SimpleNamespace(snapshot=self.snapshot, homecare=self.database, homecare_registry=kit.REGISTRY,
                                      tailnet_host="synthetic.invalid", read_only=False, allowed=None)
        self.enterContext(patch.object(local_chat_view, "_settings", return_value=({"attachment_ocr": {"enabled": False}}, "test")))
        self.enterContext(patch.object(periodic_summary_view, "enabled", return_value=True))

    def read(self, text="見本", query="group=all", *, actor=None, headers=None, logged=True, status=200):
        answers = []
        self.audit = []
        handler = chat.ChatHandler.__new__(chat.ChatHandler)
        handler.server = self.server
        handler.user = {"staff_id": actor or self.actor} if self.server.tailnet_host else None
        handler._error = handler._json = lambda code, data: answers.append((code, data))
        handler._audit = lambda *args, **kw: self.audit.append(kw) or logged
        handler.headers = Message()
        for value in [quote(text)] if headers is None else headers:
            handler.headers[local_chat_search.HEADER] = value
        handler._mcs("search-all", query)
        self.assertEqual(len(answers), 1)
        self.assertEqual(answers[0][0], status)
        return answers[0][1]

    def test_only_visible_sources_and_ids_are_returned_or_logged(self):
        result = self.read()
        self.assertEqual(result["missing"], [])
        self.assertEqual({group["source"]: group["problem"] for group in result["groups"] if group.get("problem")},
                         {"registered": "incomplete", "drugs": "unavailable", "background": "incomplete",
                          "measurements": "incomplete",
                          "handoffs": "incomplete", "signals": "incomplete"})
        self.assertTrue({"chat", "profiles", "messages", "tasks", "notifications", "requests", "attachments"}
                        <= {item["source"] for item in result["items"]})
        self.assertIn("左見本通知", str(result))
        for hidden in ("退室", "削除見本", "非公開の保管先", "login", "snapshot_json"):
            self.assertNotIn(hidden, str(result))
        self.assertNotIn("query", result)
        self.assertEqual(len(self.audit), 1)
        self.assertEqual(set(self.audit[0]["patients"]), {101, 102})
        self.assertTrue(self.audit[0]["query"])
        self.assertNotIn("見本", str(self.audit))
        self.assertEqual(self.read(logged=False, status=503), "access_log_unavailable")

    def test_withdrawn_filename_is_hidden_but_other_files_on_the_same_post_still_match(self):
        self.server.allowed = {101}
        for group in ("all", "attachments"):
            with self.subTest(group=group):
                result = self.read("見本資料", "group=" + group)
                self.assertEqual(result["missing"], [])
                self.assertEqual([(item["message_id"], item["title"]) for item in result["items"]],
                                 [(111, "左見本資料.pdf")])
                files = [g for g in result["groups"] if g["source"] == "attachments"]
                self.assertEqual(files, [{"source": "attachments", "count": 1, "more": False}])

    def test_filename_coverage_uses_only_authorized_room_history_not_ocr_or_body_state(self):
        def prepare(store):
            store.db.execute("UPDATE patients SET history_floor=-1")
            store.db.execute("UPDATE patients SET fetch_state='incomplete',history_floor=20 WHERE project_id IN (101,103)")
            store.db.execute("UPDATE messages SET body_state='pending' WHERE message_id=112")

        self.server.snapshot = _snapshot(Path(self.enterContext(TemporaryDirectory())), prepare=prepare)
        for allowed, expected in ((None, 1), ({101}, 1), ({102}, 0), ({103}, 0), (set(), 0)):
            self.server.allowed = allowed
            with self.subTest(allowed=allowed):
                whole = self.read("合成空欄", "group=all")
                only = self.read("合成空欄", "group=attachments")
                self.assertEqual(whole["coverage"]["rooms_incomplete"], expected)
                self.assertEqual(only["coverage"], {"rooms_incomplete": expected, "range_complete": not expected})
                self.assertEqual(only["items"], [])
                self.assertFalse(only["missing"])

    def test_summary_and_followup_reads_are_batched_and_keep_room_post_pairs(self):
        def prepare(store):
            entries = []
            section = next(iter(periodic_summary_view.SECTIONS))
            for i in range(200):
                pid, mid = ((101, 111), (102, 112), (101, 210), (103, 113), (101, 112))[i % 5]
                entries.append(dict(project_id=pid, message_id=mid, posted_at=123, section=section, summary="合成のまとめ"))
                store.db.execute("INSERT INTO followup_items(item_id,source_key,kind,project_id,message_id,priority,"
                                 "first_seen_at,last_seen_at,opened_at) VALUES(?,?,?,?,?,3,1,1,1)",
                                 (f"{2000+i:032x}", f"urgent:{2000+i}", "urgent", pid, mid))
            store.artifact_add_tx(periodic_summary_view.KIND, json.dumps({"slot": "2026-10-01", "entries": entries}))

        self.server.snapshot = _snapshot(Path(self.enterContext(TemporaryDirectory())), prepare=prepare)
        view = local_chat_search.View
        reads = []

        def counted(path):
            opened = view(path)
            opened.db.set_trace_callback(lambda sql: reads.append(sql.lower()) if "patients" in sql.lower() else None)
            return opened

        with patch.object(local_chat_search, "View", counted):
            for allowed in (None, {101}):
                self.server.allowed = allowed
                expected = {(101, 111), (102, 112)} if allowed is None else {(101, 111)}
                for source in ("summaries", "followups"):
                    with self.subTest(source=source, allowed=allowed):
                        reads.clear()
                        found = self.read("架空", "group=" + source + "&limit=100")
                        self.assertEqual({(item["project_id"], item["message_id"]) for item in found["items"]}, expected)
                        self.assertEqual(found["groups"][0]["count"], len(expected) * (40 if source == "summaries" else 41))
                        self.assertLessEqual(len(reads), 10)

    def test_current_handoffs_and_open_signals_recheck_all_references(self):
        for source, term, text in (("handoffs", "連携文", "最後に取得した連携文"),
                                   ("signals", "シグナル文", "有効なシグナル文")):
            for group in ("all", source):
                result = self.read(term, "group=" + group)
                self.assertEqual([(r["project_id"], r["excerpt"]) for r in result["items"]], [(101, text)])
                row = result["items"][0]
                self.assertEqual(row["source"], source)
                if source == "signals":
                    self.assertEqual(row["message_id"], 111)
                else:
                    self.assertTrue(row["last_obtained"])
        self.server.allowed = {102}
        for term in ("連携文", "シグナル文"):
            self.assertEqual(self.read(term)["items"], [])

    def test_scoped_signal_search_does_not_decode_other_rooms_or_keep_all_states(self):
        import signal_store

        class State(dict):
            pass

        self.server.allowed = {101}
        decode = signal_store.signal_content
        refs = []

        def tracked(raw, pid):
            self.assertEqual(pid, 101)
            if len(refs) >= 2:
                self.assertIsNone(refs[-2]())  # Only the immediately preceding loop variable can still be live.
            state = State(decode(raw, pid))
            refs.append(weakref.ref(state))
            return state

        with patch.object(signal_store, "signal_content", tracked):
            result = self.read("シグナル文", "group=signals")
        self.assertEqual([item["message_id"] for item in result["items"]], [111])
        self.assertEqual(len(refs), 3)
        self.assertTrue(all(ref() is None for ref in refs))

    def test_background_reuse_never_skips_scope_post_or_settings_checks(self):
        def hits(term="合成疾患"):
            return [(r["project_id"], r["message_id"]) for r in self.read(term, "group=background")["items"]]

        with patch.object(local_chat_view, "_settings", return_value=({"search_fixture": 1}, "test")), \
                patch.object(patient_context_view, "evidence", wraps=patient_context_view.evidence) as read:
            self.assertEqual(hits(), [(101, 211), (102, 212)])
            self.assertEqual(read.call_count, 2)
            self.assertEqual(hits("架空 左"), [])
            self.assertEqual(hits("左 合成疾患甲"), [(101, 211)])
            self.server.allowed = {102}
            self.assertEqual(hits(), [(102, 212)])
            with patch("care_search_view.SnapshotSearch.visible_post", return_value=False):
                self.assertEqual(hits(), [])
            self.assertEqual(read.call_count, 2)
            with patch.object(local_chat_view, "_settings", return_value=({"search_fixture": 2}, "test")):
                self.assertEqual(hits(), [(102, 212)])
            self.assertEqual(read.call_count, 3)
        with patch.object(local_chat_view, "_settings", return_value=(None, "missing")):
            result = self.read("合成疾患", "group=background")
        self.assertFalse(result["items"])
        self.assertEqual(result["groups"][0]["problem"], "unavailable")

    def test_measurements_require_supported_patient_source_and_unambiguous_correction(self):
        self.server.allowed = {101}
        row = {"project_id": 101, "message_id": 111, "state": "observed", "subject": "patient",
               "verification": "quote_supported", "kind": "vital", "key": "sbp", "unit": "mmHg",
               "measured_on": "2026-10-02", "posted_at": "2026-10-03T06:32:00+09:00", "value": 132}
        rows = [row, {**row, "value": 118, "state": "history"}, {**row, "subject": "family"},
                {**row, "message_id": 210}, {**row, "verification": "unsupported"}, {**row, "project_id": 102}]
        raw = {"coverage": {"reader_state": "bounded", "scope_state": "observed"}, "records": rows}
        with patch("measurement_reader.patient_scope_valid", return_value=True), \
                patch("measurement_reader.read_measurements", return_value=raw), \
                patch.object(local_chat_view, "_settings", return_value=({"search_fixture": 3}, "test")):
            result = self.read("収縮期血圧")
            self.assertEqual([(r["message_id"], r["excerpt"], r["historical"]) for r in result["items"]], [
                (111, "132 mmHg 2026-10-02", False), (111, "118 mmHg 2026-10-02", True)])
            self.assertEqual(self.read("架空 左", "group=measurements")["items"], [])
            self.assertEqual(len(self.read("血圧 118", "group=measurements")["items"]), 1)
            raw["coverage"]["correction_candidates"] = 1
            with patch.object(local_chat_view, "_settings", return_value=({"search_fixture": 4}, "test")):
                held = self.read("血圧", "group=measurements")
            self.assertFalse(held["items"])
            self.assertEqual(held["groups"][0]["problem"], "incomplete")

    def test_registered_match_opens_the_authorized_page_only(self):
        hit, = self.read("合成測定 70216", "group=registered")["items"]
        self.assertEqual((hit["project_id"], hit["dataset"], hit["dataset_index"], hit["row_index"]),
                         (101, "observation_values", 2, 215))
        self.assertFalse(self.read("架空 左", "group=registered")["items"])
        self.assertNotIn("lab_test_item", str(hit))

        def page(target="", allowed=None, route="registered"):
            with patch("mcs_util.config_read_state", return_value=({}, "missing")):
                return chat.response(self.snapshot, allowed, route, "project=101" + target)

        full = page()
        self.assertNotIn("row_start", full)
        self.assertEqual(len(full["datasets"][2]["rows"]), 200)
        for row, start, length in ((0, 0, 200), (199, 0, 200), (200, 200, 200), (215, 200, 200),
                                    (399, 200, 200), (400, 400, 7), (406, 400, 7)):
            part = page("&registered_at=2." + str(row), {101})
            self.assertEqual((part["dataset_index"], part["row_start"]), (2, start))
            record, = part["datasets"]
            self.assertEqual((record["rows_total"], len(record["rows"])), (407, length))
            self.assertEqual(record["rows"][row - start]["scalar"], 70001 + row)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            page("&registered_at=2.215", {102})
        for invalid in ("", "0", "2.407", "9.0", "0.0.1", "-1.0", "0.-1", "0.２", "0.1000000000",
                        "0.3&registered_at=2.8"):
            with self.assertRaises(ValueError):
                page("&registered_at=" + invalid)
        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            page("&registered_at=2.2", route="counts")

    def test_notification_visibility_is_batched_without_mixing_rooms_or_reviving_deleted_posts(self):
        directory = self.enterContext(TemporaryDirectory())
        self.server.homecare = Path(directory) / "homecare.db"
        with closing(kit.connect(self.database)) as original, closing(kit.connect(self.server.homecare)) as db:
            original.backup(db)
            with homecare_store.transaction(db):
                for index in range(320):
                    pid, mid = ((101, 111), (102, 112), (101, 210), (103, 113), (101, 112))[index % 5]
                    homecare_notifications.emit_tx(
                        db, recipients=[self.actor], category="mcs_post", title=f"合成まとめ通知{index}",
                        entity_type="mcs_message", entity_id=mid, project_id=pid, mcs_message_id=mid,
                        dedupe_key=f"batch-notice-{index}")
        reads = []
        view = local_chat_search.View

        def counted(path):
            opened = view(path)
            opened.db.set_trace_callback(lambda sql: reads.append(1) if "messages" in sql.lower() else None)
            return opened

        with patch.object(local_chat_search, "View", counted):
            for allowed, count, pairs in ((None, 128, {(101, 111), (102, 112)}), ({101}, 64, {(101, 111)})):
                self.server.allowed = allowed
                reads.clear()
                found = self.read("合成まとめ通知", "group=notifications&limit=100")
                self.assertEqual(found["groups"][0]["count"], count)
                self.assertEqual(len(found["items"]), min(count, 100))
                self.assertEqual({(item["project_id"], item["message_id"]) for item in found["items"]}, pairs)
                self.assertLessEqual(len(reads), 6)

    def test_read_reply_and_edit_previews_follow_the_archived_source(self):
        with closing(kit.connect(self.database)) as db:
            root = homecare_messages.create(db, {"body": "架空の連絡先頭"}, actor=self.actor)["message_id"]
            sibling = homecare_messages.create(db, {"parent_id": root, "body": "架空の別返信"}, actor=self.other)
            reply = homecare_messages.create(db, {"parent_id": root, "body": "架空の取下前本文"}, actor=self.other)
            edited = homecare_messages.update(db, reply["message_id"], {
                "version": reply["version"], "body": "@全員 架空の取下後追記"}, actor=self.other)

            def notices(term):
                return [item["notification_id"] for item in self.read(term, "group=notifications")["items"]]

            original, = notices("取下前本文")
            edit, = notices("取下後追記")
            self.assertNotEqual(original, edit)
            homecare_notifications.mark_read(db, [original, edit], actor=self.actor)
            self.assertEqual(notices("取下前本文"), [original])
            self.assertEqual(notices("取下後追記"), [edit])
            homecare_messages.archive(db, reply["message_id"], actor=self.other, version=edited["version"])
            # Before this fix the archive left both read rows in the live inbox.
            db.execute("UPDATE staff_notifications SET dismissed_at=NULL WHERE notification_id IN (?,?)",
                       (original, edit))
            self.assertEqual(notices("取下前本文"), [])
            self.assertEqual(notices("取下後追記"), [])
            self.assertEqual(self.read("架空の取下")["items"], [])
            self.assertEqual(len(notices("架空の別返信")), 1)
            self.assertEqual(self.read("架空の別返信", "group=messages")["items"][0]["root_id"], root)
            homecare_messages.archive(db, root, actor=self.actor, version=1)
            self.assertEqual(notices(sibling["body"]), [])

    def test_scope_actor_and_channel_are_all_required(self):
        thread = self.read("返信", "group=messages")["items"]
        self.assertEqual([item["root_id"] for item in thread], [self.thread])
        self.assertEqual(self.read("返信", actor=self.other)["items"], [])
        self.assertNotIn("共有", str(self.read(actor=self.other)))
        self.assertEqual(self.read(query=f"group=messages&actor={self.other}", status=400), "actor_required")
        self.read(query=f"group=all&scope=mine&actor={self.other}", status=400)
        scoped = self.read(query=f"group=all&scope=person:{self.left}")
        self.assertIn("診療連絡", str(scoped))
        for hidden in ("右見本", "見本の返信", "見本の共有"):
            self.assertNotIn(hidden, str(scoped))
        self.server.allowed = {102}
        self.assertEqual(self.read("左")["items"], [])
        self.assertEqual(self.read("合成薬")["items"], [])
        self.assertEqual(self.read("手順", "group=tasks")["items"][0]["title"], "右見本")
        comment = self.read("追記", "group=tasks")["items"][0]
        self.assertEqual(comment["kind"], "comment")
        self.assertEqual(comment["comment_id"], self.comment["comment_id"])

    def test_staff_event_links_name_one_visible_occurrence_even_when_titles_match(self):
        rows = self.read("全社連絡会", "group=events")["items"]
        self.assertEqual({(row["event_id"], row["event_created_at"], row["date"]) for row in rows},
                         {(row["event_id"], row["created_at"], row["event_date"]) for row in self.events})
        self.assertEqual(self.read("全社連絡会", f"group=all&scope=person:{self.left}")["items"], [])
        self.server.allowed = {101}
        self.assertEqual(self.read("全社連絡会")["items"], [])

    def test_prescription_once_and_name_only_hides_private_profile_fields(self):
        hits = self.read("ひだり 合成薬")["items"]
        self.assertEqual([row["source"] for row in hits], ["prescriptions"])
        self.assertTrue(all(drug in hits[0]["title"] for drug in ("合成薬A", "合成薬B")))
        patients = self.read("かくう　ひだり")
        self.assertEqual(patients["items"][0]["source"], "patients")
        self.assertNotIn("左見本町", str(patients))
        self.assertIn("左見本町", str(self.read("見本町", "group=profiles")))

    def test_prescription_strengths_preserve_decimal_and_unit_boundaries(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.server.homecare = directory / "strengths.db"
        strengths = ("15mg", "2.5mg", "0.5mg", "5.0mg", "５ｍｇ", "5mg/10mL", "50mg", "5μg", "1005mg")
        with closing(kit.connect(self.server.homecare)) as db:
            self.actor = kit.first_staff(db)["staff_id"]
            patient = kit.patient(db, self.actor, name="合成 左", kana="ゴウセイ ヒダリ")["patient_id"]
            for index, strength in enumerate(strengths):
                create = create_separate if index else pharmacy_prescriptions.create
                create(db, {
                    "patient_id": patient, "issued_on": "2026-11-08", "institution": "見本処方元",
                    "note": "見本の別表記 1,005mg" if strength == "1005mg" else "",
                    "lines": [line("合成錠" + strength, days=7)]}, actor=self.actor)

        def titles(term):
            result = self.read(term, "group=prescriptions&limit=100")
            self.assertNotIn("\\u0000", json.dumps(result))
            self.assertNotIn("690000001", str(result))
            self.assertFalse(result["truncated"])
            return {row["title"].removeprefix("合成錠") for row in result["items"]}

        for term in ("5mg", "５ ｍｇ", "5.00mg", "ひだり 5mg", "見本処方元 5mg", "2026-11 5mg", "合成錠5mg"):
            self.assertEqual(titles(term), {"5.0mg", "５ｍｇ", "5mg/10mL"}, term)
        # What is marked is what was compared: whole amounts with a unit, plain text without one.
        marked = {hit["title"]: hit["highlight"] for hit in self.read("5 ｍｇ", "group=prescriptions&limit=100")["items"]}
        self.assertEqual({title: [title[a:b] for a, b in found["title"]] for title, found in marked.items()},
                         {"合成錠5.0mg": ["5.0mg"], "合成錠５ｍｇ": ["５ｍｇ"], "合成錠5mg/10mL": ["5mg"]})
        unitless = self.read("合成錠15", "group=prescriptions&limit=100")["items"]
        self.assertEqual([hit["title"] for hit in unitless], ["合成錠15mg"])
        self.assertNotIn("highlight", unitless[0])
        self.assertEqual(titles("0.5mg"), {"0.5mg"})
        self.assertEqual(titles("5μg"), {"5μg"})
        self.assertEqual(titles("5mg/10ml"), {"5mg/10mL"})
        self.assertEqual(titles("1,005mg"), {"1005mg"})
        self.assertEqual(titles("1005mg"), {"1005mg"})
        self.assertEqual(titles("2026-11"), set(strengths))
        self.assertEqual(titles("みぎ 5mg"), set())

    def test_prescription_excerpt_uses_the_matching_strength_beyond_the_visible_title(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.server.homecare = directory / "long.db"
        with closing(kit.connect(self.server.homecare)) as db:
            self.actor = kit.first_staff(db)["staff_id"]
            patient = kit.patient(db, self.actor, name="合成 左", kana="ゴウセイ ヒダリ")["patient_id"]
            names = ["架空錠15mg", *(f"見本の別候補{i}錠" for i in range(15)), "合成錠５．００ｍｇ"]
            pharmacy_prescriptions.create(db, {
                "patient_id": patient, "issued_on": "2026-11-08", "institution": "見本処方元", "note": "合成メモ" * 50,
                "lines": [line(name, days=7) for name in names]}, actor=self.actor)
        for query in ("5mg", "5 mg", "合成錠5mg", "ひだり 5.0mg", "見本処方元 5mg"):
            page = self.read(query, "group=prescriptions")
            hit, = page["items"]
            self.assertNotIn("５．００ｍｇ", hit["title"])
            self.assertEqual(hit["match_text"], "５．００ｍｇ")
            self.assertIn("合成錠５．００ｍｇ", hit["excerpt"])
            self.assertNotIn("15mg", hit["excerpt"])

    def test_prescription_codes_are_searchable_but_not_quoted_in_the_result(self):
        for query in ("合成薬", "690000001", "ひだり 690000001"):
            page = self.read(query, "group=prescriptions")
            self.assertEqual(len(page["items"]), 1)
            self.assertIn("合成薬A", page["items"][0]["title"])
            self.assertNotIn("690000001", str(page))
        self.assertEqual(self.read("690", "group=prescriptions")["items"], [])

    def test_dictionary_search_ranks_before_limit_and_keeps_alias_and_strength_on_one_entry(self):
        from copy import deepcopy
        import drug_map
        from medications_testkit import DOCUMENT, _dictionary

        directory = Path(self.enterContext(TemporaryDirectory()))
        document = deepcopy(DOCUMENT)
        sample = document["entries"][0]
        document["entries"] = [
            {**sample, "id": f"fiction-{i:03d}", "display": f"架空薬錠{i}mg", "aliases": ["合成別名", f"別の名前{i}"]}
            for i in range(1, 121)]
        document["entries"].extend((
            {**sample, "id": "fiction-121", "display": "架空薬", "aliases": ["見本名"]},
            {**sample, "id": "fiction-122", "display": "架空薬錠2.5mg", "aliases": ["合成別名"]}))
        dictionary = _dictionary(directory, document)
        cfg = {"drug_map": {"path": str(directory / "fictional-drug-map.json"), "sha256": dictionary.sha256}}
        progress = {"dictionary": [dictionary.dict_id, dictionary.sha256, False, drug_map.RESOLVER_VERSION]}
        self.enterContext(patch.object(local_chat_view, "_settings", return_value=(cfg, "test")))
        self.enterContext(patch.object(drug_map, "read_annotation_progress", return_value=progress))
        for group in ("all", "drugs&limit=100"):
            result = self.read("架空薬", "group=" + group)
            hits = [item for item in result["items"] if item["source"] == "drugs"]
            data = next(row for row in result["groups"] if row["source"] == "drugs")
            self.assertEqual(data, {"source": "drugs", "count": 122, "more": True})
            self.assertEqual(len(hits), 100 if group != "all" else care_search.GROUP_LIMIT)
            self.assertEqual((hits[0]["title"], hits[0]["reason"]), ("架空薬", "exact"))
        for query in ("合成別名 ５ｍｇ", "5.0mg 合成別名", "架空薬錠5", "5mg", "5 mg", "別の名前5 5mg", "fiction-005"):
            result = self.read(query, "group=drugs")
            self.assertEqual([item["title"] for item in result["items"]], ["架空薬錠5mg"], query)
            self.assertFalse(result["truncated"])
        self.assertIn("合成別名", self.read("合成別名 5mg", "group=drugs")["items"][0]["excerpt"])
        self.assertEqual(self.read("見本名 5mg", "group=drugs")["items"], [])

        import care_search_view
        with patch.object(care_search_view.SnapshotSearch, "_check_time",
                          side_effect=[None, None, sqlite3.OperationalError("interrupted")]):
            group = self.read("架空薬", "group=drugs")["groups"][0]
            self.assertEqual(group["problem"], "interrupted")

    def test_dictionary_search_respects_approval_and_never_prints_receipt_codes(self):
        import drug_map
        from medications_testkit import _dictionary, _source_document

        directory = Path(self.enterContext(TemporaryDirectory()))
        document = _source_document()
        document["entries"][0]["aliases"].append("900000001")
        dictionary = _dictionary(directory, document)
        cfg = {"drug_map": {"path": str(directory / "fictional-drug-map.json"), "sha256": dictionary.sha256}}
        self.enterContext(patch.object(local_chat_view, "_settings", return_value=(cfg, "test")))
        self.enterContext(patch("drug_search_file.path", return_value=directory / "absent"))
        progress = {"dictionary": [dictionary.dict_id, dictionary.sha256, False, drug_map.RESOLVER_VERSION]}
        for state in (progress, None):
            with patch.object(drug_map, "read_annotation_progress", return_value=state):
                for query in ("900000001", "架空製品 ５ｍｇ"):
                    result = self.read(query, "group=drugs")
                    self.assertEqual([item["title"] for item in result["items"]], ["架空製品錠5mg"])
                    self.assertNotIn("900000001", str(result))
                expected = ["【般】架空5mg錠"] if state else []
                result = self.read("架空ブランド", "group=drugs")
                self.assertEqual([item["title"] for item in result["items"]], expected)
        del document["source"]["approved_by"]
        cfg["drug_map"]["sha256"] = _dictionary(directory, document).sha256
        result = self.read("架空製品", "group=drugs")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["groups"][0]["problem"], "unavailable")

    def test_adopted_search_tracks_the_approved_display_not_the_old_name_or_a_partial_dose(self):
        from medications_testkit import _dictionary, _source_document
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.server.homecare = directory / "adopted.db"
        with closing(kit.connect(self.server.homecare)) as db, db:
            self.actor = kit.first_staff(db)["staff_id"]
            db.executemany(
                "INSERT INTO pharmacy_adopted_drugs(code_system,drug_code,name,adopted_at,adopted_by,removed_at,"
                "created_at,updated_at) VALUES('mhlw_medicine',?,?,1,?,?,1,1)",
                [("900000002", "合成の旧名", self.actor, None), ("900000005", "架空錠15mg", self.actor, None),
                 ("900000006", "見本液15mg/5mL", self.actor, None), ("900000001", "外した薬", self.actor, 2)])
        document = _source_document()
        document["entries"][1]["products"] = [
            {"medicine": "900000002", "name": "架空後発錠5mg", "unit": "錠", "form_code": "1"}]
        dictionary = _dictionary(directory, document)
        cfg = {"drug_map": {"path": str(directory / "fictional-drug-map.json"), "sha256": dictionary.sha256}}
        with patch("mcs_util.config_read_state", return_value=(cfg, "read")), \
                patch("drug_search_file.path", return_value=directory / "not-configured"):
            for query in ("架空後発", "【般】", "架空ブランド", "５ｍｇ", "5 mg", "架空 5", "900000002", "00002"):
                page = self.read(query, "group=adopted")
                self.assertEqual([hit["title"] for hit in page["items"]], ["架空後発錠5mg"], query)
                self.assertIn("【般】架空5mg錠", page["items"][0]["excerpt"])
                self.assertNotIn("900000002", str(page))
                self.assertFalse(page["truncated"])
            found = self.read("5 mg", "group=adopted")["items"][0]["highlight"]
            self.assertEqual(found["title"], [[5, 8]])
            self.assertNotIn("highlight", self.read("架空後発", "group=adopted")["items"][0])
            for query in ("合成の旧名", "002", "外した薬", "架空製品", "0.5mg"):
                self.assertEqual(self.read(query, "group=adopted")["items"], [], query)
            self.assertEqual(self.read("15mg", "group=adopted")["items"][0]["status"], "unlisted")
        with patch("mcs_util.config_read_state", return_value=({}, "unreadable")):
            page = self.read("合成の旧名", "group=adopted")
            self.assertEqual(page["items"][0]["status"], "recorded")
            self.assertEqual(page["groups"][0]["problem"], "incomplete")
            self.assertEqual(self.read("架空後発", "group=adopted")["items"], [])

    def test_register_links_identify_the_record_within_its_type_and_authorized_patient(self):
        hits = self.read("照合用", f"group=all&scope=person:{self.left}")["items"]
        self.assertEqual(len(hits), 4)
        for field, saved, source in (("coverage_id", self.coverage, "coverage"),
                                     ("contact_id", self.contact, "cooperation"),
                                     ("case_id", self.case, "cooperation"),
                                     ("incident_id", self.incident, "cooperation")):
            hit, = [hit for hit in hits if field in hit]
            self.assertEqual((hit["source"], hit["patient_id"], hit[field]), (source, self.left, saved[field]))
            self.assertEqual({"case_id", "contact_id", "incident_id", "coverage_id"} & hit.keys(), {field})
        self.server.allowed = {102}
        self.assertEqual(self.read("照合用")["items"], [])

    def test_one_older_record_keeps_the_patient_scope_and_list_filters(self):
        with closing(kit.connect(self.database)) as db:
            for route, field, row in (("cooperation/contacts", "contact_id", self.contact),
                                      ("cooperation/cases", "case_id", self.case),
                                      ("cooperation/incidents", "incident_id", self.incident),
                                      ("work-items", "work_item_id", self.work)):
                params = {"patient": str(self.left), "id": str(row[field])}
                result = pharmacy_api.read(db, route, params, allowed={101})
                self.assertFalse(result["more"])
                self.assertEqual([(x["patient_id"], x[field]) for x in result["items"]], [(self.left, row[field])])
                for invalid in ({"id": params["id"]}, dict(params, id="0"), dict(params, id="x")):
                    with self.assertRaisesRegex(ValueError, "bad_request"):
                        pharmacy_api.read(db, route, invalid)
                with self.assertRaisesRegex(ValueError, "project_not_allowed"):
                    pharmacy_api.read(db, route, params, allowed={102})
                for other in (dict(params, patient=str(self.right)), dict(params, id=str(row[field] + 1))):
                    self.assertEqual(pharmacy_api.read(db, route, other)["items"], [])
            filtered = {"patient": str(self.left), "id": str(self.case["case_id"]), "status": "declined"}
            self.assertEqual(pharmacy_api.read(db, "cooperation/cases", filtered)["items"], [])

    def test_record_search_includes_contact_text_but_not_selection_codes(self):
        for term in ("医師向け提案", "多職種向け連絡"):
            hit, = self.read(term, f"group=records&scope=person:{self.left}")["items"]
            self.assertEqual(hit["record_id"], self.record["record_id"])
            self.assertEqual(self.read(term, f"group=records&scope=person:{self.right}")["items"], [])
        for code in ("unknown", "needed"):
            self.assertEqual(self.read(code, "group=records")["items"], [])

    def test_visit_work_search_uses_the_visit_date_and_checks_the_patient_again(self):
        result, = self.read("薬歴入力 担当 2026-12-24", f"group=work&scope=person:{self.left}")["items"]
        self.assertEqual(result["date"], "2026-12-24")
        for field in ("patient_id", "visit_id", "work_item_id", "status"):
            self.assertEqual(result[field], self.work[field])
        self.assertEqual(self.read("薬歴入力", f"group=work&scope=person:{self.right}")["items"], [])
        self.server.allowed = {102}
        self.assertEqual(self.read("薬歴入力", "group=work")["items"], [])
        params = {"patient": str(self.left), "id": str(self.work["work_item_id"]), "on": result["date"]}
        with closing(kit.connect(self.database)) as db:
            def read(**changes):
                return pharmacy_api.read(db, "work-items", {**params, **changes}, allowed={101})["items"]

            self.assertEqual(read(), [self.work])
            for other in ({"on": "2026-12-25"}, {"status": "done"}, {"assignee": str(self.other)}):
                self.assertEqual(read(**other), [])
            for invalid in ({"on": "2026-12-32"}, {"on": ""}, {"patient": ""}):
                with self.assertRaisesRegex(ValueError, "bad_request"):
                    read(**invalid)

    def test_read_only_and_unselected_operator_never_obtain_restricted_groups(self):
        self.server.read_only = True
        with patch.object(local_chat_search.hc, "directory_snapshot", side_effect=AssertionError):
            found = self.read()
            self.assertIn("chat", {g["source"] for g in found["groups"]})
            self.assertFalse({"patients", "requests", "tasks", "messages"} & {g["source"] for g in found["groups"]})
            self.read(query="group=messages", status=400)
        self.server.read_only = False
        self.server.tailnet_host = None
        found = self.read()
        self.assertTrue(found["operator_required"])
        self.assertFalse({"tasks", "messages", "notifications", "files"} & {g["source"] for g in found["groups"]})
        self.assertIn("見本の返信", str(self.read(query=f"group=messages&actor={self.actor}")))
        self.read(query=f"group=messages&scope=mine&actor={self.actor}", status=400)

    def test_partial_reads_and_legacy_clients(self):
        with patch.object(local_chat_search.hc, "directory_snapshot", side_effect=sqlite3.OperationalError):
            result = self.read()
            self.assertEqual(result["missing"], ["ledger"])
            self.assertIn("見本の投稿", str(result))
        legacy = self.read(headers=[], query="q=" + quote("見本の投稿"))
        self.assertEqual([row["source"] for row in legacy["items"]], ["chat", "chat"])
        self.server.snapshot = None
        with patch.object(local_chat_search, "View", side_effect=AssertionError("no snapshot to open")):
            result = self.read()
        self.assertEqual(result["missing"], ["snapshot"])
        self.assertIn("見本の返信", str(result))
        self.assertNotIn("左見本通知", str(result))
        self.assertEqual(next(g["problem"] for g in result["groups"] if g["source"] == "notifications"), "incomplete")

    def test_ambiguous_or_invalid_request_is_not_a_wider_read(self):
        for params in ("", "group=unknown", "group=all&q=x", "group=all&group=messages", "group=all&scope=",
                       "group=chat&order=unsafe", "group=messages&limit=101", "group=all&actor=1&actor=1"):
            with self.subTest(params=params):
                self.read(query=params, status=400)
        for headers in (["%"], ["%FF"], [""], ["%00"], ["%20%20"], ["a", "b"], ["a" * 501]):
            with self.subTest(headers=headers):
                self.read(headers=headers, status=400)
