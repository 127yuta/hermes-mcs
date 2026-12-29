"""合成の資料と一時台帳で点検表の承認、停止、適用範囲を確かめる。"""
import sqlite3
from dataclasses import replace

import pytest

import homecare_api
import homecare_testkit as kit
import pharmacy_api
import pharmacy_checklist as checklist
import pharmacy_checklist_rows as proposals


@pytest.fixture
def ledger(tmp_path):
    db = kit.connect(tmp_path / "homecare.db")
    owner = kit.first_staff(db)["staff_id"]
    yield db, owner
    db.close()


@pytest.fixture
def world(ledger, monkeypatch):
    rows = tuple(replace(row, effective_from="2026-05-01", source=proposals.Source()) for row in proposals.ROWS)
    monkeypatch.setattr(proposals, "ROWS", rows)
    return ledger


def test_shipped_proposals_cannot_be_enabled_by_supplying_a_date(ledger):
    db, owner = ledger
    items = checklist.listing(db)["items"]
    assert [item["code"] for item in items] == ["M1", "M5", "M8", "K1", "K2"]
    for item in items:
        assert not item["can_approve"] and item["effective_from_notice"] == "適用開始日は未確認"
        with pytest.raises(ValueError, match="invalid_fields"):
            write(db, owner, approve(db, item["code"]))
    assert checklist.listing(db)["version"] == 0


@pytest.mark.parametrize("kind", ["pharmacy.delivery", "pharmacy.task.collection"])
def test_errands_need_no_insurance_notice(ledger, kind):
    db, _ = ledger
    result = checklist.applicable(db, day="2026-05-01", insurance="", care_level="", visit_kind=kind)
    assert not result.rows and not result.notices


def proposal(db, code="M1", edition=1):
    items = pharmacy_api.read(db, "checklist", {}, registry=kit.REGISTRY)["items"]
    item = next(r for r in items if r["code"] == code and r["edition"] == edition)
    return dict(code=code, edition=edition, expected_decision_id=item["decision_id"], row_digest=item["row_digest"])


def approve(db, code="M1", edition=1):
    return dict(proposal(db, code, edition), state="approved", effective_from="2026-05-01",
                effective_until="2026-05-31", source_title="合成通知", source_section="合成の項目",
                source_quotation="合成の確認事項", source_origin="一次資料", source_checked_on="2026-04-30")


def write(db, actor, values, *, session=True, signed_in=None):
    context = {"staff_id": signed_in or actor, "resident": True, "auth_method": "session"} if session else {
        "staff_id": None, "resident": False, "auth_method": "none"}
    return homecare_api.write(db, "pharmacy/checklist.decide", {"actor": actor, "values": values},
                              registry=kit.REGISTRY, allowed=None, actor_context=context)["record"]


def selected(db, day="2026-05-01", insurance="medical", level="", kind="pharmacy.home_visit", stage="output"):
    return [r.code for r in checklist.applicable(db, day=day, insurance=insurance, care_level=level,
                                                visit_kind=kind, stage=stage).rows]


def test_only_approved_rows_inside_inclusive_period_and_stop_is_retroactive(world):
    db, owner = world
    assert not selected(db)
    assert all(r["state"] == "draft" for r in checklist.listing(db)["items"])
    values = approve(db)
    saved = write(db, owner, values)
    assert saved["actor_staff_id"] == owner and saved["source_origin"] == "一次資料"
    assert selected(db) == selected(db, "2026-05-31") == ["M1"]
    assert not selected(db, "2026-04-30") and not selected(db, "2026-06-01")
    assert not selected(db, kind="pharmacy.emergency_visit")
    assert not selected(db, insurance="care", level="要介護1")
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, owner, values)
    write(db, owner, dict(proposal(db), state="stopped"))
    assert not selected(db) and checklist.listing(db)["version"] == 2
    assert db.execute("SELECT COUNT(*) FROM audit_events WHERE kind LIKE 'pharmacy.checklist.%'").fetchone()[0] == 2
    for sql in ("DELETE FROM pharmacy_checklist_decisions", "UPDATE pharmacy_checklist_decisions SET note='合成'"):
        with pytest.raises(sqlite3.IntegrityError, match="append_only"):
            db.execute(sql)


def test_care_levels_and_choices(world):
    db, owner = world
    write(db, owner, approve(db, "K2"))
    row, = checklist.applicable(db, day="2026-05-01", insurance="care", care_level="要介護5",
                                visit_kind="pharmacy.home_visit").rows
    assert dict(row.choices)["meeting"] == "サービス担当者会議で伝えた"
    assert dict(row.choices)["no_plan"] == "ケアプランが無い"
    assert selected(db, insurance="care", level="要介護1") == ["K2"]
    assert not selected(db, insurance="care", level="要介護5", stage="transcribed")
    assert not selected(db, insurance="care", level="要支援2")
    assert not selected(db, insurance="care")


