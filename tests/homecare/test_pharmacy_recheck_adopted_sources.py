"""中断後の再照合で、患者既定（#1750）と継続採用（#1764）の変化が採用した薬と対象軸だけに届くか。すべて合成。

公開APIの ``pharmacy/prescription.recheck`` を薬剤師本人のセッションで使い、毎回書込み0件を確かめる。
前回処方はA・Bを別の剤にして確定し、今回処方は前回の期間を引き継ぎ、Aだけに患者既定の包外を採用して登録する。
"""
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

import homecare_api
from homecare_records import InvalidFields
from homecare_store import Conflict
import homecare_testkit as kit
import pharmacy_evidence_resume as resume
import pharmacy_medication_review as medication_review
import pharmacy_prep as prep
import pharmacy_prescriptions as prescriptions
import test_pharmacy_carryover_registration as carryover
from test_pharmacy_carryover_registration import END, START
from test_pharmacy_medication_changes import _drug, _item, _packing, _ref

DEFAULT_DAY = "2026-12-01"
OLD = ("2026-12-01", "2026-12-07")
RP = {"A": 1, "B": 2}


def _separate_rp(key, rp=1, **extra):
    return _drug(key, RP.get(key, rp), **extra)


def _lines(start, end):
    return [_separate_rp(key, days=7, started_on=start, ended_on=end) for key in "AB"]


