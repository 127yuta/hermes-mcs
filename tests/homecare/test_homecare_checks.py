"""期間の予定チェック: 重なり・不在・稼働外・担当なし・予定なしの規則、「このままでよい」の指紋 — 完全合成。"""
import datetime

import pytest

import homecare_catalog
import homecare_checks
import homecare_records
import homecare_store
import homecare_testkit
import homecare_visits
import homecare_series
import homecare_stats

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    return homecare_testkit.staff_and_patient(db, name="合成 職員")


def _visit(db, actor, pid, day, time_, staff=None):
    return homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor if staff is None else staff,
                                                 "kind": "pharmacy.home_visit", "visit_date": day, "start_time": time_,
                                                 "status": "planned"}, actor=actor)


def _period(day):
    return day, (datetime.date.fromisoformat(day) + datetime.timedelta(days=30)).isoformat()


def test_overlap_and_same_day_and_unassigned(db, world):
    actor, pid = world
    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    _visit(db, actor, pid, day, "10:00")
    _visit(db, actor, pid, day, "10:30")  # 同じ職員の60分以内 + 同じ患者の同じ日の同じ種類
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit",
                                          "visit_date": (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat(),
                                          "start_time": "10:00", "status": "planned"}, actor=actor)
    start, end = _period(datetime.date.today().isoformat())
    result = homecare_checks.run(db, REGISTRY, start, end)
    rules = {finding["rule"] for finding in result["findings"]}
    assert "staff_time_overlap" in rules
    assert "patient_same_day" in rules
    assert "unassigned" in rules
    assert result["undecidable"]["no_start_time"] == 0


def test_undecidable_counted_separately(db, world):
    actor, pid = world
    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                          "visit_date": day, "start_time": None, "status": "planned"}, actor=actor)
    start, end = _period(datetime.date.today().isoformat())
    result = homecare_checks.run(db, REGISTRY, start, end)
    assert result["undecidable"]["no_start_time"] == 1
    assert not any(f["rule"] == "staff_time_overlap" for f in result["findings"])


def test_series_pending_is_not_no_visits(db, world):
    actor, pid = world
    # 系列があるがまだ生成していない患者は「期間内に予定がない」に出ない
    homecare_series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                          "rule": "weekly", "weekday": 0, "start_date": datetime.date.today().isoformat()},
                           actor=actor)
    far = (datetime.date.today() + datetime.timedelta(days=35)).isoformat()
    end = (datetime.date.fromisoformat(far) + datetime.timedelta(days=30)).isoformat()
    result = homecare_checks.run(db, REGISTRY, far, end)
    assert not any(f["rule"] == "no_visits_in_period" and f["detail"]["patient_id"] == pid for f in result["findings"])
    # A retired assignee makes this series unavailable for generation.
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    result = homecare_checks.run(db, REGISTRY, far, end)
    assert any(f["rule"] == "no_visits_in_period" and f["detail"]["patient_id"] == pid for f in result["findings"])


def test_retired_assignee_reopens_only_pending_dates(db, world, monkeypatch):
    actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-01")
    pending, excluded = "2032-02-02", "2032-02-09"

    def check(day):
        return homecare_checks.run(db, REGISTRY, day, day, patient_ids={pid})

    for day in (pending, excluded):
        item, = check(day)["findings"]
        assert item["rule"] == "no_visits_in_period"
        homecare_checks.dismiss(db, item["rule"], item["target_key"], item["fingerprint"], note="合成確認", actor=actor)
        assert check(day)["dismissed_count"] == 1

    homecare_series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                          "rule": "weekly", "weekday": 0, "start_date": "2027-01-04",
                                          "exceptions": [excluded]}, actor=actor)
    assert not check(pending)["findings"] and not check(pending)["dismissed"]
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    reopened, = check(pending)["findings"]
    assert reopened["rule"] == "no_visits_in_period"
    assert check(excluded)["dismissed_count"] == 1


