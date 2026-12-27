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
import pharmacy_prescriptions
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
    w.write("unlink", linked, **args)
    assert not w.read(id=ident)["items"]
    assert w.db.execute("SELECT removed_by FROM pharmacy_problem_links WHERE link_id=?", (row["link_id"],)).fetchone()[0] == w.actor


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
        actor, patient = kit.staff_and_patient(db)
        _visit(db, actor, patient)
        _rx(db, actor, patient)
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
