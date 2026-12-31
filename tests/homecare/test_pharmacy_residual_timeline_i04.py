"""I04 半錠の残りを規格の変わった製品の錠数へ換算せず、無関係な薬の期間は守る。"""
from copy import deepcopy
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from homecare_records import InvalidFields
import homecare_api
import homecare_links
import homecare_settings
from homecare_store import read_snapshot, transaction
import homecare_testkit as kit
import pharmacy_api
import pharmacy_carryover as carry
import pharmacy_medication_review as review
import pharmacy_prescriptions as prescriptions
import pharmacy_read_session as session
import pharmacy_residual_evidence as residual_evidence
import pharmacy_rx_products as products
import pharmacy_sources as rx_sources
import rx_timeline_cases as catalog
from rx_testkit import line

USAGE = "１日１回朝食後　服用"
USAGE_CODE = "1011000400000000"
OLD_A = "690000101"
NEW_A = "690000102"
DRUG_Z = "690000103"
START = "2027-01-04"
END_A = "2027-01-06"
END_Z = "2027-01-31"

PRODUCTS = [(OLD_A, "合成錠A"), (NEW_A, "合成錠A"), (DRUG_Z, "合成薬Z")]


def _catalog_config(folder):
    entries = [{
        "id": f"mhlw:medicine:{code}", "kind": "product", "display": name, "aliases": [],
        "codes": {"medicine": code}, "forms": [],
        "source_codes": [{"medicine": code, "drug_price": None, "general_name": None}],
        "products": [{"medicine": code, "name": name, "unit": "錠", "form_code": "1"}]}
        for code, name in PRODUCTS]
    document = {"schema": "mcs-drug-map/2", "dict_id": "i04-synthetic-v1",
                "source": {"name": "I04 synthetic dictionary", "url": "https://example.invalid/i04",
                           "terms_checked_on": "2026-10-04", "approved_by": "synthetic-test"},
                "entries": entries}
    raw = json.dumps(document, ensure_ascii=False).encode()
    path = Path(folder) / "catalog.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    return {"drug_map": {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}}


def _paper_raw():
    rows = [
        "JAHIS11", "1,1,9100001,13,合成診療所", "2,,I04ADDR", "4,1,,合成内科",
        "5,,,合成 医師", "11,,合成 花子,", "12,2", "13,3300101", "22,I04INSURE",
        "23,I04POLICY,I04MEMBER,1,01", "27,98991237,9876543", "51,5090104",
        "82,1,8976224512346777",
        "101,1,1,,3", "111,1,1,,１日１回朝食後　服用,1",
        "201,1,1,1,2,690000102,合成錠A,1,1,錠",
        "101,2,1,,28", "111,2,1,,１日１回朝食後　服用,1",
        "201,2,1,1,2,690000103,合成薬Z,1,1,錠",
    ]
    return ("\r\n".join(rows) + "\r\n\x1a").encode("cp932")


def _prep_groups():
    return [
        {"kind": "one_pack", "group_no": 1, "positions": [1], "timings": ["morning"]},
        {"kind": "separate", "group_no": 2, "positions": [2], "timings": ["morning"]},
    ]


