"""利用者ごとの工程（#1190）: 宣言・遷移・版・期限・お知らせ・予定チェック・患者の範囲 — 完全合成の職種モジュールで確かめる。"""
from contextlib import closing
import dataclasses
from datetime import datetime, timezone
import sqlite3

import pytest

import homecare_api
import homecare_catalog
import homecare_checks
import homecare_history
import homecare_links as links
import homecare_notices as notices
import homecare_records as records
import homecare_store
import homecare_testkit
import homecare_workflows as workflows
import pharmacy_episodes
from homecare_modules import DueRule, Module, Registry, Workflow


def _line(*states):
    """The table of a course that only goes forward."""
    return {state: frozenset({after}) if after else frozenset() for state, after in zip(states, (*states[1:], None))}


# ケアマネの2つの工程と、薬局の episode と同じ遷移表。
PLAN = Workflow(
    "合成の計画", {"assessment": "課題の把握", "draft": "原案", "meeting": "会議", "consent": "同意", "delivered": "交付"},
    {**_line("assessment", "draft", "meeting", "consent", "delivered"), "meeting": frozenset({"draft", "consent"})},
    "assessment", due={"assessment": DueRule(days=14), "consent": DueRule(days=3, closed="after")}, warn_days=2,
    requires={"consent": ("care.manager",)})
MONITORING = Workflow(
    "合成の月次", {"open": "予定", "visited": "訪問済み", "recorded": "記録済み"}, _line("open", "visited", "recorded"), "open",
    period="month", due={"open": DueRule(month_day=31, closed="before"),
                         "visited": DueRule(month_day=10, months_after=1)}, warn_days=3)
EPISODE = Workflow("合成の進み", {state: f"合成{state}" for state in pharmacy_episodes.EPISODE_TRANSITIONS},
                   pharmacy_episodes.EPISODE_TRANSITIONS, "planned")
CARE = Module("care", "合成職種", qualifications={"care.manager": "合成の資格"},
              workflows={"care.plan": PLAN, "care.monitoring": MONITORING, "care.episode": EPISODE})
REGISTRY = Registry([CARE])
TODAY = "2026-06-10"  # 水曜日


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    for module in (workflows, homecare_checks.homecare_visits, notices):
        monkeypatch.setattr(module, "site_today", lambda: TODAY)


@pytest.fixture
def world(tmp_path):
    with closing(homecare_store.connect(tmp_path / "care.db", REGISTRY.modules)) as db:
        manager = records.create(db, "staff", {"name": "合成 甲", "qualifications": ["care.manager"]}, actor=None,
                                 registry=REGISTRY)["staff_id"]
        other = records.create(db, "staff", {"name": "合成 乙"}, actor=manager, registry=REGISTRY)["staff_id"]
        inside, outside = (records.create(db, "patient", {"name": name, "phone": "0"}, actor=manager,
                                          registry=REGISTRY)["patient_id"] for name in ("合成 中", "合成 外"))
        links.link(db, inside, 11, actor=manager)
        links.link(db, outside, 12, actor=manager)
        yield db, manager, other, inside, outside


def _write(db, op, *, registry=REGISTRY, allowed=None, context=None, **body):
    return homecare_api.write(db, op, body, registry=registry, allowed=allowed, actor_context=context)["record"]


def _start(db, actor, patient, kind="care.plan", *, last: object = 0, period="", reason="", **how):
    return _write(db, "workflow.start", actor=actor, patient=patient, expected_round=last,
                  values={"kind": kind, "period": period, "reason": reason}, **how)


def _advance(db, actor, row, state, *, version: object = None, **how):
    return _write(db, "workflow.advance", actor=actor, id=row["workflow_id"],
                  expected_version=row["version"] if version is None else version, values={"state": state}, **how)


def _items(db, patient, *, registry=REGISTRY, allowed=None):
    found = homecare_api.read(db, "patient-workflows", {"patient": str(patient)}, registry=registry, allowed=allowed)
    return {item["kind"]: item for item in found["items"]}


def _count(db):
    return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                 for table in ("patient_workflows", "patient_workflow_events"))


# ---- transitions and versions ----

@pytest.mark.parametrize("state", ["delivered", "assessment", "unknown"])
def test_a_change_the_declaration_does_not_have_is_refused(world, state):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient)
    with pytest.raises(records.InvalidFields) as refused:
        _advance(db, manager, row, state)
    assert refused.value.fields == ["state"]
    assert _count(db) == (1, 1) and _items(db, patient)["care.plan"]["rows"][0]["version"] == 1


