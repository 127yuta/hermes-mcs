"""#651: compare synthetic recorded intervals without using planned duration or changing the route."""
from datetime import datetime
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import homecare_api
import homecare_modules
import homecare_testkit as kit
import homecare_visits
import pharmacy_preparation
import pharmacy_visit_effort as effort
from site_time import JST
import test_pharmacy_onsite_checks as onsite
from test_pharmacy_onsite_completion import _later, _paperwork

DAY = "2026-09-30"
KIND = "pharmacy.home_visit"


def _at(day, time):
    return datetime.fromisoformat(day + "T" + time).replace(tzinfo=JST).timestamp()


def _appointment(db, staff, patient, **kwargs):
    return homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": staff, "kind": KIND,
        "visit_date": DAY, "start_time": "10:00", "planned_minutes": 15, **kwargs}, actor=staff)


def _past(db, target, day, start=None, end=None, *, next_day=0, kind=KIND, status="done", episode=None, **kwargs):
    patient = target["patient_id"]
    vid = kit.old_row(db, "visits", patient_id=patient, staff_id=target["staff_id"], kind=kind,
                      visit_date=day, status=status, start_time="11:00", planned_minutes=37,
                      actual_start_time=start, actual_end_time=end, actual_end_next_day=next_day if end else None,
                      **kwargs)
    if episode:
        kit.old_row(db, "pharmacy_visit_episodes", patient_id=patient, visit_id=vid, phase="visit_finished",
                    onsite_at=episode[0], visit_finished_at=episode[1])
    return vid


def _summary(db, target, minimum=3):
    return effort.reference(db, [target], as_of=_at(DAY, "23:00"), minimum=minimum)[target["visit_id"]]


def test_episode_is_a_separate_series_and_each_visit_counts_once(db):
    staff, patient = kit.staff_and_patient(db)
    target = _appointment(db, staff, patient)
    _past(db, target, "2026-09-01", "11:00", "11:12", episode=(_at("2026-09-01", "11:00"), _at("2026-09-01", "11:54")))
    _past(db, target, "2026-09-02", "10:00", "10:24")
    sparse = _summary(db, target)
    assert sparse["count"] == 2 and sparse["status"] == "insufficient" and "median" not in sparse
    _past(db, target, "2026-09-03", "09:00", "09:18")
    _past(db, target, "2026-09-04", episode=(_at("2026-09-04", "10:00"), _at("2026-09-04", "10:42")))
    _past(db, target, "2026-09-05", "10:00", episode=(None, _at("2026-09-05", "10:45")))
    result = _summary(db, target)
    assert [result[k] for k in ("source", "count", "median", "low", "high")] == ["actual", 3, 18, 12, 24]
    assert result["excluded"] == {"other_series": 1, "missing": 1}
    assert result["from"] == "2025-09-30" and result["before"] == "2026-09-30T10:00:00+09:00"
    assert "forecast" not in result
    assert homecare_visits.visit(db, target["visit_id"])["planned_minutes"] == 15


