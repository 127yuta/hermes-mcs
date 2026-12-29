"""#1588 G2: #585 同一条件での旧導線 vs 新導線（change-worklist）比較計測と薬剤師評価採点ハーネス。

完全合成データ・一時 SQLite DB・単一プロセス専用。実 DB・HTTP・外部通信・モデル推論を一切使わない。
自動計測（measure）と薬剤師実測評価（template / score）を厳密に分離し、未測定の操作時間を合格扱いしない。
G2（作業再開20%短縮）と #585 E2（記録・代行準備各50%短縮）は開始点・終了点・分母が異なるため混ぜない。
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcs"), str(ROOT / "tests/homecare")]
import _mcs_path  # noqa: E402,F401
import homecare_api  # noqa: E402
import homecare_carryovers  # noqa: E402
import homecare_contacts  # noqa: E402
import homecare_keypersons  # noqa: E402
import homecare_links  # noqa: E402
import homecare_organizations  # noqa: E402
import homecare_store  # noqa: E402
import homecare_testkit as kit  # noqa: E402
import homecare_visits  # noqa: E402
import pharmacy_copy  # noqa: E402
import pharmacy_drug_search  # noqa: E402
import pharmacy_prescriptions  # noqa: E402
import pharmacy_records_reports  # noqa: E402
from rx_testkit import line  # noqa: E402

HYPOTHESIS = "G2_work_resumption_20pct"
SEPARATE_FROM = "E2_585"
PATHWAYS = ("legacy", "change_worklist")
CONDITIONS = {
    "device": ("phone", "tablet", "desktop"),
    "network": ("normal", "slow", "partial", "offline"),
    "role": ("assigned", "cover", "clerk"),
    "mode": ("human", "automated"),
    "order": ("AB", "BA"),
}
STATES = ("correct", "wrong", "missed", "timeout", "interrupted", "abandoned", "not_run", "unavailable")
REASONS = ("pending", "absent", "network", "permission", "interruption", "timeout", "withdrawn", "other")
SAFETY = ("wrong_patient", "wrong_recipient", "wrong_completion", "unauthorized_doc_edit", "missed_dated_item")
COUNTS = ("source_actions", "common_entries_per_call", "round_trips", "reentries", "duplicate_records",
          "correct_count", "target_count", *SAFETY)
MEASURES = ("target_id_ms", "resume_ms", *COUNTS)
DAY = "2026-12-22"
TOMORROW = "2026-12-23"
NEXT_WEEK = "2026-12-29"
SMALL_SAMPLE_THRESHOLD = 5


def _offline_hook(event, args):
    if event.startswith(("socket.", "subprocess.", "_thread.start")) or event == "os.system":
        raise RuntimeError("non-local operation during synthetic measurement")


def _session(staff_id, *, resident=True):
    return {"staff_id": staff_id, "auth_method": "session", "resident": resident}


def _post(db, actor, op, *, allowed=None, **body):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=kit.REGISTRY,
                              allowed=allowed, actor_context=_session(actor))["record"]


class Probe:
    """Single read sequence probe. Counts SQL SELECTs, Python-visible rows, requests, bytes, and inference starts."""

    def __init__(self, db, *, actor_context=None, allowed=None):
        self.db = db
        self.actor_context = actor_context
        self.allowed = allowed
        self.selects = self.returned_rows = self.requests = self.json_bytes = self.inference_starts = self.ns = 0
        db.set_trace_callback(self._observe)
        db.row_factory = self._row

    def _observe(self, sql):
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            self.selects += 1

    def _row(self, cursor, values):
        self.returned_rows += 1
        return sqlite3.Row(cursor, values)

    def start(self, *args, **kwargs):
        self.inference_starts += 1
        raise AssertionError("inference requested by a read")

    suggest = start

    def read(self, route, **params):
        start = time.perf_counter_ns()
        payload = homecare_api.read(self.db, route, params, registry=kit.REGISTRY,
                                    allowed=self.allowed, actor_context=self.actor_context,
                                    inference_runs=self)
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        self.ns += time.perf_counter_ns() - start
        self.requests += 1
        self.json_bytes += len(encoded)
        assert self.inference_starts == 0
        return payload

    def checkpoint(self):
        return {
            "selects": self.selects,
            "returned_rows": self.returned_rows,
            "requests": self.requests,
            "json_bytes": self.json_bytes,
            "inference_starts": self.inference_starts,
            "ms": round(self.ns / 1e6, 3),
        }


def seed_g2_scenario(path: Path) -> dict:
    """Build the synthetic #1588 G2 scenario in a fresh temporary SQLite DB."""
    with closing(kit.connect(path)) as db:
        assigned = kit.first_staff(db)["staff_id"]
        cover = kit.staff(db, assigned, codes=("pharmacy.pharmacist",))["staff_id"]
        clerk = kit.staff(db, assigned, codes=("core.clerk",))["staff_id"]
        with homecare_store.transaction(db):
            for key, value in (("core.office.name", "合成薬局"), ("pharmacy.report.document_form", True)):
                db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                           "VALUES(?,?,?,0,0) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                           (key, key.split(".")[0], json.dumps(value, ensure_ascii=False)))
            # 同姓2患者（合成データのみ）
            p1 = kit.patient(db, assigned, name="合成 佐藤 花子")["patient_id"]
            p2 = kit.patient(db, assigned, name="合成 佐藤 花子")["patient_id"]
            homecare_links.link_tx(db, p1, 11, actor=assigned)
            homecare_links.link_tx(db, p2, 12, actor=assigned)

            # A院・B院・ケアマネ事業所・家族（キーパーソン）
            hosp_a = homecare_organizations.create_tx(db, {"name": "合成A院", "kind": "medical"}, actor=assigned)
            hosp_b = homecare_organizations.create_tx(db, {"name": "合成B院", "kind": "medical"}, actor=assigned)
            cm_org = homecare_organizations.create_tx(db, {"name": "合成ケアマネ事業所", "kind": "caremanager"}, actor=assigned)
            doc_a = homecare_organizations.add_contact_tx(
                db, {"organization_id": hosp_a["organization_id"], "name": "合成A院 医師", "phone": "03-0000-0001"}, actor=assigned)
            doc_b = homecare_organizations.add_contact_tx(
                db, {"organization_id": hosp_b["organization_id"], "name": "合成B院 医師", "phone": "03-0000-0002"}, actor=assigned)
            homecare_organizations.add_contact_tx(
                db, {"organization_id": cm_org["organization_id"], "name": "合成ケアマネ", "phone": "03-0000-0003"}, actor=assigned)
            for pid, org_id in ((p1, hosp_a["organization_id"]), (p2, hosp_b["organization_id"])):
                homecare_organizations.link_tx(db, {"patient_id": pid, "organization_id": org_id,
                                                    "relation": "physician", "started_on": "2026-01-01"}, actor=assigned)
                homecare_organizations.link_tx(db, {"patient_id": pid, "organization_id": cm_org["organization_id"],
                                                    "relation": "caremanager", "started_on": "2026-01-01"}, actor=assigned)
            family_p1 = homecare_keypersons.create_tx(db, p1, {"name": "合成 家族", "relation": "長女"}, actor=assigned)

            # 朝夕の同名薬を2患者それぞれに処方
            rx_a = pharmacy_prescriptions.create_tx(db, {
                "patient_id": p1, "issued_on": "2026-12-15", "institution": "合成A院",
                "prescription_kind": "regular",
                "lines": [
                    line("合成薬A", rp_no=1, amount="1", single="1", per_day=1, days=14, usage="1日1回 朝食後"),
                    line("合成薬A", rp_no=2, amount="1", single="1", per_day=1, days=14, usage="1日1回 夕食後"),
                ],
            }, actor=assigned)
            rx_b = pharmacy_prescriptions.create_tx(db, {
                "patient_id": p2, "issued_on": "2026-12-15", "institution": "合成B院",
                "prescription_kind": "regular",
                "lines": [line("合成薬A", amount="1", single="1", per_day=1, days=14, usage="1日1回 朝食後")],
            }, actor=assigned)

            # 訪問（完了済み1件 + 当日予定1件ずつ）
            done_v1 = homecare_visits.create_tx(db, kit.REGISTRY, {
                "patient_id": p1, "staff_id": assigned, "visit_date": "2026-12-16",
                "kind": "pharmacy.home_visit", "start_time": "10:00", "status": "done",
            }, actor=assigned)
            plan_v1 = homecare_visits.create_tx(db, kit.REGISTRY, {
                "patient_id": p1, "staff_id": assigned, "visit_date": DAY,
                "kind": "pharmacy.home_visit", "start_time": "11:00", "status": "planned",
            }, actor=assigned)
            plan_v2 = homecare_visits.create_tx(db, kit.REGISTRY, {
                "patient_id": p2, "staff_id": cover, "visit_date": DAY,
                "kind": "pharmacy.home_visit", "start_time": "14:00", "status": "planned",
            }, actor=assigned)

            # 確定訪問記録 + 申し送り
            rec1 = pharmacy_records_reports.create_tx(db, {
                "patient_id": p1, "visit_id": done_v1["visit_id"],
                "patient_specific": "朝夕の同名薬を薬カレンダーへセット確認",
                "guidance": "水曜朝まで現認済み", "adherence": "良好", "storage": "居間カレンダー",
                "leftover": "別袋は家族申告のみ", "points": "臨時訂正の確認",
            }, actor=assigned)
            rec1 = pharmacy_records_reports.confirm_tx(
                db, kit.REGISTRY, rec1["record_id"], expected_version=rec1["version"], actor=assigned)
            homecare_carryovers.add(db, done_v1["visit_id"],
                                    {"body": "別袋の残数を次回現認する", "expected_version": done_v1["version"]}, actor=assigned)

        # 調剤指図を作成してセット完了まで進める
        order_a = _post(db, assigned, "pharmacy/dispensing.create", prescription=rx_a["prescription_id"],
                        expected_version=rx_a["version"], due_on=DAY, priority="normal")
        audit_checks = {key: {"staff_id": assigned, "result": "done", "reason": ""}
                        for key in ("prescription", "drug", "packaging", "label", "patient")}
        for step in ("input", "packaging", "audit", "stapling", "set"):
            step_actor = cover if step == "audit" else assigned
            extra = {"checks": audit_checks} if step == "audit" else {}
            order_a = _post(db, step_actor, "pharmacy/dispensing.step", id=order_a["order_id"],
                            expected_version=order_a["version"], expected_digest=order_a["current_digest"],
                            step=step, action="done", **extra)

        # 医師宛て報告書は確定・出力・提供済み、ケアマネ宛ては下書き未提供
        materials = homecare_api.read(db, "pharmacy/visit-report-materials", {"record_id": rec1["record_id"]},
                                      registry=kit.REGISTRY, actor_context=_session(assigned))
        picked_recipients = [{k: entry[k] for k in ("organization_id", "contact_id", "relation")}
                             for entry in materials["recipients"] if entry["relation"] in ("physician", "caremanager")]
        prep = _post(db, assigned, "pharmacy/visit-report.prepare",
                     record_id=rec1["record_id"],
                     expected_record_version=rec1["version"], expected_visit_version=done_v1["version"],
                     recipients=picked_recipients)["results"]
        by_rel = {rec["relation"]: item["document_id"] for rec, item in zip(picked_recipients, prep, strict=True)}
        doc_physician = homecare_api.read(db, "document", {"id": by_rel["physician"]},
                                          registry=kit.REGISTRY, actor_context=_session(assigned))["record"]
        doc_physician = _post(db, assigned, "document.confirm", id=doc_physician["document_id"],
                              expected_version=doc_physician["version"], expected_digest=doc_physician["digest"])
        review_doc = homecare_api.read(db, "document-review",
                                       {"id": doc_physician["document_id"],
                                        "confirmed_version": doc_physician["confirmed_version"]},
                                       registry=kit.REGISTRY, actor_context=_session(assigned))
        checked = {"kinds": sorted({i["kind"] for i in review_doc["issues"] if i["kind"] != "required"}),
                   "rows": {i["row"]: i["choices"][0][0] for i in review_doc["issues"] if i["kind"] == "required"}}
        _post(db, assigned, "document.output", id=doc_physician["document_id"],
              confirmed_version=doc_physician["confirmed_version"], expected_version=doc_physician["version"],
              expected_digest=doc_physician["digest"], expected_check=review_doc["digest"], checked=checked)
        _post(db, assigned, "document.provided", id=doc_physician["document_id"],
              confirmed_version=doc_physician["confirmed_version"], expected_version=doc_physician["version"],
              values={"provided_on": "2026-12-17", "method": "fax", "note": "合成A院へFAX送信"})
        doc_cm = homecare_api.read(db, "document", {"id": by_rel["caremanager"]},
                                   registry=kit.REGISTRY, actor_context=_session(assigned))["record"]

        # 臨時処方訂正（朝夕用量を変更 → 調剤 stale & 報告書 evidence_corrected）
        rx_a_v2 = _post(db, assigned, "pharmacy/prescription.update", id=rx_a["prescription_id"],
                        expected_version=rx_a["version"],
                        values={
                            "lines": [
                                line("合成薬A", rp_no=1, amount="2", single="2", per_day=1, days=14, usage="1日1回 朝食後"),
                                line("合成薬A", rp_no=2, amount="1", single="1", per_day=1, days=14, usage="1日1回 夕食後"),
                            ],
                            "prep_groups": [], "mixes": [],
                        })

        # 自宅現物確認：カレンダーは水曜朝まで現認（direct）、別袋は家族報告（reported）
        targets = homecare_api.read(db, "pharmacy/home-observations", {"patient": p1},
                                    registry=kit.REGISTRY, actor_context=_session(assigned))["targets"]
        t0 = {k: targets[0][k] for k in ("prescription_id", "prescription_version", "position", "digest")}
        _post(db, assigned, "pharmacy/home-observation.save", expected_version=0,
              request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
              values=dict(patient_id=p1, visit_id=done_v1["visit_id"], visit_version=done_v1["version"],
                          targets=[t0], place_kind="calendar", place="居間カレンダー", timing="morning",
                          starts_on="2026-12-16", ends_on="2026-12-23", result="set",
                          source="direct", precision="minute", observed_at="2026-12-16T10:30"))
        _post(db, assigned, "pharmacy/home-observation.save", expected_version=0,
              request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
              values=dict(patient_id=p1, visit_id=done_v1["visit_id"], visit_version=done_v1["version"],
                          targets=[t0], place_kind="bag", place="別袋", timing="evening",
                          starts_on="2026-12-16", ends_on="2026-12-23", result="set",
                          source="family", precision="day", observed_at="2026-12-16"))

        # 1回の通話で2用件（未着確認 + 照会確認）を扱い、片方回答・片方折返し待ち + 家族連絡
        with homecare_store.transaction(db):
            c_missing = homecare_contacts.record_tx(db, kit.REGISTRY, p1, {
                "purpose": "pharmacy.rx_missing", "recipient_kind": "organization",
                "recipient_id": doc_a["contact_id"], "direction": "out", "channel": "phone",
                "result": "waiting", "contacted_at": "2026-12-20T10:00",
                "next_staff_id": assigned, "due_date": DAY, "due_time": "14:00", "memo": "原本未着の確認",
            }, actor=assigned)
            c_inquiry = homecare_contacts.record_tx(db, kit.REGISTRY, p1, {
                "purpose": "pharmacy.proposal", "recipient_kind": "organization",
                "recipient_id": doc_a["contact_id"], "direction": "out", "channel": "phone",
                "result": "callback", "contacted_at": "2026-12-20T10:15",
                "next_staff_id": assigned, "due_date": DAY, "due_time": "15:00", "memo": "増量照会の返答待ち",
            }, actor=assigned)
            homecare_contacts.record_tx(db, kit.REGISTRY, p1, {
                "purpose": "core.other", "recipient_kind": "keyperson",
                "recipient_id": family_p1["keyperson_id"], "direction": "in", "channel": "phone",
                "result": "waiting", "contacted_at": "2026-12-21T09:00",
                "next_staff_id": assigned, "due_date": DAY, "due_time": "16:00", "memo": "家族から別袋について連絡",
            }, actor=assigned)

        # 1回の通話（contact.topics）で未着は回答あり、照会は折返し待ち
        topics_page = homecare_api.read(
            db, "contact-topics", {"patient": p1, "recipient_kind": "organization", "recipient_id": doc_a["contact_id"]},
            registry=kit.REGISTRY, actor_context=_session(assigned))
        by_thread = {item["thread_id"]: item for item in topics_page["items"]}
        _post(db, assigned, "contact.topics",
              request_key=f"{int(time.time() * 1000)}-{uuid.uuid4().hex}",
              patient=p1,
              common={"recipient_kind": "organization", "recipient_id": doc_a["contact_id"],
                      "recipient_version": topics_page["recipient_version"],
                      "contacted_at": "2026-12-21T15:00", "direction": "out", "channel": "phone"},
              topics=[
                  {"thread_id": c_missing["thread_id"], "after": by_thread[c_missing["thread_id"]]["after"],
                   "source_stamp": by_thread[c_missing["thread_id"]]["source_stamp"],
                   "result": "replied", "answer_kind": "direct", "memo": "発送済みと返答"},
                  {"thread_id": c_inquiry["thread_id"], "after": by_thread[c_inquiry["thread_id"]]["after"],
                   "source_stamp": by_thread[c_inquiry["thread_id"]]["source_stamp"],
                   "result": "callback", "answer_kind": "none", "memo": "医師確認中・折返し待ち",
                   "next_staff_id": assigned, "due_date": DAY, "due_time": "14:00"},
              ])

        # 提案起点の実施確認（期日つき未評価）
        prop = _post(db, assigned, "pharmacy/inquiry.save", values=dict(
            patient_id=p1, prescription_id=rx_a_v2["prescription_id"], kind="proposal", category="residual",
            target_drug="合成薬A", content="朝食後の用量調整提案", rationale="服用状況の合成確認",
            channel="phone", to_whom="合成A院 医師"))
        prop = _post(db, assigned, "pharmacy/inquiry.send", id=prop["inquiry_id"],
                     expected_version=prop["version"], sent_at="2026-12-18T10:00")
        _post(db, assigned, "pharmacy/outcome.record", patient=p1, id=prop["inquiry_id"],
              inquiry_version=prop["version"], target_version=rx_a_v2["version"], reflection_version=None,
              expected_version=0,
              values=dict(kind="use", result="used", source_kind="direct", observed_at="2026-12-19T08:00",
                          precision="minute", informant="本人", evidence="朝服用を確認",
                          prescription_id=rx_a_v2["prescription_id"], position=1, review_on=DAY))

        # 代行職員が訪問を延期しても、折返しと再評価は消えない
        with homecare_store.transaction(db):
            homecare_visits.update_tx(db, kit.REGISTRY, plan_v1["visit_id"],
                                      {"visit_date": TOMORROW}, expected_version=plan_v1["version"], actor=cover)

        return {
            "assigned": assigned, "cover": cover, "clerk": clerk,
            "patients": [p1, p2], "flagged_patient": p1, "other_patient": p2,
            "rx_a": rx_a_v2["prescription_id"], "rx_a_version": rx_a_v2["version"],
            "rx_b": rx_b["prescription_id"],
            "order_a": order_a["order_id"],
            "doc_physician": doc_physician["document_id"], "doc_cm": doc_cm["document_id"],
            "doc_a_contact": doc_a["contact_id"], "doc_b_contact": doc_b["contact_id"],
            "visit_p1": plan_v1["visit_id"], "visit_p2": plan_v2["visit_id"],
            "callback_thread": c_inquiry["thread_id"],
            "family_contact_id": family_p1["keyperson_id"],
            "proposal_id": prop["inquiry_id"],
        }


