"""判定先の一時切替では、設定と元の判定を同一視しない。"""
import unittest

import semantic_jev
import semantic_policy as policy


class AutomaticJudge(unittest.TestCase):
    def resolve(self, **overrides):
        cfg = {"semantic": {"mode": "assist", "project_ids": [1], **overrides},
               "local_llm": {"model": "synthetic-local"}}
        scfg, errors = policy.semantic_config(cfg, key_present=True,
                                              transfer_status=lambda: {"state": "not_required", "auto_enable": True})
        self.assertFalse(errors)
        return cfg, scfg

    def test_automatic_selection_preserves_external_policy_and_marks_actual_judge(self):
        cfg, scfg = self.resolve()
        original = dict(scfg)
        prior = policy.policy_fingerprint(scfg)
        for reason in ("not_configured", "disabled", "review_held", "daily_budget",
                       "backlog_reserved", "circuit_open", "service_unavailable"):
            with self.subTest(reason=reason):
                actual = policy.local_fallback_policy(cfg, scfg, reason)
                self.assertTrue(policy.local_judge_available(actual))
                self.assertEqual(semantic_jev.model_in_use(actual), "local-jev/synthetic-local")
                self.assertEqual(policy.judge_meta(actual)["fallback_from_policy"], prior)
                self.assertNotEqual(policy.policy_fingerprint(actual), prior)
                self.assertEqual(actual, policy.local_fallback_candidate(scfg))
                self.assertEqual(actual["project_ids"], [1])
                self.assertEqual(actual["daily_request_budget"], 0)
                self.assertFalse(policy.external_jev_send_allowed(actual, True))
        self.assertEqual(scfg, original)
        self.assertEqual(policy.judge_meta(scfg), {})

    def test_fixed_stopped_unknown_and_out_of_scope_are_not_automatic(self):
        for overrides in ({"judge": "jev"}, {"judge": "local"}, {"mode": "off"}):
            cfg, scfg = self.resolve(**overrides)
            self.assertIsNone(policy.local_fallback_policy(cfg, scfg, "not_configured"))
            self.assertIsNone(policy.local_fallback_candidate(scfg))
        cfg, scfg = self.resolve()
        for reason in (None, "out_of_scope", "paused", "unknown", "malformed", "unanswered"):
            self.assertIsNone(policy.local_fallback_policy(cfg, scfg, reason))
        self.assertIsNone(policy.local_fallback_candidate(policy.patient_policy(scfg, cfg, 2)))
        bad, errors = policy.semantic_config({"semantic": {"mode": "bad"}}, key_present=True)
        self.assertTrue(errors)
        self.assertIsNone(policy.local_fallback_candidate(bad))

    def test_key_loss_recovers_only_the_implicit_judge_identity(self):
        cfg = {"semantic": {"project_ids": [1]}, "local_llm": {"model": "synthetic-local"}}
        local, errors = policy.semantic_config(cfg, key_present=False)
        self.assertFalse(errors)
        self.assertTrue(policy.local_judge(local))
        self.assertNotIn("fallback_from_policy", policy.judge_meta(local))
        reference, errors = policy.jev_scope_policy(cfg)
        self.assertFalse(errors)
        external = policy.implicit_jev_policy(local)
        self.assertEqual(policy.policy_fingerprint(external), policy.policy_fingerprint(reference))
        self.assertFalse(policy.external_jev_send_allowed(external, True))
        auto = policy.local_fallback_candidate(external)
        self.assertEqual(policy.policy_fingerprint(auto), policy.policy_fingerprint(local))
        self.assertEqual(policy.judge_meta(auto), policy.judge_meta(policy.local_fallback_candidate(reference)))
        self.assertIsNone(policy.implicit_jev_policy(auto))
        self.assertIsNone(policy.implicit_jev_policy(reference))
        self.assertIsNone(policy.implicit_jev_policy(policy.patient_policy(local, cfg, 2)))
        for block in ({"judge": "local"}, {"judge": "jev"}, {"mode": "off"}, {"mode": "invalid"}):
            pinned, _ = policy.semantic_config({"semantic": block})
            self.assertIsNone(policy.implicit_jev_policy(pinned))
