"""#931 E の受入試験: 新規DBと移行後の既存合成DBで同じシナリオが同じ結果を返すこと — 完全合成。

古い台帳は「pharmacy の移行を 0002 までしか持たない版」で作り、現在のコードで開き直して前へ移行する。
移行後の読み（訪問前の1枚・比較・写しの確認と出力）が新規DBと同じ形で返ることを検証する。"""
import dataclasses
import shutil
import sqlite3
import time
from contextlib import closing

import pytest

import homecare_api
import homecare_catalog
import homecare_files as files
import homecare_modules
import homecare_records
import homecare_schema_contract as contract
import homecare_store
import homecare_testkit as kit
import pharmacy_copy as copying
import pharmacy_module
import pharmacy_previsit as previsit
import pharmacy_prescriptions as prescriptions
import pharmacy_visit_report as visit_report
from homecare_document_context import PIN_UNCHANGED, EvidencePin, revalidate_pin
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


# ---- 保険の別を core の表へ写す移行（#1186） ----

COVERAGE_COLUMNS = ("coverage_id,patient_id,kind,care_level,started_on,ended_on,cert_valid_until,confirmed_on,"
                    "confirmed_method,note,version")
LEGACY = "pharmacy_patient_coverages"


def before_the_move(tmp_path):
    """保険の別が薬局の表だけにある版のモジュールの組。"""
    return [kit.through(REGISTRY.modules[0], "patient_coverages", tmp_path / "core-before", before=True),
            kit.pharmacy_before_core_coverages(tmp_path)]


def seed_coverages(path, modules):
    """番号が飛び、版が進み、後で医療保険に直した期間と取り下げた証の確認記録もある、移行前の台帳。"""
    with closing(homecare_store.connect(path, modules)) as db:
        actor, pid = _staff_and_patient(db, REGISTRY)
        other = homecare_records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor,
                                        registry=REGISTRY)["patient_id"]
        for number in (1, 2):
            files.add(db, {"patient_id": pid, "kind": "document", "title": f"合成の証{number}"},
                      b"%PDF-1.4\n% synthetic " + str(number).encode(), actor=actor)
        assert [row[0] for row in db.execute("SELECT file_id FROM patient_files ORDER BY 1")] == [1, 2]
        db.executemany(f"INSERT INTO {LEGACY}({COVERAGE_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
            (3, pid, "care", "要介護1", "2025-01-01", "2025-12-31", "2025-12-31", "2025-01-01", "card", "合成のメモ", 4),
            (7, pid, "care", "要介護2", "2026-01-01", "", "2027-12-31", "2026-01-01", "online", "", 1),
            (12, other, "care", "", "2026-02-01", "", "", "2026-02-01", "hearing", "", 2)])
        db.executemany("INSERT INTO pharmacy_care_reviews(review_id,patient_id,state,reviewed_on,coverage_id,care_level,"
                       "started_on,certificate_id,share_percent,actor_staff_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,1)", [
                           (2, pid, "applying", "2025-01-01", None, "", "", None, None, actor),
                           (5, pid, "verified", "2025-01-02", 3, "要介護1", "2025-01-01", 1, 10, actor),
                           (6, pid, "verified", "2026-01-02", 7, "要介護2", "2026-01-01", 2, 20, actor),
                           (9, other, "archive", "2026-02-02", 12, "", "2026-02-01", None, None, actor)])
        # どちらも、いま登録し直せば挿入の検査が拒む行。
        db.execute(f"UPDATE {LEGACY} SET kind='medical' WHERE coverage_id=12")
        db.execute("UPDATE patient_files SET withdrawn_at=5 WHERE file_id=2")
        return actor, pid, _rows(db, LEGACY), _rows(db, "pharmacy_care_reviews")