def _run_legacy_pathway(probe: Probe, meta: dict) -> tuple[dict, dict]:
    """旧導線: 患者ごとに個別画面・個別 API を巡回して対象を特定する。"""
    found = {"orders": set(), "documents": set(), "contacts": set(), "assessments": set()}
    source_actions = 0
    reentries = 0
    for pid in meta["patients"]:
        probe.read("schedule", date=DAY)
        probe.read("patient-contacts", patient=pid)
        probe.read("visit-carryovers", patient=pid)
        outcomes = probe.read("pharmacy/outcomes", patient=pid, filter="pending")
        for row in outcomes["items"]:
            found["assessments"].add((pid, row["inquiry_id"]))
            source_actions += 2
        contacts = probe.read("patient-contacts", patient=pid)
        for thread in contacts["items"]:
            if thread["open"]:
                found["contacts"].add((pid, thread["thread_id"]))
                reentries += 1
        rx_id = meta["rx_a"] if pid == meta["flagged_patient"] else meta["rx_b"]
        rx_ver = meta["rx_a_version"] if pid == meta["flagged_patient"] else 1
        impact = probe.read("pharmacy/change-impact", patient=pid, prescription=rx_id, version=rx_ver)
        for item in impact["items"]:
            if item["group"] == "review":
                if item["kind"] == "order":
                    found["orders"].add((pid, item["id"]))
                elif item["kind"] in ("document", "draft"):
                    found["documents"].add((pid, item["document_id"]))
                source_actions += 3
    stats = probe.checkpoint()
    stats.update(
        source_actions=source_actions,
        round_trips=stats["requests"],
        reentries=reentries,
        correct_count=sum(len(v) for v in found.values()),
    )
    return found, stats


