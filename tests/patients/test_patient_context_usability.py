"""#2037 訪問ごとの患者コンテキスト利用可否の共通判定の検証。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "mcs" / "patients"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "mcs"))

import patient_context_usability as usability_mod  # noqa: E402

usability = usability_mod.usability

ENABLED = {"invalid": False, "effective": {"enabled": True, "publication": True}}
STOPPED = {"invalid": False, "effective": {"enabled": False, "publication": False}}
VISIT = {"visit_id": "v-1", "created_at": 1000.0, "version": 3}


class TestUsabilityStates(unittest.TestCase):
    def test_published_a_with_generating_b_uses_only_a(self):
        # 公開済みA＋生成中B: Aの有効な事実だけ利用可で、Bにだけある事実は採用しない。
        facts = [
            {"key": "f1", "published": True},
            {"key": "f2", "published": True, "superseded_in_progress": True},
            {"key": "f3", "published": False},
        ]
        result = usability(ENABLED, "scan_pending", published="A", generating=True,
                           facts=facts, visit=VISIT, evaluation_time=2000.0)
        self.assertIn(result["state"], ("partial", "usable"))
        by_key = {entry["key"]: entry for entry in result["facts"]}
        self.assertTrue(by_key["f1"]["usable"])
        self.assertTrue(by_key["f2"]["usable"])
        self.assertFalse(by_key["f3"]["usable"])
        self.assertEqual(by_key["f3"]["reason"], "not_published")
        self.assertTrue(result["update_pending"])

    def test_partial_success_is_not_counted_as_full(self):
        facts = [{"key": "f1", "published": True}, {"key": "f2", "published": False}]
        result = usability(ENABLED, "complete", published="A", facts=facts)
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["usable_count"], 1)
        self.assertEqual(result["total_count"], 2)

    def test_processing_without_publication(self):
        for state in ("scan_pending", "audit_pending", "summary_pending",
                      "attachment_extraction_pending", "cloud_extraction_pending"):
            result = usability(ENABLED, state)
            self.assertEqual(result["state"], "processing", state)

    def test_processing_with_publication_still_uses_published(self):
        result = usability(ENABLED, "summary_pending", published="A",
                           facts=[{"key": "f1", "published": True}])
        self.assertEqual(result["state"], "usable")

    def test_held_states(self):
        for state in ("held", "quality_held"):
            self.assertEqual(usability(ENABLED, state)["state"], "held")

    def test_empty_states(self):
        for state in ("empty", "excluded"):
            self.assertEqual(usability(ENABLED, state)["state"], "acquired_empty")

    def test_unacquired_states(self):
        for state in ("unacquired", "incomplete", "acquisition_incomplete"):
            self.assertEqual(usability(ENABLED, state)["state"], "unacquired")

    def test_stopped_generation(self):
        self.assertEqual(usability(STOPPED, "complete", published="A")["state"], "stopped")
        self.assertEqual(usability(ENABLED, "off")["state"], "stopped")
        self.assertEqual(usability(ENABLED, "out_of_scope")["state"], "stopped")

    def test_indeterminate_is_not_waiting_complete(self):
        # 判定不能を待機完了にしない: 不明な入力はいずれも processing や usable にならない。
        cases = [
            usability(ENABLED, None),
            usability(ENABLED, "unknown_future_state"),
            usability({"invalid": True}, "complete", published="A"),
            usability(ENABLED, "dependency_gap"),
            usability(ENABLED, "complete", published=None),  # 完了なのに公開版がない矛盾
            usability(ENABLED, "complete", published="A", scope_lost=True),
            usability(ENABLED, "complete", published="A", clock_known=False),
        ]
        for result in cases:
            self.assertEqual(result["state"], "indeterminate")
            self.assertNotIn(result["state"], ("processing", "usable"))

    def test_failure_is_not_success(self):
        self.assertEqual(usability(ENABLED, "failed")["state"], "indeterminate")
        result = usability(ENABLED, "failed", published="A", facts=[{"key": "f1", "published": True}])
        self.assertEqual(result["state"], "partial")

    def test_resolution_key_binds_visit_and_evaluation_time(self):
        result = usability(ENABLED, "complete", published="A", visit=VISIT, evaluation_time=2000.0)
        key = result["resolution_key"]
        self.assertEqual(key["visit_id"], "v-1")
        self.assertEqual(key["created_at"], 1000.0)
        self.assertEqual(key["version"], 3)
        self.assertEqual(key["evaluation_time"], 2000.0)
        # 訪問を渡さなければ鍵はなく、別訪問の結果と混ぜられない。
        self.assertIsNone(usability(ENABLED, "complete", published="A")["resolution_key"])

    def test_next_process_time_is_not_a_completion_promise(self):
        result = usability(ENABLED, "scan_pending", has_next_process_time=True)
        self.assertTrue(result["next_process_time_known"])
        # 時刻そのものは返さない（完了予定と読めないようにする）。
        self.assertNotIn("next_process_time", result)

    def test_no_leak_of_unpublished_facts(self):
        # 非公開の版にだけある事実は入力に含めない規約だが、万が一混入しても内容ではなく可否だけを返す。
        facts = [{"key": "secret-ish-key", "published": False}]
        result = usability(ENABLED, "complete", published="A", facts=facts)
        for entry in result["facts"]:
            self.assertEqual(set(entry), {"key", "usable", "auto_usable", "manual_reference", "reason"})
        self.assertEqual(result["state"], "partial")

    def test_same_inputs_same_answer(self):
        # 出発前・報告前・再開時で同じ職員・版・時点なら結果が一致する（純粋関数）。
        kwargs = dict(published="A", generating=True, facts=[{"key": "f1", "published": True}],
                      visit=VISIT, evaluation_time=2000.0)
        first = usability(ENABLED, "scan_pending", **kwargs)
        second = usability(ENABLED, "scan_pending", **kwargs)
        self.assertEqual(first, second)

    def test_state_vocabulary_is_closed(self):
        for state in usability_mod.USABILITY_STATES:
            self.assertIn(state, usability_mod.STATE_JA)


if __name__ == "__main__":
    unittest.main()


class TestAuthorizedBoundary2079(unittest.TestCase):
    FACTS = [{"key": "f1", "published": True}, {"key": "f2", "published": True}]
    SCOPE = {"patient_id": 1, "staff_id": 2, "purpose": "visit_prep", "verified": True}

    def test_scope_lost_returns_no_facts_counts_or_links(self):
        # 範囲外では事実・件数・旧リンクを返さない（担当交代・部屋の紐付け変更後の旧画面）。
        result = usability(ENABLED, "complete", published="A", facts=self.FACTS,
                           visit=VISIT, evaluation_time=2000.0, scope_lost=True)
        self.assertEqual(result["facts"], [])
        self.assertNotIn("usable_count", result)
        self.assertNotIn("total_count", result)
        self.assertIsNone(result["resolution_key"])
        self.assertEqual(result["state"], "indeterminate")

    def test_clock_unknown_keeps_manual_reference_but_never_auto_adopts(self):
        result = usability(ENABLED, "complete", published="A", facts=self.FACTS, clock_known=False)
        self.assertEqual(result["state"], "indeterminate")
        for entry in result["facts"]:
            self.assertFalse(entry["auto_usable"])      # 自動採用は不可
            self.assertTrue(entry["manual_reference"])  # 公開済みは原本参照として残る

    def test_held_separates_auto_adoption_from_manual_reference(self):
        result = usability(ENABLED, "held", published="A", facts=self.FACTS)
        self.assertEqual(result["state"], "held")
        for entry in result["facts"]:
            self.assertFalse(entry["auto_usable"])
            self.assertTrue(entry["manual_reference"])

    def test_unverified_scope_fails_closed(self):
        authorized = usability_mod.authorized
        for bad in (None, {}, {"verified": True}, {**self.SCOPE, "verified": False},
                    {**self.SCOPE, "patient_id": "1"}, {**self.SCOPE, "purpose": ""}):
            result = authorized(ENABLED, "complete", scope=bad, published="A", facts=self.FACTS)
            self.assertEqual(result["state"], "indeterminate")
            self.assertEqual(result["facts"], [])
            self.assertNotIn("usable_count", result)

    def test_verified_scope_passes_and_binds_the_scope(self):
        result = usability_mod.authorized(ENABLED, "complete", scope=self.SCOPE, published="A",
                                          facts=self.FACTS, visit=VISIT, evaluation_time=2000.0)
        self.assertEqual(result["state"], "usable")
        self.assertEqual(result["scope"], {"patient_id": 1, "staff_id": 2, "purpose": "visit_prep"})
        # 照合鍵は訪問と評価時点と原典版を結び、別訪問・別職員の結果と混ぜない。
        self.assertEqual(result["resolution_key"]["source_version"], "A")

    def test_three_surfaces_agree_on_identical_inputs(self):
        # 訪問直前・帰局・翌朝で同じ職員・版・時点なら判定と理由が一致する。
        kwargs = dict(scope=self.SCOPE, published="A", facts=self.FACTS, visit=VISIT, evaluation_time=2000.0)
        first = usability_mod.authorized(ENABLED, "complete", **kwargs)
        second = usability_mod.authorized(ENABLED, "complete", **kwargs)
        self.assertEqual(first, second)
