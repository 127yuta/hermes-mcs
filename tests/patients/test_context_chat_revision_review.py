"""A displaced chat is evidence for a local check, never another current report."""
import json
import sqlite3
import unittest
from unittest.mock import patch

import inference_dependency_loss as loss
from inference_version import CURRENT_VERSION, VERSION_KEY
import patient_context_projection as projection
import patient_context_quality_controller as controller
import patient_context_refresh_readiness as readiness
import test_context_ready_edit as fixture


class ChatRevisionReview(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.ReadyEdit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        # A genuine single-patient room is required to retain a displaced original.
        f.ledger.ensure_patient(1)
        with f.db:
            f.db.execute("UPDATE patients SET project_type='medical' WHERE project_id=1")

    def edit(self, index, *, sender=1, pid=1, mid=1):
        f = self.f
        f.ledger.save_messages([fixture.Message(mid, pid, None, sender, "合成", "user", "", "",
            "2026-10-17T22:00:00+09:00", f"合成の変更記録第{index}版です。", "full", False, 0)])
        f.now += 1

    def batch(self, *edits):
        f = self.f
        f.history()
        f.now = fixture.MIDNIGHT + 32700
        for index in edits:
            self.edit(index)
        self.assertEqual(fixture.extract_llm.run_pending(f.ledger, allow_cloud=False)["done"], 1)

    def gaps(self):
        return readiness.inference_coverage(self.f.db, 1, cfg=self.f.cfg)["dependencies"]

    def originals(self):
        return self.f.db.execute("SELECT COUNT(*) FROM chat_revision_evidence").fetchone()[0]

    def test_nine_displacements_checked_in_order_reopen_and_publish_only_latest(self):
        f = self.f
        self.batch(*range(2, 12))
        coverage = self.gaps()["coverage"]
        self.assertEqual((coverage["terminal"], coverage["repairable"]), (0, 9))
        self.assertEqual(self.originals(), 9)
        f.post(21, 32710, pid=2)
        with patch.object(fixture.state.local_llm, "admitted_chat", side_effect=self.no_writer):
            for turn in range(30):
                if turn == 4:
                    f.open_ledger()
                if self.gaps()["complete"]:
                    break
                f.step()
                self.assertEqual(f.slots(), 3)
                self.assertEqual(self.gaps()["gaps"], self.originals())
        self.assertEqual(self.originals(), 0)
        self.assertEqual([int(line.split("第")[1].split("版")[0]) for line in f.scanned if "第" in line],
                         list(range(2, 11)))
        self.assertTrue(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.gap_witnesses(), 9)
        for _ in range(6):
            f.step()
        f.published(1, pid=2)
        f.open_ledger()
        f.now = fixture.MIDNIGHT + 32768
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(f.slots(), 3)
        self.assertEqual(f.step()["lane"], "A")
        view = f.published(3)
        self.assertEqual([x["evidence"] for x in view["facts"] if x["message_id"] == 1],
                         ["合成の変更記録第11版です。"])
        self.assertEqual(f.slots(), 4)
        calls = len(f.calls)
        f.open_ledger()
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual((len(f.calls), f.slots()), (calls, 4))

    def no_writer(self, *args, **kwargs):
        self.assertFalse(self.f.db.in_transaction)
        return self.f.answer(*args, **kwargs)

    def gap_witnesses(self):
        return self.f.db.execute(
            "SELECT count(*) FROM artifacts WHERE kind=? AND project_id=1 "
            "AND json_extract(content,'$.origin.kind')='unanalysed' AND json_extract(content,'$.gap')=1",
            (loss.KIND,)).fetchone()[0]

    def test_old_database_without_originals_does_not_invent_a_receipt(self):
        f = self.f
        self.batch(*range(2, 12))
        # Reproduce an earlier install: the original texts were never retained.
        with f.db:
            f.db.execute("DELETE FROM chat_revision_evidence")
        f.open_ledger()
        for _ in range(4):
            f.step()
        f.partial(2)
        f.now += 86400
        f.open_ledger()
        self.assertEqual(f.step()["done"], 0)
        self.assertEqual(self.gaps()["coverage"],
                         {"terminal": 9, "repairable": 0, "reasons": {"historical_chat_body_unavailable": 9}})
        self.assertEqual(self.gap_witnesses(), 9)
        self.assertFalse(f.scanned)
        self.assertEqual(f.slots(), 4)

    def test_aba_revisions_are_independent_and_one_altered_receipt_does_not_clear_the_other(self):
        f = self.f
        self.batch(2, 3, 2)
        self.assertEqual(self.gaps()["coverage"]["repairable"], 2)
        f.step()
        f.open_ledger()
        f.step()
        self.assertTrue(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.gap_witnesses(), 2)
        self.assertEqual(self.originals(), 0)
        rows = f.db.execute("SELECT artifact_id,content FROM artifacts WHERE kind='chat_revision_review_v1' "
                            "ORDER BY artifact_id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all("合成" not in row[1] for row in rows))
        with f.db:
            f.db.execute("UPDATE artifacts SET content=? WHERE artifact_id=?", (rows[0][1], rows[1][0]))
        self.assertFalse(loss.read(f.db, 1)["complete"])

    def test_bad_checkpoint_and_temporarily_unavailable_original_are_not_claimed(self):
        f = self.f
        self.batch(2, 3)
        with f.db:
            f.db.execute("UPDATE chat_revision_evidence SET progress=?",
                         (json.dumps({"cursor": 1, "complete": True}),))
        f.open_ledger()
        for _ in range(3):
            f.step()
        self.assertFalse(f.scanned)
        self.assertEqual(self.gap_witnesses(), 1)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.originals(), 1)
        f.now += 86400
        f.open_ledger()
        self.assertEqual(self.originals(), 0)
        self.assertEqual(self.gaps()["coverage"]["terminal"], 1)

    def displace(self, body="合成の中間版が届きました。"):
        f = self.f
        f.history(1)
        f.now = fixture.MIDNIGHT + 10900
        f.ledger.save_messages([fixture.Message(1, 1, None, 1, "合成", "user", "", "",
            "2026-10-17T23:00:00+09:00", body, "full", False, 0)])
        f.post(1, 10901, "合成の最終版が届きました。")
        self.assertEqual(self.originals(), 1)

    def test_an_access_loss_after_the_format_probe_prevents_even_the_first_body(self):
        f = self.f
        self.displace()
        send = fixture.state.local_llm.formatted_chat

        def revoke(*args, **kw):
            with f.db:
                f.db.execute("UPDATE patients SET fetch_state='forbidden' WHERE project_id=1")
            return send(*args, **kw)

        with patch.object(fixture.state.local_llm, "formatted_chat", revoke):
            f.step()
        self.assertFalse(f.calls)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        self.assertEqual(f.slots(), 1)

    def test_receipt_insertion_and_removal_of_the_original_are_atomic(self):
        f = self.f
        self.displace()
        f.db.execute("""CREATE TRIGGER reject_review BEFORE INSERT ON artifacts
                     WHEN NEW.kind='chat_revision_review_v1' BEGIN SELECT RAISE(IGNORE); END""")
        try:
            f.step()
        except sqlite3.DatabaseError as exc:
            self.assertEqual(str(exc), "chat_revision_review_unverified")
        self.assertFalse(f.db.in_transaction)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.originals(), 1)
        f.db.execute("DROP TRIGGER reject_review")
        f.open_ledger()
        f.now += 120
        f.step()
        self.assertTrue(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.originals(), 0)
        self.assertEqual(f.slots(), 1)
        with f.db:
            f.db.execute("UPDATE message_revisions SET content_hash=? WHERE message_id=1 AND seq=2", ("f" * 64,))
        self.assertFalse(loss.read(f.db, 1)["complete"])

    def test_wait_is_persistent_and_an_unanswered_scan_does_not_become_a_receipt(self):
        f = self.f
        self.displace()
        with patch.object(controller, "_scan", side_effect=fixture.state.Deferred("patient_context_endpoint_unavailable")):
            f.step()
        row = f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()
        wait = json.loads(row[0])
        self.assertEqual(wait["attempts"], 0)
        self.assertEqual(wait["next_try"], fixture.MIDNIGHT + 10961)
        f.open_ledger()
        f.now = wait["next_try"] - 1
        f.step()
        self.assertFalse(f.calls)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        f.open_ledger()
        f.step()
        self.assertEqual(len(f.scanned), 1)
        self.assertTrue(loss.read(f.db, 1)["complete"])
        self.assertEqual(f.slots(), 1)

    def test_reopen_resumes_only_the_unchecked_suffix_of_the_same_original(self):
        f = self.f
        original = "".join(f"合成の中間記録の確認番号は{i}番です。" for i in range(19))
        self.displace(original)
        with patch.object(fixture.plan, "SCAN_CHUNK", 112):
            f.step()
            checkpoint = json.loads(f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()[0])
            self.assertEqual(checkpoint["cursor"], 1)
            f.open_ledger()
            for _ in range(12):
                if not self.originals():
                    break
                f.step()
        self.assertTrue(loss.read(f.db, 1)["complete"])
        self.assertGreater(len(f.scanned), 1)
        self.assertEqual("".join(f.scanned), original)
        self.assertEqual(f.slots(), 1)

    def review_medication(self, *, named):
        def answer(owner, text, **kwargs):
            result = fixture.wire.whole_chunk_answer(json.loads(text), category="medication_management")
            result["new"][0]["subject"] = "patient"
            if named:
                result["new"][0]["details"] = [{"key": "drug_name", "value": "合成薬A"}]
            return fixture.wire.reply(result)

        with patch.object(fixture.state.local_llm, "admitted_chat", side_effect=answer):
            self.f.step()

    def test_displaced_stop_can_only_withdraw_an_older_medication_from_another_post(self):
        f = self.f
        self.displace("本人は本日、合成薬Aを中止しました。")
        self.review_medication(named=True)
        proof = loss.read(f.db, 1)
        self.assertTrue(proof["complete"])
        self.assertTrue(proof["losses"])
        self.assertNotIn("合成薬A", json.dumps(proof, ensure_ascii=False))
        f.post(2, 10903, "本人は本日、合成薬Aを服用しています。")
        source = dict(f.db.execute("SELECT * FROM messages WHERE message_id=2").fetchone())
        item = {"name": "合成薬A", "subject": "patient", "evidence": source["body_text"]}
        original = projection.clinical_state_fact(source, item, "medications")
        self.assertEqual(projection.project([original])["groups"]["current"], [original["id"]])
        projected = projection.project([original], dependency_losses=proof["losses"])
        self.assertIn(original["id"], projected["groups"]["unknown"])
        with f.db:
            f.db.execute("DELETE FROM artifacts WHERE kind=? AND json_extract(content,'$.origin.kind')=?",
                         (loss.KIND, "chat_revision_review_v1"))
        self.assertFalse(loss.read(f.db, 1)["complete"])

    def test_exact_retraction_only_records_the_identified_target_from_another_post(self):
        f = self.f
        self.displace("本人は投稿#2の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        f.post(2, 10902, "本人は本日、合成薬Aを服用しています。")
        source, item = self.prove_target()
        self.review_medication(named=False)
        self.assert_withdrawn(source, item)

    def prove_target(self, quotes=None):
        f = self.f
        source = dict(f.db.execute("SELECT * FROM messages WHERE message_id=2").fetchone())
        items = [{"name": "合成薬A", "subject": "patient", "evidence": quote}
                 for quote in (quotes or [source["body_text"]])]
        f.ledger.artifact_add("extract_llm", json.dumps({"meds": items}, ensure_ascii=False),
                              project_id=1, message_id=2, meta={VERSION_KEY: CURRENT_VERSION,
                              "hash": source["content_hash"], "source_binding": loss.source_binding(f.db, 1, 2)})
        return source, items[0]

    def assert_withdrawn(self, source, item):
        f = self.f
        proof = loss.read(f.db, 1)
        self.assertTrue(proof["complete"])
        self.assertTrue(proof["losses"])
        self.assertEqual(self.originals(), 0)
        for event in proof["losses"]:
            self.assertEqual(event["target_origin"], {"message_id": 2, "content_hash": source["content_hash"]})
        self.assertNotIn("合成薬A", json.dumps(proof, ensure_ascii=False))
        original = projection.clinical_state_fact(source, item, "medications")
        projected = projection.project([original], dependency_losses=proof["losses"])
        self.assertIn(original["id"], projected["groups"]["unknown"])

    def test_no_fact_answer_cannot_clear_an_explicit_withdrawal(self):
        f = self.f
        self.displace("本人は投稿#91の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        with patch.object(fixture.state.local_llm, "admitted_chat",
                          return_value=fixture.wire.reply({"new": []})):
            f.step()
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        self.assertEqual(json.loads(f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()[0])
                         ["reason"], "chat_revision_target_unverified")

    def test_unnamed_drug_in_a_displaced_stop_cannot_be_signed_off(self):
        self.displace("本人は本日、合成薬Aを中止しました。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1)["complete"])

    def test_unresolved_retraction_is_held_without_retrying_on_each_pass(self):
        f = self.f
        self.displace("本人は投稿#91の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        self.review_medication(named=False)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        row = f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()
        progress = json.loads(row[0])
        self.assertTrue(progress["held"])
        f.open_ledger()
        f.now += 600
        f.step()
        self.assertFalse(f.calls)
        self.assertEqual(self.gap_witnesses(), 1)

    def test_previous_day_stop_preserves_the_actual_event_day_and_does_not_cancel_a_later_dose(self):
        self.displace("本人は昨日、合成薬Aを中止しました。")
        self.review_medication(named=True)
        proof = loss.read(self.f.db, 1)
        self.assertTrue(proof["complete"])
        self.assertEqual({x["day"] for x in proof["losses"] if x["axis"] == "use_state"}, {"2026-10-16"})
        f = self.f
        f.post(2, 10903, "本人は本日、合成薬Aを服用しています。")
        source = dict(f.db.execute("SELECT * FROM messages WHERE message_id=2").fetchone())
        item = {"name": "合成薬A", "subject": "patient", "evidence": source["body_text"]}
        fact = projection.clinical_state_fact(source, item, "medications")
        groups = projection.project([fact], dependency_losses=proof["losses"])["groups"]
        self.assertEqual(groups["current"], [fact["id"]])

    def test_a_different_drug_in_the_same_quote_does_not_prove_the_stop(self):
        self.displace("本人は本日、合成薬Aを服用し、合成薬Bを中止しました。")
        self.review_medication(named=True)
        proof = loss.read(self.f.db, 1)
        self.assertFalse(proof["complete"])
        self.assertFalse(proof["losses"])
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1, source_keys=(2,))["complete"])

    def test_unquoted_reference_cannot_release_the_gap_or_the_other_post(self):
        f = self.f
        self.displace("本人は投稿#2を撤回しました。")
        with patch.object(fixture.state.local_llm, "admitted_chat",
                          return_value=fixture.wire.reply({"new": []})):
            f.step()
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(f.db, 1, source_keys=(2,))["complete"])
        self.assertTrue(loss.read(f.db, 1, source_keys=(3,))["complete"])
        f.post(2, 10902, "本人は本日、合成薬Aを服用しています。")
        f.post(3, 10903)
        self.prove_target()
        f.open_ledger()
        for _ in range(12):
            f.step()
        view, status = readiness.context_view_read(f.db, 1, cfg=f.cfg)
        self.assertFalse(status["complete"])
        self.assertEqual([fact["message_id"] for fact in view["facts"]], [3])
        self.assertEqual(self.originals(), 1)
        f.now += 86400
        f.open_ledger()
        self.assertEqual(self.originals(), 0)
        self.assertFalse(loss.read(f.db, 1, source_keys=(2,))["complete"])

    def test_late_target_rechecks_verified_quotes_without_resending_history(self):
        f = self.f
        self.displace("本人は投稿#2の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(f.db, 1, source_keys=(2,))["complete"])
        f.open_ledger()
        f.post(2, 10902, "本人は本日、合成薬Aを服用しています。")
        for _ in range(4):
            f.step()
        view, status = readiness.context_view_read(f.db, 1, cfg=f.cfg)
        self.assertFalse(status["complete"])
        self.assertFalse(any(fact["message_id"] == 2 for fact in (view or {}).get("facts", ())))
        source, item = self.prove_target()
        f.open_ledger()
        with patch.object(controller, "_scan", side_effect=AssertionError("unexpected new scan")):
            self.assertEqual(f.step().get("revision_checked"), 1)
        self.assert_withdrawn(source, item)
        self.assertEqual(f.slots(), 1)

    def test_late_wrong_target_is_not_replaced_by_equal_text_from_another_patient_or_post(self):
        f = self.f
        self.displace("本人は投稿#2の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        self.review_medication(named=False)
        f.post(2, 10902, "本人は本日、合成薬Bを服用しています。")
        f.post(3, 10903, "本人は本日、合成薬Aを服用しています。")
        f.post(4, 10904, "本人は本日、合成薬Aを服用しています。", pid=2)
        for _ in range(16):
            f.step()
        progress = json.loads(f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()[0])
        self.assertTrue(progress["held"])
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(f.db, 1, source_keys=(2,))["complete"])
        self.assertTrue(loss.read(f.db, 1, source_keys=(3,))["complete"])
        self.assertTrue(loss.read(f.db, 2)["complete"])
        self.assertFalse(loss.read(f.db, 1)["losses"])
        with patch.object(controller, "_scan", side_effect=AssertionError("unexpected rescan")):
            f.step()
        self.assertEqual(json.loads(f.db.execute("SELECT progress FROM chat_revision_evidence").fetchone()[0]),
                         progress)

    def test_uncertain_withdrawal_is_not_verified_like_an_explicit_denial(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1, source_keys=(2,))["complete"])
        self.assertFalse(loss.read(self.f.db, 1)["losses"])

    def test_conditional_nonwithdrawal_does_not_release_the_original(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回しない場合は連絡します。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1, source_keys=(2,))["complete"])

    def test_unsettled_withdrawal_does_not_release_the_original(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回しないと決まったわけではありません。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1, source_keys=(2,))["complete"])

    def test_wrapped_condition_is_not_a_completed_denial(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回しない\n場合は連絡します。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(self.f.db, 1, source_keys=(2,))["complete"])

    def test_completed_past_denial_does_not_require_a_new_target(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回していませんでした。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 0)
        proof = loss.read(self.f.db, 1)
        self.assertTrue(proof["complete"])
        self.assertFalse(proof["losses"])

    def test_only_the_quoted_stop_in_one_post_is_withdrawn(self):
        f = self.f
        stop = "本人は本日、合成薬Aを中止しました。"
        other = "本日、本人は合成薬Aを中止しています。"
        dose = "本人は本日、合成薬Aを服用しています。"
        self.displace(f"本人は投稿#2の「{stop}」を撤回しました。")
        f.post(2, 10902, stop + other)
        source, item = self.prove_target([stop, other])
        self.review_medication(named=False)
        self.assert_withdrawn(source, item)
        f.post(3, 10903, dose)
        second = dict(f.db.execute("SELECT * FROM messages WHERE message_id=3").fetchone())
        old, remaining, current = (projection.clinical_state_fact(row, {**item, "evidence": text}, "medications")
                                   for row, text in ((source, stop), (source, other), (second, dose)))
        proof = loss.read(f.db, 1)
        for facts in ([old, remaining, current], [current, remaining, old]):
            with self.subTest(first=facts[0]["message_id"]):
                groups = projection.project(facts, dependency_losses=proof["losses"])["groups"]
                self.assertCountEqual(groups["conflict"], [remaining["id"], current["id"]])
                self.assertEqual(groups["unknown"], [old["id"]])
                self.assertFalse(groups["current"])

        # The canonical extraction can put the full stop outside the evidence span.
        clipped = projection.clinical_state_fact(source, {**item, "evidence": stop[:-1]}, "medications")
        groups = projection.project([clipped, remaining, current], dependency_losses=proof["losses"])["groups"]
        self.assertEqual(groups["unknown"], [clipped["id"]])
        self.assertCountEqual(groups["conflict"], [remaining["id"], current["id"]])
        with f.db:
            changed = f.db.execute(
                "UPDATE artifacts SET content=json_remove(content,'$.origin.target_assertion') "
                "WHERE kind=? AND json_extract(content,'$.target_origin.message_id')=2", (loss.KIND,))
            self.assertGreater(changed.rowcount, 0)
        self.assertFalse(loss.read(f.db, 1)["complete"])
        self.assertEqual(self.originals(), 0)

    def test_assertion_identity_keeps_source_offsets_across_list_formatting(self):
        text = "本人は本日、合成薬Aを中止しました"
        report = "●　" + text + "。"
        line = "  " + report + "  "
        source = {"project_id": 1, "message_id": 2, "content_hash": "f" * 64}

        def key(start, quote):
            return projection.dependency_assertion({**source, "evidence": quote,
                                                    "evidence_span": [start, start + len(quote)]})

        self.assertEqual(key(0, line), key(2, report))
        self.assertEqual(key(0, line), key(4, text))
        self.assertNotEqual(key(0, line), key(len(line), line))
        self.assertNotEqual(key(0, line), key(4, "本人は本日、合成薬A"))
        self.assertIsNone(key(0, "・。"))

    def test_list_marker_around_the_withdrawn_stop_does_not_change_its_occurrence(self):
        f = self.f
        stop = "本人は本日、合成薬Aを中止しました。"
        dose = "本人は本日、合成薬Aを服用しています。"
        self.displace(f"本人は投稿#2の「{stop}」を撤回しました。")
        f.post(2, 10902, "・" + stop)
        source, item = self.prove_target([stop])
        self.review_medication(named=False)
        self.assert_withdrawn(source, item)
        f.post(3, 10903, dose)
        later = dict(f.db.execute("SELECT * FROM messages WHERE message_id=3").fetchone())
        old = projection.clinical_state_fact(source, {**item, "evidence": "・" + stop}, "medications")
        current = projection.clinical_state_fact(later, {**item, "evidence": dose}, "medications")
        proof = loss.read(f.db, 1)
        for facts in ([old, current], [current, old]):
            self.assertCountEqual(projection.project(facts)["groups"]["conflict"], [old["id"], current["id"]])
            groups = projection.project(facts, dependency_losses=proof["losses"])["groups"]
            self.assertEqual(groups["unknown"], [old["id"]])
            self.assertEqual(groups["current"], [current["id"]])
            self.assertFalse(groups["conflict"])

    def test_withdrawn_stop_is_not_a_witness_against_a_different_dose_report(self):
        f = self.f
        stop = "本人は本日、合成薬Aを中止しました。"
        dose = "本人は本日、合成薬Aを服用しています。"
        self.displace(f"本人は投稿#2の「{stop}」を撤回しました。")
        f.post(2, 10902, stop)
        source, item = self.prove_target()
        self.review_medication(named=False)
        self.assert_withdrawn(source, item)
        f.post(3, 10903, dose)
        other = dict(f.db.execute("SELECT * FROM messages WHERE message_id=3").fetchone())
        old = projection.clinical_state_fact(source, item, "medications")
        current = projection.clinical_state_fact(other, {**item, "evidence": dose}, "medications")
        proof = loss.read(f.db, 1)
        for facts in ([old, current], [current, old]):
            with self.subTest(first=facts[0]["message_id"]):
                before = projection.project(facts)["groups"]
                self.assertCountEqual(before["conflict"], [old["id"], current["id"]])
                groups = projection.project(facts, dependency_losses=proof["losses"])["groups"]
                self.assertEqual(groups["current"], [current["id"]])
                self.assertEqual(groups["unknown"], [old["id"]])
                self.assertFalse(groups["conflict"])

    def test_declared_nonwithdrawal_does_not_require_a_new_target(self):
        self.displace("本人は投稿#2の『本人は本日、合成薬Aを服用しています。』を撤回しません。")
        self.review_medication(named=False)
        self.assertEqual(self.originals(), 0)
        self.assertTrue(loss.read(self.f.db, 1)["complete"])
        self.assertFalse(loss.read(self.f.db, 1)["losses"])

    def test_accompanying_drug_stop_keeps_the_reference_for_a_late_target(self):
        f = self.f
        msg = "本人は投稿#2の「本人は本日、合成薬Aを服用しています。」を撤回しました。"
        stop = "本人は本日、合成薬Bを中止しました。"
        self.displace(msg + stop)
        def answer(owner, text, **kwargs):
            payload = json.loads(text)
            return fixture.wire.reply(fixture.wire.scan_answer(payload, [
                {"category": "medication_management", "subject": "patient", "evidence": msg, "details": []},
                {"category": "medication_management", "subject": "patient", "evidence": stop,
                 "details": [{"key": "drug_name", "value": "合成薬B"}]}]))
        with patch.object(fixture.state.local_llm, "admitted_chat", side_effect=answer):
            f.step()
        self.assertEqual(self.originals(), 1)
        self.assertFalse(loss.read(f.db, 1, source_keys=(3,))["complete"])
        f.post(2, 10902, "本人は本日、合成薬Aを服用しています。")
        source, item = self.prove_target()
        f.open_ledger()
        with patch.object(controller, "_scan", side_effect=AssertionError("no historical resend")):
            self.assertEqual(f.step().get("revision_checked"), 1)
        proof = loss.read(f.db, 1)
        self.assertTrue(proof["complete"])
        self.assertEqual(self.originals(), 0)
        self.assertEqual(len(proof["losses"]), 3)
        self.assertTrue(any(record.get("target_origin", {}).get("message_id") == 2 for record in proof["losses"]))
        for mid, drug in ((2, "合成薬A"), (3, "合成薬B")):
            text = source["body_text"].replace("合成薬A", drug)
            fact = projection.clinical_state_fact({**source, "message_id": mid, "body_text": text},
                {**item, "name": drug, "evidence": text}, "medications")
            self.assertIn(fact["id"], projection.project([fact], dependency_losses=proof["losses"])["groups"]["unknown"])

    def test_explicit_withdrawal_only_blocks_the_exact_post_and_body(self):
        f = self.f
        self.displace("本人は投稿#2の「本人は本日、合成薬Aを服用しています。」を撤回しました。")
        f.post(2, 10902, "本人は本日、合成薬Aを服用しています。")
        source, item = self.prove_target()
        self.review_medication(named=False)
        self.assert_withdrawn(source, item)
        proof = loss.read(f.db, 1)
        for mid, body in ((3, source["body_text"]), (4, "本人は本日、合成薬Aを服用しました。"),
                          (2, "本人は本日、合成薬Aを服用しています。再確認しました。")):
            with self.subTest(mid=mid):
                f.post(mid, 10903, body)
                other = dict(f.db.execute("SELECT * FROM messages WHERE message_id=?", (mid,)).fetchone())
                fact = projection.clinical_state_fact(other, {**item, "evidence": body.split("再確認")[0]}, "medications")
                self.assertIn(fact["id"], projection.project([fact])["groups"]["current"])
                view = projection.project([fact], dependency_losses=proof["losses"])
                self.assertIn(fact["id"], view["groups"]["current"])
