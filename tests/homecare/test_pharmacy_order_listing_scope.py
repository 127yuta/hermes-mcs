"""#1819 調剤の指図一覧と、選んだ指図の詳細が返す範囲。すべて合成。

薬剤師の確認点そのものの内容と、版や常駐の条件は test_pharmacy_dispensing_order_review が扱う。
"""
from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import homecare_api
import homecare_links
import homecare_testkit as kit
import homecare_visits
from local_chat_homecare import _read_params
import pharmacy_dispensing
import pharmacy_dispensing_diff_view as diff_view
import pharmacy_dispensing_order_review as review
import pharmacy_episodes
from test_pharmacy_bulk_reads import measure
from test_pharmacy_medication_changes import _drug, _packing, _world

DAY = "2027-01-04"
BOARD, VISITS, ORDER = "pharmacy/dispensing.board", "pharmacy/dispensing.by-visits", "pharmacy/dispensing.order"
PRESCRIPTIONS = "pharmacy/prescriptions"
LISTING_REVIEW_TABLES = (
    ("pharmacy_inquiries", "patient_id"),
    ("pharmacy_residual_uses", "prescription_id"),
    ("pharmacy_residual_items", "item_key"),
    ("staff_qualifications", "code"),
)


@contextmanager
def watch_listing_evidence_reads(db):
    """一覧で読んではいけない表の実列READだけを集め、authorizerを必ず外す。"""
    hits = {table: set() for table, _column in LISTING_REVIEW_TABLES}

    def authorize(action, arg, detail, schema, source):
        if action == sqlite3.SQLITE_READ and arg in hits:
            hits[arg].add(detail)
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_TRANSACTION and arg in ("BEGIN", "ROLLBACK"):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    db.set_authorizer(authorize)
    try:
        yield hits
    finally:
        db.set_authorizer(None)


