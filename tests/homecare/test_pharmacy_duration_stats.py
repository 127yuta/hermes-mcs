"""滞在時間の実績の読取り（#671）— 完全合成、一時台帳。"""
import pharmacy_duration_stats as stats


def _setup(db):
    db.execute("INSERT INTO patients(name, phone, created_at, updated_at) VALUES('患者A', '000', 0, 0)")
    db.execute("INSERT INTO staff(name, created_at, updated_at) VALUES('職員', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(1, 1, 1, 'pharmacy.home_visit', '2026-06-01', 'done', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(2, 1, 1, 'pharmacy.home_visit', '2026-06-08', 'done', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(3, 1, 1, 'pharmacy.home_visit', '2026-06-15', 'done', 0, 0)")
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(4, 1, 1, 'pharmacy.home_visit', '2026-06-22', 'done', 0, 0)")
    db.commit()


def _episode(db, episode_id, visit_id, onsite, finished, accompanying="no", phase="visit_finished"):
    db.execute(
        "INSERT INTO pharmacy_visit_episodes(episode_id, visit_id, patient_id, phase, accompanying,"
        " onsite_at, visit_finished_at, created_at, updated_at) VALUES(?,?,?,?,?,?,?,0,0)",
        (episode_id, visit_id, 1, phase, accompanying, onsite, finished))


def test_median_spread_and_exclusions(db):
    _setup(db)
    _episode(db, 1, 1, 1000, 1000 + 30 * 60)       # 30分
    _episode(db, 2, 2, 2000, 2000 + 40 * 60)       # 40分
    _episode(db, 3, 3, 3000, 3000 + 50 * 60)       # 50分 → 中央値40
    _episode(db, 4, 4, 4000, 4000 + 9 * 3600)      # 9時間 → 除外（押し忘れの疑い）
    db.execute("INSERT INTO visits(visit_id, patient_id, staff_id, kind, visit_date, status, created_at, updated_at)"
               " VALUES(5, 1, 1, 'pharmacy.home_visit', '2026-06-23', 'done', 0, 0)")
    _episode(db, 5, 5, None, 5000)                  # 時刻なし → 除外
    found = stats.durations(db)
    item = [row for row in found["items"] if row["accompanying"] == "no"][0]
    assert item["median_minutes"] == 40 and item["count"] == 3
    assert item["min_minutes"] == 30 and item["max_minutes"] == 50
    assert found["excluded"]["over_8h"] == 1 and found["excluded"]["missing_times"] == 1
    assert found["excluded_total"] == 2, "除外は黙って捨てず数える"


def test_accompanying_separate_and_negative(db):
    _setup(db)
    _episode(db, 1, 1, 1000, 1000 + 30 * 60)
    _episode(db, 2, 2, 2000, 2000 + 60 * 60, accompanying="yes")
    _episode(db, 3, 3, 3000, 2000)  # 負 → 除外
    found = stats.durations(db)
    kinds = {(item["accompanying"]) for item in found["items"]}
    assert kinds == {"no", "yes"}, "同行は別集計"
    assert found["excluded"]["negative"] == 1


def test_period_excludes_future(db):
    _setup(db)
    _episode(db, 1, 1, 1000, 1000 + 30 * 60)
    _episode(db, 2, 2, 2000, 2000 + 40 * 60)
    found = stats.durations(db, until=3000)
    assert sum(item["count"] for item in found["items"]) == 1, "未来の実績を混ぜない"
    assert found["excluded"]["out_of_period"] == 1
    unchanged = stats.durations(db, until=3000)
    assert unchanged == found, "同じ境界では同じ結果（過去の予測が未来で変わらない）"


def test_insufficient_marked(db):
    _setup(db)
    _episode(db, 1, 1, 1000, 1000 + 30 * 60)
    found = stats.durations(db)
    assert found["insufficient"], "標本の足りない組を示す"
    assert found["insufficient"][0]["count"] == 1