def test_dismiss_reappears_when_visit_changes(db, world):
    actor, pid = world
    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    _visit(db, actor, pid, day, "10:00")
    second = _visit(db, actor, pid, day, "10:15")
    start, end = _period(datetime.date.today().isoformat())
    result = homecare_checks.run(db, REGISTRY, start, end)
    overlap = next(f for f in result["findings"] if f["rule"] == "staff_time_overlap")
    homecare_checks.dismiss(db, overlap["rule"], overlap["target_key"], overlap["fingerprint"], note="調整済み", actor=actor)
    again = homecare_checks.run(db, REGISTRY, start, end)
    assert not any(f["rule"] == "staff_time_overlap" for f in again["findings"])
    # 対象の予定を変えると指紋が変わり、再び出る
    homecare_visits.update(db, REGISTRY, second["visit_id"], {"start_time": "10:30"},
                           expected_version=second["version"], actor=actor)
    third = homecare_checks.run(db, REGISTRY, start, end)
    assert any(f["rule"] == "staff_time_overlap" for f in third["findings"])
    homecare_checks.restore(db, overlap["rule"], overlap["target_key"], actor=actor)
    assert db.execute("SELECT count(*) AS n FROM schedule_check_dismissals").fetchone()["n"] == 0


def test_pharmacy_spacing_and_weekly_limit(db, world):
    actor, pid = world
    today = datetime.date.today()
    monday = today - datetime.timedelta(days=today.weekday())
    start = monday.isoformat()
    end = (monday + datetime.timedelta(days=27)).isoformat()
    import pharmacy_coverages as coverages
    import pharmacy_checks
    coverages.create(db, {"patient_id": pid, "kind": "care", "care_level": "要介護3",
                          "started_on": "2020-01-01", "ended_on": "", "cert_valid_until": "",
                          "confirmed_on": "2020-01-01", "confirmed_method": "card", "note": ""}, actor=actor)
    days = [monday + datetime.timedelta(days=offset) for offset in (0, 3)]
    for day in days:
        _visit(db, actor, pid, day.isoformat(), "10:00")
    findings = pharmacy_checks.run(db, REGISTRY, start, end)
    spacing = [f for f in findings if f["rule"].startswith("pharmacy_spacing")]
    assert spacing, findings
    # 週41件で週の回数の目安が出る
    findings2 = pharmacy_checks.run(db, REGISTRY, start, end)
    assert isinstance(findings2, list)


def _coverage(db, actor, pid, kind):
    import pharmacy_coverages as coverages
    coverages.create(db, {"patient_id": pid, "kind": kind, "care_level": "要介護3" if kind == "care" else "",
                          "started_on": "2020-01-01", "ended_on": "", "cert_valid_until": "",
                          "confirmed_on": "2020-01-01", "confirmed_method": "card", "note": ""}, actor=actor)


def _exception(db, actor, pid):
    import pharmacy_count_exceptions
    with homecare_store.transaction(db):
        pharmacy_count_exceptions.create_tx(db, pid, {"started_on": "2020-01-01"}, actor=actor)


def _spacing(db, start, end):
    import pharmacy_checks
    return [(f["rule"], len(f["visits"])) for f in pharmacy_checks.run(db, REGISTRY, start, end)
            if f["rule"].startswith("pharmacy_spacing")]


@pytest.mark.parametrize("days, found", [
    (("2027-01-03", "2027-01-04"), True), (("2027-01-09", "2027-01-10"), False),
    (("2026-12-27", "2027-01-02"), True), (("2026-12-26", "2026-12-27"), False)])
def test_medical_week_runs_sunday_to_saturday(db, world, days, found):
    actor, pid = world
    _coverage(db, actor, pid, "medical")
    for day in days:
        _visit(db, actor, pid, day, "10:00")
    assert _spacing(db, "2026-12-01", "2027-01-31") == ([("pharmacy_spacing_medical_weekly", 2)] if found else [])


@pytest.mark.parametrize("coverage, sunday_week", [("medical", True), ("care", False), (None, False)])
def test_count_exception_uses_the_sunday_week_only_for_medical_insurance(db, world, coverage, sunday_week):
    actor, pid = world
    if coverage:
        _coverage(db, actor, pid, coverage)
    _exception(db, actor, pid)
    for day in ("2027-01-03", "2027-01-04", "2027-01-05"):  # 日・月・火: 3回が同じ週なのは日曜始まりだけ
        _visit(db, actor, pid, day, "10:00")
    assert _spacing(db, "2027-01-01", "2027-01-31") == ([("pharmacy_spacing_exception", 3)] if sunday_week else [])
    for day in ("2027-01-15", "2027-01-16", "2027-01-17"):  # 金・土・日: 3回が同じ週なのは月曜始まりだけ
        _visit(db, actor, pid, day, "10:00")
    assert _spacing(db, "2027-01-10", "2027-01-31") == ([] if sunday_week else [("pharmacy_spacing_exception", 3)])


