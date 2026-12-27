"""旧台帳から照会時の処方版、分担の曜日条件、観察時の訪問日を推測しない。完全合成。"""
import json
import sqlite3
from contextlib import closing

import pytest

import homecare_store
import homecare_testkit as kit


def seed_reference_history(db):
    actor, patient = kit.staff_and_patient(db)
    db.execute("INSERT INTO pharmacy_prescriptions(patient_id,issued_on,version,created_at,updated_at) "
               "VALUES (?,'2026-01-09',2,1,1)", (patient,))
    db.execute("INSERT INTO pharmacy_inquiries(patient_id,prescription_id,kind,category,content,status,sent_at,sent_by,created_by,"
               "created_at,updated_at) VALUES (?,1,'inquiry','other','合成照会','sent','2026-01-10',?,?,1,1)",
               (patient, actor, actor))
    for visit_id in (1, 2):
        db.execute("INSERT INTO visits(visit_id,patient_id,kind,visit_date,created_at,updated_at) "
                   "VALUES (?,?,'pharmacy.home_visit','2026-01-12',1,1)", (visit_id, patient))
        db.execute("INSERT INTO pharmacy_home_observations(patient_id,visit_id,visit_version,version,actor_staff_id,"
                   "observed_at,precision,created_at,source,place_kind,place,starts_on,ends_on,timing,result,note,"
                   "reason,cancelled,targets) "
                   "VALUES (?,?,1,1,?,'2026-01-10','day',1,'direct','bag','合成の袋','','','noon','set','','',0,'[]')",
                   (patient, visit_id, actor))
    db.execute("UPDATE visits SET version=2,visit_date='2026-01-14' WHERE visit_id=2")
    for key in (1, 2, 3):
        db.execute("INSERT INTO external_visits(external_id,patient_id,kind,rule,weekday,start_date,created_at) "
                   "VALUES (?,?,'other','weekly',0,'2026-01-05',1)", (key, patient))
        db.execute("INSERT INTO pharmacy_life_rules(patient_id,version,starts_on,ends_on,weekdays,scene,time_band,"
                   "at_time,place,role,supporter_kind,supporter,external_id,external_version,source,actor_staff_id,"
                   "created_at) VALUES (?,1,'2026-01-05','','[]','lunch','noon','','合成の場所','assist',"
                   "'unknown','',?,1,'合成',?,1)", (patient, key, actor))
    db.execute("UPDATE external_visits SET version=2,weekday=3 WHERE external_id=2")
    db.execute("UPDATE external_visits SET active=0 WHERE external_id=3")
    db.commit()


def test_reference_upgrade_preserves_only_provable_history(tmp_path):
    path = tmp_path / "history.db"
    core, pharmacy = kit.REGISTRY.modules
    old = kit.through(pharmacy, "report_copies", tmp_path / "previous")
    with closing(homecare_store.connect(path, [core, old])) as db:
        seed_reference_history(db)
    for _ in range(2):
        with closing(kit.connect(path)) as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("SELECT sent_prescription_version FROM pharmacy_inquiries").fetchone()[0] is None
            assert [row[0] for row in db.execute("SELECT recorded_visit_date FROM pharmacy_home_observations "
                                                "ORDER BY observation_id")] == ["2026-01-12", None]
            current, changed, inactive = [row[0] for row in db.execute(
                "SELECT external_pattern FROM pharmacy_life_rules ORDER BY rule_id")]
            assert json.loads(current) == {"rule": "weekly", "weekday": 0, "start_date": "2026-01-05", "end_date": ""}
            assert changed is None and inactive is None
            for table in ("pharmacy_home_observations", "pharmacy_life_rules"):
                with pytest.raises(sqlite3.IntegrityError, match="append_only"):
                    db.execute(f"UPDATE {table} SET version=version+1")
            db.rollback()
