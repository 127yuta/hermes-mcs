"""週・月の予定表の帳票（#650）— 完全合成、一時台帳。"""

import pytest

import homecare_catalog
import homecare_outputs as outputs
import homecare_records as records
import homecare_visits as visits

REGISTRY = homecare_catalog.registry(["pharmacy"])


def _staff(db, name="合成 薬剤師"):
    return records.create(db, "staff", {"name": name, "qualifications": ["pharmacy.pharmacist"]},
                          actor=None, registry=REGISTRY)["staff_id"]


def _patient(db, actor, name="合成 花子", **values):
    return records.create(db, "patient", {"name": name, "phone": "000-0000-0000", **values}, actor=actor,
                          registry=REGISTRY)["patient_id"]


def _visit(db, actor, patient, day, start_time, staff_id=None, status="planned", kind="pharmacy.home_visit"):
    return visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": staff_id or actor, "kind": kind,
                                        "visit_date": day, "start_time": start_time, "status": status}, actor=actor)


def _print(db, actor, report, day, staff_id=None, fieldset="standard"):
    return outputs.output(db, REGISTRY, {"report": report, "format": "print", "fieldset": fieldset,
                                         "scope": {"date": day, "staff_id": staff_id}}, actor=actor)


def _csv(db, actor, report, day, staff_id=None, encoding="utf-8-sig"):
    return outputs.output(db, REGISTRY, {"report": report, "format": "csv", "fieldset": "standard", "encoding": encoding,
                                         "scope": {"date": day, "staff_id": staff_id}}, actor=actor)


def test_week_covers_monday_to_sunday_containing_the_date(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    # 2026-06-17 is a Wednesday; its week is 06-15 (Mon) to 06-21 (Sun)
    _visit(db, actor, patient, "2026-06-15", "09:00")
    _visit(db, actor, patient, "2026-06-21", "10:00")
    _visit(db, actor, patient, "2026-06-14", "09:00")   # Sunday before
    _visit(db, actor, patient, "2026-06-22", "09:00")   # Monday after
    answer = _print(db, actor, "weekly-visits", "2026-06-17")
    assert answer["count"] == 2
    dates = [row[0] for row in answer["rows"]]
    assert dates == ["2026-06-15", "2026-06-21"]
    assert answer["columns"][:2] == ["日付", "曜日"]
    assert answer["rows"][0][1] == "月" and answer["rows"][1][1] == "日"


def test_month_rows_are_grouped_by_weekday(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    # June 2026: 06-01 is a Monday, 06-03 Wednesday, 06-08 Monday
    _visit(db, actor, patient, "2026-06-08", "09:00")
    _visit(db, actor, patient, "2026-06-01", "09:00")
    _visit(db, actor, patient, "2026-06-03", "09:00")
    _visit(db, actor, patient, "2026-07-01", "09:00")   # outside the month
    answer = _print(db, actor, "monthly-visits", "2026-06-15")
    assert answer["count"] == 3
    dates = [row[0] for row in answer["rows"]]
    assert dates == ["2026-06-01", "2026-06-08", "2026-06-03"], "月曜の回が先に、次に水曜"


def test_month_boundary_december_and_january(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _visit(db, actor, patient, "2026-12-31", "09:00")
    _visit(db, actor, patient, "2027-01-01", "09:00")
    answer = _print(db, actor, "monthly-visits", "2026-12-15")
    assert [row[0] for row in answer["rows"]] == ["2026-12-31"]
    answer = _print(db, actor, "monthly-visits", "2027-01-15")
    assert [row[0] for row in answer["rows"]] == ["2027-01-01"]


def test_rows_match_the_day_screen_data(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _visit(db, actor, patient, "2026-06-16", "09:30")
    answer = _print(db, actor, "weekly-visits", "2026-06-16")
    row = answer["rows"][0]
    # 日付・曜日・時刻・患者・種類・状態・担当・施設部屋
    assert row[2] == "09:30" and "合成 花子" in row[3] and "合成 薬剤師" in row[6]


def test_cancelled_and_untimed_and_unassigned_are_kept_and_told(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    other = records.create(db, "staff", {"name": "合成 終了職員"}, actor=actor, registry=REGISTRY)["staff_id"]
    _visit(db, actor, patient, "2026-06-16", None)                       # 時刻未定
    _visit(db, actor, patient, "2026-06-16", "10:00", status="cancelled")  # 取消
    visits.create(db, REGISTRY, {"patient_id": patient, "staff_id": other, "kind": "pharmacy.home_visit",
                                 "visit_date": "2026-06-16", "start_time": "11:00", "status": "planned"}, actor=actor)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (other,))
    answer = _print(db, actor, "weekly-visits", "2026-06-16")
    assert answer["count"] == 3
    statuses = [row[5] for row in answer["rows"]]
    assert any("中止" in one or "取消" in one for one in statuses), "取消は状態の列で分かる"
    untimed = [row for row in answer["rows"] if row[2] == "時刻未定"]
    assert untimed, "時刻のない訪問は時刻未定と出る"
    ended = [row for row in answer["rows"] if "合成 終了職員" in row[6]]
    assert ended, "無効になった職員の予定も担当の名で残る"


def test_output_record_written_per_output_and_none_on_uncodable(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _visit(db, actor, patient, "2026-06-16", "09:00")
    before = db.execute("SELECT count(*) FROM output_events").fetchone()[0]
    _print(db, actor, "weekly-visits", "2026-06-16")
    mid = db.execute("SELECT count(*) FROM output_events").fetchone()[0]
    assert mid == before + 1
    row = db.execute("SELECT report,format,row_count FROM output_events ORDER BY output_id DESC").fetchone()
    assert row["report"] == "weekly-visits" and row["format"] == "print" and row["row_count"] == 1
    rare = _patient(db, actor, name="合成 𠮷野")  # outside cp932
    _visit(db, actor, rare, "2026-06-17", "09:00")
    with pytest.raises(ValueError, match="output_unencodable"):
        _csv(db, actor, "weekly-visits", "2026-06-17", encoding="cp932")
    after = db.execute("SELECT count(*) FROM output_events").fetchone()[0]
    assert after == mid, "記録できない出力は残さない（出力も記録もしない）"


def test_csv_formula_neutralization(db):
    actor = _staff(db)
    patient = _patient(db, actor, name="=CMD合成")
    _visit(db, actor, patient, "2026-06-16", "09:00")
    payload = _csv(db, actor, "weekly-visits", "2026-06-16")
    text = payload.data.decode("utf-8-sig")
    assert "'=CMD合成" in text, "式で始まる欄は無害化される"


def test_generated_at_on_print(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _visit(db, actor, patient, "2026-06-16", "09:00")
    answer = _print(db, actor, "weekly-visits", "2026-06-16")
    assert answer.get("generated_at"), "帳票に作った日時が付く"


def test_unknown_report_still_refused_and_phone_visits_absent(db):
    actor = _staff(db)
    patient = _patient(db, actor)
    _visit(db, actor, patient, "2026-06-16", "09:00")
    with pytest.raises(ValueError, match="output_unknown"):
        _print(db, actor, "no-such-report", "2026-06-16")
    answer = _print(db, actor, "weekly-visits", "2026-06-16")
    assert answer["count"] == 1, "電話だけの対応は訪問の行に出ない（訪問の表だけを読む）"