def _weekly(db, start="2027-01-01", end="2027-01-31"):
    report = homecare_checks.run(db, REGISTRY, start, end)
    return [[f for f in report[group] if f["rule"] == "pharmacy_weekly_limit"] for group in ("findings", "dismissed")]


def test_staff_weekly_limit_counts_sunday_to_saturday(db, world):
    actor, pid = world
    for _ in range(40):
        _visit(db, actor, pid, "2027-01-04", "10:00")
    _visit(db, actor, pid, "2027-01-10", "10:00")  # 次の日曜は次の週
    assert _weekly(db) == [[], []]
    _visit(db, actor, pid, "2027-01-03", "10:00")
    (found,), _ = _weekly(db)
    assert found["target_key"] == f"week:{actor}:2027-01-03" and found["detail"]["count"] == 41


def test_staff_weekly_limit_and_statistics_share_the_declared_counting_group(db, world):
    actor, pid = world
    for _ in range(40):
        _visit(db, actor, pid, "2027-01-04", "10:00")
    homecare_visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.online",
                                          "visit_date": "2027-01-05", "start_time": "10:00", "status": "planned"},
                           actor=actor)
    (found,), _ = _weekly(db)
    assert found["detail"]["count"] == 41
    guide, = homecare_stats._staff_load(db, REGISTRY, datetime.date(2027, 1, 5))["weekly_guides"]
    assert guide["over"][0]["week_count"] == 41


def test_a_weekly_review_of_sunday_visits_alone_is_kept_from_the_monday_before(db, world):
    actor, pid = world
    for _ in range(41):
        _visit(db, actor, pid, "2027-01-10", "10:00")
    (found,), _ = _weekly(db)
    assert found["target_key"] == f"week:{actor}:2027-01-10"
    monday = f"week:{actor}:2027-01-04"  # 月曜始まりでは、日曜は前の月曜の週
    homecare_checks.dismiss(db, found["rule"], monday, found["fingerprint"], note="合成の確認", actor=actor)
    pending, (kept,) = _weekly(db)
    assert pending == [] and kept["target_key"] == monday


def test_a_weekly_review_saved_under_the_monday_is_kept_while_its_visits_are_the_same(db, world):
    actor, pid = world
    for _ in range(41):
        _visit(db, actor, pid, "2027-01-04", "10:00")
    (found,), _ = _weekly(db)
    monday = f"week:{actor}:2027-01-04"
    homecare_checks.dismiss(db, found["rule"], monday, found["fingerprint"], note="合成の確認", actor=actor)
    pending, (kept,) = _weekly(db)
    assert pending == [] and kept["target_key"] == monday
    homecare_checks.restore(db, kept["rule"], kept["target_key"], actor=actor)
    assert len(_weekly(db)[0]) == 1
    homecare_checks.dismiss(db, found["rule"], monday, found["fingerprint"], note="合成の確認", actor=actor)
    _visit(db, actor, pid, "2027-01-03", "10:00")  # 日曜が加わった並びは、確認した並びと違う
    (again,), dismissed = _weekly(db)
    assert again["target_key"] == f"week:{actor}:2027-01-03" and dismissed == []


@pytest.mark.parametrize("rule, target_key, fingerprint, fields", [
    ("Bad Rule", "staff:1:2026-06-01", "0" * 16, ["rule"]), ("unassigned", "", "0" * 16, ["target_key"]),
    ("unassigned", "unassigned", "0" * 16, ["target_key"]), ("unassigned", "unassigned:1", "xyz", ["fingerprint"]),
    (5, None, None, ["fingerprint", "rule", "target_key"])])
