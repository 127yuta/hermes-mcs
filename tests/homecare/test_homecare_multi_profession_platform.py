"""Multi-profession homecare platform proof: synthetic nursing and caremanager with and without pharmacy.

Proves that the core platform operates completely neutrally with zero pharmacy dependency when pharmacy is
not enabled, and coexists cleanly when pharmacy is enabled alongside synthetic second and third occupations
(``nursing`` and ``caremanager``) across inference contracts, dated visit-limit rules, audit field/kind labels,
contributed output reports, permission/qualification matrix, visit kinds, report words and the neutrality gate.
"""
from __future__ import annotations

from contextlib import closing
import importlib.util
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_history
import homecare_inference_contract as inference_contract
import homecare_links as links
import homecare_modules
import homecare_output_chain
import homecare_outputs
import homecare_records as records
import homecare_registry
from homecare_report_contract import Report
import homecare_schema_contract as schema_contract
import homecare_settings
import homecare_store
import homecare_visit_limits as visit_limits
from mcs_util import payload_hash
import pharmacy_module
import pharmacy_visit_limits

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-06-15"
NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}

NURSING_CORPUS_HASH = payload_hash("synthetic-nursing-corpus-v1")
CAREMANAGER_CORPUS_HASH = payload_hash("synthetic-caremanager-corpus-v1")

NURSING_SQL = """
CREATE TABLE nursing_observations (
  observation_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  vital_summary TEXT NOT NULL DEFAULT '' CHECK (length(vital_summary) <= 200),
  wound_stage TEXT NOT NULL DEFAULT '' CHECK (length(wound_stage) <= 40),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX nursing_observations_patient ON nursing_observations(patient_id);
"""

CAREMANAGER_SQL = """
CREATE TABLE caremanager_plans (
  plan_id INTEGER PRIMARY KEY,
  patient_id INTEGER NOT NULL REFERENCES patients(patient_id),
  care_plan_cycle TEXT NOT NULL DEFAULT '' CHECK (length(care_plan_cycle) <= 40),
  service_provider TEXT NOT NULL DEFAULT '' CHECK (length(service_provider) <= 120),
  version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX caremanager_plans_patient ON caremanager_plans(patient_id);
"""


def _migration_dir(tmp_path: Path, name: str, sql: str) -> Path:
    folder = tmp_path / f"{name}_migrations"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"0001_{name}.sql").write_text(sql, encoding="utf-8")
    return folder


def _clean_date_scope(scope):
    if not isinstance(scope, dict) or set(scope) != {"date"} or not records.calendar_date(scope.get("date")):
        raise records.InvalidFields(["scope"])
    return {"date": scope["date"]}


def _validate_nursing_report(report):
    return type(report["coverage_rate"]) in (int, float) and 0 <= report["coverage_rate"] <= 1


def _check_nursing_level(report, level):
    minimum = level.get("minimum_coverage")
    return type(minimum) in (int, float) and 0 <= minimum <= 1 and report["coverage_rate"] >= minimum