def test_dates_and_scopes_never_fall_back_to_planned_time(db):
    staff, patient = kit.staff_and_patient(db)
    target = _appointment(db, staff, patient)
    _past(db, target, "2026-09-01", "23:55", "00:10", next_day=1)
    _past(db, target, "2026-09-02", "23:55", "00:10")
    _past(db, target, "2026-09-03", "09:30", "09:45", kind="pharmacy.delivery")
    _past(db, target, "2026-09-04", "09:30", "09:45", kind="pharmacy.transition_initial")
    _past(db, target, "2026-09-05", status="cancelled")
    _past(db, target, "2026-09-06", status="planned")
    _past(db, target, "2026-09-07")
    _past(db, target, "2026-09-08", episode=(_at(DAY, "09:00"), _at(DAY, "09:35")))
    _past(db, target, DAY, "10:00", "10:01")
    _past(db, target, "2026-10-01", "09:00", "09:33")
    _past(db, target, "2025-09-29", "09:00", "09:33")
    companion = kit.staff(db, staff)["staff_id"]
    joined = _past(db, target, "2026-09-09", "09:00", "11:00")
    db.execute("INSERT INTO visit_staff(visit_id,staff_id) VALUES (?,?)", (joined, companion))
    facility = kit.old_row(db, "facilities", name="合成施設")
    db.execute("INSERT INTO patient_residencies(patient_id,facility_id,started_on,ended_on) VALUES(?,?,?,?)",
               (patient, facility, "2026-09-10", "2026-09-11"))
    rid = kit.old_row(db, "visit_rounds", facility_id=facility, round_date="2026-09-10")
    _past(db, target, "2026-09-10", "09:00", "09:40", round_id=rid)
    _past(db, target, "2026-09-11", "09:00", "09:31")
    result = _summary(db, target, minimum=None)
    assert result["count"] == 1 and result["median"] == 15
    assert result["excluded"] == {"invalid": 1, "kind": 2, "cancelled": 1, "planned": 1, "missing": 1,
                                 "date": 1, "later": 1, "joined": 1, "round": 1, "facility": 1}
    _past(db, target, "2026-09-14", "00:01", "23:59")
    assert _summary(db, target, minimum=None)["high"] == 1438


def test_future_appointments_outside_the_observation_period_are_not_exclusions(db):
    actor, patient = kit.staff_and_patient(db)
    target = _appointment(db, actor, patient, visit_date="2026-10-07")
    _past(db, target, "2026-09-29", status="planned")
    _past(db, target, "2026-10-01", status="planned")
    _past(db, target, "2026-10-02", "09:00", "09:35")
    row = effort.reference(db, [target], as_of=_at(DAY, "23:59"))[target["visit_id"]]
    assert row["before"] == "2026-09-30T23:59:00+09:00"
    assert row["excluded"] == {"planned": 1} and row["count"] == 0


def test_only_finished_onsite_intervals_and_valid_target_versions(db):
    actor, patient = kit.staff_and_patient(db)
    target = _appointment(db, actor, patient)
    _past(db, target, "2026-09-13", episode=(_at("2026-09-13", "23:55"), _at("2026-09-14", "00:10")))
    row = _summary(db, target, minimum=None)
    assert row["source"] == "onsite" and row["count"] == 1 and row["median"] == 15
    assert effort.reference(db, [{**target, "version": 99}]) == {}
    assert effort.reference(db, [{**target, "patient_id": 7}]) == {}
    assert effort.reference(db, []) == {}


def test_schedule_read_is_batched_and_failure_does_not_hide_appointments(db):
    actor, patient = kit.staff_and_patient(db)
    items, sizes, queries = [], [], []
    for size in (1, 40, 200):
        while len(items) < size:
            items.append(_appointment(db, actor, patient, staff_id=None, start_time=None))
        trace = []
        db.set_trace_callback(trace.append)
        try:
            pharmacy_preparation.attach_preparation(db, items)
        finally:
            db.set_trace_callback(None)
        assert sum("pharmacy_visit_episodes" in sql for sql in trace) == 1
        queries.append(len(trace))
        sizes.append(len(json.dumps(items).encode()))
        assert all(row["visit_history"]["status"] == "empty" for row in items)
        assert all(sql.lstrip().startswith(("SELECT", "WITH")) for sql in trace)
    assert queries[0] == queries[1] == queries[2] > 0
    assert sizes[0] < sizes[1] < sizes[2]
    disabled = homecare_modules.Registry([], bundled=kit.REGISTRY.modules)
    assert all("visit_history" not in row for row in homecare_api.read(db, "schedule", {"date": DAY}, registry=disabled)["visits"])
    with patch.object(effort, "reference", side_effect=sqlite3.OperationalError):
        rows = homecare_api.read(db, "schedule", {"date": DAY}, registry=kit.REGISTRY)["visits"]
    assert len(rows) == 200 and all(r["visit_history"]["status"] == "unavailable" for r in rows)


