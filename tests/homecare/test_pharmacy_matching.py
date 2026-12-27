"""合成の薬の言及を照合し、根拠の版と人の判断を別々に検証する。"""
from types import SimpleNamespace

import pytest

import drug_map
import drug_reconciliation
import drug_timeline
import homecare_api
import homecare_links
import homecare_testkit as kit
import patient_post_matching as source
import pharmacy_matching as matching
import pharmacy_prescriptions as rx
from rx_testkit import line


def mention(**values):
    med = {"name": "合成薬Ａ錠5mg", "action": "stop", "status": "current", "workflow_status": "performed",
           "epistemic": "reported", "polarity": "affirmed", "subject": "patient", **values}
    return {"mention": med, "change": drug_timeline.change_details(med, med["subject"], None),
            "subject_bucket": med["subject"]}


@pytest.mark.parametrize("fields", [
    {"subject": "family"}, {"subject": "other"}, {"subject": "unknown"}, {"negated": True},
    {"polarity": "negated"}, {"status": "planned"}, {"status": "past"}, {"workflow_status": "ordered"},
    {"workflow_status": "cancelled"}, {"epistemic": "speculated"}, {"action": "cancelled"},
    {"event_time": "2025-01-01"}, {"name_state": "ambiguous"}, {"unverified": True},
])
def test_excludes_other_subjects_plans_withdrawals_and_past(fields):
    assert not source._observed(mention(**fields), "2026-01-01")


def test_current_valid_time_requires_verified_evidence():
    item = mention(status=None, valid_time="current", validation_status="verified")
    assert source._observed(item, "2026-01-01")
    item["mention"]["validation_status"] = "unverified"
    assert not source._observed(item, "2026-01-01")


def test_general_name_with_approved_product_code_and_distinct_strength():
    entry = drug_map.Entry("mhlw:general:GEN000000001", "general_name", "合成一般錠5mg",
                           source_codes=("690000001",))
    dictionary = drug_map.DrugMap("synthetic", "a" * 64, None, {drug_map.fold(entry.display): (entry,)})
    medicine = {"name": "合成薬Ａ錠5mg", "code_system": "mhlw_medicine", "drug_code": "690000001",
                "mark": "period", "start": "2026-01-01", "end": "2026-01-10", "route": "", "dose": "1錠"}
    refs = drug_reconciliation.medicine_references(dictionary, [medicine])
    matches = drug_reconciliation.compare_medicine(dictionary, entry.display, refs)
    assert matches[0]["match_basis"] == "single_identity_candidate"
    assert source._reason({"action": "start"}, matches, "2026-01-05") is None
    assert source._reason({"action": "stop"}, matches, "2026-01-05") == "stop"
    assert source._reason({"action": "stop"}, matches, "2026-01-15") == "period_unknown"
    assert source._reason({"action": "increase", "dose": "2錠"}, matches, "2026-01-05") == "dose"
    assert source._reason({"action": "start"}, [], "2026-01-05") == "not_listed"
    other = drug_reconciliation.compare_medicine(None, "合成薬Ａ錠10mg", refs)
    assert source._reason({"action": "change"}, other, "2026-01-05") == "surface"


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "matching.db")
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    changes = {"binding": "a" * 64, "artifact": 4}
    reads = []

    def read(selected, reader, **options):
        assert selected == patient
        reads.append(options)
        return {"state": "partial", "items": [{"project_id": 11, "post_id": 9, **changes,
                                              "name": "合成薬B", "reason": "not_listed", "matches": []}]}

    context = {"registry": kit.REGISTRY, "allowed": {11}, "care_events": SimpleNamespace(patient_read=read),
               "actor_context": {"staff_id": actor, "auth_method": "session", "resident": True}}

    def fetch():
        return homecare_api.read(db, "pharmacy/matching", {"patient": patient}, **context)

    def save(key, outcome="ledger"):
        return homecare_api.write(db, "pharmacy/matching.review",
                                  {"actor": actor, "patient_id": patient, "key": key, "outcome": outcome}, **context)

    yield db, actor, patient, changes, reads, fetch, save
    db.close()


def test_combines_current_periods_from_different_sources_without_overwriting_rx(world):
    db, actor, patient, changes, reads, fetch, save = world
    assert fetch()["state"] == "no_prescription"
    assert not reads
    def add(day, site, name, days):
        return rx.create(db, {"patient_id": patient, "issued_on": day, "institution": site,
                              "lines": [line(name, days=days)]}, actor=actor)["prescription_id"]
    add("2025-11-01", "合成医療機関 甲", "合成薬A", 5)
    add("2025-12-10", "合成医療機関 乙", "合成薬長期", 60)
    latest = add("2026-01-10", "合成医療機関 甲", "合成薬C", 7)
    before = rx.prescription(db, latest)
    item = fetch()["items"][0]
    assert reads[-1]["since_day"] == "2026-01-10"
    assert [row["name"] for row in reads[-1]["lines"]] == ["合成薬C", "合成薬長期"]
    assert db.execute("SELECT count(*) FROM suggestions").fetchone()[0] == 0
    save(item["key"], "changed")
    assert fetch()["items"][0]["decision"] == "changed"
    assert rx.prescription(db, latest) == before
    with pytest.raises(ValueError, match="version_conflict"):
        save(item["key"])
    changes["binding"] = "b" * 64
    fresh = fetch()["items"][0]
    assert fresh["decision"] is None and fresh["key"] != item["key"]
    changes["artifact"] += 1
    with pytest.raises(ValueError, match="version_conflict"):
        save(fresh["key"])
    key = fetch()["items"][0]["key"]
    add("2026-01-11", "合成医療機関 乙", "合成薬B", 9)
    with pytest.raises(ValueError, match="version_conflict"):
        save(key)
    assert db.execute("SELECT count(*) FROM suggestions").fetchone()[0] == 1


def test_ledger_link_and_launch_scope_are_checked_again(world):
    db, actor, patient, _, _, fetch, save = world
    rx.create(db, {"patient_id": patient, "issued_on": "2025-12-10", "lines": [line(days=7)]}, actor=actor)
    key = fetch()["items"][0]["key"]
    homecare_links.unlink(db, patient, 11, actor=actor)
    homecare_links.link(db, patient, 11, actor=actor)
    with pytest.raises(ValueError, match="version_conflict"):
        save(key)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "pharmacy/matching", {"patient": patient}, registry=kit.REGISTRY, allowed={22})
    assert matching._course(db, patient)[1][0]["mark"] == "period"