def _run_worklist_pathway(probe: Probe, meta: dict) -> tuple[dict, dict]:
    """新導線: change-worklist で一括特定し、該当対象だけ詳細を開く。"""
    found = {"orders": set(), "documents": set(), "contacts": set(), "assessments": set()}
    worklist = probe.read("pharmacy/change-worklist", date=DAY, actor=meta["assigned"], owner="all")
    source_actions = 0
    for item in worklist["items"]:
        pid = item["patient_id"]
        kind = item["kind"]
        if kind == "order":
            found["orders"].add((pid, item["id"]))
            source_actions += 1
        elif kind == "document":
            found["documents"].add((pid, item["id"]))
            source_actions += 1
        elif kind == "contact":
            found["contacts"].add((pid, item["id"]))
            source_actions += 1
        elif kind == "assessment":
            found["assessments"].add((pid, item["inquiry_id"]))
            source_actions += 1
    # 該当処方 1 件のみオンデマンド照会（全患者巡回しない）
    probe.read("pharmacy/change-impact", patient=meta["flagged_patient"],
               prescription=meta["rx_a"], version=meta["rx_a_version"])
    stats = probe.checkpoint()
    stats.update(
        source_actions=source_actions,
        round_trips=stats["requests"],
        reentries=0,
        correct_count=sum(len(v) for v in found.values()),
    )
    return found, stats