def test_progress_of_visible_visits_survives_history_failure_and_excludes_unlisted_history(db):
    actor, patient = kit.staff_and_patient(db)
    other = kit.patient(db, actor)["patient_id"]
    planned = _appointment(db, actor, patient)
    kit.old_row(db, "pharmacy_visit_episodes", patient_id=patient, visit_id=planned["visit_id"], phase="departed",
                departed_at=_at(DAY, "09:45"), version=7)
    delivery = _appointment(db, actor, patient, kind="pharmacy.delivery", start_time="09:00")
    unrelated = _appointment(db, actor, patient, kind="core.other")
    done = _appointment(db, actor, other, status="done")
    kit.old_row(db, "pharmacy_visit_episodes", patient_id=other, visit_id=done["visit_id"], phase="visit_finished")
    previous = _past(db, planned, "2026-09-28", episode=(_at("2026-09-28", "11:00"), _at("2026-09-28", "11:32")))
    visible = [planned, delivery, unrelated, done]
    expected = kit.episodes.visit_progress(db, [v["visit_id"] for v in visible])
    assert set(expected) == {planned["visit_id"], done["visit_id"]} and previous not in expected
    assert expected[planned["visit_id"]]["version"] == 7
    queries = []
    db.set_trace_callback(queries.append)
    try:
        with patch.object(homecare_visits, "site_now", return_value=datetime.fromtimestamp(_at(DAY, "18:00"), JST)):
            assert pharmacy_preparation.attach_preparation(db, visible) == expected
    finally:
        db.set_trace_callback(None)
    assert sum("pharmacy_visit_episodes" in sql for sql in queries) == 1
    assert planned["visit_history"]["count"] == 1 and planned["visit_history"]["median"] == 32
    assert planned["visit_history"]["excluded"] == {"planned": 1}
    assert delivery["visit_history"]["status"] == "empty"
    assert "visit_history" not in unrelated and "visit_history" not in done
    for stage in ("episode_rows", "reference"):
        with patch.object(effort, stage, side_effect=sqlite3.OperationalError):
            assert pharmacy_preparation.attach_preparation(db, visible) == expected
        assert planned["visit_history"]["status"] == delivery["visit_history"]["status"] == "unavailable"
        assert planned["preparation"]["stage"] == "no_record"
    assert pharmacy_preparation.attach_preparation(db, [unrelated, done]) == {done["visit_id"]: expected[done["visit_id"]]}


def test_first_visit_lists_work_even_when_history_unavailable(db):
    actor, patient = kit.staff_and_patient(db)
    target = _appointment(db, actor, patient, kind="pharmacy.transition_initial")
    with patch.object(effort.pharmacy_home_observations, "pending_counts", return_value={patient: 2}) as seen, \
            patch.object(effort.pharmacy_discharge, "counts_many", return_value={patient: {"pending": 1}}), \
            patch.object(effort, "reference", side_effect=sqlite3.OperationalError):
        pharmacy_preparation.attach_preparation(db, [target])
    seen.assert_called_once_with(db, {patient}, day=DAY, current=set())
    assert target["visit_history"] == {"status": "unavailable", "work": {
        "initial": True, "physical": 2, "discharge": 1, "present": None}}
    assert target["planned_minutes"] == 15
    with patch.object(effort.pharmacy_home_observations, "pending_counts", side_effect=sqlite3.OperationalError):
        pharmacy_preparation.attach_preparation(db, [target])
    assert target["visit_history"]["work"]["physical"] is None


def test_presence_belongs_to_current_visit_version_and_current_worker(db):
    params = onsite._setup(db)
    actor, visit = params["actor"], params["visit"]
    target = homecare_visits.visit(db, visit)
    item, = onsite._read(db, params)["items"]
    onsite._write(db, params, onsite._body(params, item, action="plan", methods=["present"], reason="家族と確認"))

    def present(who):
        rows = homecare_api.read(db, "schedule", {"date": target["visit_date"], "actor": actor},
                                 **onsite._context({"actor": who}))
        return rows["visits"][0]["visit_history"]["work"]["present"]

    assert present(actor) is True
    assert effort.work(db, {visit: target})[visit]["present"] is None
    new = kit.staff(db, actor, codes=("pharmacy.pharmacist",))["staff_id"]
    assert present(new) is None
    db.execute("UPDATE visits SET staff_id=?,version=version+1 WHERE visit_id=?", (new, visit))
    assert present(actor) is None and present(new) is False