def test_the_second_of_two_people_gets_a_version_conflict(world):
    db, manager, other, patient, _outside = world
    row = _start(db, manager, patient)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _start(db, other, patient)  # both screens showed no round
    _advance(db, manager, row, "draft")
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _advance(db, other, row, "draft")
    assert _count(db) == (1, 2)


def test_a_round_ends_before_the_next_one_starts_and_history_stays(world):
    db, manager, other, patient, _outside = world
    row = _start(db, other, patient, reason="合成の理由")
    with pytest.raises(records.InvalidFields):
        _start(db, manager, patient, last=1)  # still open
    for state in ("draft", "meeting", "draft", "meeting", "consent", "delivered"):
        row = _advance(db, manager, row, state)
    assert [start["round"] for start in _items(db, patient)["care.plan"]["starts"]] == [1]
    assert _start(db, manager, patient, last=1)["round"] == 2
    item = _items(db, patient)["care.plan"]
    assert item["starts"] == [] and [shown["round"] for shown in item["rows"]] == [2, 1]
    first = item["rows"][1]["events"][-1]
    assert (first["from_label"], first["to_label"], first["reason"], first["staff_name"]) == (
        None, "課題の把握", "合成の理由", "合成 乙")
    assert len(item["rows"][1]["events"]) == 7 and item["rows"][1]["next"] == []


@pytest.mark.parametrize("sql", ["DELETE FROM patient_workflow_events", "UPDATE patient_workflow_events SET reason='x'"])
def test_the_history_is_append_only(world, sql):
    db, manager, _other, patient, _outside = world
    _start(db, manager, patient)
    with pytest.raises(sqlite3.DatabaseError):
        db.execute(sql)


def test_the_pharmacy_episode_table_works_as_a_declaration(world):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient, "care.episode")
    with pytest.raises(records.InvalidFields):
        _advance(db, manager, row, "visit_finished")
    for state in ("departed", "blocked", "planned", "departed", "onsite", "visit_finished"):
        row = _advance(db, manager, row, state)
    assert row["state"] == "visit_finished"
    assert REGISTRY.transitions["care.episode"] == pharmacy_episodes.EPISODE_TRANSITIONS


def test_the_audit_names_the_change_without_the_reason(world):
    db, manager, _other, patient, _outside = world
    _advance(db, manager, _start(db, manager, patient, reason="監査に出さない理由"), "draft")
    rows = db.execute("SELECT * FROM audit_events WHERE kind LIKE 'workflow.%' ORDER BY event_id").fetchall()
    assert [row["kind"] for row in rows] == ["workflow.start", "workflow.advance"]
    assert all("監査に出さない理由" not in str(tuple(row)) for row in rows)
    assert "その他の操作" not in {homecare_history.kind_label(row["kind"]) for row in rows}


# ---- who may write ----

def test_a_qualified_state_needs_the_qualification_and_a_signed_in_session(world):
    db, manager, other, patient, _outside = world
    row = _start(db, other, patient)
    for state in ("draft", "meeting"):
        row = _advance(db, other, row, state)
    with pytest.raises(ValueError, match="not_qualified"):
        _advance(db, other, row, "consent")
    with pytest.raises(ValueError, match="auth_required"):
        _advance(db, manager, row, "consent", context={"staff_id": manager, "auth_method": "actor_only"})
    session = {"staff_id": manager, "auth_method": "session"}
    assert _advance(db, manager, row, "consent", context=session)["state"] == "consent"


def test_a_disabled_module_keeps_its_records_readable_and_refuses_changes(world):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient)
    off = Registry([], bundled=[CARE])
    item = _items(db, patient, registry=off)
    assert list(item) == ["care.plan"]  # one without a record is not named
    assert (item["care.plan"]["enabled"], item["care.plan"]["starts"], item["care.plan"]["rows"][0]["next"]) == (
        False, [], [])
    with pytest.raises(ValueError, match="module_disabled"):
        _advance(db, manager, row, "draft", registry=off)
    with pytest.raises(ValueError, match="module_disabled"):
        _start(db, manager, patient, "care.monitoring", period="2026-06", registry=off)
    with pytest.raises(ValueError, match="bad_request"):
        _start(db, manager, patient, "care.nothing")
    assert workflows.alerts(db, off, "2027-01-01") == []