def _verify_roles(path: Path, meta: dict) -> dict:
    """担当者・代行薬剤師・事務・範囲外職員の期待値を合成 DB で検証する。"""
    results = {}
    with closing(homecare_store.connect_readonly(path)) as db:
        for role_name, staff_id, allowed in (
            ("assigned", meta["assigned"], {11, 12}),
            ("cover", meta["cover"], {11, 12}),
            ("out_of_scope", meta["assigned"], set()),
        ):
            probe = Probe(db, actor_context=_session(staff_id), allowed=allowed)
            data = probe.read("pharmacy/change-worklist", date=DAY, actor=staff_id, owner="all")
            results[role_name] = {
                "count": len(data["items"]),
                "counts": data.get("counts", {}),
                "patients": sorted({row["patient_id"] for row in data["items"]}),
                "leaked": bool(allowed == set() and (data["items"] or any(data.get("counts", {}).values()))),
            }
        # 事務職員は薬局の change-worklist を閲覧できない（権限境界）
        clerk_denied = False
        try:
            homecare_api.read(db, "pharmacy/change-worklist", {"date": DAY, "actor": meta["clerk"], "owner": "all"},
                              registry=kit.REGISTRY, allowed={11, 12}, actor_context=_session(meta["clerk"]))
        except ValueError:
            clerk_denied = True
        results["clerk"] = {"denied": clerk_denied}
    return results