def test_schedule_drops_old_presence_when_the_original_observation_is_corrected(db):
    from test_pharmacy_home_observations import _case, _key, _write

    request = _case(db)
    actor, values = request["actor"], request["values"]
    values.update(source="family", result="unclear")
    original = _write(db, request)
    day = "2026-12-24"
    visit = _appointment(db, actor, values["patient_id"], visit_date=day)
    params = dict(patient=values["patient_id"], actor=actor, visit=visit["visit_id"], version=visit["version"], scope="all")

    def save_presence():
        row = next(r for r in onsite._read(db, params)["items"] if r["source"] == "observation")
        onsite._write(db, params, onsite._body(params, row, action="plan", methods=["physical", "present"], reason="家族同席"))

    def present():
        page = homecare_api.read(db, "schedule", {"date": day}, **onsite._context(params))
        return page["visits"][0]["visit_history"]["work"]["present"]

    save_presence()
    assert present() is True
    _write(db, dict(request, supersedes=original["observation_id"], expected_version=1, reason="場所を訂正",
                    request_key=_key(), values={**values, "place": "寝室"}))
    assert present() is False
    save_presence()
    assert present() is True
    db.execute("UPDATE visits SET visit_date='2026-12-22',version=version+1 WHERE visit_id=?", (values["visit_id"],))
    assert present() is False
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (values["visit_id"],))
    assert present() is False


def test_scheduled_exclusions_stop_before_the_clock_boundary(db):
    actor, patient = kit.staff_and_patient(db)
    target = _appointment(db, actor, patient, visit_date="2026-10-07")
    for clock in ("08:59", "09:00", "13:00", None):
        _appointment(db, actor, patient, start_time=clock)
    row = effort.reference(db, [target], as_of=_at(DAY, "09:00"))[target["visit_id"]]
    assert row["excluded"] == {"planned": 1}


def test_correcting_the_origin_retires_presence_even_before_replanning(db):
    params = onsite._setup(db)

    def present():
        page = homecare_api.read(db, "schedule", {"date": "2026-12-02"}, **onsite._context(params))
        return page["visits"][0]["visit_history"]["work"]["present"]

    item = onsite._read(db, params)["items"][0]
    onsite._write(db, params, onsite._body(params, item, action="plan", methods=["present"], reason="家族同席"))
    assert present() is True
    db.execute("UPDATE visits SET visit_date='2026-11-30',version=version+1 WHERE visit_id=?", (item["origin"],))
    assert present() is False
    fresh = onsite._read(db, params)["items"][0]
    onsite._write(db, params, onsite._body(params, fresh, action="plan", methods=["remote"]))
    assert present() is False
    again = onsite._read(db, params)["items"][0]
    onsite._write(db, params, onsite._body(params, again, action="plan", methods=["present"], reason="家族同席"))
    assert present() is True


def _scheduled_work(db, params, **context):
    page = homecare_api.read(db, "schedule", {"date": "2026-12-02"}, **onsite._context(params), **context)
    return page["visits"][0]["visit_history"]["work"]


def test_split_presence_survives_only_proven_task_updates(db):
    params, _ = onsite._two_uses(db)
    first, second = onsite._read(db, params)["items"]
    onsite._write(db, params, onsite._body(params, first, action="plan", methods=["present"], reason="昼だけ家族同席"))
    onsite._write(db, params, onsite._body(params, second, action="plan", methods=["self"]))
    assert _scheduled_work(db, params)["present"] is True
    saved = homecare_api.write(db, "pharmacy/visit-tasks.save", dict(
        id=params["visit"], actor=params["actor"], expected_version=params["version"],
        values={"paperwork": "done"}), **onsite._context(params))["record"]
    params["version"] = saved["version"]
    first, second = onsite._read(db, params)["items"]
    assert first["methods"] == ["present"] and second["methods"] == ["self"]
    assert _scheduled_work(db, params)["present"] is True
    onsite._write(db, params, onsite._body(params, first, action="plan", methods=["self"]))
    assert _scheduled_work(db, params)["present"] is False
    current = onsite._read(db, params)["items"][0]
    onsite._write(db, params, onsite._body(params, current, action="plan", methods=["present"], reason="再指定"))
    assert _scheduled_work(db, params)["present"] is True
    db.execute("UPDATE visits SET version=version+1 WHERE visit_id=?", (params["visit"],))
    assert _scheduled_work(db, params)["present"] is False