def build_nursing_module(tmp_path: Path) -> homecare_modules.Module:
    purpose = inference_contract.Purpose(
        label="訪問看護サマリー",
        setting="nursing.inference.visit_summary",
        fields={"vital_text": str},
        subject=lambda row: row["patient_id"],
        collect=lambda db, req: ({"vital_text": "合成バイタル"}, {"v": 1}),
        prompt="バイタル所見を整理する。",
        schema={"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]},
        max_tokens=64,
        max_chars=200,
        version=1,
        accept=lambda data, answer: answer,
    )

    def nursing_rows(db, registry, scope, *, actor, allowed):
        allowed_ids = homecare_outputs.scoped_patients(db, scope, actor=actor, allowed=allowed)
        out = []
        for row in db.execute("SELECT patient_id, name FROM patients ORDER BY patient_id"):
            if allowed_ids is not None and row["patient_id"] not in allowed_ids:
                continue
            out.append({"standard": [row["name"], scope["date"], "訪問看護記録"]})
        return out

    def write_obs(db, body, op, ctx):
        actor = body.get("actor")
        records.require_actor(db, actor)
        pid = body["patient_id"]
        now = time.time()
        with homecare_store.transaction(db):
            obs_id = db.execute(
                "INSERT INTO nursing_observations(patient_id, vital_summary, wound_stage, created_at, updated_at)"
                " VALUES(?,?,?,?,?)",
                (pid, body["vital_summary"], body["wound_stage"], now, now),
            ).lastrowid
            homecare_store.audit(
                db, actor, "nursing.observation.create", obs_id,
                {"vital_summary": "", "wound_stage": ""},
                {"vital_summary": body["vital_summary"], "wound_stage": body["wound_stage"]},
            )
        return {"observation_id": obs_id}

    def api_read(db, route, params, **context):
        if route == "observations":
            rows = [dict(r) for r in db.execute("SELECT * FROM nursing_observations ORDER BY observation_id")]
            return {"items": rows}
        raise ValueError("bad_request")

    def api_write(db, op, body, *, actor, registry, staff_id, allowed, care_events):
        if op == "observation.create":
            return write_obs(db, {**body, "actor": actor}, op, None)
        raise ValueError("bad_request")

    api = SimpleNamespace(
        read=api_read,
        write=api_write,
        READS={"observations": homecare_registry.read(api_read, subject="office")},
        WRITES={
            "observation.create": homecare_registry.write(write_obs, level="clinical_draft"),
            "observation.confirm": homecare_registry.write(write_obs, level="clinical_confirm"),
        },
        INFERENCES={"nursing.visit_summary": purpose},
        REPORTS={
            "nursing.monthly_records": Report(
                label="訪問看護一覧",
                formats=("print", "csv"),
                fieldsets={"standard": ("患者", "日付", "種別")},
                clean_scope=_clean_date_scope,
                rows=nursing_rows,
            ),
        },
    )

    rules = (
        visit_limits.Rule("weekly_days", "week", 3, group="nursing.care", count_unit="days", source="合成基準"),
        visit_limits.Rule("weekly_days", "week", 4, group="nursing.care", since="2026-06-01",
                          count_unit="days", source="合成改定"),
        visit_limits.Rule("weekly_days_exception", "week", 7, exception=True, group="nursing.care",
                          count_unit="days", source="合成特例"),
        visit_limits.Rule("monthly_visits", "month", 12, group="nursing.care", count_unit="visits", source="合成回数"),
    )

    return homecare_modules.Module(
        "nursing", "訪問看護",
        migrations=_migration_dir(tmp_path, "nursing", NURSING_SQL),
        shared_qualifications=("core.nurse",),
        roles={"nursing.primary_nurse": homecare_modules.Role("担当看護師", ("core.nurse",))},
        visit_kinds={"nursing.home_visit": "訪問看護（定期）", "nursing.emergency": "緊急訪問看護"},
        urgent_kinds=("nursing.emergency",),
        regular_kinds=("nursing.home_visit",),
        done_requires={"nursing.home_visit": ("core.nurse",), "nursing.emergency": ("core.nurse",)},
        report_words=("訪看", "看護師", "バイタル"),
        outputs={"nursing.monthly_records": "訪問看護一覧"},
        tables={"nursing_observations": schema_contract.Table(
            schema_contract.MUTABLE_ROOT, audit="audited as nursing.observation.*")},
        settings={
            "nursing.inference.visit_summary": {
                "label": "訪問看護サマリー下書き", "type": "bool", "default": False,
                "admin_only": True, "implemented": True,
            },
        },
        audit_kinds={"nursing.observation.create": "看護観察の登録"},
        audit_nouns={"nursing": "訪問看護の記録"},
        audit_field_labels={"vital_summary": "バイタル概要", "wound_stage": "創部ステージ"},
        inference_contracts={
            "nursing.visit_summary": inference_contract.InferenceContract(
                corpus=("synthetic_nursing_cases.json", NURSING_CORPUS_HASH),
                extra_fields=frozenset({"coverage_rate"}),
                validate_report=_validate_nursing_report,
                check_level=_check_nursing_level,
            ),
        },
        visit_limit_rules=rules,
        api=api,
    )


def build_caremanager_module(tmp_path: Path) -> homecare_modules.Module:
    purpose = inference_contract.Purpose(
        label="ケアプラン要点整理",
        setting="caremanager.inference.plan_draft",
        fields={"goal_text": str},
        subject=lambda row: row["patient_id"],
        collect=lambda db, req: ({"goal_text": "合成目標"}, {"v": 1}),
        prompt="ケアプランの要点を整理する。",
        schema={"type": "object", "properties": {"goal": {"type": "string"}}, "required": ["goal"]},
        max_tokens=64,
        max_chars=200,
        version=1,
        accept=lambda data, answer: answer,
    )

    def cm_rows(db, registry, scope, *, actor, allowed):
        allowed_ids = homecare_outputs.scoped_patients(db, scope, actor=actor, allowed=allowed)
        out = []
        for row in db.execute("SELECT patient_id, name FROM patients ORDER BY patient_id"):
            if allowed_ids is not None and row["patient_id"] not in allowed_ids:
                continue
            out.append({"standard": [row["name"], scope["date"], "モニタリング"]})
        return out

    def write_plan(db, body, op, ctx):
        actor = body.get("actor")
        records.require_actor(db, actor)
        pid = body["patient_id"]
        now = time.time()
        with homecare_store.transaction(db):
            plan_id = db.execute(
                "INSERT INTO caremanager_plans(patient_id, care_plan_cycle, service_provider, created_at, updated_at)"
                " VALUES(?,?,?,?,?)",
                (pid, body["care_plan_cycle"], body["service_provider"], now, now),
            ).lastrowid
            homecare_store.audit(
                db, actor, "caremanager.plan.create", plan_id,
                {"care_plan_cycle": "", "service_provider": ""},
                {"care_plan_cycle": body["care_plan_cycle"], "service_provider": body["service_provider"]},
            )
        return {"plan_id": plan_id}

    def api_read(db, route, params, **context):
        if route == "plans":
            return {"items": [dict(r) for r in db.execute("SELECT * FROM caremanager_plans ORDER BY plan_id")]}
        raise ValueError("bad_request")

    def api_write(db, op, body, *, actor, registry, staff_id, allowed, care_events):
        if op == "plan.create":
            return write_plan(db, {**body, "actor": actor}, op, None)
        raise ValueError("bad_request")

    api = SimpleNamespace(
        read=api_read,
        write=api_write,
        READS={"plans": homecare_registry.read(api_read, subject="office")},
        WRITES={"plan.create": homecare_registry.write(write_plan, level="nonclinical_write")},
        INFERENCES={"caremanager.plan_draft": purpose},
        REPORTS={
            "caremanager.monitoring_list": Report(
                label="モニタリング一覧",
                formats=("print", "csv"),
                fieldsets={"standard": ("患者", "日付", "区分")},
                clean_scope=_clean_date_scope,
                rows=cm_rows,
            ),
        },
    )

    rules = (
        visit_limits.Rule("monthly_monitoring", "month", 1, group="caremanager.monitoring", source="合成基準"),
        visit_limits.Rule("monthly_monitoring", "month", 2, group="caremanager.monitoring",
                          since="2026-07-01", source="合成改定"),
    )

    return homecare_modules.Module(
        "caremanager", "居宅介護支援",
        migrations=_migration_dir(tmp_path, "caremanager", CAREMANAGER_SQL),
        qualifications={"caremanager.specialist": "介護支援専門員"},
        roles={"caremanager.primary": homecare_modules.Role("担当ケアマネ", ("caremanager.specialist",))},
        visit_kinds={"caremanager.monitoring": "モニタリング訪問", "caremanager.assessment": "アセスメント訪問"},
        regular_kinds=("caremanager.monitoring",),
        done_requires={
            "caremanager.monitoring": ("caremanager.specialist",),
            "caremanager.assessment": ("caremanager.specialist",),
        },
        report_words=("ケアマネ", "モニタリング", "居宅"),
        outputs={"caremanager.monitoring_list": "モニタリング一覧"},
        tables={"caremanager_plans": schema_contract.Table(
            schema_contract.MUTABLE_ROOT, audit="audited as caremanager.plan.*")},
        settings={
            "caremanager.inference.plan_draft": {
                "label": "ケアプラン要点整理", "type": "bool", "default": False,
                "admin_only": True, "implemented": True,
            },
        },
        audit_kinds={"caremanager.plan.create": "ケアプランの登録"},
        audit_nouns={"caremanager": "居宅介護支援の記録"},
        audit_field_labels={"care_plan_cycle": "ケアプラン周期", "service_provider": "サービス事業所"},
        inference_contracts={
            "caremanager.plan_draft": inference_contract.InferenceContract(
                corpus=("synthetic_caremanager_cases.json", CAREMANAGER_CORPUS_HASH),
            ),
        },
        visit_limit_rules=rules,
        api=api,
    )


def _install_inference_report(root: Path, code: str, report: dict) -> None:
    folder = root / "data/homecare_inference"
    (folder / "receipts").mkdir(parents=True, exist_ok=True)
    report_path = folder / (code + ".json")
    report_path.write_text(json.dumps(report), encoding="utf-8")
    report_path.chmod(0o600)
    digest = payload_hash(report)
    receipt = {"report": digest, "reason": payload_hash("合成承認"), "at": int(time.time())}
    receipt_path = folder / "receipts" / (digest + ".json")
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    receipt_path.chmod(0o600)


@pytest.mark.parametrize("with_pharmacy", [False, True], ids=["without_pharmacy", "with_pharmacy"])
def test_multi_profession_platform_end_to_end(tmp_path, monkeypatch, with_pharmacy):
    """Nursing + caremanager work end-to-end both without pharmacy and coexisting with pharmacy."""
    nursing = build_nursing_module(tmp_path)
    caremanager = build_caremanager_module(tmp_path)
    modules = [pharmacy_module.MODULE, nursing, caremanager] if with_pharmacy else [nursing, caremanager]
    registry = homecare_modules.Registry(modules)

    db_path = tmp_path / f"homecare_{'with' if with_pharmacy else 'without'}_pharmacy.db"
    with closing(homecare_store.connect(db_path, registry.modules)) as db:
        # 1. Visit kinds, report words, and neutral office setting wording.
        assert "nursing.home_visit" in registry.visit_kinds
        assert "caremanager.monitoring" in registry.visit_kinds
        assert ("pharmacy.home_visit" in registry.visit_kinds) is with_pharmacy
        assert registry.report_words_for("nursing.home_visit") == ("訪看", "看護師", "バイタル")
        assert registry.report_words_for("caremanager.monitoring") == ("ケアマネ", "モニタリング", "居宅")
        described = registry.describe()
        assert "事業所" in homecare_settings.CORE_SCHEMA["core.schedule.lunch_fallback"]["label"]
        assert "薬局" not in homecare_settings.CORE_SCHEMA["core.schedule.lunch_fallback"]["label"]
        assert "薬局" not in homecare_settings.CORE_SCHEMA["core.schedule.lunch_fallback"]["description"]
        if not with_pharmacy:
            assert all(not code.startswith("pharmacy.") for code in described["visit_kinds"])
            assert "pharmacy" not in {m["name"] for m in described["modules"]}

        # 2. Staff qualifications, permission matrix & cross-occupation isolation.
        admin = records.create(db, "staff", {"name": "合成 管理者", "qualifications": []},
                               actor=None, registry=registry)["staff_id"]
        nurse = records.create(db, "staff", {"name": "合成 看護師", "qualifications": ["core.nurse"]},
                               actor=admin, registry=registry)["staff_id"]
        cm = records.create(db, "staff", {"name": "合成 ケアマネ", "qualifications": ["caremanager.specialist"]},
                            actor=admin, registry=registry)["staff_id"]
        pharmacist = (records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=admin, registry=registry)["staff_id"] if with_pharmacy else None)
        patient = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000"},
                                 actor=admin, registry=registry)["patient_id"]
        other = records.create(db, "patient", {"name": "合成 次郎", "kana": "ゴウセイ ジロウ", "phone": "001"},
                               actor=admin, registry=registry)["patient_id"]
        links.link(db, patient, 11, actor=admin)
        links.link(db, other, 12, actor=admin)

        def ctx(staff_id, *, signed_in=True):
            return {"staff_id": staff_id, "resident": True, "auth_method": "session"} if signed_in else NORMAL

        # Nurse can complete nursing.home_visit; caremanager cannot.
        homecare_api.write(db, "visit.create", {
            "actor": nurse,
            "values": {"patient_id": patient, "staff_id": nurse, "kind": "nursing.home_visit",
                       "visit_date": DAY, "status": "done"},
        }, registry=registry, allowed=None, actor_context=ctx(nurse))
        with pytest.raises(ValueError, match="^visit_not_qualified$"):
            homecare_api.write(db, "visit.create", {
                "actor": cm,
                "values": {"patient_id": patient, "staff_id": cm, "kind": "nursing.home_visit",
                           "visit_date": DAY, "status": "done"},
            }, registry=registry, allowed=None, actor_context=ctx(cm))

        # Caremanager can complete caremanager.monitoring; nurse cannot.
        homecare_api.write(db, "visit.create", {
            "actor": cm,
            "values": {"patient_id": patient, "staff_id": cm, "kind": "caremanager.monitoring",
                       "visit_date": DAY, "status": "done"},
        }, registry=registry, allowed=None, actor_context=ctx(cm))
        with pytest.raises(ValueError, match="^visit_not_qualified$"):
            homecare_api.write(db, "visit.create", {
                "actor": nurse,
                "values": {"patient_id": patient, "staff_id": nurse, "kind": "caremanager.monitoring",
                           "visit_date": DAY, "status": "done"},
            }, registry=registry, allowed=None, actor_context=ctx(nurse))

        if with_pharmacy:
            # Pharmacist cannot complete nursing/caremanager clinical visits, and nurse cannot complete pharmacy visit.
            with pytest.raises(ValueError, match="^visit_not_qualified$"):
                homecare_api.write(db, "visit.create", {
                    "actor": pharmacist,
                    "values": {"patient_id": patient, "staff_id": pharmacist, "kind": "nursing.home_visit",
                               "visit_date": DAY, "status": "done"},
                }, registry=registry, allowed=None, actor_context=ctx(pharmacist))
            with pytest.raises(ValueError, match="^visit_not_qualified$"):
                homecare_api.write(db, "visit.create", {
                    "actor": nurse,
                    "values": {"patient_id": patient, "staff_id": nurse, "kind": "pharmacy.home_visit",
                               "visit_date": DAY, "status": "done"},
                }, registry=registry, allowed=None, actor_context=ctx(nurse))
            homecare_api.write(db, "visit.create", {
                "actor": pharmacist,
                "values": {"patient_id": patient, "staff_id": pharmacist, "kind": "pharmacy.home_visit",
                           "visit_date": DAY, "status": "done"},
            }, registry=registry, allowed=None, actor_context=ctx(pharmacist))

        # Launch write-level matrix on module routes (clinical_draft vs nonclinical_write).
        with pytest.raises(ValueError, match="^auth_required$"):
            homecare_api.write(db, "nursing/observation.create", {
                "actor": nurse, "patient_id": patient, "vital_summary": "BP 120/70", "wound_stage": "I度",
            }, registry=registry, allowed=None, actor_context=NORMAL)
        homecare_api.write(db, "nursing/observation.create", {
            "actor": nurse, "patient_id": patient, "vital_summary": "BP 120/70", "wound_stage": "I度",
        }, registry=registry, allowed=None, actor_context=ctx(nurse))
        homecare_api.write(db, "caremanager/plan.create", {
            "actor": cm, "patient_id": patient, "care_plan_cycle": "毎月", "service_provider": "合成訪看",
        }, registry=registry, allowed=None, actor_context=NORMAL)

        # 3. Audit labels (kind + module-contributed field labels).
        assert homecare_history.kind_label("nursing.observation.create", registry) == "看護観察の登録"
        assert homecare_history.kind_label("caremanager.plan.create", registry) == "ケアプランの登録"
        assert homecare_history.field_label("vital_summary", registry) == "バイタル概要"
        assert homecare_history.field_label("wound_stage", registry) == "創部ステージ"
        assert homecare_history.field_label("care_plan_cycle", registry) == "ケアプラン周期"
        assert homecare_history.field_label("service_provider", registry) == "サービス事業所"
        if with_pharmacy:
            assert homecare_history.field_label("prescriber", registry) == "処方医"
            assert homecare_history.field_label("prescription_digest", registry) == "調剤内容の照合値"
        else:
            assert homecare_history.field_label("prescriber", registry) == "prescriber"
            assert homecare_history.field_label("prescription_digest", registry) == "prescription_digest"
        audit_items = homecare_history.audit_log(db, registry=registry, limit=100)["items"]
        nursing_audit = next(item for item in audit_items if item["kind"] == "nursing.observation.create")
        cm_audit = next(item for item in audit_items if item["kind"] == "caremanager.plan.create")
        assert "バイタル概要" in nursing_audit["summary"] and "創部ステージ" in nursing_audit["summary"]
        assert "ケアプラン周期" in cm_audit["summary"] and "サービス事業所" in cm_audit["summary"]

        # 4. Dated visit-limit rule engine (days vs visits, effective dates, pharmacy coexistence).
        before_rev = registry.applicable_visit_limit("nursing", "week", "2026-05-31", group="nursing.care")
        after_rev = registry.applicable_visit_limit("nursing", "week", "2026-06-01", group="nursing.care")
        exception_rule = registry.applicable_visit_limit(
            "nursing", "week", "2026-06-01", group="nursing.care", exception=True)
        visits_rule = registry.applicable_visit_limit("nursing", "month", "2026-06-01", group="nursing.care")
        assert (before_rev.value, before_rev.count_unit) == (3, "days")
        assert (after_rev.value, after_rev.count_unit) == (4, "days")
        assert after_rev.evidence()["count_unit"] == "days"
        assert exception_rule.value == 7
        assert visits_rule.count_unit == "visits" and "count_unit" not in visits_rule.evidence()
        sample_rows = [
            {"visit_id": 1, "visit_date": "2026-06-01", "round_id": None},
            {"visit_id": 2, "visit_date": "2026-06-01", "round_id": None},
            {"visit_id": 3, "visit_date": "2026-06-02", "round_id": None},
        ]
        assert visit_limits.count_for_rule(after_rev, sample_rows) == 2  # distinct days
        assert visit_limits.count_for_rule(visits_rule, sample_rows) == 3  # visits
        assert registry.applicable_visit_limit("caremanager", "month", "2026-06-30",
                                               group="caremanager.monitoring").value == 1
        assert registry.applicable_visit_limit("caremanager", "month", "2026-07-01",
                                               group="caremanager.monitoring").value == 2
        if with_pharmacy:
            assert registry.applicable_visit_limit("pharmacy", "month", "2026-06-01",
                                                   group="pharmacy.monthly").value == 4
            assert pharmacy_visit_limits.applicable("spacing", "2026-06-01", coverage="care").unit == "gap"

        # 5. Contributed reports (print + CSV + scope + audit chain).
        nursing_print = homecare_api.write(db, "output", {
            "actor": nurse, "report": "nursing.monthly_records", "format": "print", "scope": {"date": DAY},
        }, registry=registry, allowed={11}, actor_context=ctx(nurse))
        assert nursing_print["rows"] == [["合成 花子", DAY, "訪問看護記録"]]
        cm_csv = homecare_api.write(db, "output", {
            "actor": cm, "report": "caremanager.monitoring_list", "format": "csv", "scope": {"date": DAY},
        }, registry=registry, allowed={12}, actor_context=ctx(cm))
        assert "合成 次郎" in cm_csv.data.decode("utf-8-sig")
        assert "合成 花子" not in cm_csv.data.decode("utf-8-sig")
        assert homecare_output_chain.verify(db)["ok"]

        # 6. Dynamic inference contracts (corpus pin, extra fields, validate_report, check_level).
        criteria_path = tmp_path / "criteria.json"
        monkeypatch.setattr(inference_contract, "CRITERIA", criteria_path)
        monkeypatch.setattr(inference_contract.local_llm, "resolve", lambda cfg: ("", "合成モデル"))
        nursing_purpose = registry.inferences["nursing.visit_summary"]
        cm_purpose = registry.inferences["caremanager.plan_draft"]
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "off"
        if not with_pharmacy:
            assert inference_contract.readiness(db, registry, "pharmacy.visit_memo", {}, root=tmp_path) == "off"

        with homecare_store.transaction(db):
            homecare_settings.update_tx(db, registry, admin, [
                {"key": "nursing.inference.visit_summary", "value": True, "expected_version": 0},
                {"key": "caremanager.inference.plan_draft", "value": True, "expected_version": 0},
            ], reason="合成確認", admin=True, resident=True)
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "no_report"

        nursing_level = {
            "corpus": NURSING_CORPUS_HASH, "cases": 5, "minimum_coverage": 0.9,
            "maximum": dict.fromkeys(inference_contract.METRICS, 0),
        }
        cm_level = {
            "corpus": CAREMANAGER_CORPUS_HASH, "cases": 5,
            "maximum": dict.fromkeys(inference_contract.METRICS, 0),
        }
        criteria_path.write_text(json.dumps({
            "nursing.visit_summary": nursing_level,
            "caremanager.plan_draft": cm_level,
        }), encoding="utf-8")

        base_nursing_report = {
            "purpose": "nursing.visit_summary", "destination": "local", "approval": "owner_manual",
            "cases": 5, "seconds": 1.0, "metrics": dict.fromkeys(inference_contract.METRICS, 0),
            "model": payload_hash("合成モデル"), "contract": nursing_purpose.digest(),
            "corpus": NURSING_CORPUS_HASH, "criteria": payload_hash(nursing_level),
            "coverage_rate": 0.95,
        }
        # Bad extra field -> report_invalid
        _install_inference_report(tmp_path, "nursing.visit_summary", {**base_nursing_report, "coverage_rate": 1.5})
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "report_invalid"
        # Below custom level threshold -> below_level
        _install_inference_report(tmp_path, "nursing.visit_summary", {**base_nursing_report, "coverage_rate": 0.8})
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "below_level"
        # Wrong corpus hash -> corpus_changed
        bad_level = {**nursing_level, "corpus": payload_hash("別の資料")}
        criteria_path.write_text(json.dumps({"nursing.visit_summary": bad_level, "caremanager.plan_draft": cm_level}),
                                 encoding="utf-8")
        _install_inference_report(tmp_path, "nursing.visit_summary", {
            **base_nursing_report, "corpus": bad_level["corpus"], "criteria": payload_hash(bad_level)})
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "corpus_changed"
        # Valid nursing + caremanager reports -> ready
        criteria_path.write_text(json.dumps({
            "nursing.visit_summary": nursing_level, "caremanager.plan_draft": cm_level}), encoding="utf-8")
        _install_inference_report(tmp_path, "nursing.visit_summary", base_nursing_report)
        _install_inference_report(tmp_path, "caremanager.plan_draft", {
            "purpose": "caremanager.plan_draft", "destination": "local", "approval": "owner_manual",
            "cases": 5, "seconds": 1.0, "metrics": dict.fromkeys(inference_contract.METRICS, 0),
            "model": payload_hash("合成モデル"), "contract": cm_purpose.digest(),
            "corpus": CAREMANAGER_CORPUS_HASH, "criteria": payload_hash(cm_level),
        })
        assert inference_contract.readiness(db, registry, "nursing.visit_summary", {}, root=tmp_path) == "ready"
        assert inference_contract.readiness(db, registry, "caremanager.plan_draft", {}, root=tmp_path) == "ready"