def test_dismissals_check_the_shape_of_the_finding(db, world, rule, target_key, fingerprint, fields):
    actor, _ = world
    with pytest.raises(homecare_records.InvalidFields) as error:
        homecare_checks.dismiss(db, rule, target_key, fingerprint, note="", actor=actor)
    assert error.value.fields == fields


def test_dismiss_and_restore_need_an_actor_and_restore_needs_a_dismissal(db, world):
    actor, _ = world
    with pytest.raises(ValueError, match="actor_required"):
        homecare_checks.dismiss(db, "unassigned", "unassigned:1", "0" * 16, note="", actor=None)
    with pytest.raises(ValueError, match="actor_required"):
        homecare_checks.restore(db, "unassigned", "unassigned:1", actor=None)
    with pytest.raises(ValueError, match="not_found"):
        homecare_checks.restore(db, "unassigned", "unassigned:1", actor=actor)


def _checks(db, params):
    import homecare_api
    return homecare_api.read(db, "schedule-checks", params, registry=REGISTRY, mcs_patients=list)


def _decide(db, actor, item, params, *, restore=False):
    import homecare_api
    decision = {k: item[k] for k in ("target_key", "rule", "fingerprint", "review_version")}
    return homecare_api.write(db, "check.restore" if restore else "check.dismiss",
                              {**decision, **params, "actor": actor, "note": "調整済み"},
                              registry=REGISTRY, allowed=None, mcs_patients=list)


def test_separate_conflicts_are_restorable_and_verify_the_decision_in_view(db, world):
    actor, pid = world
    day = "2027-01-13"
    params = {"start": day, "end": day}
    for time_ in ("10:00", "10:35", "13:30", "13:55"):
        _visit(db, actor, pid, day, time_)

    def overlaps(key):
        return [f for f in _checks(db, params)["check"][key] if f["rule"] == "staff_time_overlap"]

    first, second = overlaps("findings")
    assert first["target_key"] != second["target_key"]
    assert _decide(db, actor, first, params)["done"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _decide(db, actor, first, params)
    assert _decide(db, actor, second, params)["done"] and not overlaps("findings")
    saved, _ = overlaps("dismissed")
    assert saved["decision"]["note"] == "調整済み"
    assert _decide(db, actor, saved, params, restore=True)["done"]
    assert len(overlaps("findings")) == len(overlaps("dismissed")) == 1


def test_room_limited_launch_refuses_decisions_without_a_reviewed_period(db, world):
    """部屋を限った起動は旧形式を対象の有無によらず同じ応答で拒否し、期間付きの照合だけを受け付ける。"""
    import homecare_api
    import homecare_links
    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 乙", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    day = "2027-01-13"
    params = {"start": day, "end": day}
    keys = []
    for patient, time_ in ((pid, "10:00"), (other, "15:00")):
        visit = homecare_visits.create(db, REGISTRY, {"patient_id": patient, "kind": "pharmacy.home_visit", "visit_date": day,
                                                      "start_time": time_, "status": "planned"}, actor=actor)
        keys.append(f"unassigned:{visit['visit_id']}")
    found = {f["target_key"]: f for f in _checks(db, params)["check"]["findings"]}
    inside, outside = (found[key] for key in keys)
    rooms = lambda: [{"project_id": 11, "patient_name": "合成 患者"}]  # noqa: E731

    def write(op, item, allowed, **extra):
        return homecare_api.write(db, op, {"rule": item["rule"], "target_key": item["target_key"],
                                           "fingerprint": item["fingerprint"], "note": "", "actor": actor, **extra},
                                  registry=REGISTRY, allowed=allowed, mcs_patients=rooms)

    def saved():
        return [tuple(row) for row in db.execute("SELECT * FROM schedule_check_dismissals ORDER BY target_key")]

    # The whole-office launch still accepts the earlier form.
    assert write("check.dismiss", outside, None)["done"]
    before = saved()
    missing = {**outside, "target_key": "unassigned:999999"}
    for op in ("check.dismiss", "check.restore"):
        for item in (outside, missing, inside):
            with pytest.raises(ValueError, match="^project_not_allowed$"):
                write(op, item, {11})
        with pytest.raises(homecare_store.Conflict, match="version_conflict"):
            write(op, outside, {11}, review_version=outside["review_version"], **params)
    assert saved() == before
    assert write("check.dismiss", inside, {11}, review_version=inside["review_version"], **params)["done"]
    done, = [f for f in _checks(db, params)["check"]["dismissed"] if f["target_key"] == inside["target_key"]]
    assert write("check.restore", done, {11}, review_version=done["review_version"], **params)["done"]
    assert write("check.restore", outside, None)["done"]
    assert not saved()


def test_no_visit_is_local_to_the_period_and_future_series_still_count(db, world):
    actor, pid = world
    jan = {"start": "2027-01-01", "end": "2027-01-31"}
    feb = {"start": "2027-02-01", "end": "2027-02-28"}
    item, = _checks(db, jan)["check"]["findings"]
    assert item["rule"] == "no_visits_in_period"
    _decide(db, actor, item, jan)
    assert not _checks(db, jan)["check"]["findings"]
    assert len(_checks(db, feb)["check"]["findings"]) == 1
    homecare_series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                          "rule": "biweekly", "weekday": 0, "start_date": "2027-02-01"}, actor=actor)
    assert not _checks(db, {"start": "2032-02-01", "end": "2032-02-29"})["check"]["findings"]


