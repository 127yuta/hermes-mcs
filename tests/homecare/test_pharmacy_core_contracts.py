"""Keep the pharmacy on public home-care contracts without changing selection or admission."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_carryovers as carryovers
import homecare_inference_runs as runs
import homecare_testkit as kit
import office_report
import pharmacy_brief_night as brief
import pharmacy_hearing_night as hearing
import pharmacy_round_summary as summary
import pharmacy_statistics


def test_pharmacy_uses_public_names_from_homecare_core():
    homecare = Path(__file__).resolve().parents[2] / "mcs/homecare"
    core = {p.stem for p in (homecare / "core").rglob("*.py")}
    private = []
    for path in (homecare / "pharmacy").rglob("*.py"):
        tree = ast.parse(path.read_text())
        aliases = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                aliases.update(a.asname or a.name for a in node.names if a.name in core)
            elif isinstance(node, ast.ImportFrom) and node.module in core:
                private.extend((path.name, node.lineno, a.name) for a in node.names if a.name.startswith("_"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id in aliases and node.attr.startswith("_")):
                private.append((path.name, node.lineno, node.attr))
    assert not private


def test_both_night_jobs_refuse_to_claim_after_the_daily_limit(db, monkeypatch):
    monkeypatch.setattr(runs, "DAILY", 0)
    before = db.total_changes
    target = ("local", "synthetic")
    assert brief._claim(db, kit.REGISTRY, {"patient_id": 1}, "a" * 64, target, 0, None) is None
    item = SimpleNamespace(fact={"fact_id": 1}, revision="b" * 64)
    assert hearing._claim(db, kit.REGISTRY, item, target, None) is None
    assert db.total_changes == before


def test_office_report_keeps_unread_counts_distinct_from_zero_and_empty_samples(monkeypatch):
    day = office_report.day_at(15 * 3600)
    assert day.isoformat() == "1970-01-02"
    assert office_report.ratio(1, 3) == 33.3 and office_report.ratio(0, 0) is None
    assert office_report.average([1, 1, 3]) == 1.67 and office_report.average([]) is None
    assert office_report.middle([1, 1, 3]) == 1 and office_report.middle([]) is None
    report = office_report.Report((day, day), "", 0)
    rows = [{"label": "取得不能", "counted": None, "unit": "件"}, {"label": "取得済み", "counted": 0, "unit": "件"}]
    monkeypatch.setattr(pharmacy_statistics, "facility_standards", lambda db, end_date: {"ledger_rows": rows})
    pharmacy_statistics.facility_standards_report(report, None)
    title, = report.sections
    assert report.sections[title] == (("取得不能", None, "件"), ("取得済み", 0, "件"))
    assert report.unavailable == {title: ["取得不能"]}


def test_round_summary_keeps_the_cutoff_month_unless_a_start_is_given(monkeypatch):
    monkeypatch.setattr(summary, "site_today", lambda: "2028-03-01")
    assert summary._period({"as_of": "2028-02-29"}) == ("2028-02-01", "2028-02-29", "2028-02-29")
    assert summary._period({"from": "2027-12-31"}) == ("2027-12-31", "2028-03-01", "2028-03-01")
    with pytest.raises(ValueError, match="bad_request"):
        summary._period({"as_of": "2027-02-29"})


def test_open_carryover_is_shown_once_at_the_first_possible_other_visit(db):
    actor, patient = kit.staff_and_patient(db)

    def plan(day, start):
        return kit.visits.create(db, kit.REGISTRY, {
            "patient_id": patient, "visit_date": day, "start_time": start, "kind": "pharmacy.home_visit",
        }, actor=actor)["visit_id"]

    def handovers():
        data = homecare_api.read(db, "pharmacy/change-worklist", {"actor": actor, "date": "2026-12-22"},
                                 registry=kit.REGISTRY, actor_context={"auth_method": "session", "staff_id": actor})
        return [row for row in data["items"] if row["kind"] == "handover"]

    first, second, _ = [plan("2026-12-22", hour) for hour in ("08:00", "12:00", "16:00")]
    future = plan("2026-12-23", "08:00")
    key = carryovers.add(db, first, {"body": "合成の確認"}, actor=actor)["carryover_id"]
    carryovers.add(db, future, {"body": "合成の翌日分"}, actor=actor)
    rows = handovers()
    assert [(row["id"], row["visit_id"]) for row in rows] == [(key, second)]
    assert "body" not in rows[0]
    carryovers.mark(db, key, None, {"action": "withdrawn"}, actor=actor)
    assert handovers() == []
