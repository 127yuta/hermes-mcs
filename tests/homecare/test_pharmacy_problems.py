"""薬学的課題と原文の関係、履歴、競合、移行を合成台帳で確かめる。"""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_carryovers
import homecare_store
import homecare_testkit as kit
import homecare_visits
import pharmacy_care_plans
import pharmacy_change_causes
import pharmacy_prescriptions
import pharmacy_records_reports
from rx_testkit import line

SIGNED = {"resident": True, "auth_method": "session"}


@pytest.fixture
def world(tmp_path):
    with closing(kit.connect(tmp_path / "hc.db")) as db:
        actor, patient = kit.staff_and_patient(db)
        other = kit.patient(db, actor, name="合成 乙")["patient_id"]
        posts = [{"project_id": 17, "message_id": 23, "content_hash": "v1", "binding": "ref1",
                  "posted_at_ts": 1767189600, "text": "合成投稿を転記しない"}]

        def patient_posts(pid, pairs=None, *, full=False):
            found = [p for p in posts if pid == patient and (pairs is None or (17, 23) in pairs)]
            return {"state": "ok" if found else "missing", "posts": found}

        common = {"registry": kit.REGISTRY, "care_events": SimpleNamespace(patient_posts=patient_posts)}

        def write(action, obj=None, *, who=actor, session=SIGNED, allowed=None, pid=patient, **values):
            body = {"actor": who, "patient_id": pid, **values}
            if obj:
                body.update(id=obj["problem_id"], expected_version=obj["version"])
            return homecare_api.write(db, "pharmacy/problem." + action, body, allowed=allowed,
                                      actor_context={"staff_id": who, **session}, **common)["record"]

        def read(route="problem", *, pid=patient, allowed=None, **params):
            return homecare_api.read(db, "pharmacy/" + route, {"patient": pid, **params}, allowed=allowed, **common)

        values = dict(title="合成の食事", assessment="初回評価", precision="month", started_on="2026-01", assignee=actor)
        yield SimpleNamespace(db=db, actor=actor, patient=patient, other=other, values=values, read=read,
                              write=write, posts=posts)


def _ref(item):
    return {k: item[k] for k in ("kind", "source_id", "row_key", "source_version")}


def _visit(db, actor, patient):
    return homecare_visits.create(db, kit.REGISTRY, {
        "patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-01-01",
        "start_time": "10:00", "status": "done", "note": "合成の訪問"}, actor=actor)


def _rx(db, actor, patient):
    return pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-01-01",
                                             "institution": "合成医院", "lines": [line(days=7)]}, actor=actor)


def _reason(w, rx, position, head, **values):
    body = dict(actor=w.actor, patient=w.patient, prescription_id=rx["prescription_id"],
                prescription_version=rx["version"], position=position, expected_head=head,
                change_kind="start", confirmation="confirmed", **values)
    return homecare_api.write(w.db, "pharmacy/change-reason.create", body, registry=kit.REGISTRY,
                              allowed=None, actor_context=dict(SIGNED, staff_id=w.actor))["record"]