class RecheckAdoptedSources(TestCase):
    def setUp(self):
        self.enterContext(patch.object(carryover, "_drug", _separate_rp))
        self.case = carryover.CarryoverRegistration()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.w, self.db = self.case.w, self.case.db
        self.store = resume.Store()
        self.addCleanup(self.store.discard_staff, self.w.actor)
        self.enterContext(patch.object(resume, "STORE", self.store))
        self.enterContext(patch.object(self.store, "_arm"))
        self.save_default(0, DEFAULT_DAY, self.exclude_a())
        values = self.case.values()
        values["lines"][0].update(pack_exclusion="preference", pack_exclusion_note="合成補足")
        self.proof = dict(revision=1, effective_on=DEFAULT_DAY, group_nos=[], exclusion_positions=[1])
        self.rx = self.case.create(self.w.request(values, prep_default=self.proof,
                                                  **self.case.declared(self.case.adopted())))

    # ---- 患者既定と再照合の操作 ----
    def exclude_a(self):
        drug = _drug("A")
        return [dict(kind="exclude", reason="preference", note="合成補足",
                     **{key: drug[key] for key in ("code_system", "drug_code", "drug_name")})]

    def save_default(self, revision, day, drugs):
        self.w.write("prep-default.save", dict(
            patient=self.w.pid, expected_revision=revision, effective_on=day, reason="合成の改訂",
            values=dict(packs=[], crush_all=False, holder="", print=[], note="", drugs=drugs)))

    def send(self, action, **params):
        before = self.db.total_changes
        try:
            return homecare_api.write(
                self.db, "pharmacy/prescription.recheck",
                dict(patient_id=self.w.pid, id=self.rx["prescription_id"], expected_version=self.rx["version"],
                     action=action, **params),
                registry=kit.REGISTRY, allowed=None,
                actor_context=dict(staff_id=self.w.actor, resident=True, auth_method="session",
                                   session_tag="synthetic-session"))
        finally:
            self.assertEqual(self.db.total_changes, before)

    def targets(self, sources):
        return [dict(position=position, sources=list(kinds)) for position, kinds in sources.items()]

    def capture(self, sources):
        revision = self.send("prepare")["revision"]
        reply = self.send("capture", expected_revision=revision, targets=self.targets(sources))
        self.assertEqual(reply["status"], "captured")
        return reply["recheck_id"]

    def invalidated(self, recheck_id):
        """保存位置ごとの、失効した軸と理由。返答に資料番号・薬名・照合番号がないことも確かめる。"""
        result = self.send("compare", recheck_id=recheck_id)
        self.assertIs(result["comparable"], True)
        raw = json.dumps(result, ensure_ascii=False)
        for hidden in ("evidence_refs", "合成", recheck_id, "synthetic-session"):
            self.assertNotIn(hidden, raw)
        return {position: {axis: cell["reasons"] for axis, cell in target["axes"].items()
                           if cell["status"] != "unchanged"}
                for position, target in result["targets"].items()}

    BOTH = {1: ("changes", "counts"), 2: ("changes", "counts")}
    UNCHANGED = {1: {}, 2: {}}

    def test_unchanged_evidence_stays_unchanged_on_repeated_reads(self):
        key = self.capture(self.BOTH)
        for _ in range(2):
            self.assertEqual(self.invalidated(key), self.UNCHANGED)

    def test_same_day_default_revision_reaches_only_the_packaging_axis_of_the_adopting_target(self):
        # Bは患者既定を含む「変更」を採用していない。
        key = self.capture({1: ("changes",), 2: ("prescriptions", "counts")})
        only_b = self.capture({2: ("prescriptions",)})
        request = self.w.request(self.w.values("2026-12-15", self.rx_lines_excluding_a()), prep_default=self.proof)
        self.save_default(1, DEFAULT_DAY, [])
        self.assertEqual(self.invalidated(key), {1: {"packaging": ["change_updated"]}, 2: {}})
        self.assertEqual(self.invalidated(only_b), {2: {}})
        # 再照合の後も、登録直前の根拠の確かめ直しは残る。
        before = self.case.counts()
        with self.assertRaises(InvalidFields) as refused:
            self.case.create(request)
        self.assertEqual(refused.exception.fields, ["prep_default"])
        self.assertEqual(self.case.counts(), before)

    def rx_lines_excluding_a(self):
        lines = _lines("2026-12-15", "2026-12-21")
        lines[0].update(pack_exclusion="preference", pack_exclusion_note="合成補足")
        return lines

    def test_default_effective_after_the_issue_date_is_not_applied(self):
        key = self.capture(self.BOTH)
        self.save_default(1, "2026-12-09", [])
        self.assertEqual(self.invalidated(key), self.UNCHANGED)

    def test_counted_residual_of_one_drug_does_not_reach_the_other(self):
        key = self.capture(self.BOTH)
        self.count_a()
        self.assertEqual(self.invalidated(key), {
            1: {"dates": ["change_updated"], "current_quantity": ["count_added"]}, 2: {}})

    def count_a(self):
        drug = _drug("A")
        self.w.write("residual.save", {"values": dict(
            patient_id=self.w.pid, quantity=7, unit="錠", reuse=True,
            **{key: drug[key] for key in ("drug_name", "code_system", "drug_code")})})

    def test_stop_recorded_for_one_previous_drug_does_not_reach_the_other(self):
        key = self.capture(self.BOTH)
        self.w.create("2026-12-09", [_drug("C", days=3)], kind="temporary",
                      changes=[_item("stop", start="2026-12-10", previous=_ref(self.case.old, 1))])
        self.assertEqual(self.invalidated(key), {
            1: {"packaging": ["change_updated", "new_discontinuation"],
                "dates": ["change_updated", "new_discontinuation"],
                "current_quantity": ["new_discontinuation"], "old_packet_impact": ["new_discontinuation"]},
            2: {}})

    def test_change_between_display_and_adoption_cannot_be_captured(self):
        for change in (lambda: self.save_default(1, DEFAULT_DAY, []), self.count_a):
            revision = self.send("prepare")["revision"]
            change()
            reply = self.send("capture", expected_revision=revision, targets=self.targets(self.BOTH))
            self.assertEqual(reply, resume.snapshot.compare(None, None))
            self.assertFalse(self.store._entries or self.store._pending)

    def test_failed_evidence_read_is_never_reported_as_unchanged(self):
        key = self.capture(self.BOTH)
        revision = self.send("prepare")["revision"]
        closed = resume.snapshot.compare(None, None)
        # 患者既定の読取りだけを失敗させる。例外の本文は返さない。
        with patch.object(prep, "defaults", side_effect=sqlite3.OperationalError("合成の読取失敗")):
            for reply in (self.send("compare", recheck_id=key), self.send("prepare"),
                          self.send("capture", expected_revision=revision, targets=self.targets(self.BOTH))):
                self.assertEqual(reply, closed)
                self.assertNotIn("合成", json.dumps(reply, ensure_ascii=False))
        self.assertEqual(len(self.store._entries), 1)
        self.assertEqual(self.invalidated(key), self.UNCHANGED)

    # ---- 前回処方の訂正は、採用した元の行と軸にだけ届く ----

    def test_memo_only_correction_of_previous_keeps_carried_evidence(self):
        """仕様: 版や全体の更新だけで全行を失効させない。前回のメモだけの訂正では失効しない。"""
        key = self.capture(self.BOTH)
        self.w.update(self.case.old, note="合成メモ")
        self.assertEqual(self.invalidated(key), self.UNCHANGED)

    def test_packaging_correction_of_one_previous_drug_stays_on_its_packaging(self):
        key = self.capture(self.BOTH)
        lines = _lines(*OLD)
        lines[0].update(pack_exclusion="preference", pack_exclusion_note="合成の前回訂正")
        self.w.update(self.case.old, lines=lines, prep_groups=[], mixes=[])
        self.assertEqual(self.invalidated(key), {1: {"packaging": ["change_updated"]}, 2: {}})

    def correct_previous(self, lines=None, **fields):
        if lines is None:
            lines = _lines(*OLD)
        self.w.update(self.case.old, lines=lines, prep_groups=[], **{"mixes": []} | fields)

    def test_reordering_previous_rows_keeps_each_source(self):
        key = self.capture(self.BOTH)
        lines = _lines(*OLD)[::-1]
        for number, line in enumerate(lines, 1):
            line["rp_no"] = number
        self.correct_previous(lines)
        self.assertEqual(self.invalidated(key), self.UNCHANGED)

    def test_dose_period_or_product_correction_of_previous_a_leaves_b(self):
        def dose(line):
            line.update(_separate_rp("A", amount="2", days=7, started_on=OLD[0], ended_on=OLD[1]))

        def period(line):
            line.update(days=8, ended_on="2026-12-08")

        def product(line):
            line.update(drug_name="合成薬D", drug_code="690000004")

        # 期間と製品の訂正は前回処方の期間確定を外すため、Bの元の期間も未確定になる。用量の訂正では外れない。
        unconfirmed = {"dates": ["change_updated"]}
        for change, axes, peer in ((dose, {"packaging", "dates", "current_quantity"}, {}),
                                   (period, {"dates", "current_quantity"}, unconfirmed),
                                   (product, {"packaging", "dates", "current_quantity"}, unconfirmed)):
            with self.subTest(change=change.__name__):
                self.doCleanups()
                self.setUp()
                key = self.capture(self.BOTH)
                lines = _lines(*OLD)
                change(lines[0])
                self.correct_previous(lines)
                confirmed = prescriptions.prescription(self.db, self.case.old["prescription_id"])
                self.assertEqual(bool(confirmed.get("period_confirmed_at")), not peer)
                result = self.invalidated(key)
                self.assertEqual(result[2], peer)
                self.assertEqual(set(result[1]), axes)

    def test_previous_issue_date_correction_reaches_only_the_dates_axis(self):
        key = self.capture(self.BOTH)
        self.correct_previous(issued_on="2026-11-30")
        self.assertEqual(self.invalidated(key), {n: {"dates": ["change_updated"]} for n in (1, 2)})

    def test_previous_edition_is_still_checked_at_capture_and_lost_source_is_not_unchanged(self):
        revision = self.send("prepare")["revision"]
        self.w.update(self.case.old, note="合成メモ")
        self.assertEqual(self.send("capture", expected_revision=revision, targets=self.targets(self.BOTH)),
                         resume.snapshot.compare(None, None))
        key = self.capture(self.BOTH)
        prescriptions.void(self.db, self.case.old["prescription_id"], "entry_error", "合成の取消",
                           expected_version=self.case.old["version"] + 1, actor=self.w.actor)
        result = self.invalidated(key)
        for position in (1, 2):
            self.assertEqual(set(result[position]), {"packaging", "dates", "current_quantity"})

    # ---- 前回の指示。番号ではなく中身で比べ、種類ごとの軸に届ける ----

    def reregister(self, *, lines=None, current=None, **previous):
        """指示を持つ前回処方を確定し直し、その版から引き継いだ処方を登録し直す。"""
        self.void(self.rx)
        lines = lines or _lines(*OLD)
        old = self.w.update(self.case.old, lines=lines, prep_groups=[], mixes=previous.pop("mixes", []), **previous)
        self.case.old = self.case.confirm(old)
        values = dict(self.case.values(), **(current or {}))
        self.rx = self.case.create(self.w.request(values))

    def void(self, rx):
        prescriptions.void(self.db, rx["prescription_id"], "entry_error", "合成の取消",
                           expected_version=rx["version"], actor=self.w.actor)

    def test_removing_one_instruction_does_not_renumber_the_other_drug(self):
        self.reregister(instructions=[_packing(1), _packing(2)])
        key = self.capture(self.BOTH)
        self.correct_previous(instructions=[_packing(2)])
        self.assertEqual(self.invalidated(key), {1: {"packaging": ["change_updated"]}, 2: {}})

    def test_instruction_and_component_numbers_follow_the_reordered_rows(self):
        def mixing(number):
            return dict(kind="mixing", origin={"kind": "manual"}, status="confirmed",
                        targets=[{"scope": "line", "number": number}],
                        value={"method": "compound", "mix_scope": "single_agent",
                               "components": [{"line_no": number, "role": "active", "ratio": "1"}]})

        lines = _lines(*OLD)[::-1]
        for number, line in enumerate(lines, 1):
            line["rp_no"] = number
        self.reregister(instructions=[mixing(1), mixing(2)])
        key = self.capture(self.BOTH)
        # 行も指示も逆順にする。対象と成分の行番号は、並べ替えた後の同じ薬を指す。
        self.correct_previous(lines, instructions=[mixing(1), mixing(2)])
        self.assertEqual(self.invalidated(key), self.UNCHANGED)

    def test_losing_a_shared_target_reaches_the_remaining_drug(self):
        both = _packing(1, targets=[{"scope": "line", "number": n} for n in (1, 2)])
        self.reregister(instructions=[both])
        key = self.capture(self.BOTH)
        self.correct_previous(instructions=[_packing(1)])
        self.assertEqual(self.invalidated(key), {n: {"packaging": ["change_updated"]} for n in (1, 2)})

    def test_previous_schedule_note_reaches_dates_and_quantity_but_not_packaging(self):
        def schedule(start):
            return dict(kind="schedule", status="unknown", origin={"kind": "manual"}, starts_on=start,
                        targets=[{"scope": "line", "number": 1}])

        self.reregister(instructions=[schedule(OLD[0])])
        key = self.capture(self.BOTH)
        self.correct_previous(instructions=[schedule("2026-12-02")])
        # 日程の訂正は前回処方の期間確定を外すため、Bの日付も未確定になる。
        old = prescriptions.prescription(self.db, self.case.old["prescription_id"])
        self.assertFalse(old.get("period_confirmed_at"))
        result = self.invalidated(key)
        self.assertEqual(set(result[1]), {"dates", "current_quantity"})
        self.assertEqual(result[2], {"dates": ["change_updated"]})

    def test_partner_of_a_written_ratio_is_compared_even_when_it_is_not_linked(self):
        def mixed(*keys, start=OLD[0], end=OLD[1], amount="1"):
            # AとCは同じ剤の混合、Bは別の剤。Cは今回と用量が違い、前回の行と対応しない。
            lines = []
            for key in keys:
                extra = dict(days=7, started_on=start, ended_on=end)
                if key == "C":
                    extra["amount"] = amount
                line = _separate_rp(key, **extra)
                if key != "B":
                    line.update(rp_no=1, mix_no=1, mixing=True)
                lines.append(line)
            return lines

        mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2", "note": ""}]

        def other_dose():
            return mixed("A", "C", "B", amount="3")

        def reversed_order():
            return mixed("C", "A", "B")

        for change in (other_dose, reversed_order):
            with self.subTest(change=change.__name__):
                self.doCleanups()
                self.setUp()
                self.reregister(lines=mixed("A", "C", "B"), mixes=mixes,
                                current={"lines": mixed("A", "C", "B", start=START, end=END, amount="2"),
                                         "mixes": mixes})
                key = self.capture({n: ("changes",) for n in (1, 3)})
                self.correct_previous(change(), mixes=mixes)
                old = prescriptions.prescription(self.db, self.case.old["prescription_id"])
                self.assertTrue(old["period_confirmed_at"])
                result = self.invalidated(key)
                self.assertIn("packaging", result[1])
                self.assertEqual(result.get(3, {}), {})

    def test_linked_row_without_a_public_source_is_still_comparable(self):
        ended = _item("none", start=OLD[0], role="new", ends_on=OLD[1], position=1)
        self.reregister(instructions=[_packing(1)], medication_changes=[ended])
        self.assertIn("ended", self.reasons()[0])
        key = self.capture(self.BOTH)
        self.assertEqual(self.invalidated(key), self.UNCHANGED)
        # 引継ぎの計算の後で行の対応が失われた場合は、指示の番号を解決せず比較不可にする。
        module, calls = resume.snapshot.carryover, []
        real = module._bindings

        def lose_links(*args):
            previous, links = real(*args)
            calls.append(links)
            return previous, links if len(calls) % 2 else {}

        with patch.object(module, "_bindings", lose_links):
            self.assertEqual(self.send("compare", recheck_id=key), resume.snapshot.compare(None, None))
        # 出所を公開しない行でも、対応する前回の指示の中身は比べる。
        self.w.update(self.case.old, lines=_lines(*OLD), prep_groups=[], mixes=[], instructions=[],
                      medication_changes=[ended])
        self.assertEqual(self.invalidated(key), {1: {"packaging": ["change_updated"]}, 2: {}})

    # ---- 版で守る経路。採用できなくなった行は、前回のメモだけの訂正でも失効する ----

    def reasons(self):
        current = self.w.saved_course(self.rx)
        matches = medication_review.regular_references(self.db, self.w.pid, current)["matches"]
        return [match["reasons"] for match in matches]

    def test_copy_is_invalidated_when_its_source_edition_can_no_longer_be_adopted(self):
        for name in ("memo", "receipt"):
            with self.subTest(change=name):
                self.doCleanups()
                self.setUp()
                self.void(self.rx)
                values = dict(self.case.values(), copied_from=self.case.old["prescription_id"])
                self.rx = self.case.create(self.w.request(values, expected_source_version=self.case.old["version"]))
                self.assertEqual(self.reasons(), [[], []])
                key = self.capture(self.BOTH)
                if name == "memo":
                    self.w.update(self.case.old, note="合成メモ")
                else:
                    self.case.receipt()
                # 版が進むと登録側の照合が複製元を採用できなくなる。行の内容が同じでも出所を失う。
                self.assertEqual(self.reasons(), [["other_copy_origin"]] * 2)
                result = self.invalidated(key)
                for position in (1, 2):
                    self.assertEqual(set(result[position]), {"packaging", "dates", "current_quantity"})

    def test_line_naming_the_previous_edition_is_invalidated_alone(self):
        self.void(self.rx)
        change = _item("none", start="2026-12-08", previous=_ref(self.case.old, 1), role="continue")
        self.rx = self.case.create(self.w.request(dict(self.case.values(), medication_changes=[change])))
        key = self.capture(self.BOTH)
        self.w.update(self.case.old, note="合成メモ")
        self.assertIn("previous_changed", self.reasons()[0])
        result = self.invalidated(key)
        self.assertEqual(set(result[1]), {"packaging", "dates", "current_quantity", "old_packet_impact"})
        self.assertEqual(result[2], {})
        with self.assertRaises(Conflict):
            self.case.confirm(self.rx)
