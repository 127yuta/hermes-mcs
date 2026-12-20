"""Exercise local operator edits against synthetic settings only."""

from copy import deepcopy
from unittest import TestCase

import settings_ops
from stamp_contract import config_error
from stamp_operator_settings import changes_for


class StampOperatorSettingsTests(TestCase):
    def edited(self, cfg, allowed):
        before = deepcopy(cfg)
        changes = changes_for(cfg, 7, allowed)
        self.assertIsNone(settings_ops.validate_changes(changes))
        trial = settings_ops.edit_copy(cfg, changes)
        self.assertIsNone(config_error(trial["stamps"]))
        self.assertEqual(cfg, before)
        return trial

    def test_legacy_external_and_stop_survive(self):
        cfg = {"stamps": {"account_user_id": 42, "operator": "discord:test", "enabled": False}}
        added = self.edited(cfg, True)
        self.assertEqual(added, {"stamps": {"account_user_id": 42, "enabled": False,
                                           "operators": ["discord:test", "homecare:7"]}})
        self.assertEqual(self.edited(added, False)["stamps"]["operators"], ["discord:test"])

    def test_last_removal_and_first_add(self):
        for enabled in (True, False):
            cfg = {"mcs_account_user_id": 42, "stamps": {"operator": "homecare:7", "enabled": enabled}}
            remaining = self.edited(cfg, False)["stamps"]
            self.assertEqual(remaining, {"operators": []} if enabled else {"operators": [], "enabled": False})
        self.assertEqual(self.edited({"mcs_account_user_id": 42}, True),
                         {"mcs_account_user_id": 42, "stamps": {"operators": ["homecare:7"]}})

    def test_refusals(self):
        cfg = {"mcs_account_user_id": 42}
        actor = "homecare:7"
        for source, staff, allowed, code in [
            ({}, 7, True, "stamp_account_required"),
            ({**cfg, "stamps": {"account_user_id": 43}}, 7, True, "stamp_account_required"),
            (cfg, True, True, "stamp_operator_invalid"),
            (cfg, 2**63, True, "stamp_operator_invalid"),
            (cfg, 0, True, "stamp_operator_invalid"),
            (cfg, "discord:test", True, "stamp_operator_invalid"),
            (cfg, 7, 1, "stamp_operator_invalid"),
            (cfg, 7, False, "stamp_operator_unchanged"),
            ({**cfg, "stamps": {"operator": actor}}, 7, True, "stamp_operator_unchanged"),
            ({**cfg, "stamps": {"operators": [actor, actor]}}, 7, False, "stamp_config_invalid"),
            ({**cfg, "stamps": {"operator": actor, "operators": []}}, 7, False, "stamp_config_invalid"),
            ({**cfg, "stamps": {"operators": [f"discord:{i}" for i in range(20)]}},
             7, True, "stamp_operator_limit"),
        ]:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, f"^{code}$"):
                changes_for(source, staff, allowed)
