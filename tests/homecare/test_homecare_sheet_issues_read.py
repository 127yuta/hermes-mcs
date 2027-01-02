"""施設の票の一覧の読取り（issues_of、#572）— 完全合成、一時台帳。"""
import homecare_catalog
import homecare_records as records
import homecare_sheet_issues as sheets

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                   registry=REGISTRY)
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者A', '000', 0, 0)")
    db.execute("INSERT INTO facilities(facility_id, name, created_at, updated_at) VALUES(1, '施設', 0, 0)")
    db.commit()


def _line(pid, key, content):
    return {"patient_id": pid, "change_key": key, "content": content, "applied_on": "2026-06-02"}


def test_issues_of_lists_with_counts(db):
    _setup(db)
    sheets.issue(db, 1, [_line(1, "rx", "朝1錠")], on_date="2026-06-01", actor=1)
    out = sheets.issues_of(db, 1)
    assert len(out["items"]) == 1
    row = out["items"][0]
    assert row["lines"] == 1 and row["unconfirmed"] == 1
    line_id = db.execute("SELECT sheet_line_id FROM sheet_lines").fetchone()["sheet_line_id"]
    sheets.confirm(db, line_id, actor=1)
    out = sheets.issues_of(db, 1)
    assert out["items"][0]["unconfirmed"] == 0


def test_issues_of_empty_and_other_facility(db):
    _setup(db)
    sheets.issue(db, 1, [_line(1, "rx", "朝1錠")], on_date="2026-06-01", actor=1)
    assert sheets.issues_of(db, 99)["items"] == []
    assert len(sheets.issues_of(db, 1)["items"]) == 1


def test_issues_of_orders_newest_first(db):
    _setup(db)
    sheets.issue(db, 1, [_line(1, "rx", "朝1錠")], on_date="2026-06-01", actor=1)
    sheets.issue(db, 1, [_line(1, "rx", "朝2錠")], on_date="2026-06-02", actor=1)
    items = sheets.issues_of(db, 1)["items"]
    assert items[0]["sheet_issue_id"] > items[1]["sheet_issue_id"]
