"""前回Doの下書き後に届く規格変更・処方元の訂正・閲覧範囲の移動を、公開の登録確認で照合する。すべて合成。

「同じ名称で別の登録製品コード」を規格変更とする。転院は薬の変更の保存項目に無く、登録確認も後着の
イベントを受け取らないため、ここでは作らない。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_links
from homecare_store import Conflict
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _item, _ref, _world
from test_pharmacy_onetime_store import FIRST, SECOND, _lines

THIRD = "2026-12-01"
OLD_B, NEW_B = "690000002", "690000012"


def _drugs(day, b=OLD_B):
    first, second = _lines(day)
    return [first, dict(second, drug_code=b)]


class NextRegularSourceChange(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.first = self.w.create(FIRST, _drugs(FIRST))

    def source(self, day, **kwargs):
        source, = self.w.regular(day, **kwargs)
        return source

    def do(self, source, day, lines, positions, **fields):
        fields.setdefault("institution", source["institution"])
        return _copy(self.w, source, day, lines, positions=positions, **fields)

    def outlook(self, body, **kwargs):
        """登録確認を開くだけ。入力の初期値と DB は変わらない。"""
        inputs, count = deepcopy(body), self.db.total_changes
        shown = self.w.write("prescription.preview", dict(body, next_regular_outlook=True), **kwargs)
        self.assertEqual((body, self.db.total_changes), (inputs, count))
        result = shown["next_regular_outlook"]
        self.assertTrue(result["expanded"], result)
        return result

    def held(self, result):
        """後着の薬の変更で保留する行（表示順）。全時点の行で同じ判定になることも確かめる。"""
        flags = {}
        for row in result["details"]:
            flags.setdefault(row["position"], set()).add("medication_change_recheck" in row["reasons"])
        self.assertTrue(all(len(flag) == 1 for flag in flags.values()), flags)
        return sorted(position for position, flag in flags.items() if True in flag)

    def assert_refused(self, confirm, create, error, match, **kwargs):
        """古い下書きは確認し直せず、確認済みの保存要求も登録できない。"""
        count = self.db.total_changes
        for op, body in (("prescription.preview", dict(confirm, next_regular_outlook=True)),
                         ("prescription.create", create)):
            with self.subTest(op=op), self.assertRaisesRegex(error, match):
                self.w.write(op, body, **kwargs)
        self.assertEqual(self.db.total_changes, count)

    def saved_codes(self, record):
        return [line["drug_code"] for line in self.w.saved_course(record)["lines"]]

    def test_a_later_switch_to_the_same_name_product_is_not_carried_automatically(self):
        source = self.source(SECOND)
        stale = self.do(source, SECOND, _drugs(SECOND), [1, 2])
        self.assertEqual(self.held(self.outlook(stale)), [])
        confirmed = self.w.request(**stale)
        self.w.create(SECOND, [dict(_drugs(SECOND, NEW_B)[1], rp_no=1)], kind="temporary", institution="合成別院",
                      changes=[_item("switch", start=SECOND, previous=_ref(self.first, 2), role="new")])
        self.assert_refused(stale, confirmed, Conflict, "version_conflict")

        current = self.source(SECOND)
        self.assertEqual((current["prescription_id"], current["positions"]), (self.first["prescription_id"], [1]))
        # 薬A だけの前回Doは、薬B の切替を理由に保留しない。
        only_a = self.do(current, SECOND, _drugs(SECOND)[:1], [1])
        self.assertEqual(self.held(self.outlook(only_a)), [])
        # 旧製品を手で足し戻しても、新製品を足しても、その行だけ再確認にする。
        for code in (OLD_B, NEW_B):
            with self.subTest(code=code):
                body = self.do(current, SECOND, _drugs(SECOND, code), [1, None])
                result = self.outlook(body)
                self.assertEqual(self.held(result), [2])
                self.assertTrue(all("次回は要確認" in r["text"] for r in result["current"] if r["position"] == 2))

        saved = self.w.write("prescription.create",
                             self.w.request(**self.do(current, SECOND, _drugs(SECOND, NEW_B), [1, None])))["record"]
        latest = self.source(THIRD)
        self.assertEqual((latest["prescription_id"], latest["positions"]), (saved["prescription_id"], [1, 2]))
        self.assertEqual(self.saved_codes(saved), ["690000001", NEW_B])
        following = self.do(latest, THIRD, _drugs(THIRD, NEW_B), latest["positions"])
        self.assertEqual(self.held(self.outlook(following)), [])

    def test_a_corrected_source_product_replaces_the_next_previous_do(self):
        stale = self.do(self.source(SECOND), SECOND, _drugs(SECOND), [1, 2])
        confirmed = self.w.request(**stale)
        corrected = self.w.update(self.first, lines=_drugs(FIRST, NEW_B), prep_groups=[], mixes=[])
        self.assert_refused(stale, confirmed, Conflict, "version_conflict")

        current = self.source(SECOND)
        self.assertEqual((current["version"], current["positions"]), (corrected["version"], [1, 2]))
        self.assertEqual(self.saved_codes(corrected), ["690000001", NEW_B])
        body = self.do(current, SECOND, _drugs(SECOND, NEW_B), [1, 2])
        self.assertEqual(self.held(self.outlook(body)), [])
        saved = self.w.write("prescription.create", self.w.request(**body))["record"]
        latest = self.source(THIRD)
        self.assertEqual((latest["prescription_id"], latest["positions"]), (saved["prescription_id"], [1, 2]))
        self.assertEqual(self.saved_codes(saved), ["690000001", NEW_B])
        following = self.do(latest, THIRD, _drugs(THIRD, NEW_B), latest["positions"])
        self.assertEqual(self.held(self.outlook(following)), [])

    def test_a_corrected_prescriber_institution_invalidates_the_old_comparison(self):
        stale = self.do(self.source(SECOND), SECOND, _drugs(SECOND), [1, 2])
        confirmed = self.w.request(**stale)
        corrected = self.w.update(self.first, institution="合成別院")
        self.assert_refused(stale, confirmed, Conflict, "version_conflict")

        current = self.source(SECOND)
        self.assertEqual((current["institution"], current["version"]), ("合成別院", corrected["version"]))
        self.assertNotEqual(current["source_key"], stale["expected_previous_key"])
        body = self.do(current, SECOND, _drugs(SECOND), [1, 2])
        self.assertEqual(self.held(self.outlook(body)), [])

    def test_a_patient_moved_outside_the_allowed_rooms_cannot_open_or_adopt(self):
        homecare_links.link(self.db, self.w.pid, 11, actor=self.w.actor)
        allowed = {"allowed": {11}}
        stale = self.do(self.source(SECOND, **allowed), SECOND, _drugs(SECOND), [1, 2])
        self.assertEqual(self.held(self.outlook(stale, **allowed)), [])
        confirmed = self.w.request(**stale)
        homecare_links.unlink(self.db, self.w.pid, 11, actor=self.w.actor)
        homecare_links.link(self.db, self.w.pid, 22, actor=self.w.actor)
        self.assert_refused(stale, confirmed, ValueError, "^project_not_allowed$", **allowed)
        with self.assertRaisesRegex(ValueError, "^project_not_allowed$"):
            self.w.read(part="previous-regular", on=SECOND, **allowed)
