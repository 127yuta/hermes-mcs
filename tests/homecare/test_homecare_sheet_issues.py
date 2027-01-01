"""施設の申し送り票の版と行（#572）— 完全合成、一時台帳。"""
import pytest

import homecare_catalog
import homecare_records as records
import homecare_sheet_issues as sheets

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _setup(db):
    records.create(db, "staff", {"name": "職員", "qualifications": ["pharmacy.pharmacist"]}, actor=None,
                   registry=REGISTRY)
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(1, '患者A', '000', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(2, '患者B', '000', 0, 0)")
    db.execute("INSERT INTO patients(patient_id, name, phone, created_at, updated_at) VALUES(3, '患者C', '000', 0, 0)")
    db.execute("INSERT INTO facilities(facility_id, name, created_at, updated_at) VALUES(1, '施設', 0, 0)" if
               db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='facilities'").fetchone()[0]
               else "SELECT 1")
    db.commit()


def _line(pid, key, content):
    return {"patient_id": pid, "change_key": key, "content": content, "applied_on": "2026-06-02"}


def test_version_stays_when_unchanged_and_rises_on_correction(db):
    _setup(db)
    first = sheets.issue(db, 1, [_line(1, "rx", "朝1錠"), _line(2, "rx", "夕2錠")], on_date="2026-06-01", actor=1)
    assert all(line["version"] == 1 for line in first["lines"])
    # 1人だけ訂正。変わらない行は版が上がらない。
    second = sheets.issue(db, 1, [_line(1, "rx", "朝2錠"), _line(2, "rx", "夕2錠")], on_date="2026-06-02", actor=1)
    versions = {line["patient_id"]: line["version"] for line in second["lines"]}
    assert versions[1] == 2 and versions[2] == 1, "変わった行だけ版が上がる"
    history = sheets.diff_versions(db, 1, "rx")
    assert len(history["versions"]) == 2, "古い版は消えずたどれる"


def test_confirmation_is_per_line_and_version_bound(db):
    _setup(db)
    first = sheets.issue(db, 1, [_line(1, "rx", "朝1錠")], on_date="2026-06-01", actor=1)
    view = sheets.of_issue(db, first["sheet_issue_id"])
    line_id = view["lines"][0]["sheet_line_id"]
    sheets.confirm(db, line_id, actor=1)
    assert sheets.unconfirmed(db, 1)["items"] == []
    # 訂正で版が上がると、古い版の確認では足りない
    sheets.issue(db, 1, [_line(1, "rx", "朝2錠")], on_date="2026-06-02", actor=1)
    open_items = sheets.unconfirmed(db, 1)["items"]
    assert len(open_items) == 1 and open_items[0]["version"] == 2, "版が上がると再確認が要る"
    # 確認は行ごとで、別の行を一括確認済みにしない
    sheets.issue(db, 1, [_line(1, "rx", "朝2錠"), _line(3, "rx", "眠前1錠")], on_date="2026-06-03", actor=1)
    items = sheets.unconfirmed(db, 1)["items"]
    assert len(items) == 2, "他の行を巻き込んで確認済みにしない"


def test_append_only_and_note(db):
    _setup(db)
    made = sheets.issue(db, 1, [_line(1, "rx", "朝1錠")], on_date="2026-06-01", actor=1)
    with pytest.raises(Exception):
        db.execute("DELETE FROM sheet_lines")
    with pytest.raises(Exception):
        db.execute("UPDATE sheet_issues SET on_date='2026-01-01'")
    view = sheets.of_issue(db, made["sheet_issue_id"])
    assert "配付・確認の事実になりません" in view["note"], "印刷は配付・確認にならないと明記"
    with pytest.raises(Exception):
        sheets.confirm(db, 9999, actor=1)
