"""I01・I06 の一包化。調剤時の予定と現物の取扱いを区別する合成試験。"""
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
from homecare_records import InvalidFields
import homecare_testkit as kit
from pharmacy_medication_changes import load_courses
import pharmacy_pack_review_scope as scope
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import line
from rx_timeline_cases import replay

CODES = {"test-A-1": "690000101", "test-B-1": "690000102", "test-Z-1": "690000103"}


def _day(start, offset):
    return (date.fromisoformat(start) + timedelta(days=offset)).isoformat()


class PacketTimelineI(TestCase):
    def setUp(self):
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor, self.patient = kit.staff_and_patient(self.db)
        homecare_links.link(self.db, self.patient, 11, actor=self.actor)
        self.options = dict(registry=kit.REGISTRY, allowed={11},
                            actor_context=dict(staff_id=self.actor, resident=True, auth_method="session"))
        self.items = {}
        self.enterContext(patch.object(products, "_lookup", lambda codes: {k: self.items[k] for k in codes}))
        self.serial = 0

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)

    def save(self, values, before=None, **params):
        if before:
            params.update(id=before["prescription_id"], expected_version=before["version"])
        shown = self.write("prescription.preview", values=values, **params)
        self.assertEqual(shown["unverified_products"], [])
        if not before:
            self.serial += 1
            params["request_key"] = f"{int(time.time() * 1000)}-packet-timeline-{self.serial:04}"
        return self.write("prescription.update" if before else "prescription.create",
                          values=values, expected_digest=shown["digest"], **params)["record"]

    def values(self, case, source):
        start = source.get("started_on", source["issued_on"])
        rows, groups, rp_numbers = [], {}, {}
        for key, spec in case["lines"].items():
            if "source_line" in spec:
                rp, form, code, amount, days = spec["source_line"]
                (kind, positions), = spec["directions"]["groups"]
                self.assertEqual(positions, [spec["position"]])
                name, unit, slots, group = "合成錠A", "錠", [], key
            else:
                rp, form, code = spec["rp"], "1", CODES[spec["product"]]
                name, unit, slots = spec["name"], spec["unit"], spec["timings"]
                amount, days, kind, group = spec["daily"], spec["days"], spec["pack"], spec["group"]
            self.items[code] = dict(name=name, unit=unit, form_code=form)
            # 抜粋元のRp12も、登録時には薬のまとまりを保って連番にする。
            number = rp_numbers.setdefault(rp, len(rp_numbers) + 1)
            rows.append(line(name, number, form=form, drug_code=code, amount=amount, unit=unit, days=days,
                             started_on=start, ended_on=_day(start, days - 1), timings=slots, per_day=len(slots) or None,
                             selection_digest=products.selection_digest("mhlw_medicine", code, self.items[code])))
            groups.setdefault(group, dict(kind=kind, group_no=len(groups) + 1, timings=slots,
                                          positions=[]))["positions"].append(len(rows))
        return dict(patient_id=self.patient, issued_on=source["issued_on"], institution=source["institution"],
                    department=source["department"], prescription_kind="regular", lines=rows,
                    prep_groups=list(groups.values()), mixes=[])

    def impact(self, record):
        before = self.db.total_changes
        result = homecare_api.read(self.db, "pharmacy/change-impact", dict(patient=self.patient,
            prescription=record["prescription_id"], version=record["version"], part="packets"), **self.options)
        self.assertEqual(self.db.total_changes, before)
        return result

    def test_i01_manual_then_correction_and_i06_handling_only(self):
        old, revised, slot = self.check_stop(replay("I01"), False)
        # I06単独には変更対象がない。I01で実際に生じた見直し枠に再分包だけを渡す。
        # 予定の境界だけを使い、現物観察やロット間の対応を保存しない。
        event, = replay("I06")["events"]
        self.assertEqual(event["action"], "repack")
        self.assertIsNone(event["detail"]["collection"])
        detail, = slot["changes"]
        window = dict(patient_id=self.patient, observation_id=0, version=0, targets=[detail["target"]],
                      timing=slot["timing"], starts_on=slot["day"], ends_on=slot["day"], place="", place_kind="",
                      current=True, stale=False, witnessed=False, source="", result="unclear")
        initial, = scope.review_scope(old, [revised], [window])
        handling = {initial["reference"]: {"repacked": True}}
        row, = scope.review_scope(old, [revised], [window], handling=handling)
        self.assertEqual(row["changed"], [{"position": 1, "drug_name": detail["drug_name"]}])
        self.assertEqual(row["handling"], {"repacked": True})
        self.assertEqual(row["group"], "unknown")
        self.assertIn("collection_unknown", row["reasons"])
        self.assertIn("reset_unknown", row["reasons"])
        self.assertFalse(row["observed_set"])

    def test_i01_previous_do_then_correction(self):
        self.check_stop(replay("I01"), True)

    def check_stop(self, case, copy):
        values = self.values(case, case["entry"])
        params = {}
        if copy:
            prior = self.save(self.values(case, case["previous"]))
            prior = self.write("prescription.confirm-periods", id=prior["prescription_id"],
                               expected_version=prior["version"])["record"]
            for row, saved in zip(values["lines"], prior["lines"], strict=True):
                row["one_pack"] = saved["one_pack"]
            values["copied_from"] = prior["prescription_id"]
            params.update(expected_source_version=prior["version"], expected_previous_key=sources.group_key(
                sources.key_of(self.db, prior), prior["institution"], prior["department"]))
        old = self.save(values, **params)
        self.assertEqual(old["entry_method"], "copy" if copy else "manual")
        if copy:
            self.assertEqual(old["copy_origin"], dict(kind="previous_do", source_version=prior["version"]))
        (order_id,), = self.db.execute("SELECT order_id FROM pharmacy_dispensing_orders WHERE prescription_id=?",
                               (old["prescription_id"],))
        order = homecare_api.read(self.db, "pharmacy/dispensing.order", dict(id=order_id), **self.options)["record"]
        started = self.write("dispensing.step", id=order["order_id"], step="packaging", action="start",
                             expected_digest=order["current_digest"], expected_version=order["version"])["record"]
        self.assertEqual(started["content_version"], old["version"])
        rx_id = old["prescription_id"]
        working = load_courses(self.db, self.patient, {rx_id})[rx_id]
        event, = case["events"]
        lot, = case["stock"]
        self.assertEqual((event["detail"]["old_pack"], lot["lines"], lot["amount"], lot["unit"]),
                         (lot["id"], ["A", "B"], 7, "包"))
        self.assertEqual(event["lines"], case["entry"]["stop"])
        key, = event["lines"]
        slots = case["lines"][key]["timings"]
        first = event["effective"][:10]
        self.assertEqual(first, _day(event["detail"]["after"], 1))
        stop = dict(relation=event["action"], previous=dict(position=list(case["lines"]).index(key) + 1),
                    starts_on=first, first_timing=slots[0], timings=slots, confirmation="confirmed", evidence="prescription")
        revised = self.save(dict(medication_changes=[stop]), old)
        self.assertEqual(revised["version"], old["version"] + 1)
        self.assertEqual(revised["medication_changes"], [stop])
        self.assertEqual(revised["lines"], old["lines"])
        self.assertEqual(revised["prep_groups"], old["prep_groups"])
        self.assertEqual(revised["lines"][1]["dosage"]["amount"], case["lines"]["B"]["daily"])
        self.assertEqual(revised["lines"][2]["drug_name"], case["lines"]["Z"]["name"])
        result = self.impact(revised)
        self.assertEqual(result["pending"], [])
        self.assertFalse(result["incomplete_history"])
        self.assertEqual([s["day"] for s in result["slots"]], [_day(first, n) for n in range(25)])
        self.assertEqual(result["scheduled_dose_count"], 25)
        # 在庫の7包は、各服用時点の現物確認でも1回あたりの包数でもない。
        self.assertIsNone(result["candidate_packet_count"])
        self.assertEqual(result["handling"], {})
        self.assertEqual(result["confirmed_copacked_lines"], [])
        companion, = result["companion_names"]
        self.assertEqual(companion["drug_name"], case["lines"]["B"]["name"])
        for slot in result["slots"]:
            self.assertEqual(slot["timing"], "morning")
            detail, = slot["changes"]
            change, target = detail["change"], detail["target"]
            self.assertEqual((change["prescription_id"], change["version"], change["relation"]),
                             (revised["prescription_id"], revised["version"], "stop"))
            self.assertEqual((target["prescription_id"], target["prescription_version"], target["position"]),
                             (old["prescription_id"], old["version"], 1))
            self.assertEqual(detail["planned_companions"], [dict(target, position=2)])
        return working, revised, result["slots"][0]

    def test_i06_repacking_is_not_a_prescription_change_or_collection(self):
        case = replay("I06")
        event, = case["events"]
        old, new = case["stock"]
        self.assertEqual((event["detail"]["old"], event["detail"]["new"], event["detail"]["collection"]),
                         (old["id"], new["id"], None))
        self.assertEqual((old["state"], new["state"], case["entry"]["pack"], case["entry"]["collected"]),
                         ("collection_unknown", "counted", new["id"], None))
        values = self.values(case, case["entry"])
        original = self.save(dict(values, prep_groups=[dict(values["prep_groups"][1], group_no=1)]))
        revised = self.save({k: values[k] for k in ("lines", "prep_groups", "mixes")}, original)
        self.assertEqual(revised["prep_groups"][0]["kind"], "one_pack")
        self.assertEqual(revised["lines"][1], original["lines"][1])
        for field in ("started_on", "ended_on", "dosage"):
            self.assertEqual(revised["lines"][0][field], original["lines"][0][field])
        # 他の欄が有効なことを確かめ、再分包を処方変更の種類としては登録できないことを試す。
        before = self.db.total_changes
        base = dict(id=revised["prescription_id"], expected_version=revised["version"])
        previous = dict(prescription_id=original["prescription_id"], version=original["version"], position=1)
        item = dict(position=1, previous=previous, role="continue", evidence="unknown",
                    confirmation="pending", pending_reason="relation")
        control = self.write("prescription.preview", **base,
                             values=dict(medication_changes=[dict(item, relation="unknown")]))
        values = dict(medication_changes=[dict(item, relation=event["action"])])
        for operation, extra in (("preview", {}), ("update", {"expected_digest": control["digest"]})):
            with self.subTest(operation=operation):
                with self.assertRaises(InvalidFields) as error:
                    self.write("prescription." + operation, **base, values=values, **extra)
                self.assertEqual(error.exception.fields, ["medication_changes.1"])
        self.assertEqual(self.db.total_changes, before)
        result = self.impact(revised)
        self.assertEqual(result["slots"], [])
        self.assertEqual(result["handling"], {})
        self.assertIsNone(result["candidate_packet_count"])
