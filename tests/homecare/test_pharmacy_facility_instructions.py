"""施設の1枚で、処方行とは別に追加指示の変更・要確認を伝える。すべて合成の一時台帳を使う。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_facilities as facilities
import homecare_links
from homecare_store import transaction
from homecare_testkit import REGISTRY, connect, first_staff, patient
import pharmacy_copy as copying
from pharmacy_facility_sheet import CHECK
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical, line

PREVIOUS, CURRENT = "2026-12-01", "2026-12-15"


def _instruction(kind, value, number=1):
    return {"kind": kind, "status": "confirmed", "origin": {"kind": "manual"},
            "targets": [{"scope": "line", "number": number}], "value": value}


def _schedule(amount="1", number=1):
    quantity = {"amount": amount, "unit": "錠", "basis": "product", "meaning": "single"}
    return _instruction("schedule", {"pattern": "daily", "quantity": quantity}, number)


class TestFacilityInstructions(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        folder = self.enterContext(TemporaryDirectory())
        self.db = connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = first_staff(self.db)["staff_id"]
        self.facility = facilities.create_facility(self.db, {"name": "合成ホーム"}, actor=self.actor)["facility_id"]

    def resident(self):
        pid = patient(self.db, self.actor)["patient_id"]
        facilities.start_residency(self.db, {"patient_id": pid, "facility_id": self.facility,
                                             "started_on": "2026-01-01"}, actor=self.actor)
        return pid

    def save(self, pid, day, *instructions, **changes):
        values = {"patient_id": pid, "issued_on": day, "institution": "合成医院", "prescription_kind": "regular",
                  "lines": [line(days=14, started_on=day)], "prep_groups": [], "mixes": [],
                  "instructions": list(instructions), **changes}
        digest = prescriptions.draft(self.db, values)["digest"]
        return prescriptions.create(self.db, values, actor=self.actor, expected_digest=digest)

    def read(self, *, allowed=None):
        before = self.db.total_changes
        sheet = homecare_api.read(self.db, "facility-sheet", {"facility": str(self.facility), "day": CURRENT},
                                  registry=REGISTRY, allowed=allowed)
        assert self.db.total_changes == before and sheet["unavailable"] == []
        return {row["patient_id"]: row["modules"]["pharmacy"] for row in sheet["items"]}

    def test_only_instructions_changed_without_disclosing_notes_or_copying_a_start_day(self):
        pid = self.resident()

        def packing(note):
            return _instruction("packing", {"method": "separate", "reason": "other", "note": note})

        previous = self.save(pid, PREVIOUS, _schedule(), packing("合成の前回メモ"))
        current = self.save(pid, CURRENT, _schedule("2"), packing("合成の今回メモ"))
        comparison = copying.course_details(previous, current)
        assert not comparison["differences"] and not any(comparison["marks"].values())
        assert self.read()[pid] == [{
            "label": f"処方の変更点（処方日 {CURRENT}）",
            "value": "追加指示（服用スケジュール、一包化・別包・包外）に変更があります。",
            "caution": "", "started_on": None,
            "basis": [{"kind": "pharmacy.prescription", "id": rx["prescription_id"]} for rx in (current, previous)],
        }]

    def test_same_and_absent_instructions_and_legacy_rows_keep_the_previous_wording(self):
        same, absent, legacy = self.resident(), self.resident(), self.resident()
        for day, amount in ((PREVIOUS, "1"), (CURRENT, "1.0")):
            self.save(same, day, _schedule(amount))
            self.save(absent, day)
            historical(self.db, {"patient_id": legacy, "issued_on": day, "institution": "合成医院",
                                 "lines": [{"drug_name": "合成旧薬", "dose": "1錠", "usage": "合成用法"}]},
                       actor=self.actor)
        found = self.read()
        for pid in (same, absent, legacy):
            item, = found[pid]
            assert item["value"] == f"前回（{PREVIOUS}）の処方から変わりはありません。" and not item["caution"]

    def test_one_sided_unconfirmed_or_unmatched_instructions_need_review_without_claiming_a_change(self):
        unknown = _schedule()
        unknown.pop("value")
        unknown["status"] = "unknown"
        rows = [line(days=14), line("合成薬B", 2, days=14, drug_code="690000002")]
        ids = []
        for previous, current in (([], [_schedule()]), ([_schedule()], []), ([unknown], [unknown]),
                                  ([_schedule()], [_schedule(number=2)])):
            pid = self.resident()
            ids.append(pid)
            self.save(pid, PREVIOUS, *previous, lines=rows)
            self.save(pid, CURRENT, *current, lines=rows)
        found = self.read()
        for pid in ids:
            item, = found[pid]
            assert item["value"] == "追加指示（服用スケジュール）に前回と比べられない項目があります。"
            assert item["caution"] == CHECK and item["started_on"] is None and len(item["basis"]) == 2

    def test_marked_change_and_both_instruction_states_are_kept_separate(self):
        pid = self.resident()
        crush = _instruction("processing", {"method": "crush", "confirmation": {"status": "unconfirmed"}})
        previous = self.save(pid, PREVIOUS, _schedule(), crush)
        current = self.save(pid, CURRENT, _schedule("2"), crush, lines=[line(days=7, started_on=CURRENT)])
        comparison = copying.course_details(previous, current)
        assert len(comparison["differences"]) == sum(map(len, comparison["marks"].values())) == 1
        ordinary, changed, unresolved = self.read()[pid]
        assert ordinary["value"] == comparison["differences"][0] and ordinary["started_on"] == CURRENT
        assert changed["value"] == "追加指示（服用スケジュール）に変更があります。" and not changed["caution"]
        assert "粉砕・分割・簡易懸濁" in unresolved["value"] and unresolved["caution"] == CHECK
        assert ordinary["basis"] == changed["basis"] == unresolved["basis"]

    def test_missing_or_unreadable_partner_does_not_imply_an_instruction_change(self):
        first, broken = self.resident(), self.resident()
        self.save(first, CURRENT, _schedule())
        self.save(broken, PREVIOUS, _schedule())
        prior = self.save(broken, "2026-12-10", _schedule())
        current = self.save(broken, CURRENT, _schedule("2"))
        with transaction(self.db):
            self.db.execute("UPDATE pharmacy_prescription_lines SET direction='{}' WHERE prescription_id=?",
                            (prior["prescription_id"],))
        found = self.read()
        initial, = found[first]
        unreadable, = found[broken]
        assert "比べる前回の処方はありません" in initial["value"] and initial["caution"] == CHECK
        assert "読めない行" in unreadable["value"] and unreadable["caution"] == CHECK
        assert [ref["id"] for ref in unreadable["basis"]] == [current["prescription_id"], prior["prescription_id"]]

    def test_only_selected_patient_date_and_effective_same_source_pair_reach_the_batch(self):
        pid, outside = self.resident(), self.resident()
        homecare_links.link(self.db, pid, 11, actor=self.actor)
        homecare_links.link(self.db, outside, 12, actor=self.actor)
        previous = self.save(pid, PREVIOUS, _schedule())
        self.save(pid, "2026-12-05", _schedule("2"), institution="別の合成医院")
        self.save(outside, "2026-12-08", _schedule("2"))
        voided = self.save(pid, "2026-12-11", _schedule("2"))
        prescriptions.void(self.db, voided["prescription_id"], "entry_error", "", expected_version=1, actor=self.actor)
        self.save(pid, "2026-12-13", _schedule("2"), prescription_kind="temporary")
        current = self.save(pid, CURRENT, _schedule("2"))
        self.save(pid, "2026-12-16", _schedule("2"))
        with patch.object(prescriptions, "courses_by_id", wraps=prescriptions.courses_by_id) as batch:
            found = self.read(allowed={11})
        batch.assert_called_once_with(self.db, {previous["prescription_id"], current["prescription_id"]})
        assert set(found) == {pid}
        item, = found[pid]
        assert item["value"] == "追加指示（服用スケジュール）に変更があります。"

    def test_batch_query_count_is_independent_of_residents_with_instructions(self):
        def count(size):
            seen = []
            self.db.set_trace_callback(lambda sql: seen.append(1))
            try:
                found = self.read()
            finally:
                self.db.set_trace_callback(None)
            assert len(found) == size
            assert all("服用スケジュール" in items[0]["value"] for items in found.values())
            return len(seen)

        counts = []
        for size in range(1, 7):
            pid = self.resident()
            self.save(pid, PREVIOUS, _schedule())
            self.save(pid, CURRENT, _schedule("2"))
            if size in (1, 6):
                counts.append(count(size))
        assert counts[0] == counts[1] <= 20