def test_a_restricted_launch_neither_reads_nor_changes_another_patient(world):
    db, manager, _other, inside, outside = world
    row = _start(db, manager, outside)
    for refused in (lambda: _items(db, outside, allowed={11}), lambda: _start(db, manager, outside, last=1, allowed={11}),
                    lambda: _advance(db, manager, row, "draft", allowed={11})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            refused()
    assert _items(db, inside, allowed={11})["care.plan"]["rows"] == []
    late = notices.listing(db, REGISTRY, "2026-06-29", patients={inside})["items"]
    assert {item["patient_id"] for item in late} == {inside}
    report = homecare_checks.run(db, REGISTRY, "2026-06-08", "2026-06-14", patient_ids={inside})
    assert "合成 外" not in str(report)


# ---- deadlines ----

def _alerts(db, today):
    return {(row["kind"], row["patient_id"]): row for row in workflows.alerts(db, REGISTRY, today)}


def test_a_deadline_is_soon_then_overdue_and_ends_with_the_step(world):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient)  # 14 days: 2026-06-24, a Wednesday; two business days before is Monday
    assert row["due_on"] == "2026-06-24"
    key = ("care.plan", patient)
    assert key not in _alerts(db, "2026-06-21")
    assert _alerts(db, "2026-06-22")[key]["standing"] == "soon"
    assert _alerts(db, "2026-06-24")[key]["standing"] == "soon"
    late = _alerts(db, "2026-06-25")[key]
    assert late["standing"] == "overdue" and "記録が見つかりません" in late["text"]
    _advance(db, manager, row, "draft")  # no rule for this state
    assert key not in _alerts(db, "2026-06-25")


def test_a_record_in_a_state_the_declaration_dropped_raises_no_notice_and_stays_shown(world):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient)
    kept = [state for state in PLAN.states if state != "assessment"]
    shorter = Workflow(PLAN.label, {state: PLAN.states[state] for state in kept},
                       {state: PLAN.transitions[state] for state in kept}, "draft", due={"consent": DueRule(days=3)})
    registry = Registry([dataclasses.replace(CARE, workflows={"care.plan": shorter})])
    assert ("care.plan", patient) in _alerts(db, "2026-06-25")
    with pytest.raises(records.InvalidFields):
        _advance(db, manager, row, "draft", registry=registry)
    _start(db, manager, patient, last=1, registry=registry)  # the next round does not end the old notice
    assert workflows.alerts(db, registry, "2026-06-25") == []
    shown = _items(db, patient, registry=registry)["care.plan"]["rows"][1]
    assert (shown["workflow_id"], shown["due_on"], shown["state_label"], shown["next"]) == (
        row["workflow_id"], "2026-06-24", "今は使っていない状態", [])


def test_a_month_without_a_record_is_missing_and_overdue_after_its_last_business_day(world):
    db, manager, _other, patient, outside = world
    key = ("care.monitoring", patient)
    first = _alerts(db, "2026-05-01")[key]  # 5/31 is a Sunday: the business day before it
    assert (first["standing"], first["due_on"], first["workflow_id"]) == ("missing", "2026-05-29", None)
    assert _alerts(db, "2026-05-30")[key]["standing"] == "overdue"
    row = _start(db, manager, patient, "care.monitoring", period="2026-06")
    assert key not in _alerts(db, TODAY) and ("care.monitoring", outside) in _alerts(db, TODAY)
    # The day 10 of the month after, whatever day the state is entered.
    assert _advance(db, manager, row, "visited")["due_on"] == "2026-07-10"
    records.update(db, "patient", outside, {"status": "ended"}, expected_version=1, actor=manager, registry=REGISTRY)
    assert ("care.monitoring", outside) not in _alerts(db, TODAY)


@pytest.mark.parametrize("period", ["2026-07", "2026-6", "", None, 202606, "2026-04", "0001-01", "0000-01"])
def test_a_month_that_is_not_waited_for_is_not_started(world, period):
    db, manager, _other, patient, _outside = world
    with pytest.raises(records.InvalidFields) as refused:
        _start(db, manager, patient, "care.monitoring", period=period)
    assert refused.value.fields == ["period"]


@pytest.mark.parametrize("months_after, due_on, last_day, gone", [
    (0, "2026-11-10", "2026-12-31", "2027-01-01"), (1, "2026-12-10", "2027-01-31", "2027-02-01")])