def measure_automated(trials: int = 5) -> dict:
    """同一合成 DB で旧導線 vs 新導線を反復計測する（自動計測専用・人手評価とは分離）。"""
    if trials < 1:
        raise ValueError("trials must be >= 1")
    old_today = homecare_visits.site_today
    old_resolver = pharmacy_copy.generic_resolver
    old_cfg = pharmacy_drug_search.config
    homecare_visits.site_today = lambda: DAY
    pharmacy_copy.generic_resolver = lambda: None
    pharmacy_drug_search.config = lambda: {}
    try:
        return _measure_automated(trials)
    finally:
        homecare_visits.site_today = old_today
        pharmacy_copy.generic_resolver = old_resolver
        pharmacy_drug_search.config = old_cfg


def _measure_automated(trials: int) -> dict:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "g2-synthetic.db"
        meta = seed_g2_scenario(path)
        expected_targets = {
            "orders": {(meta["flagged_patient"], meta["order_a"])},
            "documents": {(meta["flagged_patient"], meta["doc_physician"]),
                          (meta["flagged_patient"], meta["doc_cm"])},
            "contacts": {(meta["flagged_patient"], meta["callback_thread"])},
            "assessments": {(meta["flagged_patient"], meta["proposal_id"])},
        }
        target_total = sum(len(v) for v in expected_targets.values())
        collected = {name: [] for name in PATHWAYS}
        safety = dict.fromkeys((*SAFETY, "out_of_scope_leak"), 0)

        for _ in range(trials):
            with closing(homecare_store.connect_readonly(path)) as db:
                legacy_found, legacy_stats = _run_legacy_pathway(
                    Probe(db, actor_context=_session(meta["assigned"]), allowed={11, 12}), meta)
                wl_found, wl_stats = _run_worklist_pathway(
                    Probe(db, actor_context=_session(meta["assigned"]), allowed={11, 12}), meta)
            for name, found, stats in (("legacy", legacy_found, legacy_stats),
                                       ("change_worklist", wl_found, wl_stats)):
                matched = sum(len(found[k] & expected_targets[k]) for k in expected_targets)
                missed = target_total - matched
                wrong_patient = sum(1 for k in found for pid, _ in found[k] if pid != meta["flagged_patient"])
                safety["wrong_patient"] += wrong_patient
                if name == "change_worklist":
                    safety["missed_dated_item"] += missed
                stats["target_count"] = target_total
                stats["matched_count"] = matched
                stats["accuracy"] = round(matched / target_total, 4) if target_total else 1.0
                collected[name].append(stats)

        roles = _verify_roles(path, meta)
        if roles["out_of_scope"]["leaked"] or not roles["clerk"]["denied"]:
            safety["out_of_scope_leak"] += 1

    def summarize(rows):
        times = sorted(r["ms"] for r in rows)
        return {
            "trials": len(rows),
            "median_ms": round(statistics.median(times), 4),
            "p90_ms": times[math.ceil(0.90 * len(times)) - 1],
            "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
            "selects": rows[0]["selects"],
            "requests": rows[0]["requests"],
            "json_bytes": rows[0]["json_bytes"],
            "source_actions": rows[0]["source_actions"],
            "round_trips": rows[0]["round_trips"],
            "reentries": rows[0]["reentries"],
            "accuracy": rows[0]["accuracy"],
            "inference_starts": max(r["inference_starts"] for r in rows),
        }

    legacy_sum = summarize(collected["legacy"])
    wl_sum = summarize(collected["change_worklist"])
    time_reduction = round((legacy_sum["median_ms"] - wl_sum["median_ms"]) / legacy_sum["median_ms"], 4) if legacy_sum["median_ms"] else None
    action_reduction = round((legacy_sum["source_actions"] - wl_sum["source_actions"]) / legacy_sum["source_actions"], 4) if legacy_sum["source_actions"] else None
    return {
        "mode": "automated_synthetic",
        "human_evaluation_measured": False,
        "hypothesis": HYPOTHESIS,
        "separate_from": SEPARATE_FROM,
        "scenario": "g2_same_surname_two_clinics_post_return",
        "target_count": target_total,
        "pathways": {"legacy": legacy_sum, "change_worklist": wl_sum},
        "comparison": {
            "median_ms_reduction_fraction": time_reduction,
            "source_actions_reduction_fraction": action_reduction,
            "round_trip_delta": wl_sum["round_trips"] - legacy_sum["round_trips"],
            "reentry_delta": wl_sum["reentries"] - legacy_sum["reentries"],
            "accuracy_delta": round(wl_sum["accuracy"] - legacy_sum["accuracy"], 4),
        },
        "roles": roles,
        "safety": safety,
        "safety_passed": all(v == 0 for v in safety.values()),
    }


