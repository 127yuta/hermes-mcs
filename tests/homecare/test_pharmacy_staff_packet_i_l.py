"""#1735 I04 の残薬の登録・使用と、L01 の旧包の現物記録・読取りを常駐版の職員セッションで通す。すべて合成。

操作は test_pharmacy_staff_transitions_f の Staff を使い、ChatHandler の do_GET・do_POST に通す。
ソケット、TLS、接続元の確認、パスキー、画面は通さない。
合成の薬品辞書、職員・患者・ログイン・セッションの用意だけは、台帳の関数とファイルで行う。
処方内容と期待値の組立ては、I04・L01 の既存試験の helper をそのまま使う。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import homecare_testkit as kit
import pharmacy_copy
import pharmacy_rx_products
from rx_timeline_cases import CASES, replay
import test_pharmacy_fixed_timeline_l01 as fixed
import test_pharmacy_residual_timeline_i04 as i04
import test_pharmacy_staff_transitions_f as resident


class Counter(resident.Staff):
    """事務の画面。臨床の確定を含む操作は、事務の拒否を確かめてから薬剤師が行う。

    対象は、期間の確定と、確定扱いの変更指示（medication_changes）を含むプレビュー・登録。
    """

    def write(self, op, body, **_):
        if (op == "prescription.confirm-periods" or body.get("confirm_periods")
                or body.get("values", {}).get("medication_changes")):
            self.case.refused(self, "pharmacy/" + op, body, 400, "pharmacist_required")
            return self.case.pharmacist.write(op, body)
        return super().write(op, body)


class _Resident(TestCase):
    rows = resident.ResidentStaffTransitions.rows
    refused = resident.ResidentStaffTransitions.refused

    def start(self, config):
        self.enterContext(patch("mcs_util.load_config", return_value=config))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = kit.connect(folder / "resident.db")
        self.addCleanup(self.db.close)
        first, self.patient = kit.staff_and_patient(self.db)
        second = kit.staff(self.db, first, name="合成 交代薬剤師", qualifications=["pharmacy.pharmacist"])["staff_id"]
        clerk = kit.staff(self.db, first, name="合成 事務", qualifications=["core.clerk"])["staff_id"]
        self.server = SimpleNamespace(
            tailnet_host=resident.HOST, https_identity=None, server_port=8443, csrf=resident.CSRF,
            homecare=str(folder / "resident.db"), homecare_registry=kit.REGISTRY, allowed=None,
            snapshot=folder / "unused", route_settings=None, access_log_dir=folder / "access", read_only=False,
            viewer_login=None, denials=SimpleNamespace(due=lambda *args, **kwargs: False))
        self.pharmacist, self.successor = (resident.Staff(self, who, self.patient) for who in (first, second))
        self.clerk = Counter(self, clerk, self.patient)

    def new_patient(self):
        self.patient = kit.patient(self.db, self.pharmacist.actor, birth_date="1955-01-01")["patient_id"]
        for staff in (self.pharmacist, self.successor, self.clerk):
            staff.pid = self.patient

    def get(self, staff, route, **params):
        before = self.db.execute("PRAGMA data_version").fetchone()[0]
        status, payload = staff.send("GET", "pharmacy/" + route, urlencode({"patient": self.patient, **params}))
        self.assertEqual(status, 200, (route, payload))
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone()[0], before, route)
        return payload

    def both(self, route, **params):
        """事務と薬剤師が同じ内容を読み、読取りでは何も書かない。"""
        result = self.get(self.clerk, route, **params)
        self.assertEqual(result, self.get(self.pharmacist, route, **params), route)
        return result


class ResidentResidualI04(_Resident):
    product_line = i04.ResidualTimelineI04.product_line
    previous_lines = i04.ResidualTimelineI04.previous_lines
    current_lines = i04.ResidualTimelineI04.current_lines
    values = i04.ResidualTimelineI04.values
    replacement = i04.ResidualTimelineI04.replacement

    def setUp(self):
        self.start(i04._catalog_config(self.enterContext(TemporaryDirectory())))
        self.fixture = replay("I04")

    def register(self, values, **params):
        preview = self.clerk.write("prescription.preview", {"values": values, **params})
        self.assertEqual(preview["unverified_products"], [])
        self.serial = getattr(self, "serial", 0) + 1
        return self.clerk.write("prescription.create", {
            "values": values, **params, "expected_digest": preview["digest"],
            "request_key": f"{int(time.time() * 1000)}-i04-resident-{self.serial:04}"})["record"]

    def counted(self):
        """旧規格の半錠の処方と 1.5 錠の残薬。登録は事務、期間の確定は薬剤師。"""
        self.new_patient()
        day = self.fixture["previous"]["issued_on"]
        old = self.register(self.values(self.patient, day, self.previous_lines()))
        old = self.clerk.write("prescription.confirm-periods",
                               {"id": old["prescription_id"], "expected_version": old["version"]})["record"]
        source, stock = old["lines"][0], self.fixture["stock"][0]
        self.assertEqual((source["drug_code"], source["dosage"]["amount"]), (i04.OLD_A, "0.5"))
        item = self.clerk.write("residual.save", {"values": {
            "patient_id": self.patient, "drug_name": source["drug_name"], "code_system": source["code_system"],
            "drug_code": source["drug_code"], "quantity": stock["amount"], "unit": stock["unit"],
            "reuse": True}})["record"]
        self.assertEqual((item["quantity"], item["unit"], item["actor_staff_id"]), (1.5, "錠", self.clerk.actor))
        return old, item

    def use(self, item, current):
        return {"item_key": item["item_key"], "expected_version": item["version"],
                "prescription": current["prescription_id"], "prescription_version": current["version"],
                "used_quantity": 1.5}

    def balance(self, old):
        evidence = self.both("residuals", part="evidence", prescription=old["prescription_id"], reconcile=0)
        count, = evidence["counts"]
        return count["quantity"], count["remaining"], len(count["uses"]), count["candidate_lines"]

    def test_i04_half_tablet_stock_is_refused_for_the_new_strength_by_every_role(self):
        for route in ("manual", "do"):
            with self.subTest(route=route):
                old, item = self.counted()
                values = self.values(self.patient, i04.START, self.current_lines(),
                                     medication_changes=[self.replacement(old)])
                params = {}
                if route == "do":
                    values["copied_from"] = old["prescription_id"]
                    params = {"expected_source_version": old["version"],
                              "expected_previous_key": f"source:{old['source_id']}"}
                current = self.register(values, **params)
                self.assertEqual(current["lines"][0]["drug_code"], i04.NEW_A)
                method, = self.db.execute("SELECT entry_method FROM pharmacy_prescriptions WHERE prescription_id=?",
                                          (current["prescription_id"],)).fetchone()
                self.assertEqual(method, {"manual": "manual", "do": "copy"}[route])
                body = self.use(item, current)
                for op in ("residual.preview", "residual.use"):
                    self.refused(self.clerk, "pharmacy/" + op, body, 400, "pharmacist_required")
                    for staff in (self.pharmacist, self.successor):
                        self.refused(staff, "pharmacy/" + op, body, 400, "invalid_fields")
                self.assertEqual(self.balance(old), (1.5, 1.5, 0, [1]))

    def test_i04_the_same_product_is_usable_by_a_pharmacist_but_not_the_clerk(self):
        old, item = self.counted()
        lines = self.current_lines()
        lines[0] = self.product_line(i04.OLD_A, 1, amount="0.5", days=3, started_on=i04.START, ended_on=i04.END_A)
        lines[0]["one_pack"] = True
        current = self.register(self.values(self.patient, i04.START, lines))
        current = self.clerk.write("prescription.confirm-periods", {
            "id": current["prescription_id"], "expected_version": current["version"]})["record"]
        body = self.use(item, current)
        self.refused(self.clerk, "pharmacy/residual.use", body, 400, "pharmacist_required")
        self.assertEqual(self.balance(old), (1.5, 1.5, 0, [1]))
        self.successor.write("residual.use", body)
        self.assertEqual(self.balance(old)[:3], (1.5, 0, 1))
        # 引当て済みの画面をもう一度送っても、二重には引けない。
        self.refused(self.pharmacist, "pharmacy/residual.use", body, 409, "version_conflict")


class ResidentOldPackL01(_Resident):
    previous = fixed.FixedTimelineL01.previous
    register = fixed.FixedTimelineL01.register
    pack_reviews_of = staticmethod(lambda impact: [
        review for row in impact["items"] if row["kind"] == "home" for review in row.get("pack_review", ())])

    def setUp(self):
        self.start({})
        self.enterContext(patch.object(pharmacy_rx_products, "_lookup", return_value={}))
        self.enterContext(patch.object(pharmacy_copy, "generic_resolver", return_value=None))

    def read(self, route, **params):
        """既存の L01 helper の読取り。事務の画面で読む。"""
        return self.get(self.clerk, route)

    def variant(self, *, shared):
        ident = next(v["id"] for v in CASES["L01"]["variants"]
                     if v["id"].startswith("held-")
                     and (replay("L01", v["id"])["lines"]["A"]["group"]
                          == replay("L01", v["id"])["lines"]["B"]["group"]) == shared)
        self.new_patient()
        self.w = self.clerk
        return replay("L01", ident)

    def observe(self, old, positions):
        """事務が訪問を予定し、担当の薬剤師だけが旧包の現物を記録する。"""
        visit = self.clerk.record("visit.create", {"patient_id": self.patient, "staff_id": self.pharmacist.actor,
                                                  "kind": "pharmacy.home_visit", "visit_date": "2027-01-04"})
        targets = [{key: target[key] for key in ("prescription_id", "prescription_version", "position", "digest")}
                   for target in self.both("home-observations")["targets"]
                   if target["prescription_id"] == old["prescription_id"] and target["position"] in positions]
        self.assertEqual([t["position"] for t in targets], positions)
        body = {"expected_version": 0, "request_key": f"{int(time.time() * 1000)}-l01-resident-{time.monotonic_ns()}",
                "values": {"patient_id": self.patient, "visit_id": visit["visit_id"],
                           "visit_version": visit["version"], "source": "direct", "place": "合成施設の旧包",
                           "place_kind": "bag", "result": "set", "timing": "morning", "precision": "day",
                           "observed_at": "2027-01-04", "starts_on": "2027-01-04", "ends_on": "2027-01-06",
                           "targets": targets}}
        # どちらも訪問の担当者でないための拒否で、資格の差ではない。
        for staff in (self.clerk, self.successor):
            self.refused(staff, "pharmacy/home-observation.save", body, 409, "version_conflict")
        self.assertEqual(self.both("home-observations")["items"], [])
        self.pharmacist.write("home-observation.save", body)

    def recorded(self):
        return [(t["prescription_id"], t["position"])
                for row in self.both("home-observations")["items"] for t in row["targets"]]

    def impact(self, rx):
        """旧包の見直しは薬剤師だけが読める。事務には拒否だけが返り、何も書かない。"""
        params = {"prescription": rx["prescription_id"], "version": rx["version"]}
        before = self.db.execute("PRAGMA data_version").fetchone()[0]
        status, payload = self.clerk.send("GET", "pharmacy/change-impact",
                                          urlencode({"patient": self.patient, **params}))
        self.assertEqual((status, payload), (400, {"error": "pharmacist_required"}))
        self.assertEqual(self.db.execute("PRAGMA data_version").fetchone()[0], before)
        return self.pack_reviews_of(self.get(self.pharmacist, "change-impact", **params))

    def test_l01_extended_course_reviews_the_recorded_pack_and_keeps_collection_unknown(self):
        for shared in (True, False):
            with self.subTest(shared=shared):
                case = self.variant(shared=shared)
                old, same_pack = self.previous(case, days=35, last="2027-01-10")
                self.assertEqual(same_pack, shared)
                positions = [1, 2] if shared else [2]
                self.observe(old, positions)
                saved = self.register(case, old, d_period=("2027-01-11", "2027-02-07"))
                self.assertEqual(saved["period_confirmed_by"], self.pharmacist.actor)
                self.assertEqual(self.recorded(), [(old["prescription_id"], n) for n in positions])
                now = [r for r in self.impact(saved) if r["reference"]["change"]["version"] == saved["version"]]
                self.assertEqual([(r["reference"]["date"], r["reference"]["timing"]) for r in now],
                                 [("2027-01-05", "morning"), ("2027-01-06", "morning")])
                for row in now:
                    self.assertEqual(row["reference"]["origin"],
                                     {"prescription_id": old["prescription_id"], "version": old["version"]})
                    self.assertEqual([d["drug_name"] for d in row["changed"]], ["合成薬B"])
                    self.assertEqual([d["drug_name"] for d in row["planned_companions"]],
                                     ["合成薬A"] if shared else [])
                    self.assertEqual((row["group"], row["reasons"]), ("unknown", ["collection_unknown"]))

    def test_l01_fixed_course_records_the_pack_without_supplying_a_collection_fact(self):
        case = self.variant(shared=True)
        old, _ = self.previous(case)
        self.observe(old, [1, 2])
        saved = self.register(case, old)
        self.assertEqual(self.recorded(), [(old["prescription_id"], 1), (old["prescription_id"], 2)])
        # 固定例の見直し行は正解表の対象外なので件数を期待しない。ここでは読取りの権限と書込0だけを見る。
        self.impact(saved)
        observation, = self.both("home-observations")["items"]
        self.assertEqual((observation["result"], observation["ends_on"]), ("set", "2027-01-06"))