class ResidualTimelineI04(TestCase):
    def setUp(self):
        self.fixture = catalog.replay("I04")
        folder = self.enterContext(TemporaryDirectory())
        self.db = kit.connect(Path(folder) / "synthetic.db")
        self.addCleanup(self.db.close)
        self.actor = kit.first_staff(self.db)["staff_id"]
        self.allowed = {11}
        self.next_project = 11
        self.serial = 0
        cfg = _catalog_config(folder)
        self.enterContext(patch("mcs_util.load_config", return_value=cfg))
        self.enterContext(patch.object(session, "STORE", session.Store()))
        with transaction(self.db):
            homecare_settings.update_tx(self.db, kit.REGISTRY, self.actor, [
                {"key": session.SETTING_ENABLED, "value": True, "expected_version": 0},
                {"key": session.SETTING_CODE, "value": "1349000001", "expected_version": 0}],
                reason="合成試験", admin=True, resident=True)

    def write(self, op, body):
        return homecare_api.write(self.db, "pharmacy/" + op, {"actor": self.actor, **body},
                                  registry=kit.REGISTRY, allowed=self.allowed,
                                  actor_context={"staff_id": self.actor, "resident": True, "auth_method": "session"})

    def product_line(self, code, rp, *, amount, days, started_on, ended_on, supplements=()):
        item = products._lookup({code})[code]
        row = line(item["name"], rp, drug_code=code, amount=amount, unit="錠", days=days,
                   per_day=1, timings=["morning"], usage=USAGE, code=USAGE_CODE,
                   started_on=started_on, ended_on=ended_on, supplements=supplements)
        row["selection_digest"] = products.selection_digest("mhlw_medicine", code, item)
        return row

    def previous_lines(self):
        previous = self.fixture["previous"]
        line_a, line_z = self.fixture["lines"]["A"], self.fixture["lines"]["Z"]
        source = line_a["source_line"]
        started = previous["started_on"]
        ended_a = (date.fromisoformat(started) + timedelta(days=source[4] - 1)).isoformat()
        return [
            self.product_line(source[2], 1, amount=source[3], days=source[4], started_on=started, ended_on=ended_a,
                              supplements=[{"kind": "5", "text": line_a["directions"]["selection"]}]),
            self.product_line(DRUG_Z, 2, amount=line_z["daily"], days=line_z["days"], started_on=started,
                              ended_on=previous["ended_on"]),
        ]

    def current_lines(self):
        current_a = self.product_line(NEW_A, 1, amount="1", days=3, started_on=START, ended_on=END_A)
        current_a["one_pack"] = True
        return [current_a, self.product_line(DRUG_Z, 2, amount="1", days=28, started_on=START, ended_on=END_Z)]

    def values(self, patient, day, lines, **extra):
        return {"patient_id": patient, "issued_on": day, "institution": "合成診療所", "department": "合成内科",
                "prescription_kind": "regular", "lines": lines, "prep_groups": _prep_groups(), "mixes": [], **extra}

    def create(self, values, **params):
        body = {"values": values, **params}
        preview = self.write("prescription.preview", body)
        self.assertEqual(preview["unverified_products"], [])
        self.assertNotIn("registration", preview)
        self.serial += 1
        body.update(expected_digest=preview["digest"],
                    request_key=f"{int(time.time() * 1000)}-i04-synthetic-{self.serial:04}")
        return self.write("prescription.create", body)["record"]

    def replacement(self, old):
        return {"role": "new", "relation": "replace", "position": 1,
                "previous": {"prescription_id": old["prescription_id"], "version": old["version"], "position": 1},
                "timings": ["morning"], "starts_on": START, "first_timing": "morning",
                "ends_on": END_A, "last_timing": "morning",
                "confirmation": "confirmed", "evidence": "prescription"}

    def patient(self):
        pid = kit.patient(self.db, self.actor, birth_date="1955-01-01")["patient_id"]
        homecare_links.link(self.db, pid, self.next_project, actor=self.actor)
        self.allowed = {self.next_project}
        self.next_project += 1
        return pid

    def previous(self, patient):
        values = self.values(patient, self.fixture["previous"]["issued_on"], self.previous_lines())
        created = self.create(values)
        return self.write("prescription.confirm-periods",
                          {"id": created["prescription_id"], "expected_version": created["version"]})["record"]

    def count_residual(self, patient, old):
        source = old["lines"][0]
        values = {"patient_id": patient, "drug_name": source["drug_name"], "code_system": source["code_system"],
                  "drug_code": source["drug_code"], "quantity": self.fixture["stock"][0]["amount"],
                  "unit": self.fixture["stock"][0]["unit"], "reuse": True}
        return pharmacy_api.write(self.db, "residual.save", {"values": values}, actor=self.actor)["record"]

    def scan_current_values(self, patient):
        draft, = self.write("prescription.scan",
                            {"patient_id": patient, "symbols": [(_paper_raw(), None)], "unreadable": 0})["drafts"]
        record = draft["record"]
        self.assertEqual(record["issued_on"], START)
        self.assertEqual([row["drug_code"] for row in record["lines"]], [NEW_A, DRUG_Z])
        self.assertTrue(all(row.get("selection_digest") for row in record["lines"]))
        self.assertTrue(all((row.get("direction") or {}).get("code") for row in record["lines"]))
        lines = []
        for row, days, end in zip(record["lines"], (3, 28), (END_A, END_Z), strict=True):
            self.assertEqual(row["days"], days)
            lines.append({**deepcopy(row), "started_on": START, "ended_on": end, "timings": ["morning"]})
        values = {"patient_id": patient, "issued_on": record["issued_on"], "institution": record["institution"],
                  "department": record["department"], "prescriber": record["prescriber"],
                  "prescription_kind": "regular", "lines": lines, "prep_groups": _prep_groups(), "mixes": []}
        return values, {"id": draft["read_id"], "row_ids": [1, 2]}

    def enter_current(self, route, patient, old):
        lines = self.current_lines()
        values = self.values(patient, START, lines, medication_changes=[self.replacement(old)])
        params = {}
        if route == "manual":
            pass
        elif route == "do":
            values["copied_from"] = old["prescription_id"]
            source_key = rx_sources.key_of(self.db, old)
            params.update(expected_source_version=old["version"],
                          expected_previous_key=rx_sources.group_key(source_key, old["institution"], old["department"]))
        elif route == "paper":
            values, read = self.scan_current_values(patient)
            values["medication_changes"] = [self.replacement(old)]
            params["read"] = read
        else:
            raise AssertionError(route)
        return self.create(values, **params)

    def saved(self, record):
        return prescriptions.prescription(self.db, record["prescription_id"], for_review=True,
                                          include_instruction_state=True, include_empty_instructions=True)

    def check_residual(self, patient, old, current, item):
        before = self.db.total_changes
        evidence = residual_evidence.read(self.db, patient, old["prescription_id"], actor=self.actor,
                                          allowed=self.allowed)
        self.assertEqual(self.db.total_changes, before)
        count, = evidence["counts"]
        self.assertEqual((count["item_key"], count["quantity"], count["remaining"], count["unit"]),
                         (item["item_key"], 1.5, 1.5, "錠"))
        self.assertEqual(count["candidate_lines"], [1])
        self.assertEqual(count["uses"], [])
        self.assertNotIn("removed", count["reasons"])
        request = {"item_key": item["item_key"], "expected_version": item["version"],
                   "prescription": current["prescription_id"], "prescription_version": current["version"],
                   "used_quantity": 1.5}
        before = self.db.total_changes
        with self.assertRaises(InvalidFields) as raised:
            pharmacy_api.write(self.db, "residual.use", request, actor=self.actor, registry=kit.REGISTRY)
        self.assertEqual(raised.exception.fields, ["prescription"])
        self.assertEqual(self.db.total_changes, before)
        after = residual_evidence.read(self.db, patient, old["prescription_id"], actor=self.actor,
                                       allowed=self.allowed)
        count, = after["counts"]
        self.assertEqual((count["quantity"], count["remaining"], count["uses"]), (1.5, 1.5, []))

    def check_carryover(self, patient, old, current, route):
        before = self.db.total_changes
        with read_snapshot(self.db):
            references = review.regular_references(self.db, patient, current)
            ctx = SimpleNamespace(allowed=self.allowed, staff_id=self.actor, care_events=None)
            result = carry.read(self.db, current, references, ctx, row_keys=["A", "Z"])
        self.assertEqual(self.db.total_changes, before)
        rows = {row["row_key"]: row for row in result["rows"]}
        a_row, z_row = rows["A"], rows["Z"]

        self.assertIsNone(a_row["source"])
        self.assertFalse(any(fact["kind"] == "residual" for fact in a_row["evidence"]))
        self.assertFalse(a_row["period"]["eligible"])
        self.assertEqual(a_row["period"]["reasons"],
                         ["awaiting_resume", "current_period", "intervening_change", "new", "no_unique_match", "replace"])
        self.assertFalse(a_row["quantity"]["eligible"])
        self.assertEqual(a_row["quantity"]["current"]["days"], 3)
        if route == "paper":
            self.assertEqual(a_row["quantity"]["original"],
                             {"origin_position": 1, "days": 3, "times": None, "amount": "1", "unit": "錠"})
        else:
            self.assertIsNone(a_row["quantity"]["original"])
        expected_origin = {"do": "previous_do", "manual": "manual", "paper": "original"}[route]
        self.assertEqual(a_row["quantity"]["origin"], expected_origin)

        self.assertIsNotNone(z_row["source"], z_row)
        self.assertEqual(z_row["source"]["position"], 2)
        self.assertFalse(z_row["period"]["eligible"], z_row)
        self.assertEqual(z_row["period"]["reasons"], ["current_period"])
        self.assertIsNone(z_row["period"]["next_start"])
        self.assertEqual(z_row["period"]["current"], {"started_on": START, "ended_on": END_Z})
        self.assertEqual(z_row["quantity"]["current"]["days"], 28)
        self.assertFalse(any(fact["kind"] == "residual" for fact in z_row["evidence"]))

    def check_saved_route(self, route, saved, old):
        self.assertEqual(saved["entry_method"], {"do": "copy", "manual": "manual", "paper": "read"}[route])
        change, = saved["medication_changes"]
        self.assertEqual((change["relation"], change["role"], change["position"], change["previous"]["position"]),
                         ("replace", "new", 1, 1))
        self.assertEqual((old["lines"][0]["drug_code"], old["lines"][0]["dosage"]["amount"],
                          old["lines"][0]["days"], old["lines"][0]["started_on"], old["lines"][0]["ended_on"],
                          old["lines"][0]["direction"]["supplements"]),
                         (OLD_A, "0.5", 3, self.fixture["previous"]["started_on"], "2026-12-09",
                          [{"kind": "5", "text": "半錠に分割"}]))
        self.assertEqual((old["lines"][1]["days"], old["lines"][1]["ended_on"]),
                         (28, self.fixture["previous"]["ended_on"]))
        self.assertEqual((saved["lines"][0]["drug_code"], saved["lines"][0]["dosage"]["amount"],
                          saved["lines"][0]["direction"]["supplements"]),
                         (NEW_A, "1", []))
        self.assertEqual((saved["lines"][1]["drug_code"], saved["lines"][1]["started_on"], saved["lines"][1]["ended_on"]),
                         (DRUG_Z, START, END_Z))
        if route == "do":
            self.assertEqual(saved["copy_origin"], {"kind": "previous_do", "source_version": old["version"]})
        if route == "paper":
            self.assertEqual(saved["read_source_kind"], "rx")
            origin_a, origin_z = saved["paper_origin"]["lines"]
            self.assertEqual((origin_a["drug_code"], origin_a["amount"], origin_a["days"]), (NEW_A, "1", 3))
            self.assertEqual((origin_z["drug_code"], origin_z["amount"], origin_z["days"]), (DRUG_Z, "1", 28))

    def test_half_tablet_residual_is_not_converted_after_a_strength_change(self):
        self.assertEqual(self.fixture["lines"]["A"]["source_line"], [1, "1", OLD_A, "0.5", 3])
        self.assertEqual(self.fixture["stock"][0]["amount"], 1.5)
        self.assertEqual(self.fixture["expected"]["forbidden"], "旧錠数を転記しない")
        for route in ("do", "manual", "paper"):
            with self.subTest(route=route):
                patient = self.patient()
                old = self.previous(patient)
                item = self.count_residual(patient, old)
                created = self.enter_current(route, patient, old)
                current = self.saved(created)
                self.check_saved_route(route, current, old)
                self.check_carryover(patient, old, current, route)
                self.check_residual(patient, old, current, item)