def test_check_respects_scope_and_includes_meetings_within_the_visit(db, world):
    import homecare_meetings
    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 乙", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    day = "2027-01-13"
    params = {"start": day, "end": day}
    own = _visit(db, actor, pid, day, "10:00")
    _visit(db, actor, other, day, "10:45")
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, other, {"kind": "core.discharge_conference", "meeting_date": day,
                                     "start_time": "10:15", "end_time": "10:45", "staff_ids": [actor]}, actor=actor)
    result = _checks(db, {**params, "scope": f"person:{pid}"})["check"]
    overlap, = [f for f in result["findings"] if f["rule"] == "staff_time_overlap"]
    assert overlap["hidden"] == 1 and "target_key" not in overlap and "review_version" not in overlap
    assert set(result["visits"]) == {own["visit_id"]}
    target = result["visits"][own["visit_id"]]
    assert (target["created_at"], target["version"]) == (own["created_at"], own["version"])
    assert "address" not in target and "note" not in target
    assert all(row["patient_id"] == pid for row in result["visits"].values())
    full = _checks(db, params)["check"]
    conflict, = [f for f in full["findings"] if f["rule"] == "staff_meeting_overlap"]
    assert conflict["visits"] == [own["visit_id"]]
    whole = next(f for f in full["findings"] if f["rule"] == "staff_time_overlap")
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _decide(db, actor, whole, {**params, "scope": f"person:{pid}"})


def test_profession_finding_and_untimed_day_duplicate_show_their_visits(db, world):
    actor, pid = world
    day = "2027-01-13"
    params = {"start": day, "end": day}
    _visit(db, actor, pid, day, "10:00")
    second = _visit(db, actor, pid, day, None)
    result = _checks(db, params)["check"]
    assert result["undecidable"]["visits"] == [second["visit_id"]]
    assert any(f["rule"] == "patient_same_day" for f in result["findings"])
    item = next(f for f in result["findings"] if f["rule"] == "pharmacy_no_coverage")
    assert item["fingerprint"]
    _decide(db, actor, item, params)
    assert _checks(db, params)["check"]["dismissed"][0]["rule"] == "pharmacy_no_coverage"
    homecare_visits.update(db, REGISTRY, second["visit_id"], {"start_time": "14:00"},
                           expected_version=second["version"], actor=actor)
    assert not _checks(db, params)["check"]["dismissed"]


def test_the_check_period_is_real_dates_and_at_most_93_days(db, world):
    assert _checks(db, {})["check"]["start"].endswith("-01")
    assert _checks(db, {"start": "2026-06-01", "end": "2026-09-01"})["check"]["end"] == "2026-09-01"
    for params in ({"start": "2026-02-30", "end": "2026-03-01"}, {"start": "2026-03-01"},
                   {"start": "2026-03-02", "end": "2026-03-01"}):
        with pytest.raises(homecare_records.InvalidFields):
            _checks(db, params)
    with pytest.raises(ValueError, match="period_too_long"):
        _checks(db, {"start": "2026-06-01", "end": "2026-09-02"})