def _rows(db, table):
    return [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY 1")]


def test_the_coverages_move_to_the_core_with_their_ids_versions_and_reviews(tmp_path):
    path = tmp_path / "homecare.db"
    actor, pid, coverages, reviews = seed_coverages(path, before_the_move(tmp_path))
    source = dataclasses.replace(visit_report.COVERAGE, table=LEGACY)
    with closing(homecare_store.connect_readonly(path)) as db:
        seen = {key: source.observe(db, key) for key in (3, 7, 12)}
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db, \
            closing(homecare_store.connect(tmp_path / "fresh.db", REGISTRY.modules)) as fresh:
        assert len(coverages) == 3 and len(reviews) == 4
        assert _rows(db, "patient_coverages") == _rows(db, LEGACY) == coverages
        assert _rows(db, "pharmacy_care_reviews") == reviews
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert contract.schema_dump(db) == contract.schema_dump(fresh)
        # 保存済みの文書が固定した根拠は、移行の後も変わっていない。
        for key, old in seen.items():
            pin = EvidencePin("pharmacy.coverage", key, old.version, old.status, 1.0, 1)
            assert revalidate_pin(db, visit_report.COVERAGE, pin) == PIN_UNCHANGED
        # 元の表は控えで、もう書けない。
        for statement in (f"INSERT INTO {LEGACY}(patient_id,kind,started_on,confirmed_on,confirmed_method) "
                          "VALUES(1,'care','2030-01-01','2030-01-01','card')",
                          f"UPDATE {LEGACY} SET note='x'", f"DELETE FROM {LEGACY}"):
            with pytest.raises(sqlite3.IntegrityError, match="moved_to_core"):
                db.execute(statement)
        for statement in ("UPDATE pharmacy_care_reviews SET state=state", "DELETE FROM pharmacy_care_reviews"):
            with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                db.execute(statement)

        def write(op, **body):
            return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **body}, registry=REGISTRY,
                                      allowed=None)["record"]

        # 移行の後に登録した期間は次の番号になり、確認記録を結べる。
        write("coverage.update", id=7, expected_version=1, values={"ended_on": "2026-06-30"})
        added = write("coverage.create", values={"patient_id": pid, "kind": "care", "care_level": "要介護3",
                                                 "started_on": "2026-07-01", "confirmed_on": "2026-07-01",
                                                 "confirmed_method": "card"})
        assert (added["coverage_id"], added["version"]) == (13, 1)
        panel = homecare_api.read(db, "pharmacy/coverages", {"patient": str(pid)}, registry=REGISTRY)
        assert [row["coverage_id"] for row in panel["items"]] == [13, 7, 3]
        assert [row["review_id"] for row in panel["reviews"]] == [6, 5, 2]
        db.execute("INSERT INTO pharmacy_care_reviews(patient_id,state,reviewed_on,coverage_id,actor_staff_id,at) "
                   "VALUES(?,'verified','2026-07-02',13,?,1)", (pid, actor))
        with pytest.raises(sqlite3.IntegrityError, match="patient_mismatch"):
            db.execute("INSERT INTO pharmacy_care_reviews(patient_id,state,reviewed_on,coverage_id,actor_staff_id,at) "
                       "VALUES(?,'verified','2026-07-02',12,?,1)", (pid, actor))


def test_a_failure_in_the_move_restores_the_core_and_the_pharmacy(tmp_path):
    path = tmp_path / "homecare.db"
    _actor, _pid, coverages, reviews = seed_coverages(path, before_the_move(tmp_path))
    with closing(homecare_store.connect_readonly(path)) as db:
        before = contract.schema_dump(db), _rows(db, "schema_migrations")
    core, pharmacy = REGISTRY.modules
    broken = kit.through(pharmacy, "coverages_to_core", tmp_path / "broken")
    with max(broken.migrations.iterdir()).open("a", encoding="utf-8") as stream:
        stream.write("INSERT INTO patient_coverages SELECT * FROM pharmacy_patient_coverages;\n")
    with pytest.raises(sqlite3.IntegrityError):
        homecare_store.connect(path, [core, broken])
    with closing(homecare_store.connect_readonly(path)) as db:
        assert (contract.schema_dump(db), _rows(db, "schema_migrations")) == before
        assert (_rows(db, LEGACY), _rows(db, "pharmacy_care_reviews")) == (coverages, reviews)
    homecare_store.connect(path, REGISTRY.modules).close()  # 直した版で開けば、そのまま移る


# ---- 補正に元の残薬の記録を持たせる移行（#638） ----