def test_only_the_current_dated_use_can_request_presence(db):
    params, _ = onsite._two_uses(db)
    first = onsite._read(db, params)["items"][0]["reviews"][0]

    def correct(previous, version, day):
        values = dict(kind="use", result="used", source_kind="direct", observed_at="2026-12-01T12:00",
                      precision="minute", informant="本人", evidence="合成の使用記録", position=1,
                      prescription_id=first["prescription_id"], review_on=day, reason="確認予定日の訂正")
        body = dict(actor=params["actor"], id=first["inquiry_id"], patient=params["patient"], inquiry_version=3,
                    target_version=1, reflection_version=None, expected_version=version, supersedes=previous, values=values)
        return homecare_api.write(db, "pharmacy/outcome.record", body, **onsite._context(params))["record"]

    dated = correct(first["outcome_id"], 2, "2026-12-02")
    item, = [r for r in onsite._read(db, params)["items"] if r["source"] == "outcome"]
    onsite._write(db, params, onsite._body(params, item, action="plan", methods=["present"], reason="家族同席"))
    assert _scheduled_work(db, params)["present"] is True
    params = _paperwork(db, params)
    retained, = [r for r in onsite._read(db, params)["items"] if r["source"] == "outcome"]
    assert retained["methods"] == ["present"] and _scheduled_work(db, params)["present"] is True
    correct(dated["outcome_id"], 3, "")
    assert not any(r["source"] == "outcome" for r in onsite._read(db, params)["items"])
    assert _scheduled_work(db, params)["present"] is False


def test_discharge_post_needs_detail_even_when_excluded(db):
    params = onsite._setup(db)
    calls = []
    binding = "synthetic-edition"

    def posts(patient, pairs, *, full=False):
        assert patient == params["patient"] and pairs in (None, [(11, 7)])
        calls.append(full)
        return {"state": "ok", "posts": [dict(project_id=11, message_id=7, binding=binding, content_hash="synthetic",
                posted_at_ts=1798359000, text="合成の抜粋")]}

    reader = SimpleNamespace(patient_posts=posts)
    context = dict(onsite._context(params), care_events=reader)

    def save(**values):
        body = dict(actor=params["actor"], values=dict(patient_id=params["patient"], **values), expected_version=0)
        return homecare_api.write(db, "pharmacy/discharge.save", body, **context)["record"]

    def read(**kwargs):
        return homecare_api.read(db, "pharmacy/discharge", dict(patient=params["patient"], **kwargs), **context)

    source, = read(sources="1")["posts"]["items"]
    ref = {k: source[k] for k in ("kind", "source_id", "row_key", "source_version")}
    header = save(hospital="合成病院", post=ref)
    save(transition_id=header["root_id"], transition_version=1, state="excluded", reason="合成対象外", drug="合成薬")
    for binding, expected in (("synthetic-correction", 1), ("synthetic-edition", 0)):
        calls.clear()
        work = _scheduled_work(db, params, care_events=reader)
        assert not calls and "合成の抜粋" not in str(work)
        assert read()["counts"]["pending"] == expected
        assert work["verify_posts"] == 1


def test_work_reports_failed_sources_separately_from_unassigned_presence(db):
    params = onsite._setup(db)
    new = kit.staff(db, params["actor"], codes=("pharmacy.pharmacist",))["staff_id"]
    other = _scheduled_work(db, dict(params, actor=new))
    assert other["present"] is None and not other.get("failed")
    with patch.object(effort.pharmacy_home_observations, "pending_counts", side_effect=sqlite3.OperationalError), \
            patch.object(effort.pharmacy_discharge, "counts_many", side_effect=sqlite3.OperationalError):
        work = _scheduled_work(db, params)
        assert set(work["failed"]) == {"physical", "discharge", "present"}
        assert all(work[key] is None for key in work["failed"])
        assert set(_scheduled_work(db, dict(params, actor=new))["failed"]) == {"physical", "discharge"}
    with patch.object(effort, "_present", side_effect=sqlite3.OperationalError):
        work = _scheduled_work(db, params)
        assert work["failed"] == ["present"] and work["present"] is None