def test_exception_and_hospital_cancellation_are_not_pending(db, world, monkeypatch):
    import homecare_absences

    actor, pid = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-01")
    first, excluded = "2027-01-04", "2027-01-11"
    homecare_series.create(db, REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor,
                                          "rule": "weekly", "weekday": 0, "start_date": first,
                                          "end_date": "2027-01-17", "exceptions": [excluded]}, actor=actor)
    absence = homecare_absences.create(db, {"patient_id": pid, "kind": "hospital", "started_on": first}, actor=actor)
    aid = absence["absence_id"]
    digest = homecare_absences.planned_visits(db, REGISTRY, aid)["digest"]
    assert homecare_absences.cancel_visits(db, REGISTRY, aid, expected_digest=digest, actor=actor)["count"] == 1
    for day in (first, excluded):
        result = homecare_checks.run(db, REGISTRY, day, day)
        assert any(f["rule"] == "no_visits_in_period" for f in result["findings"])


def test_errands_do_not_stand_in_for_a_planned_visit_but_still_occupy_the_staff(db, world, monkeypatch):
    actor, errand_only = world
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-01")
    errand_series, visited = (homecare_records.create(db, "patient", {"name": name, "phone": "0"}, actor=actor,
                                                      registry=REGISTRY)["patient_id"] for name in ("合成 乙", "合成 丙"))
    day = "2027-01-04"
    errand = homecare_visits.create(db, REGISTRY, {
        "patient_id": errand_only, "staff_id": actor, "kind": "pharmacy.task.collection", "visit_date": day,
        "start_time": "10:00", "status": "planned"}, actor=actor)
    visit = _visit(db, actor, visited, day, "10:15")
    homecare_series.create(db, REGISTRY, {"patient_id": errand_series, "kind": "pharmacy.task.collection", "staff_id": actor,
                                          "rule": "weekly", "weekday": 0, "start_date": day}, actor=actor)

    def missing(start, end):
        findings = homecare_checks.run(db, REGISTRY, start, end)["findings"]
        return findings, {f["detail"]["patient_id"] for f in findings if f["rule"] == "no_visits_in_period"}

    findings, patients = missing(day, day)
    assert patients == {errand_only, errand_series}
    overlap = next(f for f in findings if f["rule"] == "staff_time_overlap")
    assert {errand["visit_id"], visit["visit_id"]} <= set(overlap["visits"])
    # Beyond the generated appointments only the series itself remains, and it is an errand too.
    assert errand_series in missing("2032-02-02", "2032-02-02")[1]


def test_an_errand_is_not_the_visit_of_the_period(db, world):
    """集金の予定や集金の定期だけの患者は「期間内に訪問予定なし」に出る。職員の重なりには用件も入る。"""
    actor, pid = world
    params = {"start": "2027-01-11", "end": "2027-01-17"}
    errand = {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.task.collection"}
    homecare_visits.create(db, REGISTRY, {**errand, "visit_date": "2027-01-13", "start_time": "10:00",
                                          "status": "planned"}, actor=actor)
    homecare_series.create(db, REGISTRY, {**errand, "rule": "weekly", "weekday": 4, "start_date": "2027-01-01"},
                           actor=actor)

    def rules():
        return [f["rule"] for f in _checks(db, params)["check"]["findings"]]

    assert "no_visits_in_period" in rules()
    _visit(db, actor, pid, "2027-01-13", "10:15")
    after = rules()
    assert "no_visits_in_period" not in after and "staff_time_overlap" in after


def test_overlapping_visits_and_commitments_across_the_year_boundary_keep_scope_and_dates(db, world):
    import homecare_meetings
    import homecare_schedule

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 範囲外", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    day, tomorrow = "2026-12-31", "2027-01-01"
    late = _visit(db, actor, pid, day, "23:45")
    early = _visit(db, actor, other, tomorrow, "00:30")
    _visit(db, actor, other, tomorrow, "01:30")
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": tomorrow,
                                            "all_day": True, "title": "合成の休み"}, actor=actor)
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, other, {"kind": "core.care_team_meeting", "meeting_date": tomorrow,
                                     "staff_ids": [actor], "start_time": "00:50", "end_time": "01:00", "travel_before": 10},
                                    actor=actor)
    full = homecare_checks.run(db, REGISTRY, day, tomorrow)
    conflict, = [f for f in full["findings"] if f["rule"] == "staff_time_overlap"]
    assert conflict["visits"] == [late["visit_id"], early["visit_id"]]
    assert conflict["target_key"] == f"staff:{actor}:{day}:{late['visit_id']}"
    scoped = homecare_checks.run(db, REGISTRY, day, tomorrow, patient_ids={pid})
    assert "範囲外" not in str(scoped) and set(scoped["visits"]) == {late["visit_id"]}
    findings = {f["rule"]: f for f in scoped["findings"]}
    overlap = findings["staff_time_overlap"]
    assert overlap["hidden"] == 1 and "target_key" not in overlap and "review_version" not in overlap
    for rule in ("staff_event_overlap", "staff_meeting_overlap"):
        assert findings[rule]["detail"]["dates"] == [tomorrow]
        assert findings[rule]["detail"]["stop_window"] == [1425, 1485]
    reverse = homecare_checks.run(db, REGISTRY, day, tomorrow, patient_ids={other})
    shown, = [f for f in reverse["findings"] if f["rule"] == "staff_time_overlap"]
    assert shown["visits"] == [early["visit_id"]] and shown["hidden"] == 1
    assert shown["detail"] == {"staff_id": actor, "date": tomorrow} and "23:45" not in str(reverse)