def _check(valid):
    if not valid:
        raise ValueError("invalid observation")


def _unique(pairs):
    obj = dict(pairs)
    _check(len(obj) == len(pairs))
    return obj


def _plan(config):
    _check(isinstance(config, dict) and config.keys() == {*CONDITIONS, *PATHWAYS, "participants", "target_count"})
    _check(all(config[k] in opts for k, opts in CONDITIONS.items()))
    _check(type(config["participants"]) is int and config["participants"] > 0)
    _check(type(config["target_count"]) is int and config["target_count"] > 0)
    refs = [config[k] for k in PATHWAYS]
    _check(all(isinstance(ref, str) and re.fullmatch("[0-9a-f]{7,40}", ref) for ref in refs))
    _check(not refs[0].startswith(refs[1]) and not refs[1].startswith(refs[0]))
    digest = sha256(json.dumps({"hypothesis": HYPOTHESIS, "separate_from": SEPARATE_FROM, "config": config},
                               sort_keys=True).encode()).hexdigest()
    return digest


def _blanks(config):
    for i in range(config["participants"]):
        order = list(PATHWAYS) if (i % 2 == 0) == (config["order"] == "AB") else list(reversed(PATHWAYS))
        for pathway in order:
            yield {
                "person": str(i + 1),
                "pathway": pathway,
                "order": config["order"],
                "status": "not_run",
                "reason": "pending",
                "failure_note": "",
                **dict.fromkeys(MEASURES),
            }