def test_linked_prescription_reasons_match_the_line_edition_and_link_time(world):
    w = world
    lines = [line("合成薬A錠", days=7, usage="朝食後"), line("合成薬A錠", 2, days=14, usage="夕食後")]
    rx = pharmacy_prescriptions.create(w.db, dict(patient_id=w.patient, issued_on="2026-01-01", lines=lines), actor=w.actor)
    _reason(w, rx, 2, 0, reason_kind="assessment", assessment="当時の薬剤師評価")
    problem = w.write("create", values=w.values)
    refs = [_ref(row) for row in w.read("problem-sources", kind="prescription")["items"]]
    for ref in refs:
        problem = w.write("link", problem, source=ref, relation="prescription")
    _reason(w, rx, 1, 1, reason_kind="assessment", assessment="関連付け後の追記")
    _reason(w, rx, 2, 2, reason_kind="assessment", assessment="関連付け後の別の評価")
    signed = dict(SIGNED, staff_id=w.actor)

    def original(item, session=signed, allowed=None):
        params = dict(patient=w.patient, id=problem["problem_id"], version=problem["version"], link=item["link_id"])
        return homecare_api.read(w.db, "pharmacy/problem-sources", params, registry=kit.REGISTRY,
                                 actor_context=session, allowed=allowed)["source"]

    clerk = kit.staff(w.db, w.actor)["staff_id"]
    before = w.db.total_changes
    second, first = w.read(id=problem["problem_id"])["items"]
    assert [item["row_key"] for item in (second, first)] == [2, 1]
    assert "change_reasons" not in second and "original" not in second
    for session in (None, dict(signed, staff_id=clerk), dict(signed, auth_method="none")):
        limited = original(second, session)
        assert limited["original"]["lines"][1]["usage"] == "夕食後"
        assert limited["change_reasons"] is None and "薬剤師評価" not in str(limited)
    with pytest.raises(ValueError, match="project_not_allowed"):
        original(second, allowed=set())
    source = original(second)
    assert [row["position"] for row in source["original"]["lines"]] == [1, 2]
    reason, = source["change_reasons"]["items"]
    assert reason["assessment"] == "当時の薬剤師評価" and reason["created_at"] <= source["linked_at"]
    assert original(first)["change_reasons"] == {"items": [], "sources": []}
    assert "関連付け後" not in str(source) and w.db.total_changes == before
    pharmacy_prescriptions.update(w.db, rx["prescription_id"], {
        "lines": [dict(row, rp_no=i) for i, row in enumerate(reversed(lines), 1)], "mixes": [], "prep_groups": []},
        expected_version=1, actor=w.actor)
    with pytest.raises(homecare_store.Conflict):
        original(second)
    for item in w.read(id=problem["problem_id"])["items"]:
        assert item["stale"] and not {"row_key", "source_id", "source_version", "situation"}.intersection(item)
    problem = w.write("create", values=w.values)
    current = w.read("problem-sources", kind="prescription")["items"][1]
    problem = w.write("link", problem, source=_ref(current), relation="prescription")
    fresh, = w.read(id=problem["problem_id"])["items"]
    assert original(fresh)["change_reasons"]["items"] == []