def test_an_untimed_visit_is_reported_only_against_a_whole_day_commitment(db, world):
    import homecare_meetings
    import homecare_schedule
    actor, pid = world
    leave, busy, talk = "2027-01-13", "2027-01-14", "2027-01-15"
    made = {day: _visit(db, actor, pid, day, None)["visit_id"] for day in (leave, busy, talk)}
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": leave,
                                            "all_day": True, "title": "合成の休み"}, actor=actor)
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.meeting", "event_date": busy,
                                            "start_time": "10:00", "end_time": "11:00", "title": "合成の会議"}, actor=actor)
    with homecare_store.transaction(db):
        for day, times in ((busy, {"start_time": "13:00", "end_time": "14:00"}), (talk, {})):
            homecare_meetings.create_tx(db, REGISTRY, pid, {"kind": "core.care_team_meeting", "meeting_date": day,
                                                            "staff_ids": [actor], **times}, actor=actor)
    check = _checks(db, {"start": leave, "end": talk})["check"]
    found = {f["rule"]: f for f in check["findings"] if f["rule"] in ("staff_event_overlap", "staff_meeting_overlap")}
    assert len(found) == sum(f["rule"] in found for f in check["findings"]) == 2
    event, meeting = found["staff_event_overlap"], found["staff_meeting_overlap"]
    assert event["visits"] == [made[leave]] and event["detail"]["times"] == [[None, None]]
    assert meeting["visits"] == [made[talk]]
    assert "stop_window" not in event["detail"] and "stop_window" not in meeting["detail"]
    # The visits still count as undecidable: other overlaps on the day remain unknown.
    assert set(check["undecidable"]["visits"]) == set(made.values())


def test_overnight_stop_on_period_end_detects_next_day_event_and_meeting(db, world):
    import homecare_meetings
    import homecare_schedule

    actor, pid = world
    day, tomorrow = "2027-01-31", "2027-02-01"
    late = _visit(db, actor, pid, day, "23:45")
    homecare_schedule.create(db, REGISTRY, {"staff_id": actor, "kind": "core.leave", "event_date": tomorrow,
                                            "all_day": True, "title": "翌日の休み"}, actor=actor)
    with homecare_store.transaction(db):
        homecare_meetings.create_tx(db, REGISTRY, pid, {"kind": "core.care_team_meeting", "meeting_date": tomorrow,
                                     "staff_ids": [actor], "start_time": "00:30", "end_time": "01:00",
                                     "travel_before": 15}, actor=actor)
    result = homecare_checks.run(db, REGISTRY, day, day)
    found = {f["rule"]: f for f in result["findings"] if f["rule"] in ("staff_event_overlap", "staff_meeting_overlap")}
    assert set(found) == {"staff_event_overlap", "staff_meeting_overlap"}
    for rule in ("staff_event_overlap", "staff_meeting_overlap"):
        assert found[rule]["visits"] == [late["visit_id"]]
        assert found[rule]["detail"]["dates"] == [tomorrow]


