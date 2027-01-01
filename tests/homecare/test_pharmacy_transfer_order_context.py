"""#1871 転院の記録を、指図の確認先の「変更初回」と登録前の服用変更の要約に混ぜない。合成処方と公開APIだけを使う。

転院の記録は次回の確認のためで、薬の中止や変更ではない。記録の有無で同じ結果になることを確かめる。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
from test_pharmacy_medication_changes import _drug, _item, _ref, _world

ISSUED, CHANGED, STOPPED, MOVED = "2027-01-05", "2027-01-05", "2027-01-07", "2027-02-01"


def _transfer(position):
    return dict(relation="care_transfer", position=position, starts_on=MOVED, timings=[],
                confirmation="confirmed", evidence="pharmacist")


def _lines():
    return [_drug("A", 1, started_on=ISSUED), _drug("B", 2, started_on=ISSUED)]


class TransferOrderContext(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def draft(self, kind):
        """前回処方の後の下書きを、扱いの種類ごとに作る。戻り値は (下書きの行, ほかの扱いを作る関数)。"""
        w = self.w
        w.pid = kit.patient(self.db, w.actor)["patient_id"]
        previous = w.create("2027-01-01", _lines())
        if kind == "total":
            return _lines(), [_item("total", previous=_ref(previous), role="continue", position=1,
                                    start=CHANGED, ends_on="2027-01-08")]
        if kind == "stop":
            return _lines()[:1], [_item("stop", previous=_ref(previous, 2), start=STOPPED)]
        return _lines(), []

    def summary(self, lines, changes):
        values = self.w.values(ISSUED, lines, changes=changes)
        return self.w.write("prescription.preview", dict(values=values, entry_summary=True))["entry_summary"]

    def destinations(self, rx):
        """薬剤師が指図の詳細で受け取る確認先。(種類, 対象, 日付)。"""
        order_id, version = self.db.execute(
            "SELECT order_id,version FROM pharmacy_dispensing_orders WHERE prescription_id=?",
            (rx["prescription_id"],)).fetchone()
        handoff = homecare_api.read(
            self.db, "pharmacy/dispensing.order",
            dict(id=order_id, version=version, part="handoff", patient=self.w.pid,
                 prescription=rx["prescription_id"], prescription_version=rx["version"]),
            registry=kit.REGISTRY, allowed=None,
            actor_context={"auth_method": "session", "resident": True, "staff_id": self.w.actor})["handoff"]
        found, pending = [], [handoff]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                if "dated_on" in value:
                    found.append((value["kind"], value["target_key"], value["dated_on"] or ""))
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
        return sorted(found)

    def register(self, lines, changes):
        return self.w.create(ISSUED, lines, changes=changes)

    def change_firsts(self, rx):
        return [row[1:] for row in self.destinations(rx) if row[0] == "change_first"]

    def test_the_preview_summary_is_the_same_with_and_without_a_transfer(self):
        for kind in ("none", "total", "stop"):
            with self.subTest(kind=kind):
                lines, changes = self.draft(kind)
                shown, plain = (self.summary(lines, c) for c in ([_transfer(1), *changes], changes))
                # 照合の版は入力案の変更指示全体に結び付くため、記録を足すと変わる。表示する内容は同じ。
                revisions = [v["change_navigation"]["zero_dispense"].pop("revision") for v in (shown, plain)]
                self.assertNotEqual(*revisions)
                self.assertEqual(shown, plain)

    def test_a_transfer_alone_adds_no_first_change_date(self):
        lines, _ = self.draft("none")
        rx = self.register(lines, [_transfer(1)])
        self.assertEqual(self.change_firsts(rx), [])
        # 指図の処方に記録は残る。外すのは表示の手掛かりだけ。
        self.assertEqual(rx["medication_changes"], [_transfer(1)])

    def test_a_transfer_keeps_the_first_change_date_of_the_same_drug(self):
        lines, changes = self.draft("total")
        rx = self.register(lines, [_transfer(1), *changes])
        self.assertEqual(self.change_firsts(rx), [("line:1", CHANGED)])

    def test_a_transfer_keeps_the_change_number_of_a_stop(self):
        lines, changes = self.draft("stop")
        rx = self.register(lines, [_transfer(1), *changes])
        self.assertEqual(self.change_firsts(rx), [("change:2", STOPPED)])