def test_the_corrections_keep_their_rows_and_gain_an_empty_count(tmp_path):
    core, pharmacy = REGISTRY.modules
    path, table = tmp_path / "homecare.db", "pharmacy_supply_adjustments"
    before = kit.through(pharmacy, "supply_adjustment_observations", tmp_path / "before", before=True)
    with closing(homecare_store.connect(path, [core, before])) as db:
        actor, pid = _staff_and_patient(db, REGISTRY)
        # Build the source with the columns of 0050, before the issue-date basis introduced in 0076.
        with homecare_store.transaction(db):
            rx_id = kit.old_row(db, "pharmacy_prescriptions", patient_id=pid, issued_on="2026-01-05",
                                institution="合成医院", entry_method="manual")
            db.execute("INSERT INTO pharmacy_prescription_lines"
                       "(prescription_id,position,rp_no,line_kind,drug_name,days,started_on,ended_on)"
                       " VALUES(?,1,1,'regular','合成薬',14,'2026-01-05','2026-01-18')", (rx_id,))
        visit = kit.visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                 "visit_date": "2026-01-05", "status": "done"}, actor=actor)
        count = kit.old_row(db, "pharmacy_supply_observations", patient_id=pid, visit_id=visit["visit_id"],
                            basis_prescription_id=rx_id, basis_version=1, remaining_days=7,
                            includes_visit_day=1, covers="previous", recorded_by=actor)
        common = {"patient_id": pid, "reason": "合成", "basis_prescription_id": rx_id, "created_by": actor}
        live = kit.old_row(db, table, kind="next", adjusted_on="2026-01-20", **common)
        kit.old_row(db, table, kind="runout", adjusted_on="2026-01-18", cancelled_at=2, cancelled_by=actor, version=2, **common)
        db.commit()
        old, counts = _rows(db, table), _rows(db, "pharmacy_supply_observations")
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db, \
            closing(homecare_store.connect(tmp_path / "fresh.db", REGISTRY.modules)) as fresh:
        assert len(old) == 2 and _rows(db, table) == [row + (None, None) for row in old]
        assert len(counts) == 1 and _rows(db, "pharmacy_supply_observations") == counts
        previous = prescriptions.prescription(db, rx_id)
        assert previous.get("issued_on_basis") is None
        assert previous["issued_on"] == "2026-01-05"
        assert [(row["drug_name"], row["days"]) for row in previous["lines"]] == [("合成薬", 14)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert contract.schema_dump(db) == contract.schema_dump(fresh)
        # 記録の番号と版はそろって入り、ない記録は指せない。
        for pair in ((count, None), (None, 1), (count, 0), (99, 1)):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(f"UPDATE {table} SET observation_id=?,observation_version=? WHERE adjustment_id=?", (*pair, live))


def test_instruction_migration_rolls_back_and_keeps_existing_sources_on_retry(tmp_path):
    from rx_origin_cases import seed_0047

    path = tmp_path / "homecare.db"
    core, pharmacy = REGISTRY.modules
    core = kit.through(core, "carryover_rechecks", tmp_path / "core-0084")
    legacy = kit.through(pharmacy, "read_prescriptions", tmp_path / "legacy")
    with closing(homecare_store.connect(path, [core, legacy])) as db:
        seed_0047(db)
    previous = kit.through(pharmacy, "dispensing_sources", tmp_path / "previous")
    carried = ("pharmacy_prescription_lines", "pharmacy_dispensing_orders",
               "pharmacy_read_sources", "pharmacy_read_prescriptions")
    core_version = max(number for number, _, _ in homecare_store.migrations(core.migrations))
    with closing(homecare_store.connect(path, [core, previous])) as db:
        assert homecare_store.verified_backup_versions(db) == {"core": core_version, "pharmacy": 77}
        shape = contract.schema_dump(db)
        history = _rows(db, "schema_migrations")
        headers = _rows(db, "pharmacy_prescriptions")
        records = {name: _rows(db, name) for name in carried}
        assert len(headers) == 3 and all(records.values())

    # 合成DBで0078の最後の文だけを失敗させる。
    stem = next(name[5:-4] for number, name, _ in homecare_store.migrations(pharmacy.migrations) if number == 78)
    broken = kit.through(pharmacy, stem, tmp_path / "broken")
    with max(broken.migrations.iterdir()).open("a", encoding="utf-8") as stream:
        stream.write("\nINSERT INTO synthetic_missing_instruction_table VALUES(1);\n")
    with pytest.raises(sqlite3.OperationalError, match="synthetic_missing_instruction_table"):
        homecare_store.connect(path, [core, broken])
    with closing(homecare_store.connect_readonly(path)) as db:
        assert contract.schema_dump(db) == shape
        assert _rows(db, "schema_migrations") == history
        assert _rows(db, "pharmacy_prescriptions") == headers
        assert {name: _rows(db, name) for name in carried} == records

    corrected = kit.through(pharmacy, stem, tmp_path / "corrected")
    with closing(homecare_store.connect(path, [core, corrected])) as db:
        assert homecare_store.verified_backup_versions(db) == {"core": core_version, "pharmacy": 78}
        assert _rows(db, "pharmacy_prescriptions") == [(*row, None) for row in headers]
        assert {name: _rows(db, name) for name in carried} == records
        for name in ("pharmacy_instruction_versions", "pharmacy_instructions", "pharmacy_instruction_targets"):
            assert not _rows(db, name)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