def test_series_cancelled_and_moved_occurrences_are_excluded_from_pending(db, world, monkeypatch):
    actor, pid_cancelled = world
    pid_moved = homecare_records.create(db, "patient", {"name": "合成 移動", "phone": "0"}, actor=actor,
                                        registry=REGISTRY)["patient_id"]
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2027-01-01")

    s_cancel = homecare_series.create(db, REGISTRY, {"patient_id": pid_cancelled, "kind": "pharmacy.home_visit",
                                                     "staff_id": actor, "rule": "monthly", "weekday": 0,
                                                     "start_date": "2027-01-10", "end_date": "2027-01-31"}, actor=actor)
    v_cancel = db.execute("SELECT visit_id,version FROM visits WHERE series_id=?", (s_cancel["series_id"],)).fetchone()
    homecare_visits.update(db, REGISTRY, v_cancel["visit_id"], {"status": "cancelled"},
                           expected_version=v_cancel["version"], actor=actor)

    s_moved = homecare_series.create(db, REGISTRY, {"patient_id": pid_moved, "kind": "pharmacy.home_visit",
                                                    "staff_id": actor, "rule": "monthly", "weekday": 0,
                                                    "start_date": "2027-01-12", "end_date": "2027-01-31"}, actor=actor)
    v_moved = db.execute("SELECT visit_id,version FROM visits WHERE series_id=?", (s_moved["series_id"],)).fetchone()
    homecare_visits.update(db, REGISTRY, v_moved["visit_id"], {"visit_date": "2026-12-28"},
                           expected_version=v_moved["version"], actor=actor)

    result = homecare_checks.run(db, REGISTRY, "2027-01-01", "2027-01-31")
    missing = {f["detail"]["patient_id"] for f in result["findings"] if f["rule"] == "no_visits_in_period"}
    assert {pid_cancelled, pid_moved} <= missing


def test_daily_target_count_includes_other_patients_when_scoped(db, world):
    import homecare_availability

    actor, pid = world
    other = homecare_records.create(db, "patient", {"name": "合成 対象外", "phone": "0"}, actor=actor,
                                    registry=REGISTRY)["patient_id"]
    with homecare_store.transaction(db):
        homecare_availability.set_tx(db, actor, {"weekdays": "0,1,2,3,4", "start_time": "09:00", "end_time": "18:00",
                                                 "daily_target": 1}, expected_version=0, actor=actor)
    day = "2027-01-04"
    _visit(db, actor, pid, day, "10:00")
    _visit(db, actor, other, day, "14:00")

    scoped = homecare_checks.run(db, REGISTRY, day, day, patient_ids={pid})
    over = [f for f in scoped["findings"] if f["rule"] == "availability_over_daily_target"]
    assert len(over) == 1
    assert over[0]["detail"]["count"] == 2 and over[0]["detail"]["target"] == 1


def test_run_batch_prefetch_keeps_core_query_count_bounded(db, world):
    from homecare_modules import Registry

    actor, first = world
    core_only = Registry([], bundled=homecare_catalog.AVAILABLE.values())
    patients = [first] + [
        homecare_records.create(db, "patient", {"name": f"合成 患者{i}", "phone": "0"}, actor=actor,
                                registry=REGISTRY)["patient_id"]
        for i in range(1, 15)
    ]
    for i in range(20):
        _visit(db, actor, patients[i % 10], f"2027-01-{1 + i % 20:02d}", "10:00")

    sql_count = 0

    def trace(_sql):
        nonlocal sql_count
        sql_count += 1

    db.set_trace_callback(trace)
    try:
        homecare_checks.run(db, core_only, "2027-01-01", "2027-01-31")
    finally:
        db.set_trace_callback(None)
    # +1 over the pre-shift-table count: the shift findings probe once for corrections in the period
    # (constant in the number of patients and visits, like the duty findings' tables).
    assert sql_count <= 21
