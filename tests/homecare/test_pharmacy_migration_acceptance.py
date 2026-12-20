"""#931 E の受入試験: 新規DBと移行後の既存合成DBで同じシナリオが同じ結果を返すこと — 完全合成。

古い台帳は「pharmacy の移行を 0002 までしか持たない版」で作り、現在のコードで開き直して前へ移行する。
移行後の読み（訪問前の1枚・比較・写しの確認と出力）が新規DBと同じ形で返ることを検証する。"""
import dataclasses
import shutil
import time

import homecare_catalog
import homecare_modules
import homecare_records
import homecare_store
import pharmacy_copy as copying
import pharmacy_module
import pharmacy_previsit as previsit
import pharmacy_prescriptions as prescriptions
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])

FIXTURE_LINES = [
    ("2026-01-01", "5mg"),
    ("2026-01-15", "10mg"),
]


def _staff_and_patient(db, registry):
    actor = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                    actor=None, registry=registry)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=registry)["patient_id"]
    return actor, pid


def _confirmed(dose):
    return line("合成薬A", amount=dose.removesuffix("mg"), unit="mg", usage="合成の朝食後", days=14)


def _fresh_ledger(path):
    db = homecare_store.connect(path, REGISTRY.modules)
    actor, pid = _staff_and_patient(db, REGISTRY)
    with homecare_store.transaction(db):
        for issued, dose in FIXTURE_LINES:
            prescriptions.create_tx(db, {"patient_id": pid, "issued_on": issued, "institution": "合成病院",
                                         "prescription_kind": "regular",
                                         "lines": [_confirmed(dose)]},
                                    actor=actor)
    return db, actor, pid


def _old_ledger(path, tmp_path):
    """A ledger migrated only up to pharmacy 0002, holding the two prescriptions in the oldest line shape."""
    old_sql = tmp_path / "old_migrations"
    old_sql.mkdir()
    for sql in sorted(pharmacy_module.MODULE.migrations.glob("000[12]_*.sql")):
        shutil.copy(sql, old_sql / sql.name)
    stale = dataclasses.replace(pharmacy_module.MODULE, migrations=old_sql)
    registry = homecare_modules.Registry([stale], bundled=[stale])
    db = homecare_store.connect(path, registry.modules)
    actor, pid = _staff_and_patient(db, registry)
    now = time.time()
    with homecare_store.transaction(db):
        for rx_id, (issued, dose) in enumerate(FIXTURE_LINES, start=1):
            db.execute("INSERT INTO pharmacy_prescriptions (prescription_id, patient_id, issued_on, institution,"
                       " version, created_at, updated_at) VALUES (?,?,?,?,1,?,?)",
                       (rx_id, pid, issued, "合成病院", now, now))
            db.execute("INSERT INTO pharmacy_prescription_lines (prescription_id, position, drug_name, dose, usage, days)"
                       " VALUES (?,1,'合成薬A',?,'朝食後',14)", (rx_id, dose))
    db.close()
    return actor, pid


def _scenario(db, pid, actor):
    """The one scenario run on both databases: the visit sheet, the comparison, a reviewed copy."""
    sheet = previsit.sheet(db, pid)
    diff = sheet["prescription_diff"]
    key = diff["evidence"][0]["prescription_id"]
    info = copying.review(db, key, "diff")
    record = copying.copy_text(db, key, "diff", actor=actor, expected_digest=info["digest"])
    return sheet, diff, record


def test_the_same_scenario_on_a_fresh_and_a_migrated_ledger(tmp_path):
    fresh, fresh_actor, fresh_pid = _fresh_ledger(tmp_path / "fresh.db")
    fresh_sheet, fresh_diff, fresh_record = _scenario(fresh, fresh_pid, fresh_actor)

    old_actor, old_pid = _old_ledger(tmp_path / "migrated.db", tmp_path)
    migrated = homecare_store.connect(tmp_path / "migrated.db", REGISTRY.modules)
    numbers = [row["number"] for row in
               migrated.execute("SELECT number FROM schema_migrations WHERE module='pharmacy' ORDER BY number")]
    total = len(list(pharmacy_module.MODULE.migrations.glob("*.sql")))
    assert numbers == list(range(1, total + 1)), "the old ledger migrated forward through every migration"

    # the migrated rows predate prescription sources: reads never fail, and the comparison says honestly
    # why it cannot run (「処方元が記録されていないため」) instead of guessing across texts — never a silent compare
    mig_sheet, mig_diff, mig_record = _scenario(migrated, old_pid, old_actor)
    assert mig_diff["state"] == "unlinked" and mig_diff["items"] == []
    assert mig_sheet["prescription_diff"]["state"] == "unlinked"
    info = copying.review(migrated, mig_sheet["prescription_diff"]["evidence"][0]["prescription_id"], "diff")
    record = copying.copy_text(migrated, mig_sheet["prescription_diff"]["evidence"][0]["prescription_id"],
                               "diff", actor=old_actor, expected_digest=info["digest"])
    assert "処方元が記録されていないため" in record["text"], "the copied text itself carries the honest limit"

    # Re-entering each old row with a confirmed code and dose links it to its source. The diff evidence of an
    # unlinked prescription names only itself, so the correction walks the patient's whole history. Then the
    # scenario answers exactly as on a fresh ledger — same items, same state, same copied text
    for legacy in prescriptions.for_patient(migrated, old_pid):
        current = prescriptions.prescription(migrated, legacy["prescription_id"])
        prescriptions.update(migrated, current["prescription_id"],
                             {"lines": [_confirmed(dict(FIXTURE_LINES)[current["issued_on"]])], "prep_groups": [], "mixes": []},
                             expected_version=current["version"], actor=old_actor)
    fixed_sheet, fixed_diff, fixed_record = _scenario(migrated, old_pid, old_actor)
    assert fixed_diff["state"] == fresh_diff["state"] == "ok"
    assert fixed_diff["items"] == fresh_diff["items"]
    assert fixed_record["text"] == fresh_record["text"]
    assert fixed_record["text"].startswith("患者名 合成 患者\n")

    # both output audits carry ids only — no patient name, no copied text
    for db in (fresh, migrated):
        rows = db.execute("SELECT scope_json FROM output_events").fetchall()
        assert rows and all("合成" not in row["scope_json"] for row in rows)
    fresh.close()
    migrated.close()
