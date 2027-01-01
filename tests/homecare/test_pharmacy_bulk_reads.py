"""#1734 処方プレビュー（entry_summary）と指図 pharmacist-diff 読取のDB負荷回帰試験（完全合成・一時DB）。

1/12/60薬（60薬は30剤）で、通常・変更1薬・複数未決の各条件について、実サービスを呼ばない一時DB上の
prescription.preview + entry_summary:true と dispensing.order part=pharmacist-diff の初回/再読を比較する。
誤対象がないこと・読取に書込がないこと・薬数に比例したSQL再取得（N+1）がないことを、
SQLiteの実行記録で照会を数え、認可コールバックで書込みを拒否する（SQL本文は保存・出力しない）。
保存済みの全行指示（120件）と、日付指定を加えた上限（240件）も比較する。
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_testkit as kit
from rx_testkit import line as rx_line
from test_pharmacy_medication_changes import _World, _item, _ref, _world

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
    counts = {"total": 0, "select": 0, "write": 0, "other": 0, "instructions": False, "targets": False}

    def authorize(action, arg, detail, schema, source):
        # SQLite に文を解釈させ、CTE 内の参照は重複計上せず、0行更新も拒否する。
        if action == sqlite3.SQLITE_READ:
            if arg == "pharmacy_instructions":
                counts["instructions"] = True
            if arg == "pharmacy_instruction_targets":
                counts["targets"] = True
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_TRANSACTION and arg in ("BEGIN", "ROLLBACK"):
            return sqlite3.SQLITE_OK
        counts["write"] += 1
        return sqlite3.SQLITE_DENY

    def callback(sql):
        counts["total"] += 1
        if sql.strip().rstrip(";").upper() in ("BEGIN", "BEGIN IMMEDIATE", "ROLLBACK"):
            counts["other"] += 1
        else:
            counts["select"] += 1

    before = db.total_changes
    db.set_authorizer(authorize)
    db.set_trace_callback(callback)
    try:
        result = call()
    finally:
        db.set_trace_callback(None)
        db.set_authorizer(None)
    return result, counts, db.total_changes - before


def response_bytes(result):
    return len(json.dumps(result, ensure_ascii=False, sort_keys=True).encode())


def send_inquiry(w, rx, index):
    inquiry = w.write("inquiry.save", {"values": {
        "patient_id": w.pid, "prescription_id": rx["prescription_id"], "kind": "inquiry",
        "category": "other", "channel": "phone", "content": f"合成の照会{index}",
        "rationale": "合成の検討", "to_whom": "合成医師"}})["record"]["inquiry_id"]
    w.write("inquiry.send", {"id": inquiry, "expected_version": 1, "sent_at": "2027-01-04T10:00"})
    return inquiry


def distractor(w, day, institution="合成診療所"):
    line = lines_for(1)[0]
    line["dosage"]["amount"] = "9"
    rx = w.create(day, [line], institution=institution, instructions=[processing(1, confirmed=False)])
    send_inquiry(w, rx, 0)
    item = w.write("residual.save", {"values": dict(patient_id=w.pid, drug_name=line["drug_name"],
                   quantity=5, unit="錠", reuse=True, code_system=line["code_system"], drug_code=line["drug_code"])})["record"]
    w.write("residual.use", dict(item_key=item["item_key"], expected_version=item["version"],
            prescription=rx["prescription_id"], prescription_version=rx["version"], line_no=1, used_quantity=1))


@contextmanager
def build(count, scenario, saved=(), *, diff=False):
    # 同じ薬の残薬使用は自動継続を止める。自動提案の通常例では別患者のみに置く。
    with (TemporaryDirectory() as folder, patch("mcs_util.load_config", return_value={}),
          closing(kit.connect(Path(folder) / "synthetic.db")) as db, _world(db) as w):
        automatic = scenario == "normal" and not saved and not diff
        if not automatic:
            distractor(w, "2026-11-01", "合成別施設")
        if diff and scenario == "changed1":
            saved = [packing(1)]
        lines = lines_for(count)
        old = w.create("2027-01-01", [dict(row, started_on="2027-01-01", ended_on="2027-01-28") for row in lines],
                       instructions=list(saved))
        previous = w.write("prescription.confirm-periods",
                           {"id": old["prescription_id"], "expected_version": old["version"]})["record"]
        pid = kit.patient(db, w.actor, name="合成 患者")["patient_id"]
        other = _World(db, staff_and_patient=(w.actor, pid))
        other.serial = w.serial
        distractor(other, "2027-01-02")
        key = previous["prescription_id"]
        origin = dict(kind="prescription", id=key, version=previous["version"])
        # 前回の粉砕確認は転記できない。包装・日付指定だけ出典を付けて複製する。
        instructions = [processing(item["targets"][0]["number"], confirmed=False) if item["kind"] == "processing"
                        else dict(item, origin=origin) for item in saved]
        groups = []
        if scenario == "changed1":
            lines[0]["dosage"]["amount"] = "2"
            groups = [dict(group_no=1, kind="separate", positions=[1], timings=["morning"])]
        if scenario == "undecided":
            instructions = [processing(i, confirmed=False) for i in range(1, min(12, count) + 1)]
        if not automatic:
            for row in lines:
                row.update(started_on="2027-01-29", ended_on="2027-02-25")
        values = w.values("2027-01-29", lines, copied_from=key, instructions=instructions, prep_groups=groups)
        source = db.execute("SELECT source_id FROM pharmacy_prescriptions WHERE prescription_id=?", (key,)).fetchone()[0]
        body = {"values": values, "expected_source_version": previous["version"], "entry_summary": True,
                "expected_previous_key": f"source:{source}"}
        if automatic:
            body["regular_starts"] = True
        order_id = db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?", (key,)).fetchone()[0]
        yield db, w, previous, body, order_id


def prepare_diff(w, previous, scenario, body, order_id):
    if scenario == "changed1":
        order = w.db.execute("SELECT version,step FROM pharmacy_dispensing_orders WHERE order_id=?", (order_id,)).fetchone()
        w.write("dispensing.step", dict(id=order_id, expected_version=order["version"], step=order["step"], action="start"))
        before = read_diff(w.db, w, order_id)["record"]["pharmacist_diff"]
        assert before["transition_mode"] == "matched_locked" and not before["changed"]
        assert before["versions"]["work_started"]["content_version"] == previous["version"]
        assert [t["effective_instruction"]["daily_quantity"] for t in before["targets"]] == [1] * len(previous["lines"])
        values = body["values"]
        lines = [dict(row, started_on="2027-01-01", ended_on="2027-01-28") for row in values["lines"]]
        updated = w.update(previous, lines=lines, prep_groups=values["prep_groups"], mixes=[], instructions=[])
        assert updated["version"] == previous["version"] + 1
    if scenario == "undecided":
        return [send_inquiry(w, previous, index) for index in range(8)]
    return []


def read_diff(db, w, order_id):
    session = {"auth_method": "session", "resident": True, "staff_id": w.actor}
    return homecare_api.read(db, "pharmacy/dispensing.order", dict(id=order_id, part="pharmacist-diff"),
                             registry=kit.REGISTRY, allowed=None, actor_context=session)


class BulkReads(TestCase):
    """処方レビューと指図差分の読取が、薬数に比例しない固定件数の照会で済むこと。"""

    def test_measure_counts_ctes_and_rejects_writes(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE sample (n INTEGER)")
            cte = "/* synthetic */ WITH items AS (SELECT 1) "
            _, counts, _ = measure(db, lambda: db.execute(cte + "SELECT * FROM items").fetchall())
            self.assertEqual((counts["total"], counts["select"]), (1, 1))
            for sql in (cte + "UPDATE sample SET n=1 WHERE 0", "DROP TABLE sample", "PRAGMA user_version=1"):
                with self.assertRaises(sqlite3.DatabaseError):
                    measure(db, lambda: db.execute(sql))

    def check_pair(self, db, call, label):
        """初回/再読で応答・照会件数が一致し、書込がないこと。"""
        first, counts1, changes1 = measure(db, call)
        second, counts2, changes2 = measure(db, call)
        self.assertEqual(first, second, label)
        self.assertEqual(counts1, counts2, label)
        self.assertEqual((counts1["write"], counts2["write"], changes1 + changes2), (0, 0, 0), label)
        return first, counts1, response_bytes(first)

    def check_scaling(self, measurements):
        for scenario in SCENARIOS:
            selects = {count: measurements[(scenario, count)][1:] for count in SIZES}
            self.assertEqual(len(set(selects.values())), 1, f"{scenario}: 薬数比例の照会 {selects}")

    def test_preview_entry_summary_has_no_writes_or_per_drug_queries(self):
        measurements = {}
        for scenario in SCENARIOS:
            for count in SIZES:
                with self.subTest(scenario=scenario, count=count):
                    with build(count, scenario) as (db, w, previous, body, _order):
                        first, counts, size = self.check_pair(
                            db, lambda: w.write("prescription.preview", dict(body)), f"{scenario}/{count}")
                        summary = first["entry_summary"]
                        self.assertEqual(first["comparison_state"], "ok")
                        self.assertEqual((first["previous"]["prescription_id"], first["previous"]["version"]),
                                         (previous["prescription_id"], previous["version"]))
                        self.assertEqual(first["line_pairs"], [[n, n] for n in range(1, count + 1)])
                        changed = [1] if scenario == "changed1" else []
                        self.assertEqual([row["position"] for row in first["marks"]["lines"]], changed)
                        self.assertEqual([row["position"] for row in summary["references"]["dispensing_changed"]], changed)
                        self.assertEqual(summary["dispensing"]["changed_count"], len(changed))
                        if scenario == "normal":
                            self.assertEqual(summary["administration"]["continuable_count"], (count + 1) // 2)
                            self.assertEqual(summary["dispensing"]["same_count"], count)
                        if scenario == "changed1":
                            field, = first["marks"]["lines"][0]["fields"]
                            self.assertEqual((field["key"], field["before"], field["after"]), ("daily", "1錠", "2錠"))
                        self.assertEqual(summary["dispensing"]["total_drugs"], count)
                        self.assertEqual(first["header"]["patient_id"], w.pid)
                        self.assertEqual(len(first["lines"]), count)
                        if scenario == "undecided":
                            self.assertEqual(first["instructions"], body["values"]["instructions"])
                            self.assertEqual(summary["dispensing"]["uncomparable_count"], min(12, count))
                        measurements[(scenario, count)] = (size, counts["select"], counts["total"])
        self.check_scaling(measurements)
        for key in sorted(measurements):
            size, selects, _ = measurements[key]
            print(f"preview entry_summary {key[0]:9s} {key[1]:2d}薬: 応答{size}バイト 照会{selects}件（初回・再読同一）")

    def test_next_regular_outlook_later_stop_has_no_per_drug_queries(self):
        measurements = {}
        # 1薬では中止が唯一の薬に当たり、継続する薬の根拠を読まない。照会数の一致は継続する薬が残る薬数で比べる。
        for count in (SIZES[0], 2, *SIZES[1:]):
            with self.subTest(count=count):
                with build(count, "changed1") as (db, w, previous, body, _order):
                    stop_line = dict(lines_for(1)[0], drug_name="合成中止薬", drug_code="699999999")
                    change = _item("stop", start="2027-01-10", previous=_ref(previous, min(2, count)))
                    w.create("2027-01-10", [stop_line], kind="temporary", institution="合成別院", changes=[change])
                    first, counts, size = self.check_pair(
                        db, lambda: w.write("prescription.preview", dict(body, next_regular_outlook=True)),
                        f"next_regular_outlook/{count}")
                    outlook = first["next_regular_outlook"]
                    self.assertIn(outlook["status"], ("ready", "unknown"))
                    self.assertEqual(len(first["lines"]), count)
                    measurements[count] = counts["select"], counts["total"]
                    print(f"next_regular_outlook {count:2d}薬: 応答{size}バイト 照会{counts['select']}件（初回・再読同一）")
        only_stopped = measurements.pop(SIZES[0])
        self.assertEqual(len(set(measurements.values())), 1, f"薬数比例の照会 {measurements}")
        self.assertLessEqual(only_stopped, measurements[2])

    def test_pharmacist_diff_read_has_no_writes_or_per_drug_queries(self):
        measurements = {}
        for scenario in SCENARIOS:
            for count in SIZES:
                with self.subTest(scenario=scenario, count=count):
                    with build(count, scenario, diff=True) as (db, w, previous, body, order_id):
                        ids = prepare_diff(w, previous, scenario, body, order_id)
                        first, counts, size = self.check_pair(
                            db, lambda: read_diff(db, w, order_id), f"{scenario}/{count}")
                        record = first["record"]
                        self.assertEqual((record["patient_id"], record["prescription_id"]),
                                         (w.pid, previous["prescription_id"]))
                        diff = record["pharmacist_diff"]
                        self.assertEqual(diff["order_id"], order_id)
                        self.check_diff(diff, previous, count, scenario, ids)
                        if scenario == "changed1":
                            self.assertTrue(counts["instructions"] and counts["targets"])
                        measurements[(scenario, count)] = (size, counts["select"], counts["total"])
        self.check_scaling(measurements)
        for key in sorted(measurements):
            size, selects, _ = measurements[key]
            print(f"pharmacist-diff 読取 {key[0]:9s} {key[1]:2d}薬: 応答{size}バイト 照会{selects}件（初回・再読同一）")

    def check_diff(self, diff, previous, count, scenario, ids):
        self.assertEqual((diff["patient_id"], diff["prescription_id"]),
                         (previous["patient_id"], previous["prescription_id"]))
        changed = scenario == "changed1"
        self.assertEqual(diff["changed"], changed)
        self.assertEqual(diff["transition_mode"], "post_start_substantive_change" if changed else "pre_start_follow_current")
        versions = diff["versions"]
        self.assertEqual(versions["work_started"]["content_version"], previous["version"] if changed else None)
        self.assertEqual(versions["current"]["prescription_version"], previous["version"] + changed)
        self.assertEqual(len(diff["targets"]), count)
        for n, target in enumerate(diff["targets"], 1):
            self.assertEqual(target["target_key"], f"line:{n}")
            line = target["effective_instruction"]
            self.assertEqual((line["drug_name"], line["drug_code"], line["daily_quantity"]),
                             (f"合成薬{n:02d}", f"69{n:07}", 2 if changed and n == 1 else 1))
        self.assertCountEqual([i["inquiry_id"] for i in diff["inquiries"]], ids)
        self.assertEqual(diff["residual_uses"], [])

    def test_max_structured_instructions_stay_batch_read(self):
        for mode in ("manual", "saved", "limit"):
            measurements = {}
            for count in (12, 60):
                saved = [item for i in range(1, count + 1) for item in (packing(i), processing(i, confirmed=True))]
                if mode == "limit":
                    for i in range(2 * count):
                        saved.append(dict(kind="schedule", status="unknown", origin={"kind": "manual"},
                                          targets=[{"scope": "line", "number": i // 2 + 1}],
                                          starts_on=(date(2027, 1, 1) + timedelta(days=i)).isoformat()))
                manual = mode == "manual"
                with (self.subTest(count=count, mode=mode),
                      build(count, "normal", () if manual else saved) as (db, w, previous, body, order)):
                    self.assertEqual(len(saved), count * (4 if mode == "limit" else 2))
                    if manual:
                        # 保存前に全件を確認した従来の下書きも残す。
                        body.pop("regular_starts")
                        body["values"]["instructions"] = saved
                    else:
                        self.assertEqual(previous["instructions"], saved)
                    calls = {"preview": lambda: w.write("prescription.preview", dict(body))}
                    if not manual:
                        calls["pharmacist-diff"] = lambda: read_diff(db, w, order)
                    for name, call in calls.items():
                        first, counts, size = self.check_pair(db, call, f"{mode}/{name}/{count}")
                        measurements[name, count] = counts["select"], counts["total"]
                        if not manual:
                            self.assertTrue(counts["instructions"] and counts["targets"])
                        if name == "preview":
                            self.assertEqual(first["entry_summary"]["dispensing"]["total_drugs"], count)
                            self.assertEqual(first["instructions"], body["values"]["instructions"])
                        else:
                            self.check_diff(first["record"]["pharmacist_diff"], previous, count, "normal", [])
                        print(f"{mode} {name} 指示{len(saved)}件: 応答{size}バイト 照会{counts['select']}件")
            for name in (("preview",) if mode == "manual" else ("preview", "pharmacist-diff")):
                self.assertEqual(measurements[name, 12], measurements[name, 60])