def test_homecare_core_neutral_gate_blocks_pharmacy_string_literals(tmp_path, monkeypatch):
    """Enhanced gate_homecare_core_neutral passes on the real tree and rejects pharmacy.* literals in core/."""
    spec = importlib.util.spec_from_file_location("ci_gates_neutral_check", ROOT / "ci/gates.py")
    gates = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gates)
    assert gates.gate_homecare_core_neutral() == []

    monkeypatch.setattr(gates, "MCS", tmp_path)
    core_dir = tmp_path / "homecare/core"
    core_dir.mkdir(parents=True)
    # 職種名は木そのものから読む（#1201）。合成の木にも職種の入れ物がないと literal 検査は無効のまま。
    (tmp_path / "homecare/pharmacy").mkdir()
    # Allowlisted migration & external org kind files pass; docstrings pass.
    (core_dir / "homecare_coverages.py").write_text(
        '_A, _B = "pharmacy", "pharmacy_patient_coverages"\n', encoding="utf-8")
    (core_dir / "homecare_organizations.py").write_text(
        'KINDS = {"pharmacy": "薬局"}\n', encoding="utf-8")
    (core_dir / "homecare_doc_only.py").write_text(
        '"""Docstring mentioning pharmacy.visit_memo is allowed."""\nX = 1\n', encoding="utf-8")
    assert gates.gate_homecare_core_neutral() == []

    # Any non-allowlisted pharmacy. literal in core/ is caught mechanically.
    (core_dir / "homecare_leaky.py").write_text(
        '"""Synthetic leak."""\ndef bad(code):\n    return code == "pharmacy.visit_conversation"\n',
        encoding="utf-8")
    violations = gates.gate_homecare_core_neutral()
    assert len(violations) == 1
    assert "homecare/core/homecare_leaky.py:3" in violations[0]
    assert "pharmacy.visit_conversation" in violations[0]