def test_a_month_without_a_record_stays_until_the_month_after_its_deadline_ends(
        world, monkeypatch, months_after, due_on, last_day, gone):
    db, manager, _other, patient, _outside = world
    late = Workflow("合成の月次", MONITORING.states, MONITORING.transitions, "open", period="month",
                    due={"open": DueRule(month_day=10, months_after=months_after)})
    registry = Registry([dataclasses.replace(CARE, workflows={"care.monitoring": late})])
    # Registered on 2026-11-01 at the site, still October in UTC.
    db.execute("UPDATE patients SET created_at=? WHERE patient_id=?",
               (datetime(2026, 10, 31, 15, tzinfo=timezone.utc).timestamp(), patient))
    db.commit()

    def waited(today):
        monkeypatch.setattr(workflows, "site_today", lambda: today)
        found = {row["period"]: (row["standing"], row["due_on"]) for row in workflows.alerts(db, registry, today)
                 if row["patient_id"] == patient}
        starts = _items(db, patient, registry=registry)["care.monitoring"]["starts"]
        assert {start["period"]: start["due_on"] for start in starts} == {
            period: due for period, (_standing, due) in found.items()}
        return found

    assert waited("2026-11-01") == {"2026-11": ("missing", due_on)}  # nothing before the registration
    if months_after:
        assert waited("2026-12-01")["2026-11"] == ("missing", due_on)
    assert waited("2026-12-11")["2026-11"] == ("overdue", due_on)
    assert waited(last_day)["2026-11"] == ("overdue", due_on)
    assert "2026-11" not in waited(gone)
    waited(last_day)
    row = _start(db, manager, patient, "care.monitoring", period="2026-11", registry=registry)
    assert row["due_on"] == due_on
    assert "2026-11" not in {start["period"] for start in _items(
        db, patient, registry=registry)["care.monitoring"]["starts"]}
    (alert,) = [found for found in workflows.alerts(db, registry, last_day) if found["workflow_id"] == row["workflow_id"]]
    assert alert["standing"] == "overdue"


def test_an_unconfirmed_year_is_marked_until_the_office_confirms_it(world):
    db, manager, _other, patient, _outside = world
    assert _items(db, patient)["care.monitoring"]["starts"][0]["due_unconfirmed"] is True
    assert "未確認の年" in _alerts(db, TODAY)[("care.monitoring", patient)]["text"]
    _write(db, "office-calendar.confirm-year", actor=manager, year=2026, confirmed=True, expected_version=0,
           expected_revision=0)
    assert _items(db, patient)["care.monitoring"]["starts"][0]["due_unconfirmed"] is False
    assert "未確認の年" not in _alerts(db, TODAY)[("care.monitoring", patient)]["text"]


