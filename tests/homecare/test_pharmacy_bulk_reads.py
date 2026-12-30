"""#1734 処方プレビュー（entry_summary）と指図 pharmacist-diff 読取のDB負荷回帰試験（完全合成・一時DB）。

1/12/60薬（60薬は30剤）で、通常・変更1薬・複数未決の各条件について、実サービスを呼ばない一時DB上の
prescription.preview + entry_summary:true と dispensing.order part=pharmacist-diff の初回/再読を比較する。
誤対象がないこと・読取に書込がないこと・薬数に比例したSQL再取得（N+1）がないことを、
trace callback で参照件数だけを集計して検証する（SQL本文は保存・出力しない）。
構造化指示は競合しない既存の上限構成（packing+processing を全60行、計120件）でも同じことを確かめる。
"""
from __future__ import annotations

from contextlib import ExitStack, closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
from rx_testkit import line as rx_line
from test_pharmacy_medication_changes import _world

SIZES = (1, 12, 60)  # 60薬は2薬ずつの30剤
SCENARIOS = ("normal", "changed1", "undecided")


def lines_for(count):
    """完全合成の薬品行。60薬では2行ごとに1つのRP（30剤）を共有する。"""
    return [rx_line(f"合成薬{i:02d}", (i + 1) // 2, drug_code=f"69{i:07}", days=28, per_day=1,
                    timings=["morning"]) for i in range(1, count + 1)]


def _instruction(kind, number, value):
    return {"kind": kind, "origin": {"kind": "manual"}, "status": "confirmed",
            "targets": [{"scope": "line", "number": number}], "value": value}


def packing(number):
    return _instruction("packing", number, {"method": "one_pack"})


def processing(number, *, confirmed):
    confirmation = {"status": "confirmed", "evidence_source": "合成インタビューフォーム",
                    "evidence_version": "2026.12", "evidence_date": "2026-12-20",
                    "confirmed_by": 1} if confirmed else {"status": "unconfirmed"}
    return _instruction("processing", number, {"method": "crush", "confirmation": confirmation})


def measure(db, call):
    """1回の呼出しを計測する。SQL本文は保持せず、種別ごとの件数だけを数える。"""
    counts = {"total": 0, "select": 0, "write": 0, "other": 0}

    def callback(sql):
        counts["total"] += 1
        word = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if word in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            counts["write"] += 1
        elif word == "SELECT":
            counts["select"] += 1
        else:
            counts["other"] += 1

    before = db.total_changes
    db.set_trace_callback(callback)
    try:
        result = call()
    finally:
        db.set_trace_callback(None)
    return result, counts, db.total_changes - before


def response_bytes(result):
    return len(json.dumps(result, ensure_ascii=False, sort_keys=True).encode())


def build(count, scenario):
    """1患者・1前回処方だけを持つ一時DBと、条件ごとの入力を組み立てる。終了処理つき。"""
    stack = ExitStack()
    folder = stack.enter_context(TemporaryDirectory())
    stack.enter_context(patch("mcs_util.load_config", return_value={}))
    db = stack.enter_context(closing(kit.connect(Path(folder) / "synthetic.db")))
    w = stack.enter_context(_world(db))
    lines = lines_for(count)
    previous = w.create("2027-01-01", [dict(row) for row in lines])
    copied = [dict(row) for row in lines]
    instructions = []
    if scenario == "changed1":
        copied[0] = dict(copied[0], dosage={**copied[0]["dosage"], "amount": "2"})
    if scenario == "undecided":
        # 未確認の粉砕指示を重複しない行に置く（1薬では1件、12薬以上では12件）。
        instructions = [processing(i, confirmed=False) for i in range(1, min(12, count) + 1)]
    values = w.values("2027-01-15", copied, copied_from=previous["prescription_id"], instructions=instructions)
    body = {"values": values, "expected_source_version": previous["version"], "entry_summary": True}
    order_id = db.execute("SELECT order_id FROM pharmacy_dispensing_orders ORDER BY order_id LIMIT 1").fetchone()[0]
    return stack, db, w, previous, body, order_id, copied


def prepare_diff(w, previous, scenario, copied):
    """指図 pharmacist-diff 側の条件を種る。変更1薬は版を進め、複数未決は未回答の照会を残す。"""
    if scenario == "changed1":
        updated = w.update(previous, lines=copied, prep_groups=[], mixes=[])
        assert updated["version"] == previous["version"] + 1
    if scenario == "undecided":
        for index in range(8):
            inquiry = w.write("inquiry.save", {"values": {
                "patient_id": w.pid, "prescription_id": previous["prescription_id"], "kind": "inquiry",
                "category": "other", "channel": "phone", "content": f"合成の照会{index}",
                "rationale": "合成の検討", "to_whom": "合成医師"}})["record"]["inquiry_id"]
            w.write("inquiry.send", {"id": inquiry, "expected_version": 1, "sent_at": "2027-01-04T10:00"})


def read_diff(db, w, order_id):
    session = {"auth_method": "session", "resident": True, "staff_id": w.actor}
    return homecare_api.read(db, "pharmacy/dispensing.order", dict(id=order_id, part="pharmacist-diff"),
                             registry=kit.REGISTRY, allowed=None, actor_context=session)


