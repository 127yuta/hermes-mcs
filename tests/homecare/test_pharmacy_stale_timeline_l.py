"""L04・L05 の古い画面と患者の切替を、登録・訂正・撮影読取の現行 API で確かめる。すべて合成。

画面の応答が後から届く動きは対象外。古い根拠を持った要求がサーバーで結び直されないことを確かめる。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest import TestCase
from unittest.mock import patch

from homecare_store import Conflict, transaction
import homecare_api
import homecare_settings
import homecare_testkit as kit
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as read_session
import pharmacy_rx_products as products
import pharmacy_sources as sources
from rx_testkit import line
from rx_timeline_cases import replay
from techo_testkit import encode, example, oral_rp

CODES = {"test-A-1": "690000101", "test-Z-1": "690000791"}
NAMES = {"690000101": "合成薬A", "690000791": "合成薬Z"}
USAGE, USAGE_CODE = "１日１回朝食後　服用", "1011000400000000"


def item(code):
    return {"name": NAMES[code], "unit": "錠", "form_code": "1", "generic_name": "", "generic": False}


class StaleTimelineL(TestCase):
    def setUp(self):
        self.enterContext(patch.object(products, "_lookup", lambda codes: {c: item(c) for c in codes if c in NAMES}))
        self.enterContext(patch.object(read_session, "STORE", read_session.Store()))
        self.enterContext(patch.object(read_session, "_candidate_lookup", lambda codes, names: {}))
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.enterContext(patch("pharmacy_copy.generic_resolver", return_value=None))
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = kit.first_staff(self.db)["staff_id"]
        self.options = dict(registry=kit.REGISTRY, allowed=None,
                            actor_context=dict(staff_id=self.actor, resident=True, auth_method="session"))
        self.serial = 0

    def patient(self):
        """氏名・カナ・生年月日が同じ患者を作れる。値は合成のお薬手帳の患者欄に合わせる。"""
        return kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]

    def write(self, op, **body):
        return homecare_api.write(self.db, "pharmacy/" + op, dict(actor=self.actor, **body), **self.options)

    def read(self, patient, **params):
        return homecare_api.read(self.db, "pharmacy/prescriptions", dict(patient=patient, **params), **self.options)

    def ledger(self):
        return list(self.db.iterdump())

    def rows(self, case, *, start=None):
        rows = []
        for number, spec in enumerate(case["lines"].values(), 1):
            code = CODES[spec["product"]]
            dated = {"started_on": start, "ended_on": prescriptions.period_end(start, spec["days"])} if start else {}
            rows.append(line(spec["name"], number, drug_code=code, amount=spec["daily"], unit=spec["unit"],
                             days=spec["days"], timings=spec["timings"], per_day=1, usage=USAGE, code=USAGE_CODE,
                             selection_digest=products.selection_digest("mhlw_medicine", code, item(code)), **dated))
        return rows

    def values(self, patient, source, rows, **extra):
        return dict(patient_id=patient, issued_on=source["issued_on"], institution=source["institution"],
                    department=source["department"], prescription_kind="regular", lines=rows, prep_groups=[],
                    mixes=[], **extra)

    def request(self, values, **params):
        """画面が確認を終えて送る直前の要求。"""
        shown = self.write("prescription.preview", values=values, **params)
        if "id" not in params:
            self.serial += 1
            params["request_key"] = f"{int(time.time() * 1000)}-synthetic-timeline-l-{self.serial:04}"
        return dict(params, values=values, expected_digest=shown["digest"])

    def send(self, request):
        return self.write("prescription.update" if "id" in request else "prescription.create", **request)["record"]

    def previous(self, case, patient, *, confirm=True):
        """期間を確認すると版が1つ進むため、版番号を正解表に合わせる試験では確認しない。"""
        source = case["previous"]
        values = self.values(patient, source, self.rows(case, start=source["started_on"]))
        request = self.request(values)
        record = self.send(dict(request, confirm_periods=True) if confirm else request)
        self.assertEqual(record["period_confirmed_at"] is not None, confirm)
        return record

    def do_values(self, case, patient, source_rx):
        return self.values(patient, case["entry"], self.rows(case), copied_from=source_rx["prescription_id"])

    def do_params(self, source_rx):
        return dict(expected_source_version=source_rx["version"], expected_previous_key=sources.group_key(
            sources.key_of(self.db, source_rx), source_rx["institution"], source_rx["department"]))

    def refused(self, error, text, call):
        before = self.ledger()
        with self.assertRaisesRegex(error, text) as caught:
            call()
        self.assertEqual(self.ledger(), before)
        return caught.exception

    def test_l04_requests_from_version_one_are_refused_after_correction_and_void(self):
        case = replay("L04")
        corrected_on, voided_on = (event["detail"]["version"] for event in case["events"])
        based_on = case["entry"]["based_on"]
        patients = self.patient(), self.patient()
        screens = []
        for patient in patients:
            original = self.previous(case, patient, confirm=False)
            self.assertEqual(original["version"], based_on)
            key = original["prescription_id"]
            correction = self.request({"lines": original["lines"], "prep_groups": [], "mixes": [],
                                       "note": "旧画面の合成メモ"}, id=key, expected_version=based_on)
            copy = self.request(self.do_values(case, patient, original), **self.do_params(original))
            screens.append((original, correction, copy))

        # 成功対照。版が変わらない患者では、同じ形の要求がそのまま登録できる。
        original, correction, copy = screens[1]
        copied = self.send(copy)
        self.assertEqual((copied["entry_method"], copied["copied_from"]), ("copy", original["prescription_id"]))
        self.assertEqual(self.send(correction)["version"], based_on + 1)

        original, correction, copy = screens[0]
        key, z = original["prescription_id"], original["lines"][1]
        # 訂正内容は正解表にないため、合成の増量とする。
        source = case["previous"]
        changed = self.rows(case, start=source["started_on"])
        changed[0]["dosage"]["amount"] = "2"
        current = self.send(self.request({"lines": changed, "prep_groups": [], "mixes": []},
                                         id=key, expected_version=based_on))
        self.assertEqual((current["version"], current["lines"][0]["dosage"]["amount"], current["lines"][1]),
                         (corrected_on, "2", z))
        self.refused(Conflict, "version_conflict", lambda: self.send(correction))
        self.refused(Conflict, "version_conflict", lambda: self.send(copy))

        voided = self.write("prescription.void", id=key, expected_version=corrected_on, kind="entry_error",
                            note="")["record"]
        self.assertEqual(voided["version"], voided_on)
        self.assertEqual(voided_on, case["entry"]["stored_version"])
        self.refused(ValueError, "prescription_voided", lambda: self.send(correction))
        # 再送しても同じ理由で断り、何も書かない。
        for _ in range(2):
            self.refused(Conflict, "version_conflict", lambda: self.send(copy))
        stored, = self.read(patients[0], id=str(key))["items"]
        self.assertEqual((stored["version"], stored["lines"][0]["dosage"]["amount"], stored["lines"][1]),
                         (voided_on, "2", z))

    def same_named_pair(self, case):
        """同名で同じ内容の前回処方を持つ二人。切替先にも処方元があるので、空だから断るのではない。"""
        first, second = self.patient(), self.patient()
        return first, second, self.previous(case, first), self.previous(case, second)

    def ids(self, patient):
        return [row["prescription_id"] for row in self.read(patient)["items"]]

    def test_l05_previous_do_does_not_rebind_to_the_same_named_patient(self):
        case = replay("L05")
        first, second, old, own = self.same_named_pair(case)
        params = self.do_params(old)
        # 処方元の識別子と版は二人で同じになる。断る根拠は処方の持ち主。
        self.assertEqual(params, self.do_params(own))
        # 患者を切り替える前の確認結果を持った要求。
        ready = self.request(self.do_values(case, first, old), **params)
        switched = dict(ready["values"], patient_id=second)
        for call in (lambda: self.send(dict(ready, values=switched)),
                     lambda: self.write("prescription.preview", values=switched, **params),
                     lambda: self.write("prescription.preview", values=switched)):
            self.refused(ValueError, "copy_not_allowed", call)
        # 成功対照。元の患者の要求と、切替先が自分の処方を使う前回Doは通る。
        first_copy = self.send(ready)
        second_copy = self.send(self.request(self.do_values(case, second, own), **self.do_params(own)))
        self.assertEqual((first_copy["patient_id"], first_copy["copied_from"]), (first, old["prescription_id"]))
        self.assertEqual((second_copy["patient_id"], second_copy["copied_from"]), (second, own["prescription_id"]))
        self.assertEqual(sorted(self.ids(second)), [own["prescription_id"], second_copy["prescription_id"]])

    def test_l05_manual_entry_cannot_name_the_other_patients_row(self):
        case = replay("L05")
        first, second, old, own = self.same_named_pair(case)

        def values(patient, source_rx):
            change = dict(position=1, role="continue", relation="total", starts_on=case["entry"]["issued_on"],
                          confirmation="confirmed", evidence="prescription",
                          previous=dict(prescription_id=source_rx["prescription_id"], version=source_rx["version"],
                                        position=1))
            return self.values(patient, case["entry"], self.rows(case), medication_changes=[change])

        ready = self.request(values(first, old))
        switched = values(second, old)
        for call in (lambda: self.send(dict(ready, values=switched)),
                     lambda: self.write("prescription.preview", values=switched)):
            error = self.refused(Conflict, "version_conflict", call)
            self.assertEqual(error.fields, ["medication_changes.1.previous"])
        self.assertEqual(self.send(ready)["patient_id"], first)
        record = self.send(self.request(values(second, own)))
        self.assertEqual(record["medication_changes"][0]["previous"]["prescription_id"], own["prescription_id"])
        self.assertEqual(sorted(self.ids(second)), [own["prescription_id"], record["prescription_id"]])

    def test_l05_reads_match_patient_and_version(self):
        case = replay("L05")
        first, second, old, own = self.same_named_pair(case)
        key, version = str(old["prescription_id"]), str(old["version"])
        queries = (dict(id=key),
                   dict(part="medication-changes", id=key, version=version, on=case["entry"]["issued_on"]),
                   dict(part="previous-regular", current=key, current_version=version))
        for query in queries:
            self.read(first, **query)
            self.refused(ValueError, "not_found", lambda: self.read(second, **query))
        self.refused(Conflict, "version_conflict", lambda: self.read(
            first, part="previous-regular", current=key, current_version=str(old["version"] + 1)))
        # 一覧と前回Doの候補は、指定した患者の処方だけを返す。
        self.assertEqual(self.ids(second), [own["prescription_id"]])
        self.assertEqual([row["prescription_id"] for row in self.read(second, previous="1")["items"]],
                         [own["prescription_id"]])

    def test_l05_a_scanned_prescription_stays_with_the_patient_it_was_read_for(self):
        case = replay("L05")
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": read_session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": read_session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成の理由", admin=True, resident=True)
        first, second = self.patient(), self.patient()
        spec = case["lines"]["A"]
        raw = example(date="R090104")[:7] + oral_rp(1, name=spec["name"], amount=spec["daily"],
                                                     code=CODES[spec["product"]], usage=USAGE, days=spec["days"])
        draft, = self.write("prescription.scan", patient_id=first, unreadable=0,
                            symbols=[(encode(raw), None)])["drafts"]
        values = self.values(first, case["entry"], self.rows(case)[:1])
        values.update(issued_on=draft["dispensed_on"], institution=draft["record"]["institution"],
                      department=draft["record"]["department"])
        read = {"id": draft["read_id"], "row_ids": [1], "excluded": [], "selected_usage_rows": []}
        ready = self.request(values, read=read)
        switched = dict(values, patient_id=second)
        for call in (lambda: self.send(dict(ready, values=switched)),
                     lambda: self.write("prescription.preview", values=switched, read=read)):
            self.refused(ValueError, "scan_expired", call)
        record = self.send(ready)
        self.assertEqual((record["patient_id"], record["entry_method"]), (first, "read"))
        self.assertEqual(self.ids(second), [])