def test_linked_prescription_only_exposes_the_cited_field_until_corrected_or_withdrawn(world):
    w = world
    rx = _rx(w.db, w.actor, w.patient)
    visit = _visit(w.db, w.actor, w.patient)
    with homecare_store.transaction(w.db):
        cause = pharmacy_change_causes.create_tx(w.db, dict(prescription_id=rx["prescription_id"],
            expected_prescription_version=rx["version"], visit_id=visit["visit_id"],
            expected_target_version=visit["version"]), actor=w.actor, registry=kit.REGISTRY)
    reason = _reason(w, rx, 1, 0, reason_kind="explicit", cause_id=cause["cause_id"], target_version=visit["version"],
                     source_field="note", source_quote="合成の訪問", stated_on="2026-01-01", speaker="合成の発言者")
    obj = w.write("create", values=w.values)
    ref = _ref(w.read("problem-sources", kind="prescription")["items"][0])
    obj = w.write("link", obj, source=ref, relation="prescription")
    row, = w.read(id=obj["problem_id"])["items"]
    signed = dict(SIGNED, staff_id=w.actor)

    def read():
        params = dict(patient=w.patient, id=obj["problem_id"], version=obj["version"], link=row["link_id"])
        return homecare_api.read(w.db, "pharmacy/problem-sources", params, registry=kit.REGISTRY,
                                 actor_context=signed)["source"]["change_reasons"]

    current = read()
    assert current["sources"][0]["fields"] == {"note": "合成の訪問"}
    assert current["items"][0]["source_quote"] == "合成の訪問"
    w.db.execute("UPDATE visits SET note='訂正後の訪問', version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    for state in ("unavailable", "withdrawn"):
        result = read()
        assert result["items"][0]["state"] == state and not result["sources"]
        assert not any(term in str(result) for term in ("合成の訪問", "訂正後の訪問", "合成の発言者"))
        if state == "unavailable":
            homecare_api.write(w.db, "pharmacy/change-reason.remove", dict(actor=w.actor, patient=w.patient,
                id=reason["reason_id"], expected_version=1, withdrawal="合成撤回"), actor_context=signed,
                registry=kit.REGISTRY, allowed=None)


def test_problem_permissions_scope_and_history(world):
    w = world
    clerk = kit.staff(w.db, w.actor)["staff_id"]
    for args, code in (({"session": {"auth_method": "none"}}, "auth_required"), ({"who": clerk}, "pharmacist_required"),
                       ({"allowed": set()}, "project_not_allowed"), ({"session": {**SIGNED, "staff_id": clerk}}, "actor_required")):
        with pytest.raises(ValueError, match=code):
            w.write("create", values=w.values, **args)
    for field, value in (("started_on", "2026-13"), ("precision", "day"), ("assessment", "  "), ("title", "名" * 81)):
        with pytest.raises(ValueError, match="invalid_fields"):
            w.write("create", values={**w.values, field: value})
    obj = w.write("create", values=w.values)
    ident = obj["problem_id"]
    assert "assessment" not in w.read("problems")["items"][0]
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.read(id=ident, allowed=set())
    with pytest.raises(ValueError, match="not_found"):
        w.read(id=ident, pid=w.other)
    obj = w.write("update", obj, values=dict(w.values, assessment="再評価"))
    with pytest.raises(ValueError, match="invalid_fields"):
        w.write("close", obj, reason="")
    obj = w.write("close", obj, reason="合成の終了理由")
    tracking = w.read("problems")
    assert not tracking["items"] and tracking["closed_count"] == 1 and w.read("problems", status="closed")["items"]
    assert w.read("problems", pid=w.other)["closed_count"] == 0
    with pytest.raises(ValueError, match="bad_transition"):
        w.write("update", obj, values=w.values)
    obj = w.write("reopen", obj)
    assert w.read("problems")["closed_count"] == 0
    history = w.read(id=ident, history="1", version=obj["version"])["items"]
    assert [item["action"] for item in history] == ["reopen", "close", "update", "create"]
    assert history[1]["reason"] == "合成の終了理由" and history[-1]["assessment"] == "初回評価"
    assert all(item["updated_at"] and item["updated_by"] == w.actor for item in history)
    rows = w.db.execute("SELECT kind,before_json,after_json FROM audit_events WHERE kind LIKE 'pharmacy.problem.%' "
                        "ORDER BY event_id").fetchall()
    assert [row[0] for row in rows] == ["pharmacy.problem." + a for a in ("create", "update", "close", "reopen")]
    assert json.loads(rows[1][1])["assessment"] == "初回評価" and json.loads(rows[1][2])["assessment"] == "再評価"


def test_post_has_two_links_but_no_copy_and_stale_content_is_hidden(world):
    w = world
    source = _ref(w.read("problem-sources", kind="post")["items"][0])
    preview = dict(kind="post", source_id=23, row_key=17)
    assert _ref(w.read("problem-sources", **preview)["source"]) == source
    with pytest.raises(ValueError, match="not_found"):
        w.read("problem-sources", pid=w.other, **preview)
    first, second = [w.write("create", values=dict(w.values, title=name)) for name in ("合成の便秘", "合成の食事")]
    other = w.write("create", values=w.values, pid=w.other)
    with pytest.raises(homecare_store.Conflict):
        w.write("link", other, pid=w.other, relation="observation", source=source)
    args = dict(relation="observation", source=source)
    linked = w.write("link", first, **args)
    w.write("link", second, **args)
    for obj in (first, linked):
        with pytest.raises(homecare_store.Conflict):
            w.write("link", obj, **args)
    assert w.db.execute("SELECT COUNT(*) FROM pharmacy_problem_links").fetchone()[0] == 2
    assert not w.db.execute("SELECT 1 FROM audit_events WHERE after_json LIKE '%合成投稿%'").fetchone()
    ident = linked["problem_id"]
    row, = w.read(id=ident)["items"]
    assert row["occurred"] == "" and row["recorded"] and not row["stale"]
    query = dict(id=ident, link=row["link_id"], version=linked["version"])
    assert w.read("problem-sources", **query)["source"]["situation"] == w.posts[0]["text"]
    original = w.posts[0].copy()
    w.posts[0]["binding"] = "ref3"  # edited then restored, same text and content hash
    for _ in range(2):
        stale, = w.read(id=ident)["items"]
        assert "version_change" not in stale
        assert stale["stale"] and "situation" not in stale and "recorded" not in stale
        with pytest.raises(homecare_store.Conflict):
            w.read("problem-sources", **query)
        w.posts.clear()
    args = dict(link_id=row["link_id"], expected_link_version=1)
    with pytest.raises(homecare_store.Conflict):
        w.write("unlink", first, **args)
    with pytest.raises(homecare_store.Conflict):
        w.write("unlink", linked, link_id=row["link_id"], expected_link_version=2)
    unlinked = w.write("unlink", linked, **args)
    assert not w.read(id=ident)["items"]
    w.posts.append(dict(original, binding="ref4"))
    assert not w.read(id=ident)["items"]
    assert w.read(id=second["problem_id"])["items"][0]["stale"]
    with pytest.raises(homecare_store.Conflict):
        w.write("link", unlinked, relation="observation", source=source)
    fresh = _ref(w.read("problem-sources", kind="post")["items"][0])
    w.write("link", unlinked, relation="observation", source=fresh)
    replacement, = w.read(id=ident)["items"]
    assert replacement["link_id"] != row["link_id"] and replacement["situation"] == original["text"]
    assert w.db.execute("SELECT removed_by FROM pharmacy_problem_links WHERE link_id=?", (row["link_id"],)).fetchone()[0] == w.actor


@pytest.mark.parametrize("first", ["update", "unlink"])
def test_problem_correction_and_unlink_are_atomic_in_either_order(world, first):
    w = world
    _visit(w.db, w.actor, w.patient)
    source = _ref(w.read("problem-sources", kind="visit")["items"][0])
    assert w.read("problems")["items"] == []
    created = w.write("create", values=w.values)
    ident = created["problem_id"]
    assert w.read(id=ident)["items"] == []
    linked = w.write("link", created, relation="action", source=source)
    row, = w.read(id=ident)["items"]
    event = w.db.execute("SELECT kind,entity_id,before_json,after_json FROM audit_events "
                         "ORDER BY event_id DESC LIMIT 1").fetchone()
    assert (event["kind"], event["entity_id"]) == ("pharmacy.problem.link", ident)
    assert json.loads(event["before_json"])["link"] is None
    assert json.loads(event["after_json"])["link"]["link_id"] == row["link_id"]
    commands = {"update": dict(values=dict(w.values, assessment="訂正済み")),
                "unlink": dict(link_id=row["link_id"], expected_link_version=row["version"])}
    second = "update" if first == "unlink" else "unlink"

    def snapshot():
        return {table: [tuple(r) for r in w.db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("pharmacy_problems", "pharmacy_problem_links", "pharmacy_problem_revisions", "audit_events")}

    # Both editors started from the same problem version. Fail after the business writes on purpose.
    initial = snapshot()
    w.db.execute("CREATE TEMP TRIGGER reject_problem_audit BEFORE INSERT ON audit_events "
                 "WHEN NEW.kind LIKE 'pharmacy.problem.%' BEGIN SELECT RAISE(ABORT,'audit_failed'); END")
    with pytest.raises(sqlite3.IntegrityError, match="audit_failed"):
        w.write(first, linked, **commands[first])
    w.db.execute("DROP TRIGGER reject_problem_audit")
    assert snapshot() == initial
    saved = w.write(first, linked, **commands[first])
    committed = snapshot()
    with pytest.raises(homecare_store.Conflict):
        w.write(second, linked, **commands[second])
    assert snapshot() == committed
    detail = w.read(id=ident)
    assert saved["version"] == linked["version"] + 1 == detail["problem"]["version"]
    assert detail["problem"]["assessment"] == ("訂正済み" if first == "update" else w.values["assessment"])
    assert bool(detail["items"]) == (first == "update")
    assert len(committed["audit_events"]) == len(initial["audit_events"]) + 1
    assert w.db.execute("SELECT kind FROM audit_events ORDER BY event_id DESC LIMIT 1").fetchone()[0] == "pharmacy.problem." + first
    if first == "unlink":
        event = w.db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='pharmacy.problem.unlink' "
                             "AND entity_id=?", (ident,)).fetchone()
        assert json.loads(event["before_json"])["link"]["removed_at"] is None
        assert json.loads(event["after_json"])["link"]["removed_by"] == w.actor


def test_shared_visit_reference_closed_history_and_read_only_plan(world):
    w = world
    visits = [_visit(w.db, w.actor, w.patient) for _ in range(2)]
    for index, visit in enumerate(visits):
        homecare_carryovers.add(w.db, visit["visit_id"], {"body": f"合成の確認{index}"}, actor=w.actor)
    refs = [_ref(item) for kind in ("visit", "carryover") for item in w.read("problem-sources", kind=kind)["items"]]
    assert len(refs) == 4
    first, second = [w.write("create", values=dict(w.values, title=title)) for title in ("合成の食事", "合成の服薬")]
    ident = first["problem_id"]
    with homecare_store.transaction(w.db):
        plan = pharmacy_care_plans.create_tx(w.db, {"patient_id": w.patient, "guidance": "確定の指導"}, actor=w.actor)
        confirmed = pharmacy_care_plans.confirm_tx(w.db, kit.REGISTRY, plan["plan_id"], expected_version=1, actor=w.actor)
        pharmacy_care_plans.create_tx(w.db, {"patient_id": w.patient, "guidance": "編集途中"}, actor=w.actor)
        other = pharmacy_care_plans.create_tx(w.db, {"patient_id": w.other, "guidance": "別患者"}, actor=w.actor)
        pharmacy_care_plans.confirm_tx(w.db, kit.REGISTRY, other["plan_id"], expected_version=1, actor=w.actor)
    untouched = ("visits", "visit_carryovers", "pharmacy_care_plans", "pharmacy_care_plan_revisions")

    def originals():
        return {table: [tuple(r) for r in w.db.execute(f"SELECT * FROM {table} ORDER BY rowid")] for table in untouched}

    before = originals()
    for i, source in enumerate(refs):
        first = w.write("link", first, relation="review", source=source)
        if i % 2 == 0:
            second = w.write("link", second, relation="review", source=source)
    full = w.read(id=ident, kind="visit")
    subset = w.read(id=second["problem_id"], kind="visit")
    assert (len(full["items"]), full["outstanding"], len(subset["items"]), subset["outstanding"]) == (2, 2, 1, 1)
    assert "plan" not in full
    for problem, detail in ((first, full), (second, subset)):
        opened = []
        for row in detail["items"]:
            current = w.read("problem-sources", id=problem["problem_id"], version=problem["version"], link=row["link_id"])
            opened.append(current["source"]["original"]["visit_id"])
        assert opened == ([refs[1]["source_id"], refs[0]["source_id"]] if problem == first else [refs[0]["source_id"]])
    with pytest.raises(homecare_store.Conflict):
        w.read("problem-sources", id=ident, version=first["version"], link=subset["items"][0]["link_id"])
    assert w.read(id=ident, version=first["version"], plan="1") == {"plan": confirmed}
    with pytest.raises(homecare_store.Conflict):
        w.read(id=ident, version=1, plan="1")
    with pytest.raises(ValueError, match="project_not_allowed"):
        w.read(id=ident, version=first["version"], plan="1", allowed=set())
    closed = w.write("close", first, reason="合成の終了理由")
    done = w.read(id=ident)
    assert len(done["items"]) == 4 and not done["outstanding"] and done["next_check"] is None
    assert w.read(id=second["problem_id"])["outstanding"] == 1
    history = w.read(id=ident, version=closed["version"], history="1")["items"]
    assert history[-1]["assessment"] == w.values["assessment"] and history[0]["action"] == "close"
    w.write("reopen", closed)
    assert w.read(id=ident)["outstanding"] == 2
    assert originals() == before
    assert not w.db.execute("SELECT 1 FROM audit_events WHERE kind='care_plan.revise'").fetchone()


def test_link_and_unlink_leave_edited_visit_record_intact(world):
    w = world
    visit = _visit(w.db, w.actor, w.patient)
    with homecare_store.transaction(w.db):
        draft = pharmacy_records_reports.create_tx(w.db, dict(visit_id=visit["visit_id"], patient_id=w.patient,
                                                             patient_specific="合成の訪問評価", guidance="合成の初回指導"), actor=w.actor)
        key = draft["record_id"]
        pharmacy_records_reports.confirm_tx(w.db, kit.REGISTRY, key, expected_version=1, actor=w.actor)
        revision = {"patient_specific": "合成の訪問評価", "guidance": "合成の訂正後の指導"}
        revised = pharmacy_records_reports.correct_tx(w.db, key, revision, reason="合成の訂正理由",
                                                       expected_version=2, actor=w.actor)
    assert not w.read("problems")["items"]
    source, = w.read("problem-sources", kind="record")["items"]
    assert source["source_version"] == f'{revised["version"]}:{visit["version"]}'
    first, second = [w.write("create", values=dict(w.values, title=title)) for title in ("合成課題1", "合成課題2")]
    for problem in (first, second):
        linked = w.write("link", problem, relation="observation", source=_ref(source))
        row, = w.read(id=problem["problem_id"])["items"]
        assert row["action"] == "合成の訂正後の指導"
        w.write("unlink", linked, link_id=row["link_id"], expected_link_version=row["version"])
    after = w.db.execute("SELECT * FROM pharmacy_visit_records WHERE record_id=?", (key,)).fetchone()
    assert dict(after) == revised
    assert w.db.execute("SELECT COUNT(*) FROM pharmacy_visit_record_revisions WHERE record_id=?", (key,)).fetchone()[0] == 1


def test_same_day_stable_pages_and_target_correction(world):
    w = world
    problem = w.write("create", values=w.values)
    ident = problem["problem_id"]
    for _ in range(26):
        _visit(w.db, w.actor, w.patient)
    for offset in (0, 25):
        for item in w.read("problem-sources", kind="visit", offset=offset)["items"]:
            problem = w.write("link", problem, source=_ref(item), relation="action")
    with pytest.raises(ValueError):
        w.read("problem-sources", kind="unsupported")
    with pytest.raises(homecare_store.Conflict):
        w.read(id=ident, offset=25, version=1)
    first = w.read(id=ident)
    second = w.read(id=ident, offset=25, version=problem["version"])
    assert first["more"] and not second["more"]
    assert [row["link_id"] for row in first["items"] + second["items"]] == list(range(26, 0, -1))
    assert not w.read(id=ident, **{"from": "2026-01-02"})["items"]
    assert not w.read(id=ident, kind="inquiry")["items"]
    rx = _rx(w.db, w.actor, w.patient)
    source = _ref(w.read("problem-sources", kind="prescription")["items"][0])
    problem = w.write("link", problem, source=source, relation="prescription")
    assert pharmacy_prescriptions.prescription(w.db, rx["prescription_id"])["version"] == rx["version"]
    w.db.execute("UPDATE pharmacy_prescriptions SET version=version+1 WHERE prescription_id=?", (rx["prescription_id"],))
    row, = w.read(id=ident, kind="prescription")["items"]
    assert row["stale"] and not {"situation", "action", "result", "recorded", "occurred"}.intersection(row)
    assert row["version_change"] == {"linked": "1", "current": "2"}
    with pytest.raises(homecare_store.Conflict):
        w.read("problem-sources", id=ident, link=row["link_id"], version=problem["version"])
    pharmacy_prescriptions.void(w.db, rx["prescription_id"], "other", "合成取消", expected_version=2, actor=w.actor)
    withdrawn, = w.read(id=ident, kind="prescription")["items"]
    assert withdrawn["stale"] and "version_change" not in withdrawn
    visit = _visit(w.db, w.actor, w.patient)
    carry = homecare_carryovers.add(w.db, visit["visit_id"], {"body": "合成の確認項目"}, actor=w.actor)
    source = _ref(w.read("problem-sources", kind="carryover")["items"][0])
    w.write("link", problem, source=source, relation="review")
    assert w.read(id=ident, kind="carryover")["items"][0]["result"] == "未解決"
    filtered = w.read(id=ident, kind="visit")
    assert filtered["outstanding"] == 1 and filtered["next_check"] == "合成の確認項目"
    w.db.execute("UPDATE visits SET version=version+1 WHERE visit_id=?", (visit["visit_id"],))
    changed = w.read(id=ident, kind="carryover")
    assert changed["outstanding"] == 0 and changed["next_check"] is None
    assert changed["items"][0]["version_change"] == {"linked": "1:0", "current": "2:0"}
    assert homecare_carryovers.for_patient(w.db, w.patient)[0]["carryover_id"] == carry["carryover_id"]


def test_migration_rollback_restore_and_counts(tmp_path):
    core, pharmacy = kit.REGISTRY.modules
    before = kit.through(pharmacy, "problems", tmp_path / "before", before=True)
    broken = kit.through(pharmacy, "problems", tmp_path / "broken")
    with (broken.migrations / "0054_problems.sql").open("a") as stream:
        stream.write("INSERT INTO missing_problem_table VALUES(1);\n")
    path = tmp_path / "hc.db"
    with closing(homecare_store.connect(path, (core, before))) as db:
        from rx_testkit import historical

        actor, patient = kit.staff_and_patient(db)
        _visit(db, actor, patient)
        historical(db, {"patient_id": patient, "issued_on": "2026-01-01",
                        "institution": "合成医院",
                        "lines": [{"drug_name": "合成薬A錠5mg", "days": 7, "line_kind": "regular"}]}, actor=actor)
    backup = path.read_bytes()
    with pytest.raises(sqlite3.OperationalError, match="missing_problem_table"):
        homecare_store.connect(path, (core, broken))
    with closing(homecare_store.connect(path, (core, before))) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_problems'").fetchone()
    for ledger in (path, tmp_path / "restored.db"):
        if ledger != path:
            ledger.write_bytes(backup)
            ledger.chmod(0o600)
        for _ in range(2):
            with closing(kit.connect(ledger)) as db:
                for table in ("patients", "visits", "pharmacy_prescriptions"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
                assert not db.execute("SELECT 1 FROM pharmacy_problems").fetchone()


def test_first_page_reads_only_selected_patient_and_resolves_by_kind(world):
    w = world
    visits = [_visit(w.db, w.actor, w.patient) for _ in range(25)]
    problems = [w.write("create", values=dict(w.values, title=f"合成課題{i}")) for i in range(100)]
    refs = [_ref(row) for row in w.read("problem-sources", kind="visit")["items"]]
    assert len(refs) == len(visits)
    with homecare_store.transaction(w.db):
        for obj in problems[:40]:
            for ref in refs:
                obj = w.write("link", obj, source=ref, relation="action")
    trace = []
    w.db.set_trace_callback(trace.append)
    try:
        result = w.read("problems")
        assert result["more"] and len(result["items"]) == 25
        assert not any("pharmacy_problem_links" in sql for sql in trace)
        assert len(json.dumps(result, ensure_ascii=False).encode()) < 10_000
        trace.clear()
        result = w.read(id=problems[0]["problem_id"])
        assert len(result["items"]) == 25
        assert len([sql for sql in trace if sql.startswith("SELECT")]) <= 6
        assert len(json.dumps(result, ensure_ascii=False).encode()) < 12_000
    finally:
        w.db.set_trace_callback(None)