def test_with_two_occupations_only_the_patients_of_one_are_waited_for(tmp_path):
    other = Module("nursing", "合成の別職種", visit_kinds={"nursing.visit": "合成の訪問"})
    both = Registry([CARE, other])
    with closing(homecare_store.connect(tmp_path / "both.db", both.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成"}, actor=None, registry=both)["staff_id"]
        mine, theirs = (records.create(db, "patient", {"name": name, "phone": "0"}, actor=actor, registry=both)["patient_id"]
                        for name in ("合成 甲", "合成 乙"))
        _start(db, actor, mine, "care.episode", registry=both)
        waited = {row["patient_id"] for row in workflows.alerts(db, both, TODAY) if row["standing"] == "missing"}
        assert waited == {mine} and theirs not in waited


# ---- notices and schedule checks ----

def test_notices_and_checks_list_the_same_deadlines(world):
    db, manager, _other, patient, outside = world
    _start(db, manager, patient)
    shown = [item for item in notices.listing(db, REGISTRY, "2026-06-25")["items"] if "workflow" in item["rule"]]
    assert [(item["rule"], item["priority"], item["patient_id"]) for item in shown] == [
        ("core.workflow_overdue", "high", patient), ("core.workflow_missing", "normal", patient),
        ("core.workflow_missing", "normal", outside)]
    report = homecare_checks.run(db, REGISTRY, "2026-06-08", "2026-06-14")  # the week that has today in it
    found = [item for item in report["findings"] if item["rule"].startswith("workflow_")]
    assert {(item["rule"], item["detail"]["patient_id"]) for item in found} == {
        ("workflow_missing", patient), ("workflow_missing", outside)}
    kept = found[0]
    homecare_checks.dismiss(db, kept["rule"], kept["target_key"], kept["fingerprint"], note="合成", actor=manager)
    assert homecare_checks.run(db, REGISTRY, "2026-06-08", "2026-06-14")["dismissed_count"] == 1
    later = homecare_checks.run(db, REGISTRY, "2026-07-06", "2026-07-12")["findings"]
    assert not [item for item in later if item["rule"].startswith("workflow_")]


def test_an_acknowledged_notice_returns_when_the_workflow_moves_on(world):
    db, manager, _other, patient, _outside = world
    row = _start(db, manager, patient, "care.monitoring", period="2026-06")
    before = {item["notice_id"] for item in notices.compute(db, REGISTRY, "2026-07-20") if item["patient_id"] == patient}
    _advance(db, manager, row, "visited")
    after = {item["notice_id"] for item in notices.compute(db, REGISTRY, "2026-07-20") if item["patient_id"] == patient}
    assert f"core:core.workflow_overdue:workflow:{row['workflow_id']}/1" in before - after
    assert f"core:core.workflow_overdue:workflow:{row['workflow_id']}/2" in after - before


def test_pharmacy_alone_answers_as_before(db):
    pharmacy = homecare_catalog.registry(["pharmacy"])
    actor = records.create(db, "staff", {"name": "合成"}, actor=None, registry=pharmacy)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=pharmacy)["patient_id"]
    assert "workflows" not in pharmacy.describe()
    assert not [rule for rule in notices.listing(db, pharmacy, TODAY)["rules"] if "workflow" in rule]
    assert not [item for item in homecare_checks.run(db, pharmacy, "2026-06-08", "2026-06-14")["findings"]
                if item["rule"].startswith("workflow_")]
    assert _items(db, patient, registry=pharmacy) == {}


# ---- declarations and the upgrade ----

@pytest.mark.parametrize("change", [
    {"initial": "nothing"}, {"period": "week"}, {"warn_days": -1}, {"warn_days": True}, {"label": ""},
    {"states": {"assessment": "課題の把握"}}, {"transitions": _line("assessment", "draft")},
    {"due": {"delivered": DueRule(days=1)}}, {"due": {"draft": DueRule(month_day=1)}}, {"due": {"draft": 14}},
    {"requires": {"nothing": ("care.manager",)}}, {"requires": {"consent": ()}}, {"requires": {"consent": "care.manager"}}])
def test_a_malformed_workflow_is_refused_at_the_declaration(change):
    with pytest.raises(ValueError, match="malformed workflow"):
        dataclasses.replace(PLAN, **change)


@pytest.mark.parametrize("rule", [{}, {"days": -1}, {"days": True}, {"days": 1, "month_day": 1}, {"month_day": 32},
                                  {"month_day": 1, "months_after": 13}, {"days": 1, "closed": "skip"}])
def test_a_malformed_deadline_is_refused_at_the_declaration(rule):
    with pytest.raises(ValueError, match="malformed due rule"):
        DueRule(**rule)


def test_a_module_declares_workflows_in_its_own_namespace_with_known_qualifications():
    with pytest.raises(ValueError, match="outside its namespace"):
        Module("care", "合成職種", workflows={"nursing.plan": MONITORING})
    with pytest.raises(ValueError, match="malformed workflow"):
        Module("care", "合成職種", workflows={"care." + "a" * 28: MONITORING})
    with pytest.raises(ValueError, match="twice"):
        Module("care", "合成職種", workflows={"care.plan": MONITORING}, transitions={"care.plan": MONITORING.transitions})
    with pytest.raises(ValueError, match="unknown qualification"):
        Registry([Module("care", "合成職種", workflows={"care.plan": PLAN})])


def test_a_ledger_before_the_workflows_upgrades_with_its_rows(tmp_path):
    core, pharmacy = REGISTRY.modules[0], homecare_testkit.pharmacy_before_core_coverages(tmp_path)
    entries = homecare_store._compiled_migrations(core.migrations)
    (number,) = [entry[0] for entry in entries if entry[1].endswith("_patient_workflows.sql")]
    folder = tmp_path / "before"
    folder.mkdir()
    for _number, name, sql, _digest in entries[:number - 1]:
        (folder / name).write_text(sql, encoding="utf-8")
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, [dataclasses.replace(core, migrations=folder), pharmacy])) as db:
        actor = records.create(db, "staff", {"name": "合成"}, actor=None, registry=REGISTRY)["staff_id"]
        patient = homecare_testkit.old_row(db, "patients", name="合成 花子", phone="0")
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        assert _items(db, patient)["care.plan"]["rows"] == []
        assert _start(db, actor, patient)["version"] == 1
