"""合成の一時台帳で新旧の報告と訪問の結び付きを確かめる。"""
import sqlite3
from dataclasses import asdict, replace

import pytest

import homecare_document_review as document_review
import pharmacy_checklist as checklist
import pharmacy_checklist_rows as proposals
import pharmacy_checklist_rules as rules


@pytest.fixture
def db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE visits(visit_id,patient_id,visit_date,kind,created_at);
        INSERT INTO visits VALUES(1,10,'2026-05-02','pharmacy.transition_initial',123.25),(2,10,'2026-05-03','pharmacy.home_visit',124);
        ALTER TABLE visits ADD COLUMN request_on;
        ALTER TABLE visits ADD COLUMN request_note;
        CREATE TABLE documents(document_id,visit_id,patient_id,kind,status,confirmed_version,recipient_relation);
        CREATE TABLE document_versions(document_id,confirmed_version);
        CREATE TABLE pharmacy_visit_records(record_id,visit_id,patient_id);
        INSERT INTO pharmacy_visit_records VALUES(5,1,10),(6,2,10);
        CREATE TABLE pharmacy_reports(record_id,patient_id,status,recipient_kind);
        CREATE TABLE pharmacy_checklist_decisions(decision_id,row_code,edition,row_digest,state,effective_from,effective_until,source_origin);
    """)
    rows = tuple(replace(r, effective_from="2026-05-01") for r in proposals.ROWS)
    monkeypatch.setattr(proposals, "ROWS", rows)
    monkeypatch.setattr(rules.coverages, "on_day", lambda *_: None)
    for i, row in enumerate(rows, 1):
        conn.execute("INSERT INTO pharmacy_checklist_decisions VALUES(?,?,1,?,'approved','2026-05-01','','一次資料')",
                     (i, row.code, checklist.digest(row)))
    yield conn
    conn.close()


def test_each_missing_recipient_and_both_formats(db):
    issue, = rules.review(db, 1).issues
    assert issue.row == "M8" and "医師" in issue.found and "ケアマネジャー" in issue.found
    assert issue.item == "recipient" and issue.missing_recipients == ("physician", "caremanager")
    assert issue.visit_created_at == 123.25
    review = {"issues": [asdict(issue)], "table": 5, "digest": "a" * 64}
    receipt = document_review.receipt(review, review["digest"], {"rows": {"M8": "proceed"}})
    assert receipt["rows"] == {"M8": "proceed"} and receipt["n"] == {"required": 1}
    db.execute("INSERT INTO pharmacy_reports VALUES(5,10,'confirmed','physician')")
    issue, = rules.review(db, 1).issues
    assert "医師" not in issue.found and "ケアマネジャー" in issue.found
    assert issue.missing_recipients == ("caremanager",)
    db.execute("INSERT INTO documents VALUES(8,1,10,'pharmacy.visit_report','confirmed',1,'caremanager')")
    assert rules.review(db, 1).issues
    db.execute("INSERT INTO document_versions VALUES(8,1)")
    assert not rules.review(db, 1).issues
    assert rules.review(db, 2).notices


def test_only_the_missing_role_links_to_this_visit(db):
    db.execute("INSERT INTO pharmacy_reports VALUES(5,10,'confirmed','caremanager'),(6,10,'confirmed','physician')")
    issue, = rules.review(db, 1).issues
    assert issue.missing_recipients == ("physician",)
    assert issue.visit_created_at == 123.25


@pytest.mark.parametrize("state", ["draft", "discarded"])
def test_other_visit_and_unconfirmed_reports_do_not_count(db, state):
    db.execute("INSERT INTO pharmacy_reports VALUES(6,10,'confirmed','physician'),(5,10,'draft','physician')")
    db.execute("INSERT INTO documents VALUES(8,1,10,'pharmacy.visit_report',?,0,'caremanager')", (state,))
    assert not rules.confirmed_recipients(db, 1)
    assert "見つかりません" in rules.review(db, 1).issues[0].found


def test_choices_for_care_manager(db, monkeypatch):
    monkeypatch.setattr(rules.coverages, "on_day", lambda *_: {"kind": "care", "care_level": "要介護2"})
    db.execute("INSERT INTO pharmacy_reports VALUES(6,10,'confirmed','physician')")
    issue, = rules.review(db, 2).issues
    assert issue.row == "K2" and "meeting" in dict(issue.choices)


def test_secondary_only_legacy_decision_and_unavailable_coverage_are_not_zero_findings(db):
    db.execute("UPDATE pharmacy_checklist_decisions SET source_origin='転載'")
    missing = rules.review(db, 1)
    assert not missing.editions and not missing.issues and "未適用" in missing.notices[0]
    assert "判定不可" in rules.review(db, 2).notices[0]


def test_approved_request_rule_and_manual_checks_are_distinct_and_limited_to_output(db, monkeypatch):
    db.execute("UPDATE visits SET kind='pharmacy.emergency_visit' WHERE visit_id=1")
    monkeypatch.setattr(rules.coverages, "on_day", lambda *_: {"kind": "medical"})
    base = proposals.ROWS[1]
    row = replace(base, rule="emergency_request", item="合成の依頼を確認")
    manual = replace(base, code="Q1", method="manual", item="合成の手動確認")
    later = replace(manual, code="Q2", stage="transcribed")
    monkeypatch.setattr(proposals, "ROWS", (row, manual, later))
    assert not rules.review(db, 1).editions  # 旧版の承認は新しい判定には使わない
    for index, approved in enumerate((row, manual, later), 10):
        db.execute("INSERT INTO pharmacy_checklist_decisions VALUES(?,?,1,?,'approved','2026-05-01','','一次資料')",
                   (index, approved.code, checklist.digest(approved)))
    checked = rules.review(db, 1)
    assert checked.editions == (("M5", 1), ("Q1", 1))
    missing, requested = checked.issues
    assert missing.item == "request_on" and "依頼の日・依頼の内容" in missing.found
    assert missing.missing_items == ("request_on", "request_note")
    assert requested.row == "Q1" and "薬剤師が確認" in requested.found
    assert "missing_recipients" not in asdict(requested) and "missing_recipients" not in asdict(missing)
    # 不足が2欄でも、回答と出力記録は承認した行ごとに1つ。
    review = {"issues": [asdict(issue) for issue in checked.issues], "table": checked.version,
              "checklist_rows": checked.editions, "digest": "a" * 64}
    answers = {"rows": {"M5": "proceed", "Q1": "proceed"}}
    receipt = document_review.receipt(review, review["digest"], answers)
    assert receipt["rows"] == answers["rows"] and receipt["n"] == {"required": 2}
    db.execute("UPDATE visits SET request_note='合成の依頼' WHERE visit_id=1")
    assert rules.review(db, 1).issues[0].missing_items == ("request_on",)
    db.execute("UPDATE visits SET request_on='2026-05-01',request_note='　' WHERE visit_id=1")
    missing = rules.review(db, 1).issues[0]
    assert missing.item == "request_note" and missing.missing_items == ("request_note",)
    db.execute("UPDATE visits SET request_note='合成の依頼' WHERE visit_id=1")
    assert [i.row for i in rules.review(db, 1).issues] == ["Q1"]
    monkeypatch.setattr(proposals, "ROWS", (row,))
    assert "指摘は0件" in rules.review(db, 1).notices[0]
