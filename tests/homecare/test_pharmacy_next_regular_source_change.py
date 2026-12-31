"""前回Doの下書き後に届く規格変更・処方元の訂正・閲覧範囲の移動を、公開の登録確認で照合する。すべて合成。

各例は、開始日だけを送る旧形式と、処方日（issued_on）を送る現行の前回Doの両方で確かめる。
「同じ名称で別の登録製品コード」を規格変更とする。

この例で確かめない範囲: 転院は薬の変更の保存項目に無く、登録確認も後着のイベントを受け取らない。
保留は「次回は要確認」で示し、規格変更という理由は区別しない。画面の表示は確かめない。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_links
from homecare_store import Conflict
import homecare_testkit as kit
from test_pharmacy_medication_changes import _copy, _item, _ref, _world
from test_pharmacy_onetime_store import FIRST, SECOND, _lines

THIRD = "2026-12-01"
A, OLD_B, NEW_B = "690000001", "690000002", "690000012"


def _drugs(day, b=OLD_B):
    first, second = _lines(day)
    return [first, dict(second, drug_code=b)]


class NextRegularSourceChange(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))

    def use_path(self, issued):
        """経路ごとに別の合成患者と元の定期処方を用意する。"""
        self.issued = issued
        self.w.pid = kit.patient(self.db, self.w.actor)["patient_id"]
        self.first = self.w.create(FIRST, _drugs(FIRST))

    def sources(self, day, **kwargs):
        if self.issued:
            return self.w.read(part="previous-regular", issued_on=day, **kwargs)["items"]
        return self.w.regular(day, **kwargs)

    def source(self, day, **kwargs):
        source, = self.sources(day, **kwargs)
        return source

    def do(self, source, day, lines, positions, **fields):
        fields.setdefault("institution", source["institution"])
        body = _copy(self.w, source, day, lines, positions=positions, **fields)
        if self.issued:
            body["values"]["regular_copy"]["issued_on"] = day
        return body

    def preview(self, body, **kwargs):
        """登録確認を開くだけ。入力の初期値と DB は変わらない。"""
        inputs, count = deepcopy(body), self.db.total_changes
        shown = self.w.write("prescription.preview", dict(body, next_regular_outlook=True), **kwargs)
        self.assertEqual((body, self.db.total_changes), (inputs, count))
        return shown["next_regular_outlook"]

    def assert_outlook(self, body, lines, held=(), **kwargs):
        """対象の行がすべて返り、保留するのは ``held`` の行だけ。各薬は朝と夕の 2 時点。"""
        result = self.preview(body, **kwargs)
        self.assertEqual((result["status"], result["expanded"]), ("ready", True), result)
        cells = [(position, timing) for position in range(1, lines + 1) for timing in ("evening", "morning")]
        for key in ("current", "details"):
            self.assertEqual(sorted((row["position"], row["timing"]) for row in result[key]), cells, key)
        self.assertEqual({row["position"] for row in result["details"]
                          if "medication_change_recheck" in row["reasons"]}, set(held))
        self.assertEqual(sum("medication_change_recheck" in row["reasons"] for row in result["details"]), 2 * len(held))
        for row in result["details"]:
            expected = "needs_recheck_next" if row["position"] in held else "candidate_if_same_composition"
            self.assertEqual(row["classification"], expected, row)
        for row in result["current"]:
            self.assertEqual(row["position"] in held, "次回は要確認" in row["text"], row)
        return result

    def assert_next_do(self, saved, codes):
        """保存した版が次の前回Doの元になり、行と薬の対応も同じ。"""
        latest = self.source(THIRD)
        self.assertEqual((latest["prescription_id"], latest["version"], latest["positions"]),
                         (saved["prescription_id"], saved["version"], [1, 2]))
        rows = [(row["position"], row["line"]["drug_name"], row["line"]["drug_code"]) for row in latest["rows"]]
        self.assertEqual(rows, [(1, "合成薬A", codes[0]), (2, "合成薬B", codes[1])])
        result = self.assert_outlook(self.do(latest, THIRD, _drugs(THIRD, codes[1]), [1, 2]), 2)
        self.assertEqual({(row["position"], row["drug_name"]) for row in result["current"]},
                         {(1, "合成薬A"), (2, "合成薬B")})

    def assert_refused(self, confirm, create, error, match, **kwargs):
        """下書きは確認し直せず、確認済みの保存要求も登録できない。どちらも何も書かない。"""
        count = self.db.total_changes
        for op, body in (("prescription.preview", dict(confirm, next_regular_outlook=True)),
                         ("prescription.create", create)):
            with self.subTest(op=op), self.assertRaisesRegex(error, match):
                self.w.write(op, body, **kwargs)
        self.assertEqual(self.db.total_changes, count)

    def assert_row_not_reused(self, body, valid):
        """元の行として受け付けない。``valid`` を確認した後に差し替えた登録も拒否し、どちらも何も書かない。"""
        create = {**self.w.request(**valid), **body}
        count = self.db.total_changes
        for op, request in (("prescription.preview", body), ("prescription.create", create)):
            with self.subTest(op=op):
                with self.assertRaises(InvalidFields) as refused:
                    self.w.write(op, request)
                self.assertEqual(refused.exception.fields, ["regular_copy.positions"])
        self.assertEqual(self.db.total_changes, count)

    def test_a_later_switch_to_the_same_name_product_is_not_carried_automatically(self):
        for issued in (False, True):
            with self.subTest(issued=issued):
                self.use_path(issued)
                source = self.source(SECOND)
                self.assertEqual(source["positions"], [1, 2])
                stale = self.do(source, SECOND, _drugs(SECOND), [1, 2])
                self.assert_outlook(stale, 2)
                confirmed = self.w.request(**stale)
                self.w.create(SECOND, [dict(_drugs(SECOND, NEW_B)[1], rp_no=1)], kind="temporary", institution="合成別院",
                              changes=[_item("switch", start=SECOND, previous=_ref(self.first, 2), role="new")])
                self.assert_refused(stale, confirmed, Conflict, "version_conflict")

                current = self.source(SECOND)
                self.assertEqual((current["prescription_id"], current["positions"]), (self.first["prescription_id"], [1]))
                # 薬A だけの前回Doは、薬B の切替を理由に保留しない。
                self.assert_outlook(self.do(current, SECOND, _drugs(SECOND)[:1], [1]), 1)
                # 外れた元の行は、新製品でも旧製品でも指し直せない。
                for code in (OLD_B, NEW_B):
                    self.assert_row_not_reused(self.do(current, SECOND, _drugs(SECOND, code), [1, 2]),
                                               self.do(current, SECOND, _drugs(SECOND)[:1], [1]))
                # 元の行を指さない追加の行なら入力でき、その行だけ再確認にする。
                for code in (OLD_B, NEW_B):
                    self.assert_outlook(self.do(current, SECOND, _drugs(SECOND, code), [1, None]), 2, held=(2,))

                body = self.do(current, SECOND, _drugs(SECOND, NEW_B), [1, None])
                saved = self.w.write("prescription.create", self.w.request(**body))["record"]
                self.assert_next_do(saved, (A, NEW_B))

    def test_another_product_cannot_claim_a_source_row_but_edits_and_additions_remain(self):
        for issued in (False, True):
            with self.subTest(issued=issued):
                self.use_path(issued)
                source = self.source(SECOND)
                valid = self.do(source, SECOND, _drugs(SECOND), [1, 2])
                self.assert_row_not_reused(self.do(source, SECOND, _drugs(SECOND, NEW_B), [1, 2]), valid)
                # 定期の前回Doは候補の行をすべて指す契約なので、1 行を外す・差し替える指定は受け付けない。
                self.assert_row_not_reused(self.do(source, SECOND, _drugs(SECOND, NEW_B), [1, None]), valid)
                self.assert_row_not_reused(self.do(source, SECOND, _drugs(SECOND)[:1], [1]), valid)
                # 差し替えは、版を指定した通常の複製でできる。
                replaced = _copy(self.w, source, SECOND, _drugs(SECOND, NEW_B), institution=source["institution"])
                self.assert_outlook(replaced, 2)
                # 元の行を指したままの日数の訂正と、別製品の行の追加は止めない。
                longer = [dict(line, days=14) for line in _drugs(SECOND)]  # 2 薬は同じ剤
                self.assert_outlook(self.do(source, SECOND, longer, [1, 2]), 2)
                # 用量を変えた行は、処方日を送る現行の経路では元の行にしない（既存の一致条件）。旧形式は直せる。
                dosed = _drugs(SECOND)
                dosed[1]["dosage"] = dict(dosed[1]["dosage"], amount="2")
                if self.issued:
                    self.assert_row_not_reused(self.do(source, SECOND, dosed, [1, 2]), valid)
                else:
                    self.assert_outlook(self.do(source, SECOND, dosed, [1, 2]), 2)
                self.assert_outlook(_copy(self.w, source, SECOND, dosed, institution=source["institution"]), 2)
                added = [*_drugs(SECOND), dict(_drugs(SECOND, NEW_B)[1], rp_no=1)]
                self.assert_outlook(self.do(source, SECOND, added, [1, 2, None]), 3)
                saved = self.w.write("prescription.create", self.w.request(**replaced))["record"]
                self.assert_next_do(saved, (A, NEW_B))

    def test_a_corrected_source_product_replaces_the_next_previous_do(self):
        for issued in (False, True):
            with self.subTest(issued=issued):
                self.use_path(issued)
                stale = self.do(self.source(SECOND), SECOND, _drugs(SECOND), [1, 2])
                confirmed = self.w.request(**stale)
                corrected = self.w.update(self.first, lines=_drugs(FIRST, NEW_B), prep_groups=[], mixes=[])
                self.assert_refused(stale, confirmed, Conflict, "version_conflict")

                current = self.source(SECOND)
                self.assertEqual((current["version"], current["positions"]), (corrected["version"], [1, 2]))
                body = self.do(current, SECOND, _drugs(SECOND, NEW_B), [1, 2])
                self.assert_outlook(body, 2)
                saved = self.w.write("prescription.create", self.w.request(**body))["record"]
                self.assert_next_do(saved, (A, NEW_B))

    def test_a_corrected_institution_refuses_the_old_comparison_key_on_the_latest_version(self):
        for issued in (False, True):
            with self.subTest(issued=issued):
                self.use_path(issued)
                stale = self.do(self.source(SECOND), SECOND, _drugs(SECOND), [1, 2])
                confirmed = self.w.request(**stale)
                corrected = self.w.update(self.first, institution="合成別院")
                self.assert_refused(stale, confirmed, Conflict, "version_conflict")

                current = self.source(SECOND)
                self.assertEqual((current["institution"], current["version"]), ("合成別院", corrected["version"]))
                self.assertNotEqual(current["source_key"], stale["expected_previous_key"])
                body = self.do(current, SECOND, _drugs(SECOND), [1, 2])
                self.assert_outlook(body, 2)
                confirmed = self.w.request(**body)
                # 版と根拠は最新でも、比較元の鍵だけが古ければ採用しない。
                old_key = {"expected_previous_key": stale["expected_previous_key"]}
                self.assert_refused({**body, **old_key}, {**confirmed, **old_key}, Conflict, "version_conflict")
                saved = self.w.write("prescription.create", confirmed)["record"]
                self.assertEqual(saved["institution"], "合成別院")
                self.assert_next_do(saved, (A, OLD_B))
                self.assertEqual(self.source(THIRD)["institution"], "合成別院")

    def test_a_patient_moved_outside_the_allowed_rooms_cannot_open_or_adopt(self):
        for issued in (False, True):
            with self.subTest(issued=issued):
                self.use_path(issued)
                inside, outside = (31, 42) if issued else (11, 22)
                homecare_links.link(self.db, self.w.pid, inside, actor=self.w.actor)
                allowed = {"allowed": {inside}}
                stale = self.do(self.source(SECOND, **allowed), SECOND, _drugs(SECOND), [1, 2])
                self.assert_outlook(stale, 2, **allowed)
                confirmed = self.w.request(**stale)
                homecare_links.unlink(self.db, self.w.pid, inside, actor=self.w.actor)
                homecare_links.link(self.db, self.w.pid, outside, actor=self.w.actor)
                self.assert_refused(stale, confirmed, ValueError, "^project_not_allowed$", **allowed)
                count = self.db.total_changes
                with self.assertRaisesRegex(ValueError, "^project_not_allowed$"):
                    self.sources(SECOND, **allowed)
                self.assertEqual(self.db.total_changes, count)