@pytest.mark.parametrize(("level", "kind", "reason"), [
    ("要支援1", "pharmacy.home_visit", "要支援"),
    ("要支援2", "pharmacy.home_visit", "要支援"),
    ("要介護2", "pharmacy.emergency_visit", "介護保険の緊急訪問"),
])
def test_excluded_visits_have_an_explanation(world, level, kind, reason):
    db, owner = world
    write(db, owner, approve(db, "K2"))
    result = checklist.applicable(db, day="2026-05-01", insurance="care", care_level=level, visit_kind=kind)
    assert not result.rows
    notice, = result.notices
    assert reason in notice and "対象外" in notice


def test_changed_text_invalidates_approval_and_stale_screen(world, monkeypatch):
    db, owner = world
    write(db, owner, approve(db))
    old = proposal(db)
    monkeypatch.setattr(proposals, "ROWS", (replace(proposals.ROWS[0], item="合成の変更"),))
    assert not selected(db)
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, owner, dict(old, state="stopped"))


def test_editions_cannot_overlap(world, monkeypatch):
    db, owner = world
    first = proposals.ROWS[0]
    monkeypatch.setattr(proposals, "ROWS", (first, replace(first, edition=2, effective_from="2026-05-31")))
    write(db, owner, approve(db))
    new = dict(approve(db, edition=2), effective_from="2026-05-31", effective_until="")
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, owner, new)
    monkeypatch.setattr(proposals, "ROWS", (first, replace(first, edition=2, effective_from="2026-06-01")))
    write(db, owner, dict(approve(db, edition=2), effective_from="2026-06-01", effective_until=""))
    assert selected(db, "2026-06-01") == ["M1"]


@pytest.mark.parametrize("changes", [{"effective_from": ""}, {"effective_from": "2026-05-02"}, {"effective_until": "2026-04-30"},
                                    {"source_checked_on": "2026-02-30"}, {"source_quotation": "未確認"},
                                    {"source_origin": "不明"}, {"source_origin": "転載"}, {"edition": True}, {"rows": []}])
def test_one_complete_row_required(world, changes):
    db, owner = world
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, owner, {**approve(db), **changes})
    assert checklist.listing(db)["version"] == 0


def test_only_signed_in_pharmacist_admin(world):
    db, owner = world
    clerk = kit.staff(db, owner, admin=True)["staff_id"]
    pharmacist = kit.staff(db, owner, codes=("pharmacy.pharmacist",))["staff_id"]
    values = approve(db)
    for actor, error in ((clerk, "pharmacist_required"), (pharmacist, "admin_required")):
        with pytest.raises(ValueError, match=error):
            write(db, actor, values)
    with pytest.raises(ValueError, match="auth_required"):
        write(db, owner, values, session=False)
    with pytest.raises(ValueError, match="auth_required"):
        write(db, owner, values, signed_in=pharmacist)
    assert not selected(db)


def test_unverified_source_and_unknown_target_cannot_be_approved(world, monkeypatch):
    db, owner = world
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, owner, dict(proposal(db), state="approved", effective_from="2026-05-01"))
    monkeypatch.setattr(proposals, "ROWS", (replace(proposals.ROWS[2], relations=()),))
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, owner, approve(db, "M8"))
    assert checklist.listing(db)["version"] == 0


def test_sources_and_transition_recipients():
    rows = {row.code: row for row in proposals.ROWS}
    for row in rows.values():
        assert row.source.checked_on and row.source.quotation != "未確認"
    assert rows["M8"].relations == ("physician", "caremanager")
    assert not rows["M8"].insurances
    assert [s.origin for s in rows["K2"].additional_sources] == ["一次資料"] * 3 + ["転載"] * 2


@pytest.mark.parametrize(("insurance", "level", "reason"), [
    (None, None, "保険の別"), ("", "", "保険の別"), ("care", "", "要介護度"), ("care", None, "要介護度"),
])
def test_missing_coverage_explains_why_selection_is_empty(world, insurance, level, reason):
    db, _ = world
    result = checklist.applicable(db, day="2026-05-01", insurance=insurance, care_level=level,
                                  visit_kind="pharmacy.home_visit")
    assert not result.rows
    assert result.notices == (reason + "が未登録のため、確かめる事項を選べません。",)


@pytest.mark.parametrize("removed", [True, False])
def test_obsolete_edition_does_not_reserve_its_period(world, monkeypatch, removed):
    db, owner = world
    first = proposals.ROWS[0]
    write(db, owner, approve(db))
    new = replace(first, edition=2)
    rows = (new,) if removed else (replace(first, item="変更された合成の事項"), new)
    monkeypatch.setattr(proposals, "ROWS", rows)
    write(db, owner, approve(db, edition=2))
    assert selected(db) == ["M1"]


def test_reprinted_primary_source_is_not_eligible_even_if_the_date_is_known(world, monkeypatch):
    db, owner = world
    row = replace(proposals.ROWS[0], source=proposals.Source(origin="転載"))
    monkeypatch.setattr(proposals, "ROWS", (row,))
    assert not checklist.listing(db)["items"][0]["can_approve"]
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, owner, approve(db))
    assert not selected(db)
