"""臨時の指示を訂正した後の再読、旧版の競合、旧クライアントの保護（#1760、#1735 の E03〜E06）。入力は全て合成。

正解は docs/development/pharmacy-timeline-acceptance-1.5.4.md の E03〜E06 と
docs/specs/pharmacy-medication-changes.md の条件。旧指示2・今回1の量は訂正で合算も書換えもしない。
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
from test_pharmacy_medication_changes import _World, _copy, _drug, _item, _packing, _timeline, _world

_CORRECTED = [{"number": 1, "reason": "correction"}]


class TestTemporaryCorrections(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "synthetic.db"
        self.db = kit.connect(self.path)
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def _saved(self, rx):
        return prescriptions.prescription(self.db, rx["prescription_id"])

    def test_e03_to_e05_keep_both_doses_after_correcting_the_end_and_reordering(self):
        w = self.w
        # 期間中の適用先、終了後の適用先と状態、期間中と終了後の定期候補（並替後は臨時1・Z2・A3）。
        cases = (("E03", "add", "both", "before", "ended", [2, 3], [2, 3]),
                 ("E04", "total", "after", "before", "ended", [2], [2, 3]),
                 ("E05", "replace", "after", "review", "awaiting_resume", [2], [2]))
        for case, relation, during, after, ended, regular_during, regular_after in cases:
            with self.subTest(case=case):
                w.pid = kit.patient(self.db, w.actor)["patient_id"]
                wrong = _item(relation, position=2, previous={"position": 1}, ends_on="2027-01-07")
                first = w.create("2027-01-04", [_drug("A", amount="2"), _drug("A", 2), _drug("Z", 3)],
                                 changes=[wrong])
                right = dict(wrong, ends_on="2027-01-08")
                # 登録済みの判断は、撤回を示さずに差し替えられない。
                with self.assertRaises(InvalidFields):
                    w.update(first, medication_changes=[right])
                corrected = w.update(first, medication_changes=[right], medication_withdrawals=_CORRECTED)
                lines = [dict(corrected["lines"][n], rp_no=i) for i, n in enumerate((1, 2, 0), 1)]
                moved_item = dict(right, position=1, previous={"position": 3})
                moved = w.update(corrected, lines=lines, prep_groups=[], mixes=[], medication_changes=[moved_item])

                with closing(kit.connect(self.path)) as db:
                    reread = _World(db, staff_and_patient=(w.actor, w.pid))
                    stored, = reread.read(id=moved["prescription_id"])["items"]
                    assert stored["version"] == 3
                    assert [(row["drug_name"], row["dosage"]["amount"]) for row in stored["lines"]] == [
                        ("合成薬A", "1"), ("合成薬Z", "1"), ("合成薬A", "2")]
                    for day, state, applies in (("05", "future", "before"), ("06", "active", during),
                                                ("08", "active", during), ("09", ended, after)):
                        event, = reread.detail(moved, "2027-01-" + day)["events"]
                        assert event["issues"] == []
                        assert event["timings"]["morning"] == {"state": state, "applies": applies}, (day, event)
                        assert event["timings"]["evening"]["applies"] == "none"
                        assert [event[side]["position"] for side in ("before", "after")] == [3, 1]
                        assert [event[side]["line"]["dosage"]["amount"] for side in ("before", "after")] == ["2", "1"]
                    for day, positions in (("05", [2, 3]), ("06", regular_during), ("08", regular_during),
                                           ("09", regular_after)):
                        source, = reread.regular("2027-01-" + day)
                        assert source["positions"] == positions, (day, source["rows"])

                # 旧版は訂正前の終了日と並びのまま読み、撤回は対象の版を指す。
                event, = w.detail(first, "2027-01-08")["events"]
                assert event["item"]["ends_on"] == "2027-01-07"
                assert event["timings"]["morning"] == {"state": ended, "applies": after}
                assert [event[side]["position"] for side in ("before", "after")] == [1, 2]
                assert w.detail(moved)["withdrawals"] == [dict(_CORRECTED[0], version=first["version"])]

    def test_e06_correcting_the_bridge_end_releases_the_fourth_and_rejects_old_editions(self):
        w = self.w
        old = _timeline(w, "E06")
        old_before = self._saved(old)
        source, = w.regular("2027-01-04")
        assert source["positions"] == [2] and source["rows"][0]["checks"][0]["reasons"] == ["bridge_overlap"]
        reference, = source["rows"][0]["references"]
        bridge, = w.read(id=reference["prescription_id"])["items"]
        item, = bridge["medication_changes"]
        assert item["ends_on"] == "2027-01-05"
        stale_copy = w.request(**_copy(w, source, "2027-01-04", [_drug("Z")], positions=[2]))
        stale_edit = w.request({"medication_changes": [dict(item, ends_on="2027-01-04")],
                                "medication_withdrawals": _CORRECTED}, editing=bridge)

        corrected = w.update(bridge, medication_changes=[dict(item, ends_on="2027-01-03")],
                             medication_withdrawals=_CORRECTED)

        with self.assertRaises(Conflict):
            w.write("prescription.update", stale_edit)
        with self.assertRaises(Conflict):
            w.write("prescription.preview", stale_edit)
        with self.assertRaises(Conflict):
            w.write("prescription.create", stale_copy)
        assert self._saved(corrected)["version"] == bridge["version"] + 1
        assert self.db.execute("SELECT COUNT(*) FROM pharmacy_prescriptions").fetchone()[0] == 2
        source, = w.regular("2027-01-03")
        assert source["positions"] == [2] and source["rows"][0]["checks"][0]["reasons"] == ["bridge_overlap"]
        source, = w.regular("2027-01-04")
        assert source["positions"] == [1, 2] and source["rows"][0]["checks"][0]["reasons"] == []
        # 旧定期の版と、訂正前のつなぎ（夕のみ）の根拠は変えない。
        assert self._saved(old) == old_before
        event, = w.detail(bridge, "2027-01-04")["events"]
        assert event["item"] == item and event["timings"]["evening"]["state"] == "active"
        event, = w.detail(corrected, "2027-01-04")["events"]
        assert event["item"]["ends_on"] == "2027-01-03" and event["timings"]["evening"]["state"] == "ended"
        w.write("prescription.create", w.request(
            **_copy(w, source, "2027-01-04", [_drug("A"), _drug("Z", 2)], positions=[1, 2])))

    def test_client_without_change_fields_cannot_move_the_date_kind_or_instructions(self):
        w = self.w
        changes = [_item("add", position=2, previous={"position": 1})]
        rx = w.create("2027-01-04", [_drug("A", amount="2"), _drug("A", 2)], changes=changes)
        saved = self._saved(rx)
        counts = self._counts()
        for values in ({"issued_on": "2027-01-05"}, {"prescription_kind": "temporary"},
                       {"instructions": [_packing(1)]}, {"instructions": []}):
            body = {"id": rx["prescription_id"], "expected_version": rx["version"], "values": values}
            for op in ("prescription.preview", "prescription.update"):
                with self.subTest(values=values, op=op), self.assertRaisesRegex(ValueError, "^stale_client$"):
                    w.write(op, body)
        assert self._saved(rx) == saved and self._counts() == counts

        # 値が同じ見出しの再送とメモの訂正は止めず、判断を保つ。
        updated = w.update(rx, issued_on=rx["issued_on"], prescription_kind=rx["prescription_kind"], note="合成メモ")
        assert updated["version"] == rx["version"] + 1
        assert updated["medication_changes"] == rx["medication_changes"]
        event, = w.detail(updated)["events"]
        assert event["issues"] == [] and event["timings"]["morning"] == {"state": "active", "applies": "both"}

    def _counts(self):
        return [self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("pharmacy_prescriptions", "pharmacy_prescription_lines", "audit_events")]