def test_schedule_batches_split_review_evidence_for_assigned_visits(db):
    params, _ = onsite._two_uses(db)
    first = onsite._read(db, params)["items"][0]
    onsite._write(db, params, onsite._body(params, first, action="plan", methods=["present"], reason="家族同席"))
    appointments = [homecare_visits.visit(db, params["visit"])]
    ctx = SimpleNamespace(**onsite._context(params))
    counts = []
    for size in (1, 40, 200):
        while len(appointments) < size:
            appointments.append(_appointment(db, params["actor"], params["patient"], visit_date="2026-12-02",
                                             start_time=None))
        trace = []
        db.set_trace_callback(trace.append)
        try:
            work = effort.work(db, {a["visit_id"]: a for a in appointments}, ctx=ctx)
        finally:
            db.set_trace_callback(None)
        assert [key for key, row in work.items() if row["present"]] == [params["visit"]]
        assert sum("pharmacy_intervention_outcomes" in sql for sql in trace) == 1
        assert sum("FROM pharmacy_onsite_checks c" in sql for sql in trace) == 1
        counts.append(len(trace))
    assert counts[0] == counts[1] == counts[2]


def test_task_only_keeps_single_presence_until_a_new_method_or_time(db):
    params = onsite._setup(db)
    item, = onsite._read(db, params)["items"]
    onsite._write(db, params, onsite._body(params, item, action="plan", methods=["present"], reason="夕は家族同席"))
    params = _paperwork(db, params)
    held, = onsite._read(db, params)["items"]
    assert held["methods"] == ["present"] and _scheduled_work(db, params)["present"] is True
    onsite._write(db, params, onsite._body(params, held, action="plan", methods=["remote"]))
    assert _scheduled_work(db, params)["present"] is False
    params = _paperwork(db, params, "prescription")
    assert _scheduled_work(db, params)["present"] is False
    fresh, = onsite._read(db, params)["items"]
    onsite._write(db, params, onsite._body(params, fresh, action="plan", methods=["present"], reason="再指定"))
    params = onsite._change(db, params, start_time="13:00")
    assert _scheduled_work(db, _paperwork(db, params))["present"] is False


def _support_plan(db):
    from state_review_testkit import World, life_change, observation

    world = World(db)
    world.posts = [observation(1, text="合成の通所先へ薬を持参", item="medication")]
    world.confirm(1, "2026-01-03", "持参", scene="daycare", role="carry", target="合成薬A", scale="", unit="", denominator="")
    change = life_change(world, "change")
    visit = _appointment(db, world.actor, world.patient, visit_date="2026-12-02")
    params = dict(patient=world.patient, actor=world.actor, visit=visit["visit_id"], version=visit["version"], scope="all")
    context = dict(onsite._context(params), allowed=world.allowed, care_events=world.reader)

    def items():
        return homecare_api.read(db, "pharmacy/onsite-checks", params, **context)["items"]

    row, = items()
    body = onsite._body(params, row, action="plan", methods=["present"], reason="変更後の家族の分担を確認")
    homecare_api.write(db, "pharmacy/onsite.save", body, **context)
    assert items()[0]["methods"] == ["present"]
    return world, params, change, items


def test_state_cancellation_does_not_assert_presence_or_fetch_posts(db):
    from state_review_testkit import life_change

    world, params, change, items = _support_plan(db)
    before = _scheduled_work(db, params, care_events=world.reader)
    assert before["verify_presence"] and before["present"] is None
    life_change(world, "change", status="cancelled", existing=change)
    assert items() == []
    with patch.object(world.reader, "patient_read", side_effect=AssertionError("予定表からの投稿照会")):
        work = _scheduled_work(db, params, care_events=world.reader)
        assert work["present"] is None and work["verify_presence"] and not work.get("failed")
        other = kit.staff(db, world.actor, codes=("pharmacy.pharmacist",))["staff_id"]
        assert "verify_presence" not in _scheduled_work(db, dict(params, actor=other), care_events=world.reader)