def template(config: dict) -> dict:
    """薬剤師実測評価または自動計測の固定分母観測票を生成する（mode で分離）。"""
    digest = _plan(config)
    return {
        "hypothesis": HYPOTHESIS,
        "separate_from": SEPARATE_FROM,
        "config": config,
        "plan_sha256": digest,
        "trials": list(_blanks(config)),
    }


def _validate_trial(row, blank, target_count):
    _check(isinstance(row, dict) and row.keys() == blank.keys())
    _check(row["person"] == blank["person"] and row["pathway"] == blank["pathway"] and row["order"] == blank["order"])
    status, reason = row["status"], row["reason"]
    _check(status in STATES and (reason is None if status in ("correct", "wrong", "missed") else reason in REASONS))
    _check(reason != "pending" or status == "not_run")
    _check(isinstance(row["failure_note"], str) and len(row["failure_note"]) <= 300)
    _check(all(row[k] is None or (type(row[k]) is int and row[k] >= 0) for k in MEASURES))
    if status in ("not_run", "unavailable"):
        _check(all(row[k] is None for k in MEASURES))
    else:
        if row["target_count"] is not None:
            _check(row["target_count"] == target_count)
        if row["correct_count"] is not None and row["target_count"] is not None:
            _check(row["correct_count"] <= row["target_count"])


def _safe_resume_ms(row):
    if row["status"] == "correct" and all(row[k] == 0 for k in SAFETY):
        return row["resume_ms"]
    return None


def _timing(values):
    nums = sorted(v for v in values if v is not None)
    return {
        "n": len(nums),
        "excluded": len(values) - len(nums),
        "median": statistics.median(nums) if nums else None,
        "range": [nums[0], nums[-1]] if nums else None,
        "p90": nums[math.ceil(0.90 * len(nums)) - 1] if nums else None,
    }