class BulkReads(TestCase):
    """処方レビューと指図差分の読取が、薬数に比例しない固定件数の照会で済むこと。"""

    def check_pair(self, first, second, counts1, counts2, changes, label):
        """初回/再読で応答・照会件数が一致し、書込がないこと。"""
        self.assertEqual(first, second, label)
        self.assertEqual(counts1, counts2, label)
        self.assertEqual((counts1["write"], counts2["write"], changes), (0, 0, 0), label)
        return counts1, response_bytes(first)

    def check_scaling(self, measurements, key_index=1):
        for scenario in SCENARIOS:
            selects = {count: measurements[(scenario, count)][1] for count in SIZES}
            self.assertEqual(len(set(selects.values())), 1, f"{scenario}: 薬数比例の照会 {selects}")

    def test_preview_entry_summary_has_no_writes_or_per_drug_queries(self):
        measurements = {}
        for scenario in SCENARIOS:
            for count in SIZES:
                with self.subTest(scenario=scenario, count=count):
                    stack, db, w, _previous, body, _order, _copied = build(count, scenario)
                    with stack:
                        first, counts1, changes1 = measure(db, lambda: w.write("prescription.preview", dict(body)))
                        second, counts2, changes2 = measure(db, lambda: w.write("prescription.preview", dict(body)))
                        counts, size = self.check_pair(first, second, counts1, counts2, changes1 + changes2,
                                                       f"{scenario}/{count}")
                        summary = first["entry_summary"]
                        self.assertEqual(summary["dispensing"]["total_drugs"], count)
                        self.assertEqual(first["header"]["patient_id"], w.pid)
                        self.assertEqual(len(first["lines"]), count)
                        if scenario == "undecided":
                            self.assertTrue(first["instructions"])
                        measurements[(scenario, count)] = (size, counts["select"])
        self.check_scaling(measurements)
        for key in sorted(measurements):
            size, selects = measurements[key]
            print(f"preview entry_summary {key[0]:9s} {key[1]:2d}薬: 応答{size}バイト 照会{selects}件（初回・再読同一）")

    def test_pharmacist_diff_read_has_no_writes_or_per_drug_queries(self):
        measurements = {}
        for scenario in SCENARIOS:
            for count in SIZES:
                with self.subTest(scenario=scenario, count=count):
                    stack, db, w, previous, _body, order_id, copied = build(count, scenario)
                    with stack:
                        prepare_diff(w, previous, scenario, copied)
                        first, counts1, changes1 = measure(db, lambda: read_diff(db, w, order_id))
                        second, counts2, changes2 = measure(db, lambda: read_diff(db, w, order_id))
                        counts, size = self.check_pair(first, second, counts1, counts2, changes1 + changes2,
                                                       f"{scenario}/{count}")
                        record = first["record"]
                        self.assertEqual((record["patient_id"], record["prescription_id"]),
                                         (w.pid, previous["prescription_id"]))
                        diff = record["pharmacist_diff"]
                        self.assertEqual((diff["patient_id"], diff["prescription_id"]),
                                         (w.pid, previous["prescription_id"]))
                        self.assertEqual(len(diff["targets"]), count)
                        self.assertEqual({target["target_key"] for target in diff["targets"]},
                                         {f"line:{n}" for n in range(1, count + 1)})
                        if scenario == "undecided":
                            self.assertEqual(len(diff["inquiries"]), 8)
                        measurements[(scenario, count)] = (size, counts["select"])
        self.check_scaling(measurements)
        for key in sorted(measurements):
            size, selects = measurements[key]
            print(f"pharmacist-diff 読取 {key[0]:9s} {key[1]:2d}薬: 応答{size}バイト 照会{selects}件（初回・再読同一）")

    def test_max_structured_instructions_stay_batch_read(self):
        """競合しない構造化指示の上限構成（全行に packing+processing）でも照会数は薬数に比例しない。"""
        measurements = {}
        for count in (12, 60):
            with self.subTest(count=count):
                stack, db, w, previous, _body, _order, _copied = build(count, "normal")
                with stack:
                    instructions = [item for i in range(1, count + 1)
                                    for item in (packing(i), processing(i, confirmed=True))]
                    values = w.values("2027-01-15", lines_for(count), copied_from=previous["prescription_id"],
                                      instructions=instructions)
                    body = {"values": values, "expected_source_version": previous["version"], "entry_summary": True}
                    self.assertEqual(len(instructions), count * 2)
                    first, counts1, changes1 = measure(db, lambda: w.write("prescription.preview", dict(body)))
                    second, counts2, changes2 = measure(db, lambda: w.write("prescription.preview", dict(body)))
                    counts, size = self.check_pair(first, second, counts1, counts2, changes1 + changes2,
                                                   f"instructions/{count}")
                    self.assertEqual(first["entry_summary"]["dispensing"]["total_drugs"], count)
                    measurements[count] = (size, counts["select"])
        selects = {count: measurements[count][1] for count in measurements}
        self.assertEqual(len(set(selects.values())), 1, f"指示数比例の照会 {selects}")
        for count in sorted(measurements):
            size, n_selects = measurements[count]
            print(f"preview entry_summary 指示{count * 2:3d}件 {count:2d}薬: 応答{size}バイト 照会{n_selects}件")


if __name__ == "__main__":
    import unittest
    unittest.main()
