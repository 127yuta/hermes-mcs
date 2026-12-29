"""Synthetic generation-13 chat snapshots share the detail reader's records and source spans."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import clinical_values
import extract_validation
from extract_validation_vocab import SUMMARY_MAX_CHARS
from inference_version import CURRENT_VERSION, VERSION_KEY
import ledger
import local_chat_view as chat
import mcs_queries
import mcs_view
import patient_context
import post_summary
import read_model
from semantic_projection import PROJECTION_VERSION
import structured_view


DENIAL = "本人に発熱はありません"
REQUEST = "看護師へ、血圧が160を超えたら医師に連絡してください"
WALK = "本人は歩行に介助が必要です"
MEAL = "栄養：全量摂取。"
CONTACT = "連絡先：合成窓口"
BODY = f"📌合成の報告です。{DENIAL}。{REQUEST}。{WALK}。\n{MEAL}\n{CONTACT}"
PROSE = "本人は発熱あり。訪問を依頼。"


def _record(category, text, subject="patient", **extra):
    return dict(category=category, text=text, evidence=text, subject=subject, **extra)


def _seed(store, mid, body, extracted, *, version=13, rule=None, projection=None):
    digest = f"{mid:064x}"
    store.db.execute("""INSERT INTO messages(message_id,project_id,sender_id,sender_name,posted_at_ts,
                         body_text,body_state,content_hash) VALUES(?,11,7,'合成 職員',?,?,'full',?)""",
                     (mid, 1797559300 + mid, body, digest))
    for kind, doc, extra in (("extract_v1", rule, {}), ("extract_llm", extracted, {"extract_version": version}),
                             ("canonical_projection", projection, {"projection_version": PROJECTION_VERSION})):
        if doc is not None:
            store.artifact_add_tx(kind, json.dumps(doc, ensure_ascii=False), project_id=11, message_id=mid,
                                  meta={"hash": digest, VERSION_KEY: CURRENT_VERSION, **extra})


def _summary(message):
    return "\n".join(message["summary_lines"])


def _quotes(item, body):
    encoded = body.encode("utf-16-le")
    return [encoded[2 * start:2 * end].decode("utf-16-le") for start, end in item["spans"]]


class ChatRecordsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        path = root / "ledger.db"
        symptom = dict(text="発熱", evidence=DENIAL, subject="patient", status="ongoing", negated=True)
        request = dict(kind="request", to="看護師", action="医師に連絡", condition="血圧が160を超えたら", evidence=REQUEST)
        doc = extract_validation.validate({
            "summary": PROSE, "points": ["発熱あり"], "symptoms": [symptom], "requests": [request],
            "patient_context": [_record("adl", WALK)]}, BODY)
        rule = {"patient_context": patient_context.extract_context(BODY)}
        with closing(ledger.Ledger(str(path))) as store:
            with store.db as db:
                db.execute("INSERT INTO patients(project_id,patient_name,project_type,karte_id) "
                           "VALUES(11,'合成 試験','patient',1)")
                _seed(store, 1, BODY, doc, rule=rule)
                _seed(store, 2, BODY, doc, rule=rule, version=12)
                # Only the projection owns typed claims. Context additions stay additive.
                _seed(store, 3, BODY, doc, rule=rule, projection={"patient_context": [
                    _record("adl", WALK), _record("course", "合成の報告です")]})
                _seed(store, 4, "母は腰痛です。本人は眠いとのこと。咳は未確認。\n状態：\n外出。\n" + CONTACT, {
                    "summary": PROSE, "points": ["発熱あり"], "patient_context": [
                        _record("course", "母は腰痛です", "family"), _record("course", "本人は眠いとのこと"),
                        _record("course", "咳は未確認", unverified=True),
                        _record("course", "状態：\n外出。\n" + CONTACT), _record("contacts", CONTACT)]})
                _seed(store, 5, f"{DENIAL}。{DENIAL}。", {"summary": PROSE, "symptoms": [symptom]})
                _seed(store, 6, "合成の会議を調整中です。", {"summary": "合成の会議を調整中", "symptoms": []})
                long = "本人は" + "合成の記録" * 14 + "を希望しています"
                _seed(store, 7, f"{long}。{DENIAL}。", {"symptoms": [symptom],
                      "patient_context": [_record("preferences", long)]})
                _seed(store, 8, REQUEST + "。", {"summary": "医師に連絡", "requests": [
                    dict(request, unverified=True, condition=None)]})
                first = "合成薬Aを朝夕に飲んでいます"
                correction = first + "。同薬は、服用できていません。"
                corrected = extract_validation.validate({
                    "meds": [dict(name="合成薬A", evidence=correction, status="current",
                                  subject="patient", action="none", negated=False)],
                    "patient_context": [_record("medication_management", first)], "summary": first}, correction)
                _seed(store, 9, correction, corrected)
                _seed(store, 12, correction, corrected, projection={"meds": []})
                variant = dict(corrected["meds"][0], evidence=correction.replace("薬A", "薬 Ａ"))
                _seed(store, 17, correction, dict(corrected, meds=[variant]), projection={"meds": []})
                first = "合成薬Aを朝夕に服用しています。"
                correction = first + "現在は服用できていません。"
                heading = "服薬状況："
                body = heading + correction
                corrected = extract_validation.validate({
                    "meds": [dict(name="合成薬A", evidence=correction, status="current",
                                  subject="patient", action="none", negated=False)],
                    "patient_context": [_record("medication_management", heading + first)]}, body)
                _seed(store, 27, body, corrected, projection={"meds": []})
                facts = ["本人は歩行できます", "本人は全量摂取しました", "本人は自宅を希望しています", "本人は会話できます"]
                _seed(store, 10, "。".join(facts) + "。", {"summary": facts[-1] + "。合成の推測です",
                      "patient_context": [_record("course", line) for line in facts]})
                _seed(store, 11, CONTACT, {"summary": CONTACT, "patient_context": [_record("contacts", CONTACT)]})
                for mid, body, readings in (
                    (13, "📌体温は38℃。体重は38.0kg。", {"bt": 38}),
                    (14, "血圧１２０／７０、脈拍70。", {"sbp": 120, "dbp": 70, "hr": 70}),
                    (15, "脈拍70。脈拍70。", {"hr": 70}),
                    (16, "体温38℃。訂正、体温は37℃です。", {"bt": 38}),
                    (18, "体温38℃、体重は38kg。", {"bt": 38}),
                    (19, "血糖値は１２０mg/dL。", {"bs": 120}),
                    (20, "体温38℃。訂正、体温は37℃以上なら連絡してください。", {"bt": 38}),
                    (21, "体温38℃。訂正、体温は38℃以上なら連絡してください。", {"bt": 38}),
                    (22, "P72。訂正、P72以上なら連絡。", {"hr": 72}),
                    (23, "体温38℃を37℃に訂正、体温37℃以上なら連絡してください。", {"bt": 38}),
                    (24, "体温38℃。37℃に訂正する必要はありません。", {"bt": 38}),
                    (25, "体温38℃。体温は37℃に訂正はしません。", {"bt": 37}),
                    (26, "体温38℃ではありません。37℃に訂正はしません。", {"bt": 38}),
                    (28, "本人の2026-09-19測定で体温36.5℃。食事は全量摂取。家族の体温36.5℃は未確認です。", {"bt": 36.5}),
                    (29, "母の体温36.5℃は未確認です。本人は2026-09-19測定で体温36.5℃。", {"bt": 36.5}),
                    (30, "本人の体温36.5℃は未確認です。家族の体温36.5℃。", {"bt": 36.5}),
                    (31, "家族の2026-09-19測定で体温36.5℃。家族の体温36.5℃は未確認です。", {"bt": 36.5}),
                    (32, "本人の体温36.5℃。妻の体温36.5℃は未確認です。先ほどの本人の体温も未確認です。", {"bt": 36.5}),
                    (33, "本人の2026-09-19測定で体温36.5℃。妻の体温36.5℃。連絡の基準値は訂正します。", {"bt": 36.5}),
                    (34, "合成試験さんは2026-09-19測定で体温36.5℃。妻の体温36.5℃。", {"bt": 36.5}),
                    (35, "合成別人さんは2026-09-19測定で体温36.5℃。妻の体温36.5℃。", {"bt": 36.5}),
                    (36, "妻の体温36.5℃。本人の2026-09-19測定で体温36.5℃。", {"bt": 36.5}),
                    (37, "妻の2026-09-19測定で体温36.5℃。", {"bt": 36.5}),
                ):
                    _seed(store, mid, body, extract_validation.validate({"vitals": readings}, body))
            snapshot = ledger.publish_snapshot(str(path), str(root / "snapshots"))
        cls.view = mcs_view.View(snapshot)
        cls.addClassCleanup(cls.view.close)

    def message(self, mid):
        return chat.read(self.view, {11}, "evidence", 11, message_id=mid)["message"]

    def test_post_and_page_reuse_the_same_checked_records_and_link_complete_claims(self):
        with patch.object(read_model, "message_patient_context", side_effect=AssertionError("second read")):
            message = self.message(1)
            page = chat.read(self.view, {11}, "timeline", 11)["items"]
        same = next(row for row in page if row["message_id"] == 1)
        self.assertEqual(message["summary_zones"], same["summary_zones"])
        lead = message["summary_zones"][0]
        self.assertEqual(lead["key"], "headline")
        self.assertTrue(lead["is_summary"])
        item, = lead["items"]
        self.assertEqual(item["text"], f"{REQUEST}。発熱なし。{WALK}")
        self.assertEqual(_quotes(item, BODY), [DENIAL, REQUEST, WALK])
        self.assertNotIn("発熱あり", _summary(message))
        self.assertIn(MEAL, _summary(message))
        self.assertNotIn("合成窓口", _summary(message))
        self.assertEqual([r["evidence"] for r in message["patient_context"]], [MEAL, CONTACT, WALK])

    def test_legacy_and_notification_reads_do_not_join_extra_chat_records(self):
        self.assertEqual(self.message(2)["summary_lines"][0], PROSE)
        self.assertNotIn(MEAL, _summary(self.message(2)))
        public, _, _ = structured_view.tiered_summary(self.view.db, 1, drug_candidates=False)
        self.assertNotIn(MEAL, "\n".join(public))
        self.assertNotIn("合成窓口", "\n".join(public))
        self.assertEqual(self.message(6)["summary_lines"], ["合成の会議を調整中"])

    def test_projection_owns_typed_facts_and_adds_to_source_context_once(self):
        message = self.message(3)
        self.assertNotIn("医師に連絡", _summary(message))
        self.assertNotIn("発熱", _summary(message))
        records = [r["evidence"] for r in message["patient_context"]]
        self.assertEqual(records.count(WALK), 1)
        self.assertIn("合成の報告です", records)
        self.assertIn(MEAL, _summary(message))
        self.assertIn(WALK, _summary(message))

    def test_a_rejected_selection_cannot_be_replaced_with_detail_records(self):
        db = self.view.db
        message = self.message(3)
        rule, _, original, version = mcs_queries.current_summary_inputs(db, 3)
        for base, selection, expected in ((None, None, False), (rule, None, False), (None, {}, True)):
            with self.subTest(rule=bool(base), selection=selection), patch.object(
                    mcs_queries, "current_summary_inputs", return_value=(base, selection, original, version)):
                lines, _, _ = structured_view.tiered_summary(db, 3, drug_candidates=False, chat_post=message)
                self.assertEqual(WALK in "\n".join(lines), expected)
                if base is None and selection is None:
                    self.assertEqual(lines, [])

    def test_summary_matches_the_current_selectors_and_proves_each_artifact_once_per_call(self):
        db = self.view.db
        for mid in (1, 2, 3, 99):
            expected = (mcs_queries.current_message_extract(db, "extract_v1", mid),
                        mcs_queries.current_message_facts(db, mid),
                        mcs_queries.current_message_extract(db, "extract_llm", mid),
                        mcs_queries.current_message_extract_version(db, "extract_llm", mid))
            with patch.object(mcs_queries, "selected_artifact_proof_valid",
                              wraps=mcs_queries.selected_artifact_proof_valid) as proof:
                self.assertEqual(mcs_queries.current_summary_inputs(db, mid), expected)
            ids = [call.args[1] for call in proof.call_args_list]
            self.assertEqual(len(ids), len(set(ids)))
        with patch.object(mcs_queries, "selected_artifact_proof_valid", return_value=False):
            self.assertEqual(mcs_queries.current_summary_inputs(db, 1), (None,) * 4)
        self.assertTrue(db.in_transaction)
        self.assertEqual(mcs_queries.current_summary_inputs(db, 1)[3], 13)

    def test_summary_reuses_the_selection_statement_and_binds_only_message_ids(self):
        statements = []
        for mid, version in ((2, 12), (3, 13)):
            db = Mock(wraps=self.view.db)
            self.assertEqual(mcs_queries.current_summary_inputs(db, mid)[3], version)
            # Trace callbacks expand the parameters and cannot detect a bound
            # kind that makes SQLite recompile the statement for every post.
            reads = [call.args for call in db.execute.call_args_list if call.args[0].startswith("SELECT")]
            self.assertTrue(reads)
            sql, params = reads[0]
            self.assertEqual(params, (mid, mid, mid))
            statements.append(sql)
        self.assertEqual(statements[0], statements[1])

    def test_private_multiline_ambiguous_or_unconfirmed_text_never_becomes_a_headline(self):
        for mid in (4, 5, 8, 9):
            message = self.message(mid)
            self.assertNotIn("headline", [zone["key"] for zone in message["summary_zones"]])
            self.assertNotIn("発熱あり", _summary(message))
            self.assertNotIn("合成窓口", _summary(message))
        self.assertEqual({z["key"] for z in self.message(4)["summary_zones"]}, {"others", "hearsay", "unverified"})
        self.assertEqual([z["key"] for z in self.message(8)["summary_zones"]], ["unverified"])
        self.assertIn("unverified", [z["key"] for z in self.message(9)["summary_zones"]])

    def test_model_can_prioritize_an_existing_claim_but_cannot_add_prose(self):
        message = self.message(10)
        lead = message["summary_zones"][0]["items"][0]
        self.assertTrue(lead["text"].startswith("本人は会話できます"))
        self.assertNotIn("合成の推測", _summary(message))
        self.assertEqual(len(lead["spans"]), 3)

    def test_projection_cannot_promote_a_corrected_medication_from_the_original_context(self):
        for mid in (12, 17, 27):
            with self.subTest(mid=mid):
                message = self.message(mid)
                _, selected, original, _ = mcs_queries.current_summary_inputs(self.view.db, mid)
                self.assertEqual(selected, {"meds": []})
                self.assertTrue(original["meds"][0]["unverified"])
                self.assertTrue(message["patient_context"])
                self.assertEqual([z["key"] for z in message["summary_zones"]], ["unverified"])
                self.assertEqual(len(message["summary_zones"][0]["items"]), 1)

    def test_only_an_overlapping_claim_inherits_the_hold(self):
        heading = "📌服薬状況："
        use = "合成薬Aを服用しています。"
        denial = "現在は服用できていません。"
        other = "本人は歩行できます。"
        body = heading + use + denial + other
        for held, record, expected in (
            (use + denial, heading + use, "candidate"),
            (heading + use, use + denial, "candidate"),
            (use.replace("A", " Ａ") + denial, heading + use, "candidate"),
            (use + denial, other, "confirmed"),
            (use + denial, "。" + other, "confirmed"),
        ):
            document = {"meds": [{"name": "合成薬A", "evidence": held, "unverified": True}]}
            for selected, original in ((document, None), ({"meds": []}, document)):
                with self.subTest(held=held, record=record, projected=original is not None):
                    frame = post_summary.post_summary_from_documents(
                        llm=selected, body=body, extract_version=13, chat_original=original,
                        chat_records=[_record("medication_management", record)])
                    row, = [row for group in frame.groups for row in group.rows if row.kind == "patient_context"]
                    self.assertEqual(row.state["verification"], expected)
                    ref, = row.evidence_refs
                    self.assertEqual(body[ref.start:ref.end], record)

    def test_measurements_link_the_written_number_of_the_matching_vital(self):
        for mid, expected in ((13, ["38"]), (14, ["１２０", "７０", "70"]), (18, ["38"]), (19, ["１２０"]),
                              (20, ["38"]), (21, ["38"]), (22, ["72"]), (24, ["38"])):
            with self.subTest(mid=mid):
                with patch.object(clinical_values, "patient_current_vitals",
                                  wraps=clinical_values.patient_current_vitals) as scope:
                    message = self.message(mid)
                scope.assert_called_once()
                lead = message["summary_zones"][0]
                self.assertEqual(lead["key"], "headline")
                item, = lead["items"]
                self.assertEqual(_quotes(item, message["body_text"]), expected)
                if mid == 14:
                    zone, = [z for z in message["summary_zones"] if z["key"] == "measurements"]
                    self.assertEqual(sorted(_quotes(i, message["body_text"]) for i in zone["items"]),
                                     [["70"], ["１２０", "７０"]])

    def test_a_shared_number_links_to_the_patient_in_either_order(self):
        for mid in (28, 29, 33, 34, 36):
            with self.subTest(mid=mid):
                message = self.message(mid)
                body = message["body_text"]
                lead = message["summary_zones"][0]
                self.assertEqual(lead["key"], "headline")
                item, = lead["items"]
                self.assertEqual(_quotes(item, body), ["36.5"])
                owner = "合成試験" if mid == 34 else "本人"
                self.assertEqual(item["spans"][0][0], body.index("36.5", body.index(owner)))

    def test_ambiguous_or_retracted_readings_supply_no_link_or_headline(self):
        for mid in (15, 16, 23, 25, 26, 30, 31, 32, 35, 37):
            with self.subTest(mid=mid):
                message = self.message(mid)
                self.assertNotIn("headline", [z["key"] for z in message["summary_zones"]])
                self.assertFalse(any(i["spans"] for z in message["summary_zones"] for i in z["items"]))

    def test_a_private_only_result_does_not_look_queued_after_completion(self):
        complete = {"state": "complete", "completed": 1, "total": 1}
        with patch.object(chat._PageReads, "progress_state", return_value=complete), \
                patch.object(chat._PageReads, "cfg", return_value={}):
            message = self.message(11)
            self.assertEqual(message["summary_lines"], [])
            self.assertEqual(message["summary_state"], "done")
            self.assertIsNone(message["summary_state_label"])
            with patch.object(chat, "extraction_failures", return_value={11}):
                self.assertEqual(self.message(11)["summary_state"], "failed")

    def test_long_record_is_kept_whole_below_the_lead_even_without_a_free_summary(self):
        message = self.message(7)
        self.assertEqual(message["summary_lines"][0], "発熱なし")
        self.assertLessEqual(len(message["summary_lines"][0]), SUMMARY_MAX_CHARS)
        self.assertIn(message["patient_context"][0]["text"], _summary(message))

    def test_a_mismatched_record_or_post_is_read_again_from_the_current_source(self):
        db = self.view.db
        source, _ = structured_view.source_rows(db, [1])[1]
        post = dict(source)
        records = read_model.message_patient_context(db, post)
        post["patient_context"] = records
        self.assertIs(structured_view._post_records(db, 1, source, post), records)
        for key, bad in (("message_id", 2), ("project_id", 12), ("content_hash", "b" * 64), ("posted_at_ts", 1)):
            foreign = dict(records[0], source={**records[0]["source"], key: bad}, text="合成の別室")
            for changed in ({**post, key: bad, "patient_context": []}, {**post, "patient_context": [foreign]}):
                self.assertEqual(structured_view._post_records(db, 1, source, changed), records)

    def test_one_pass_preserves_precedence_details_and_uncertainty(self):
        first = _record("course", DENIAL)
        early = {"patient_context": [first]}
        later = {"patient_context": [dict(first, unverified=True), _record("adl", WALK)]}
        with patch.object(patient_context, "context_items", wraps=patient_context.context_items) as reader:
            merged = patient_context.merged_context(early, later, BODY, addition=later)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual([r["text"] for r in merged], [DENIAL, WALK])
        self.assertTrue(merged[0]["unverified"])
        self.assertNotIn("unverified", first)