class OrderListingScope(TestCase):
    def setUp(self):
        self.enterContext(patch("mcs_util.load_config", return_value={}))
        self.open()

    def open(self):
        """空の一時DBに、職員2人と患者2人を用意する。"""
        self.db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "listing.db")
        self.addCleanup(self.db.close)
        self.w = self.enterContext(_world(self.db))
        self.actor = self.w.actor
        self.clerk = kit.staff(self.db, self.actor)["staff_id"]
        self.patient = self.w.pid
        self.other = kit.patient(self.db, self.actor)["patient_id"]
        for patient, project in ((self.patient, 11), (self.other, 22)):
            homecare_links.link(self.db, patient, project, actor=self.actor)

    def read(self, route, query="", *, actor=None, allowed=None):
        """画面と同じ引数の検査を通して読む。読取りは何も書かない。"""
        before = self.db.total_changes
        result = homecare_api.read(
            self.db, route, _read_params(route, query), registry=kit.REGISTRY, allowed=allowed,
            actor_context={"auth_method": "session", "resident": True, "staff_id": actor or self.actor})
        self.assertEqual(self.db.total_changes, before)
        return result

    def order(self, patient, drugs, *, code_base, episode=None, instructions=()):
        """処方を登録すると指図ができる。訪問を結び、残薬の使用と照会を1件ずつ持たせる。"""
        self.w.pid = patient
        lines = [_drug(key, n, days=14, usage="1日1回朝食後") for n, key in enumerate(drugs, 1)]
        rx = self.w.create(DAY, lines, instructions=list(instructions))
        row, = self.read(BOARD, f"patient={patient}&prescription={rx['prescription_id']}")["items"]
        if episode is None:
            visit = homecare_visits.create(self.db, kit.REGISTRY, {
                "patient_id": patient, "staff_id": self.actor, "kind": "pharmacy.home_visit", "visit_date": DAY},
                actor=self.actor)
            episode = pharmacy_episodes.create_episode(self.db, {"visit_id": visit["visit_id"]}, actor=self.actor)
        self.w.write("dispensing.schedule", {"id": row["order_id"], "expected_version": row["version"],
                                             "episode_id": episode["episode_id"], "due_on": DAY})
        stock = self.w.write("residual.save", {"values": {
            "patient_id": patient, "drug_name": "合成薬" + drugs[0], "code_system": "mhlw_medicine",
            "drug_code": code_base, "quantity": 7, "unit": "錠", "reuse": True}})["record"]
        self.w.write("residual.use", {"item_key": stock["item_key"], "expected_version": stock["version"],
                                      "prescription": rx["prescription_id"], "prescription_version": rx["version"],
                                      "days": 7})
        inquiry = self.w.write("inquiry.save", {"values": {
            "patient_id": patient, "prescription_id": rx["prescription_id"], "kind": "inquiry", "category": "other",
            "channel": "phone", "content": "合成の照会" + drugs, "rationale": "合成の検討",
            "to_whom": "合成医師"}})["record"]
        self.w.write("inquiry.send", {"id": inquiry["inquiry_id"], "expected_version": inquiry["version"],
                                      "sent_at": DAY + "T10:00"})
        return {"patient": patient, "rx": rx["prescription_id"], "id": row["order_id"], "record": rx, "lines": lines,
                "episode": episode, "visit": episode["visit_id"], "inquiry": inquiry["inquiry_id"],
                "item": stock["item_key"]}

    def revise(self, order):
        """作業を始めた後に指示を外して訂正し、一覧が作業時の版も読む状態にする。"""
        row = self.read(ORDER, f"id={order['id']}")["record"]
        self.w.write("dispensing.step", {"id": order["id"], "expected_version": row["version"],
                                         "step": row["step"], "action": "start"})
        self.w.update(order["record"], lines=order["lines"], prep_groups=[], mixes=[], instructions=[])

    def populate(self, orders, patients, visits, *, revised):
        """指図・患者・訪問の数を別々に指定して合成する。"""
        self.open()
        people = [self.patient, self.other]
        while len(people) < patients:
            people.append(kit.patient(self.db, self.actor)["patient_id"])
        made, episodes = [], {}
        for n in range(orders):
            patient, slot = people[n % patients], n % visits
            key = chr(ord("A") + n)
            made.append(self.order(patient, key, code_base=f"6900000{n + 1:02}", episode=episodes.get(slot),
                                   instructions=[_packing(1)] if revised else []))
            episodes[slot] = made[-1]["episode"]
        if revised:
            for order in made:
                self.revise(order)
        self.assertEqual((len({o["patient"] for o in made}), len({o["visit"] for o in made})), (patients, visits))
        return made

    def count_listing(self, orders):
        """dispensing.board と by-visits を1回ずつ読み、応答とSELECT数を返す。measure は書込みを拒否する。"""
        refuse = dict(side_effect=AssertionError("一覧で薬剤師の確認を作らない"))
        replies, selects = [], []
        with patch.object(review, "viewer", **refuse), patch.object(review, "assemble_evidence", **refuse), \
                patch.object(diff_view, "build_pharmacist_diff_view", **refuse):
            for call in (self.board, lambda: self.by_visits(orders)):
                reply, counts, changes = measure(self.db, call)
                self.assertEqual((counts["write"], changes), (0, 0))
                replies.append(reply)
                selects.append(counts["select"])
        return (*replies, tuple(selects))

    def board(self, query="", **options):
        return {row["order_id"]: row for row in self.read(BOARD, query, **options)["items"]}

    def by_visits(self, orders, **options):
        query = "visit_ids=" + ",".join(str(order["visit"]) for order in orders)
        return self.read(VISITS, query, **options)["visits"]

    def detail(self, order, *, patient=None, prescription=None, actor=None, session=None):
        query = (f"id={order['id']}&patient={patient or order['patient']}&prescription={prescription or order['rx']}"
                 f"&actor={actor or self.actor}&part=pharmacist-diff")
        return self.read(ORDER, query, actor=session or actor)

    def handoff(self, order):
        """薬剤師が選んだ指図を、現在の指図版と処方版で引継ぎ詳細として読む。"""
        row = self.read(ORDER, f"id={order['id']}")["record"]
        query = (f"part=handoff&id={order['id']}&version={row['version']}"
                 f"&patient={order['patient']}&prescription={order['rx']}"
                 f"&prescription_version={row['current_version']}&actor={self.actor}")
        return self.read(ORDER, query)["handoff"]

    def resolve_handoff(self, patient, rx, *, order=None):
        """登録済みの処方から指図を解決する読取り。order を付けるとその指図に限定する。"""
        query = (f"part=dispensing-handoff&patient={patient}&id={rx['prescription_id']}"
                 f"&version={rx['version']}&actor={self.actor}")
        if order is not None:
            query += f"&order={order['id']}"
        return self.read(PRESCRIPTIONS, query)

    def three(self):
        first = self.order(self.patient, "AB", code_base="690000001")
        alone = (self.board(), self.by_visits([first]), self.detail(first))
        sibling = self.order(self.patient, "CD", code_base="690000003")
        foreign = self.order(self.other, "E", code_base="690000005")
        return first, sibling, foreign, alone

    def test_one_order_and_many_orders_list_the_same_row_without_the_pharmacist_review(self):
        first, sibling, foreign, (board, visits, detail) = self.three()
        refuse = dict(side_effect=AssertionError("一覧で薬剤師の確認を作らない"))
        with patch.object(review, "viewer", **refuse), patch.object(review, "assemble_evidence", **refuse), \
                patch.object(diff_view, "build_pharmacist_diff_view", **refuse):
            listed, grouped = self.board(), self.by_visits([first, sibling, foreign])
        self.assertEqual(set(board), {first["id"]})
        self.assertEqual(set(listed), {first["id"], sibling["id"], foreign["id"]})
        self.assertEqual(listed[first["id"]], board[first["id"]])
        self.assertEqual(grouped[str(first["visit"])], visits[str(first["visit"])])
        for order in (first, sibling, foreign):
            row, = grouped[str(order["visit"])]
            self.assertEqual(row, listed[order["id"]])
            self.assertEqual((row["patient_id"], row["prescription_id"]), (order["patient"], order["rx"]))
            self.assertFalse({"pharmacist_diff", "events", "workers", "lines", "residual_uses", "inquiries"} & set(row))
        self.assertNotIn("合成の照会", json.dumps([listed, grouped], ensure_ascii=False))
        # 詳細の行は一覧の行に作業の履歴を足したもの。確認の作成は選んだ1件に1回だけ。
        record = {k: v for k, v in detail["record"].items() if k not in ("events", "workers", "pharmacist_diff")}
        self.assertEqual(record, listed[first["id"]])
        with patch.object(diff_view, "build_pharmacist_diff_view", wraps=diff_view.build_pharmacist_diff_view) as built:
            self.detail(first)
        self.assertEqual(built.call_count, 1)

    def test_listing_routes_do_not_read_inquiry_residual_or_staff_qualification_tables(self):
        orders = list(self.three()[:3])
        expected = {order["id"] for order in orders}
        self.assertTrue(all(order["inquiry"] and order["item"] for order in orders))
        before = self.db.total_changes
        with watch_listing_evidence_reads(self.db) as hits:
            listed = self.board()
            grouped = self.by_visits(orders)
        self.assertEqual(set(listed), expected)
        self.assertEqual({row["order_id"] for rows in grouped.values() for row in rows}, expected)
        empty = {table: set() for table, _column in LISTING_REVIEW_TABLES}
        self.assertEqual(hits, empty)
        self.assertEqual(self.db.total_changes, before)

        with watch_listing_evidence_reads(self.db) as positive:
            for table, column in LISTING_REVIEW_TABLES:
                self.db.execute(f"SELECT {column} FROM {table} LIMIT 1").fetchall()
                self.assertIn(column, positive[table])
        for columns in positive.values():
            columns.clear()
        for table, column in LISTING_REVIEW_TABLES:
            self.db.execute(f"SELECT {column} FROM {table} LIMIT 1").fetchall()
        self.assertEqual(positive, empty)
        self.assertEqual(self.db.total_changes, before)

    def test_the_selected_detail_carries_only_its_own_residual_use_and_inquiry(self):
        first, sibling, foreign, (_, _, before) = self.three()
        for order in (first, sibling, foreign):
            reply = self.detail(order)
            diff = reply["record"]["pharmacist_diff"]
            use, = diff["residual_uses"]
            self.assertEqual((use["item_key"], use["inquiry_id"]), (order["item"], None))
            self.assertEqual([row["inquiry_id"] for row in diff["inquiries"]], [order["inquiry"]])
            self.assertEqual(reply["prescription"]["prescription_id"], order["rx"])
        # 同じ患者の別の指図と他患者の記録が増えても、選んだ指図の応答は変わらない。
        self.assertEqual(self.detail(first), before)

    def test_handoff_diff_links_and_resolution_stay_inside_the_selected_order_scope(self):
        first, sibling, foreign, _ = self.three()
        before = self.db.total_changes
        for order in (first, sibling, foreign):
            with self.subTest(order=order["id"]):
                view = self.handoff(order)
                self.assertEqual(view["role"], "pharmacist")
                diff = view["diff"]
                use, = diff["residual_uses"]
                self.assertEqual((use["item_key"], use["line_no"], use["inquiry_id"]),
                                 (order["item"], 1, None))
                inquiry, = diff["inquiries"]
                self.assertEqual(inquiry["inquiry_id"], order["inquiry"])
                target = {"patient": order["patient"], "prescription": order["rx"],
                          "prescriptionVersion": order["record"]["version"]}
                use_link, = [link for link in view["links"] if link["kind"] == "on_hand"]
                inquiry_link, = [link for link in view["links"] if link["kind"] == "inquiry"]
                self.assertEqual((use_link["destination"], use_link["line"], use_link["target"]),
                                 ("line", 1, target))
                self.assertEqual((inquiry_link["inquiry_id"], inquiry_link["destination"], inquiry_link["line"],
                                  inquiry_link["dated_on"], inquiry_link["target"]),
                                 (order["inquiry"], "inquiry", None, DAY, target))
                for link in view["links"]:
                    if link["target"] is not None:
                        self.assertEqual(link["target"], target)

        for label, order in (("sibling", sibling), ("foreign", foreign)):
            with self.subTest(label):
                handoff = self.resolve_handoff(order["patient"], order["record"], order=first)["handoff"]
                self.assertEqual((handoff["state"], handoff["target"], handoff["candidates"]),
                                 ("not_found", None, []))
        for label, patient, rx in (("other_patient_with_ab", self.other, first["record"]),
                                   ("ab_patient_with_foreign", self.patient, foreign["record"])):
            with self.subTest(label), self.assertRaisesRegex(ValueError, "^not_found$"):
                self.resolve_handoff(patient, rx, order=first)
        self.assertEqual(self.db.total_changes, before)

    def test_another_patient_prescription_or_staff_adds_nothing_to_the_plain_record(self):
        first, sibling, foreign, _ = self.three()
        plain = self.read(ORDER, f"id={first['id']}")
        self.assertNotIn("pharmacist_diff", plain["record"])
        self.assertIn("pharmacist_diff", self.detail(first)["record"])
        refuse = dict(side_effect=AssertionError("条件の合わない要求で根拠を読まない"))
        with patch.object(review, "assemble_evidence", **refuse):
            for label, options in (("another_patient", dict(patient=self.other)),
                                   ("another_prescription", dict(prescription=sibling["rx"])),
                                   ("foreign_prescription", dict(prescription=foreign["rx"])),
                                   ("clerk", dict(actor=self.clerk)),
                                   ("switched_staff", dict(actor=self.actor, session=self.clerk)),
                                   ("stale_actor", dict(actor=self.clerk, session=self.actor))):
                with self.subTest(label):
                    self.assertEqual(self.detail(first, **options), plain)
        # 一覧は事務全体の情報で、読む職員で中身が変わらない。
        self.assertEqual(self.board(actor=self.clerk), self.board())

    def test_the_launch_scope_leaves_other_patients_out_of_every_route(self):
        first, sibling, foreign, _ = self.three()
        own = {first["id"], sibling["id"]}
        self.assertEqual(set(self.board(allowed={11})), own)
        self.assertEqual(set(self.board(f"patient={self.patient}", allowed={11})), own)
        self.assertEqual(set(self.board(f"prescription={sibling['rx']}", allowed={11})), {sibling["id"]})
        self.assertEqual(self.board(f"prescription={foreign['rx']}", allowed={11}), {})
        self.assertEqual(self.by_visits([foreign], allowed={11}), {str(foreign["visit"]): []})
        for route, query in ((BOARD, f"patient={self.other}"), (ORDER, f"id={foreign['id']}")):
            with self.subTest(route), self.assertRaises(ValueError):
                self.read(route, query, allowed={11})

    def test_listing_select_count_does_not_grow_with_orders_patients_or_visits(self):
        shapes = ((1, 1, 1), (12, 1, 1), (12, 1, 12), (12, 12, 12))  # 指図・患者・訪問
        for revised in (False, True):
            measured = {}
            for shape in shapes:
                with self.subTest(revised=revised, shape=shape):
                    made = self.populate(*shape, revised=revised)
                    listed, grouped, measured[shape] = self.count_listing(made)
                    self.assertEqual(set(listed), {o["id"] for o in made})
                    self.assertEqual({row["order_id"] for rows in grouped.values() for row in rows}, set(listed))
                    self.assertEqual({(row["stale"], row["changed"]) for row in listed.values()},
                                     {(revised, revised)})
                    print(f"指図一覧 {'訂正後' if revised else '通常'} 指図{shape[0]} 患者{shape[1]} 訪問{shape[2]}: "
                          f"board {measured[shape][0]}件 by-visits {measured[shape][1]}件")
            self.assertEqual(len(set(measured.values())), 1, f"行数・患者数・訪問数で照会が増える: {measured}")

    def test_the_select_count_would_see_one_extra_query_per_row(self):
        made = self.populate(3, 1, 1, revised=False)
        *_, plain = self.count_listing(made)
        state = pharmacy_dispensing._state

        def per_row(*args):
            self.db.execute("SELECT 1").fetchone()
            return state(*args)

        with patch.object(pharmacy_dispensing, "_state", per_row):
            *_, noisy = self.count_listing(made)
        self.assertEqual(noisy, tuple(count + len(made) for count in plain))
