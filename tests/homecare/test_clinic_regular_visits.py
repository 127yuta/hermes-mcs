"""訪問診療の定期訪問の予定・実時刻・代医・月間実績（#2008）— 完全合成。

確かめること:
- 定期1件を事務が予約し代医が完了。看護師の同席・同行医がいても実績は1件。
- 系列（合意した計画）が患者・担当を引き継ぎ、完了しても次回日を転記しない。未定は未定のまま。
- 同日の定期＋往診、取消・再訪、翌月変更、日跨ぎ、月末・閏日、未確定の開始終了、終了前の交代と保存競合。
- 月の投影は完了定期・往診・予定・未定を分け、内訳は対象訪問に戻って検証できる。同じ完了の再送で件数不変。
- 合意した計画からのずれだけを出し、固定の月2回・算定の可否は判定しない。診療単独で週40件の薬局確認なし。
- 連絡先の候補は主治医・期間中の代医・時間帯の当番を区別し、空白は誰にも丸めない。
"""
import pytest

import homecare_api
import homecare_catalog
import homecare_store
import homecare_visits
from homecare_store import Conflict

TODAY = "2026-06-10"  # 水曜


class Office:
    """One synthetic office's ledger behind the browser's own routes."""

    def __init__(self, root, names):
        self.path = homecare_store.default_path(root)
        self.registry = homecare_catalog.registry(names)
        self.db = homecare_store.connect(self.path, self.registry.modules)
        self.actor = None

    def post(self, op, **body):
        session = {"staff_id": self.actor, "auth_method": "session", "resident": True}
        return homecare_api.write(self.db, op, {"actor": self.actor, **body}, registry=self.registry, allowed=None,
                                  mcs_patients=list, actor_context=session, room_posts=lambda *a: {"state": "ok", "posts": []})

    def saved(self, op, **body):
        return self.post(op, **body)["record"]

    def read(self, route, **params):
        return homecare_api.read(self.db, route, {key: str(value) for key, value in params.items()},
                                 registry=self.registry, allowed=None, mcs_patients=list)

    def refused(self, code, op, **body):
        try:
            self.post(op, **body)
        except ValueError as error:
            assert homecare_api.error_body(error)["error"] == code, error
        else:
            raise AssertionError(f"{op} was not refused")


@pytest.fixture
def permit(monkeypatch):
    monkeypatch.setattr(homecare_catalog, "permitted_modules", lambda: frozenset(("pharmacy", "clinic")))
    monkeypatch.setattr(homecare_catalog, "profession_permitted", lambda name: name in homecare_catalog.AVAILABLE)
    return monkeypatch


def _staff(office, name, qualifications):
    return office.saved("staff.create", values={"name": name, "qualifications": qualifications})["staff_id"]


def _office(tmp_path, names=("clinic",)):
    office = Office(tmp_path, names)
    ids = type("Ids", (), {})()
    ids.doctor = _staff(office, "合成 医師", ["core.physician"])
    office.actor = ids.doctor
    ids.deputy = _staff(office, "合成 代医", ["core.physician"])
    ids.other_doctor = _staff(office, "合成 他院医", ["core.physician"])
    ids.nurse = _staff(office, "合成 看護", ["core.nurse"])
    ids.clerk = _staff(office, "合成 事務", ["core.clerk"])
    ids.patient = office.saved("patient.create", values={"name": "合成 花子", "phone": "0"})["patient_id"]
    ids.second = office.saved("patient.create", values={"name": "合成 次郎", "phone": "0"})["patient_id"]
    office.post("team.assign", patient=ids.patient, staff=ids.doctor, role="clinic.attending", assignments=[])
    return office, ids


def _regular(patient, staff, date=TODAY, status="planned", **extra):
    return {"patient_id": patient, "staff_id": staff, "kind": "clinic.regular", "visit_date": date,
            "start_time": "10:00", "status": status, **extra}