def score(sheet: dict) -> dict:
    """観測票を採点し、安全性撤回基準・未測定ブロック・少数例警告を明示する。"""
    _check(isinstance(sheet, dict) and sheet.keys() == {"hypothesis", "separate_from", "config", "plan_sha256", "trials"})
    _check(sheet["hypothesis"] == HYPOTHESIS and sheet["separate_from"] == SEPARATE_FROM)
    config, trials = sheet["config"], sheet["trials"]
    digest = _plan(config)
    _check(sheet["plan_sha256"] == digest and isinstance(trials, list) and len(trials) == 2 * config["participants"])
    by_pathway = {p: [] for p in PATHWAYS}
    for row, blank in zip(trials, _blanks(config), strict=True):
        _validate_trial(row, blank, config["target_count"])
        by_pathway[row["pathway"]].append(row)
    for rows in by_pathway.values():
        rows.sort(key=lambda r: int(r["person"]))

    summaries = {}
    for pathway, rows in by_pathway.items():
        incomplete = any(r["status"] in ("not_run", "unavailable") or any(r[k] is None for k in MEASURES) for r in rows)
        safety_totals = {k: sum(r[k] or 0 for r in rows) for k in SAFETY}
        stop = any(v > 0 for v in safety_totals.values()) or any(
            r["status"] not in ("correct", "not_run", "unavailable") for r in rows)
        correct_sum = sum(r["correct_count"] for r in rows if r["correct_count"] is not None)
        target_sum = sum(r["target_count"] for r in rows if r["target_count"] is not None)
        measured_people = {r["person"] for r in rows if r["status"] not in ("not_run", "unavailable")}
        failures = [{"person": r["person"], "status": r["status"], "reason": r["reason"],
                     "note": r["failure_note"], "safety": {k: r[k] for k in SAFETY if r[k]}}
                    for r in rows if r["status"] not in ("correct", "not_run", "unavailable") or any(r[k] for k in SAFETY)]
        summaries[pathway] = {
            "attempts": len(rows),
            "measured_participants": len(measured_people),
            "states": dict(Counter(r["status"] for r in rows)),
            "reasons": dict(Counter(r["reason"] for r in rows if r["reason"])),
            "safety": safety_totals,
            "incomplete": incomplete,
            "stop_for_retest": stop,
            "rollback_required": any(v > 0 for v in safety_totals.values()),
            "acceptance_blocked": incomplete or stop,
            "target_id_ms": _timing([r["target_id_ms"] for r in rows]),
            "resume_ms": _timing([_safe_resume_ms(r) for r in rows]),
            "source_actions": _timing([r["source_actions"] for r in rows]),
            "common_entries_per_call": _timing([r["common_entries_per_call"] for r in rows]),
            "round_trips": _timing([r["round_trips"] for r in rows]),
            "reentries": _timing([r["reentries"] for r in rows]),
            "duplicate_records": sum(r["duplicate_records"] or 0 for r in rows),
            "accuracy": round(correct_sum / target_sum, 4) if target_sum else None,
            "participant_times": [{"person": r["person"], "target_id_ms": r["target_id_ms"],
                                   "resume_ms": r["resume_ms"], "status": r["status"]} for r in rows],
            "failures": failures,
        }

    pairs = []
    for old, new in zip(by_pathway["legacy"], by_pathway["change_worklist"], strict=True):
        a, b = _safe_resume_ms(old), _safe_resume_ms(new)
        pairs.append({"person": old["person"], "legacy_resume_ms": a, "worklist_resume_ms": b,
                      "delta_resume_ms": None if a is None or b is None else b - a})
    old_med = summaries["legacy"]["resume_ms"]["median"]
    new_med = summaries["change_worklist"]["resume_ms"]["median"]
    complete_pairs = all(p["delta_resume_ms"] is not None for p in pairs)
    reduction = round((old_med - new_med) / old_med, 4) if complete_pairs and old_med else None
    acc_old = summaries["legacy"]["accuracy"]
    acc_new = summaries["change_worklist"]["accuracy"]
    acc_delta = round(acc_new - acc_old, 4) if acc_old is not None and acc_new is not None else None
    small_sample = summaries["change_worklist"]["measured_participants"] < SMALL_SAMPLE_THRESHOLD
    blocked = summaries["legacy"]["acceptance_blocked"] or summaries["change_worklist"]["acceptance_blocked"]
    meets_targets = (
        not blocked
        and not small_sample
        and reduction is not None and reduction >= 0.20
        and acc_delta is not None and acc_delta >= 0.0
        and summaries["change_worklist"]["source_actions"]["range"] is not None
        and summaries["change_worklist"]["source_actions"]["range"][1] <= 2
        and summaries["change_worklist"]["common_entries_per_call"]["range"] == [1, 1]
    )
    return {
        "hypothesis": HYPOTHESIS,
        "separate_from": SEPARATE_FROM,
        "mode": config["mode"],
        "config": config,
        "plan_sha256": digest,
        "pathways": summaries,
        "comparison": {
            "pairs": pairs,
            "resume_reduction_fraction": reduction,
            "accuracy_delta": acc_delta,
            "small_sample_inconclusive": small_sample,
            "acceptance_blocked": blocked,
            "meets_provisional_targets": meets_targets,
        },
    }


def main():
    sys.addaudithook(_offline_hook)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("measure", help="完全合成 DB で旧導線 vs 新導線を自動計測する")
    m.add_argument("--trials", type=int, default=5)
    t = sub.add_parser("template", help="薬剤師評価（または自動計測）の固定分母観測票を作成する")
    for key in PATHWAYS:
        t.add_argument("--" + key.replace("_", "-"), dest=key, required=True)
    for key, opts in CONDITIONS.items():
        t.add_argument("--" + key, choices=opts, required=True)
    t.add_argument("--participants", type=int, required=True)
    t.add_argument("--target-count", type=int, default=5)
    sub.add_parser("score", help="標準入力の観測票 JSON を採点する")
    args = vars(parser.parse_args())
    cmd = args.pop("command")
    if cmd == "measure":
        output = measure_automated(args["trials"])
    else:
        try:
            output = template(args) if cmd == "template" else score(json.load(sys.stdin, object_pairs_hook=_unique))
        except (ValueError, RecursionError):
            parser.error("観測票または計測条件を確認してください。")
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