def test_state_recheck_removes_only_the_matched_instruction(db):
    world, params, _, items = _support_plan(db)
    check, = world.read()["reviews"]
    world.write(check, "review", "rechecked", {}, "合成の分担を確認")
    assert items() == []
    work = _scheduled_work(db, params, care_events=world.reader)
    assert work["present"] is False and not work.get("verify_presence")


@pytest.mark.parametrize("variant", ["match", "evening", "method", "reason", "cancelled", "changed", "overnight"])
def test_schedule_uses_the_same_prior_confirmation_as_the_revisit(db, variant):
    first, _ = onsite._two_uses(db)
    second = _later(db, first)

    def plan(params, index, method="present", reason="昼の同席"):
        row = onsite._read(db, params)["items"][index]
        onsite._write(db, params, onsite._body(params, row, action="plan", methods=[method], reason=reason))

    plan(second, 0)
    if variant == "evening":
        plan(second, 1, reason="夕の同席")
    plan(first, 0, "self" if variant == "method" else "present", "別の理由" if variant == "reason" else "昼の同席")
    noon = onsite._read(db, first)["items"][0]
    onsite._write(db, first, onsite._body(first, noon, action="checked", note="昼の使用を確認"))
    if variant == "cancelled":
        onsite._change(db, first, status="cancelled")
    elif variant == "changed":
        onsite._change(db, first, start_time="11:30")
    elif variant == "overnight":
        onsite._change(db, first, status="done", actual_start_time="23:00", actual_end_time="00:10", actual_end_next_day=True)
    else:
        onsite._change(db, first, status="done", actual_start_time="11:30", actual_end_time="11:50")
    for paperwork in (False, True):
        if paperwork:
            second = _paperwork(db, second)
        noon, evening = onsite._read(db, second)["items"]
        assert noon["action"] == ("checked" if variant in ("match", "evening") else "plan")
        assert (evening.get("action") == "plan") == (variant == "evening")
        page = homecare_api.read(db, "schedule", {"date": "2026-12-03"}, **onsite._context(second))
        work = page["visits"][0]["visit_history"]["work"]
        assert work["present"] is (variant != "match")
        assert "昼の使用を確認" not in str(page) and "昼の同席" not in str(page)


@pytest.mark.parametrize("variant", ["unconfirmed", "cancel_before", "cancel_after", "rechecked", "moved", "gap"])
def test_paperwork_alone_retains_support_for_verification_without_reading_posts(db, variant):
    from state_review_testkit import life_change

    world, params, change, items = _support_plan(db)
    if variant == "cancel_before":
        life_change(world, "change", status="cancelled", existing=change)
    params.update(_paperwork(db, params))
    if variant == "cancel_after":
        life_change(world, "change", status="cancelled", existing=change)
    elif variant == "rechecked":
        check, = world.read()["reviews"]
        world.write(check, "review", "rechecked", {}, "合成の分担を確認")
    elif variant == "moved":
        params.update(onsite._change(db, params, start_time="13:00"))
    elif variant == "gap":
        db.execute("UPDATE visits SET version=version+1 WHERE visit_id=?", (params["visit"],))
        params["version"] += 1
    if variant == "unconfirmed":
        assert items()[0]["recheck"]
    elif variant in ("cancel_before", "cancel_after", "rechecked"):
        assert not items()
    with patch.object(world.reader, "patient_read", side_effect=AssertionError("予定表からの投稿照会")):
        work = _scheduled_work(db, params, care_events=world.reader)
    if variant in ("unconfirmed", "cancel_before", "cancel_after"):
        assert work["present"] is None and work["verify_presence"] and not work.get("failed")
    else:
        assert work["present"] is False and not work.get("verify_presence")