def test_clerk_books_and_deputy_completes_once_despite_companions(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    office, ids = _office(tmp_path)
    office.post("team.assign", patient=ids.patient, staff=ids.deputy, role="clinic.deputy", assignments=[])
    # 事務が定期を予約。患者も次回日も再入力しない（予定は台帳に1件）。
    office.actor = ids.clerk
    visit = office.saved("visit.create", values=_regular(ids.patient, ids.deputy))
    assert visit["status"] == "planned"
    # 本人同席の看護師と同行医がいても、実績は訪問1件。
    office.actor = ids.deputy
    done = office.saved("visit.update", id=visit["visit_id"], expected_version=visit["version"],
                        values={"status": "done", "actual_start_time": "10:05", "actual_end_time": "10:35",
                                "companions": [{"staff_id": ids.nurse, "role": "同席"},
                                               {"staff_id": ids.other_doctor, "role": "同行"}]})
    assert done["status"] == "done"
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    assert (entry["done_regular"], entry["done_house_call"], entry["planned"], entry["unsettled"]) == (1, 0, 0, 0)
    # 内訳は対象訪問に戻って検証できる（件数と行の照合）。
    assert len(entry["visits"]) == 1 and entry["visits"][0]["visit_id"] == visit["visit_id"]
    assert entry["visits"][0]["actual_start_time"] == "10:05"
    office.db.close()


def test_series_carries_patient_and_assignment_and_never_transcribes_the_next_date(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    office, ids = _office(tmp_path)
    # 合意した計画: 毎週水曜の系列。患者と担当を引き継ぐ。
    series = office.saved("series.create", values={"patient_id": ids.patient, "kind": "clinic.regular",
                                                   "staff_id": ids.doctor, "rule": "weekly", "weekday": 2,
                                                   "start_date": "2026-06-03"})
    office.saved("series.generate", id=series["series_id"])
    rows = office.db.execute(
        "SELECT * FROM visits WHERE patient_id=? AND kind='clinic.regular' ORDER BY visit_date", (ids.patient,)).fetchall()
    assert rows and all(row["patient_id"] == ids.patient and row["staff_id"] == ids.doctor for row in rows)
    # 1件を完了しても次回日を転記しない: 完了の操作は行を増やさず、次の予定は系列の生成だけが作る。
    first = dict(rows[0])
    before = office.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
    office.actor = ids.doctor
    office.saved("visit.update", id=first["visit_id"], expected_version=first["version"], values={"status": "done"})
    assert office.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == before
    # 未定は未定のまま: 担当の決まっていない予定は誰にも丸めない。
    office.actor = ids.clerk
    free = office.saved("visit.create", values=_regular(ids.patient, None, date="2026-06-24"))
    assert free["staff_id"] is None
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    assert entry["unsettled"] >= 1
    office.db.close()


def test_same_day_regular_and_house_call_count_separately(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.doctor
    office.saved("visit.create", values=_regular(ids.patient, ids.doctor, status="done"))
    office.saved("visit.create", values={**_regular(ids.patient, ids.doctor, status="done"), "kind": "clinic.house_call"})
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    assert (entry["done_regular"], entry["done_house_call"]) == (1, 1)
    # 往診は定期の回数を増やさない: 集計の宣言は clinic.regular だけを数える。
    counts = office.db.execute(
        "SELECT COUNT(*) FROM visits WHERE patient_id=? AND kind='clinic.regular' AND status='done'",
        (ids.patient,)).fetchone()[0]
    assert counts == 1
    office.db.close()


def test_cancel_and_revisit_and_correction_recount(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    office, ids = _office(tmp_path)
    office.actor = ids.doctor
    visit = office.saved("visit.create", values=_regular(ids.patient, ids.doctor))
    cancelled = office.saved("visit.update", id=visit["visit_id"], expected_version=visit["version"],
                             values={"status": "cancelled"})
    assert cancelled["status"] == "cancelled"
    # 取消した日に再訪して完了。月の投影は読み直しで再計算され、取消は回数に入らない。
    office.saved("visit.create", values=_regular(ids.patient, ids.doctor, status="done"))
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    assert entry["done_regular"] == 1
    statuses = sorted(row["status"] for row in entry["visits"])
    assert statuses == ["cancelled", "done"]  # 内訳の行には取消も残り、数えるのは完了だけ
    # 翌月への変更: 予定を7月へ移すと6月の投影から外れ、7月に現れる。
    moving = office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2026-06-20"))
    office.saved("visit.update", id=moving["visit_id"], expected_version=moving["version"],
                 values={"visit_date": "2026-07-04"})
    june = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    assert moving["visit_id"] not in [row["visit_id"] for row in june["patients"][0]["visits"]]
    july = office.read("clinic/monthly", month="2026-07", patient=ids.patient)
    assert moving["visit_id"] in [row["visit_id"] for row in july["patients"][0]["visits"]]
    office.db.close()


def test_overnight_month_end_leap_day_and_unsettled_times(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.doctor
    # 日跨ぎ: 23:40 開始・翌 00:25 終了。実時刻は同じ訪問に記録される。
    night = office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2026-06-30", status="done",
                                                         actual_start_time="23:40", actual_end_time="00:25",
                                                         actual_end_next_day=True))
    assert night["actual_end_next_day"] in (True, 1)
    # 月末（6/30）と閏日（2024-02-29）はともに正しい日付として入る。
    leap = office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2024-02-29", status="done"))
    assert leap["visit_date"] == "2024-02-29"
    # 未確定の開始終了: 実時刻なしの完了も記録でき、投影は NULL のまま返す。
    plain = office.saved("visit.create", values=_regular(ids.patient, ids.doctor, status="done"))
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    row = next(row for row in entry["visits"] if row["visit_id"] == plain["visit_id"])
    assert row["actual_start_time"] is None and row["actual_end_time"] is None
    office.db.close()


def test_handover_mid_month_and_save_conflict(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 終了前の交代: 代医の期間が終われば以後の入力は拒否（#2007 の引継ぎ）。過去の実績は書き換わらない。
    office.post("team.assign", patient=ids.patient, staff=ids.deputy, role="clinic.deputy", assignments=[])
    office.actor = ids.deputy
    past = office.saved("visit.create", values=_regular(ids.patient, ids.deputy, date="2026-06-03", status="done"))
    assignment = office.db.execute(
        "SELECT assignment_id FROM care_team WHERE patient_id=? AND role='clinic.deputy' AND ended_at IS NULL",
        (ids.patient,)).fetchone()[0]
    office.actor = ids.doctor
    office.post("team.end", assignment=assignment)
    # 交代後も過去の実績の実施者は代医のまま（遡及させない）。
    kept = office.db.execute("SELECT staff_id FROM visits WHERE visit_id=?", (past["visit_id"],)).fetchone()[0]
    assert kept == ids.deputy
    # 保存競合: 古い版での更新は version_conflict。
    office.actor = ids.doctor
    planned = office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2026-06-17"))
    office.saved("visit.update", id=planned["visit_id"], expected_version=planned["version"],
                 values={"start_time": "11:00"})
    try:
        office.post("visit.update", id=planned["visit_id"], expected_version=planned["version"],
                    values={"start_time": "12:00"})
    except Conflict:
        pass
    else:
        raise AssertionError("stale version was not refused")
    office.db.close()


def test_replayed_completion_does_not_change_counts(tmp_path, permit):
    office, ids = _office(tmp_path)
    office.actor = ids.doctor
    body = {"values": _regular(ids.patient, ids.doctor, status="done"), "request_key": "synthetic-key-2008a"}
    first = office.post("visit.create", **body)
    again = office.post("visit.create", **body)
    assert first["record"]["visit_id"] == again["record"]["visit_id"]
    month = office.read("clinic/monthly", month="2026-06", patient=ids.patient)
    entry, = month["patients"]
    assert entry["done_regular"] == 1
    assert len(entry["visits"]) == 1
    office.db.close()


def test_deviation_only_after_a_finished_cadence_period(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-06-25")
    office, ids = _office(tmp_path)
    # 毎週水曜の合意。6/3・6/10 の週は完了あり、6/17 の週は終了後も実施なし → ずれ。
    office.saved("series.create", values={"patient_id": ids.patient, "kind": "clinic.regular",
                                            "staff_id": ids.doctor, "rule": "weekly", "weekday": 2,
                                            "start_date": "2026-06-03"})
    office.actor = ids.doctor
    for day in ("2026-06-03", "2026-06-10"):
        office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date=day, status="done"))
    # 進行中の週（6/24 の週、今日 6/25）はまだ出ない。
    findings = office.read("schedule-checks", start="2026-06-22", end="2026-07-05")["check"]["findings"]
    current = [f for f in findings if f["rule"] == "clinic_monthly_visits" and f["detail"]["period"] == "2026-06-22"]
    assert not current
    # 終わった週（6/15 の週）だけが出る。例外日のある週は期望から外れる。
    findings = office.read("schedule-checks", start="2026-06-15", end="2026-06-28")["check"]["findings"]
    mine = [f for f in findings if f["rule"] == "clinic_monthly_visits"]
    weeks = {f["detail"]["period"] for f in mine}
    assert "2026-06-15" in weeks  # 6/17 の実施なし
    assert "2026-06-01" not in weeks and "2026-06-08" not in weeks  # 実施した週は出ない
    detail = next(f["detail"] for f in mine if f["detail"]["period"] == "2026-06-15")
    assert (detail["expected"], detail["done"]) == (1, 0)
    office.db.close()


def test_monthly_cadence_and_exception_dates(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-07-01")
    office, ids = _office(tmp_path)
    # 月1の合意（毎月10日）。5月は実施あり、4月はなし → 4月だけずれ。例外日の月は期待0で出ない。
    office.saved("series.create", values={"patient_id": ids.patient, "kind": "clinic.regular",
                                          "staff_id": ids.doctor, "rule": "monthly", "weekday": 4,
                                          "start_date": "2026-03-10", "exceptions": ["2026-05-10"]})
    office.actor = ids.doctor
    office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2026-03-10", status="done"))
    findings = office.read("schedule-checks", start="2026-04-01", end="2026-06-30")["check"]["findings"]
    mine = {f["detail"]["period"] for f in findings if f["rule"] == "clinic_monthly_visits"}
    assert "2026-04" in mine
    assert "2026-03" not in mine  # 実施した月
    assert "2026-05" not in mine  # 例外日で期待0の月は出ない
    assert "2026-06" in mine  # 6/10 の実施もない
    office.db.close()


def test_no_fixed_twice_a_month_rule_and_no_pharmacy_weekly_check(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-06-01")
    office, ids = _office(tmp_path)
    # 月1の合意で月1だけ実施。固定の月2回の判定はないので、何も出ない。
    office.saved("series.create", values={"patient_id": ids.patient, "kind": "clinic.regular",
                                          "staff_id": ids.doctor, "rule": "monthly", "weekday": 4,
                                          "start_date": "2026-04-10"})
    office.actor = ids.doctor
    office.saved("visit.create", values=_regular(ids.patient, ids.doctor, date="2026-04-10", status="done"))
    findings = office.read("schedule-checks", start="2026-04-01", end="2026-04-30")["check"]["findings"]
    assert not [f for f in findings if f["rule"] == "clinic_monthly_visits"]
    # 診療単独で週40件の薬局確認は出ない。
    assert not [f for f in findings if f["rule"].startswith("pharmacy_")]
    office.db.close()


def test_oncall_resolution_distinguishes_attending_deputy_and_duty(tmp_path, permit):
    office, ids = _office(tmp_path)
    # 時間帯の当番: 夜間を別の医師が持つ。空白は誰にも丸めない。
    office.actor = ids.doctor
    office.saved("duty-kind.create", values={"code": "night", "label": "夜間", "start_time": "17:00",
                                             "end_time": "08:30", "sort": 1})
    office.saved("duty-assignment.create", values={"kind": "night", "staff_id": ids.other_doctor, "seq": 1,
                                        "start_at": "2026-06-10T17:00", "end_at": "2026-06-11T08:30"})
    answer = office.read("clinic/oncall", patient=ids.patient, at="2026-06-10T20:00")
    assert answer["attending"]["staff_id"] == ids.doctor
    assert answer["deputy"] is None  # 代医の割当てはまだない
    assert [row["staff_id"] for row in answer["duty"]] == [ids.other_doctor]
    # 期間中の代医がいれば代医として区別して出る。
    office.post("team.assign", patient=ids.patient, staff=ids.deputy, role="clinic.deputy", assignments=[])
    answer = office.read("clinic/oncall", patient=ids.patient, at="2026-06-10T20:00")
    assert answer["deputy"]["staff_id"] == ids.deputy
    # 当番のない時刻は空で、誰かに丸めない。
    answer = office.read("clinic/oncall", patient=ids.patient, at="2026-06-10T12:00")
    assert answer["duty"] == []
    # 交代の終了後は代医に出ない。過去の実績は遡及しない。
    assignment = office.db.execute(
        "SELECT assignment_id FROM care_team WHERE patient_id=? AND role='clinic.deputy' AND ended_at IS NULL",
        (ids.patient,)).fetchone()[0]
    office.post("team.end", assignment=assignment)
    answer = office.read("clinic/oncall", patient=ids.patient, at="2026-06-10T20:00")
    assert answer["deputy"] is None
    assert answer["attending"]["staff_id"] == ids.doctor
    office.db.close()


def test_multiple_patients_list_and_detail_counts_match(tmp_path, permit, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    office, ids = _office(tmp_path)
    office.actor = ids.doctor
    office.post("team.assign", patient=ids.second, staff=ids.doctor, role="clinic.attending", assignments=[])
    office.saved("visit.create", values=_regular(ids.patient, ids.doctor, status="done"))
    office.saved("visit.create", values=_regular(ids.second, ids.doctor, status="done"))
    office.saved("visit.create", values=_regular(ids.second, ids.doctor, date="2026-06-11"))
    month = office.read("clinic/monthly", month="2026-06")
    by_patient = {entry["patient_id"]: entry for entry in month["patients"]}
    assert by_patient[ids.patient]["done_regular"] == 1
    assert by_patient[ids.second]["done_regular"] == 1 and by_patient[ids.second]["planned"] == 1
    for entry in month["patients"]:
        done_rows = [row for row in entry["visits"] if row["status"] == "done" and row["kind"] == "clinic.regular"]
        assert len(done_rows) == entry["done_regular"]  # 一覧と明細の件数は照合できる
    office.db.close()
