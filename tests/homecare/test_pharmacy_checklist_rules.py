"""合成の一時台帳で新旧の報告と訪問の結び付きを確かめる。"""
import sqlite3
from dataclasses import replace

import pytest

import pharmacy_checklist as checklist
import pharmacy_checklist_rows as proposals
import pharmacy_checklist_rules as rules


@pytest.fixture
def db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE visits(visit_id,patient_id,visit_date,kind);
        INSERT INTO visits VALUES(1,10,'2026-05-02','pharmacy.transition_initial'),(2,10,'2026-05-03','pharmacy.home_visit');
        CREATE TABLE documents(document_id,visit_id,patient_id,kind,status,confirmed_version,recipient_relation);
        CREATE TABLE document_versions(document_id,confirmed_version);
        CREATE TABLE pharmacy_visit_records(record_id,visit_id,patient_id);
        INSERT INTO pharmacy_visit_records VALUES(5,1,10),(6,2,10);
        CREATE TABLE pharmacy_reports(record_id,patient_id,status,recipient_kind);
        CREATE TABLE pharmacy_checklist_decisions(decision_id,row_code,edition,row_digest,state,effective_from,effective_until);
    """)
    rows = tuple(replace(r, effective_from="2026-05-01") for r in proposals.ROWS)
    monkeypatch.setattr(proposals, "ROWS", rows)
    monkeypatch.setattr(rules.coverages, "on_day", lambda *_: None)
    for i, row in enumerate(rows, 1):
        conn.execute("INSERT INTO pharmacy_checklist_decisions VALUES(?,?,1,?,'approved','2026-05-01','')",
                     (i, row.code, checklist.digest(row)))
    yield conn
    conn.close()


def test_each_missing_recipient_and_both_formats(db):
    issue, = rules.review(db, 1).issues
    assert issue.row == "M8" and "医師" in issue.found and "ケアマネジャー" in issue.found
    db.execute("INSERT INTO pharmacy_reports VALUES(5,10,'confirmed','physician')")
    issue, = rules.review(db, 1).issues
    assert "医師" not in issue.found and "ケアマネジャー" in issue.found
    db.execute("INSERT INTO documents VALUES(8,1,10,'pharmacy.visit_report','confirmed',1,'caremanager')")
    assert rules.review(db, 1).issues
    db.execute("INSERT INTO document_versions VALUES(8,1)")
    assert not rules.review(db, 1).issues
    assert rules.review(db, 2).notices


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
