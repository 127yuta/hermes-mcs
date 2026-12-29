"""合成の処方提案で、反映・実施・人の評価が互いを確定しないことを確認する。"""
from contextlib import closing
import sqlite3

import pytest

import homecare_api
import homecare_carryovers
import homecare_links
import homecare_store
import homecare_testkit as kit
import pharmacy_api
import pharmacy_outcomes
import pharmacy_prescriptions as rx
from rx_testkit import line

DAY = "2026-12-10"
USE = dict(kind="use", result="used", source_kind="direct", observed_at=DAY + "T23:55", precision="minute",
           informant="本人", evidence="合成の確認", position=1)
REVIEW = dict(USE, kind="assessment", result="worse", item="痛み", value="3", scale="NRS",
              observed_at="2026-12-11T00:10")


def post(db, actor, op, *, allowed=None, **body):
    return homecare_api.write(db, "pharmacy/" + op, {"actor": actor, **body}, registry=kit.REGISTRY, allowed=allowed,
                              actor_context={"staff_id": actor, "auth_method": "session", "resident": True})["record"]


def proposal(db, actor, patient, rid):
    row = post(db, actor, "inquiry.save", values=dict(
        patient_id=patient, prescription_id=rid, kind="proposal", category="residual", target_drug="合成薬AとB",
        content="合成の提案", rationale="合成の根拠", channel="phone", to_whom="合成医"))
    ident = row["inquiry_id"]
    post(db, actor, "inquiry.send", id=ident, expected_version=1, sent_at=DAY + "T10:00")
    post(db, actor, "inquiry.answer", id=ident, expected_version=2, answered_at=DAY + "T11:00",
         answer="合成薬Aのみ", answer_source="合成医から電話")
    return ident


@pytest.fixture
def case(db):
    actor = kit.first_staff(db)["staff_id"]
    pid = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, pid, 11, actor=actor)
    rid = rx.create(db, {"patient_id": pid, "issued_on": DAY, "lines": [
        line("合成薬A", days=7), line("合成薬B", days=7)]}, actor=actor)["prescription_id"]
    ident = proposal(db, actor, pid, rid)
    return actor, pid, rid, ident


def read(db, pid, **params):
    return pharmacy_api.read(db, "outcomes", {"patient": pid, **params}, allowed={11})


def append(db, case, version, values, **extra):
    actor, patient, rid, ident = case
    return post(db, actor, "outcome.record", allowed={11}, **{
        "id": ident, "patient": patient, "inquiry_version": 3, "target_version": 1, "reflection_version": None,
        "expected_version": version, "values": dict(values, prescription_id=rid), **extra})


def test_explicit_prescription_and_patient_only(db, case):
    _, pid, rid, ident = case
    append(db, case, 0, USE)
    row, = pharmacy_outcomes.for_prescription(db, pid, rid)
    assert row["inquiry_id"] == ident and row["history"][0]["result"] == "used"
    assert not pharmacy_outcomes.for_prescription(db, pid + 1, rid)
    assert not pharmacy_outcomes.for_prescription(db, pid, rid + 1)


def test_partial_reflection_and_answers_do_not_create_use_or_assessments(db, case):
    actor, pid, rid, ident = case
    assert read(db, pid)["items"][0]["history"] == []
    post(db, actor, "inquiry.resolve", id=ident, expected_version=3, status="partial",
         reflected_prescription_id=rid, reflected_scope="合成薬A")
    row = read(db, pid, filter="pending")["items"][0]
    assert row["history"] == [] and row["reflected_scope"] == "合成薬A"
    assert [line["position"] for line in row["lines"]] == [1, 2]
    for version, result in enumerate(("included", "excluded")):
        append(db, case, version, dict(USE, kind="scope", result=result, position=version + 1),
               inquiry_version=4, reflection_version=1)
    assert not pharmacy_outcomes.live_history(db, pid, DAY, DAY)
    basis = dict(inquiry_version=4, reflection_version=1)
    use = append(db, case, 2, USE, **basis)
    with pytest.raises(ValueError, match="version_conflict"):
        append(db, case, 2, USE, **basis)
    append(db, case, 3, dict(REVIEW, use_id=use["outcome_id"]), **basis)
    append(db, case, 4, dict(REVIEW, use_id=use["outcome_id"], observed_at="2026-12-11T12:00",
                            result="uncertain", value=""), **basis)
    history = read(db, pid)["items"][0]["history"]
    assert [(e["position"], e["result"]) for e in history] == [
        (1, "included"), (2, "excluded"), (1, "used"), (1, "worse"), (1, "uncertain")]
    assert read(db, pid, filter="pending")["count"] == 1  # 2行目は未評価


def test_separate_reports_review_correction_and_cancel(db, case):
    actor, pid, rid, ident = case
    append(db, case, 0, dict(USE, result="unused", observed_at="", precision="unknown"))
    use = append(db, case, 1, dict(USE, informant="看護師"))
    first = append(db, case, 2, dict(REVIEW, use_id=use["outcome_id"]))
    append(db, case, 3, dict(REVIEW, result="uncertain", value="", observed_at="2026-12-11T10:00"))
    assert read(db, pid, filter="pending")["count"] == 0
    assert read(db, pid, filter="worse")["count"] == 1
    correction = dict(REVIEW, result="same", value="0", reason="合成の訂正", use_id=use["outcome_id"])
    new = append(db, case, 4, correction, supersedes=first["outcome_id"])
    with pytest.raises(ValueError, match="version_conflict"):
        append(db, case, 4, correction, supersedes=first["outcome_id"])
    with pytest.raises(ValueError, match="version_conflict"):
        append(db, case, 5, correction, supersedes=first["outcome_id"])
    shown = read(db, pid, id=ident)["items"][0]
    assert [e["result"] for e in shown["history"]] == ["unused", "used", "worse", "uncertain", "same"]
    assert shown["history"][2]["replaced_by"] == new["outcome_id"]
    assert read(db, pid, filter="worse")["count"] == 0
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='pharmacy.outcome.record'").fetchone()[0] == 5
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_intervention_outcomes")
    rx.update(db, rid, {"prescriber": "合成の訂正"}, expected_version=1, actor=actor)
    assert read(db, pid, filter="pending")["count"] == 1
    assert all(e["stale"] for e in read(db, pid)["items"][0]["history"])
    with pytest.raises(ValueError, match="version_conflict"):
        append(db, case, 5, USE)
    rx.void(db, rid, "duplicate", "", expected_version=2, actor=actor)
    cancelled = read(db, pid, filter="withdrawn")
    assert cancelled["count"] == 1
    assert [e["outcome_id"] for e in cancelled["items"][0]["history"]] == [e["outcome_id"] for e in shown["history"]]
    assert not pharmacy_outcomes.live_history(db, pid, DAY, "2026-12-11")
    assert read(db, pid, filter="pending")["count"] == 0
    with pytest.raises(ValueError, match="bad_transition"):
        append(db, case, 5, USE, target_version=3)


def test_only_explicit_same_line_use_is_linked_and_remains_in_its_own_period(db, case):
    _, pid, _, _ = case
    use = append(db, case, 0, USE)["outcome_id"]
    with pytest.raises(ValueError, match="invalid_fields"):
        append(db, case, 1, dict(REVIEW, use_id=use, position=2))
    with pytest.raises(ValueError, match="invalid_fields"):
        append(db, case, 1, dict(REVIEW, use_id=use, observed_at=DAY + "T23:54"))
    append(db, case, 1, dict(USE, source_kind="quote", use_id=use))
    append(db, case, 2, dict(REVIEW, use_id=use))
    append(db, case, 3, dict(REVIEW, value="0"))
    history = pharmacy_outcomes.live_history
    assert [e["source_kind"] for e in history(db, pid, DAY, DAY)] == ["direct", "quote"]
    next_day = history(db, pid, "2026-12-11", "2026-12-11")
    assert {(e["drug_code"], e["code_system"]) for e in next_day} == {("690000001", "mhlw_medicine")}
    assert [(e["use_valid"], e["use_observed_at"], e["use_precision"], e["use_version"]) for e in next_day] == [
        (1, USE["observed_at"], "minute", 1), (0, None, None, None)]
    append(db, case, 4, dict(USE, reason="合成の訂正", result="unknown"), supersedes=use)
    assert all(not e["use_valid"] and e["use_observed_at"] is None and e["use_precision"] is None
               and e["use_version"] is None for e in history(db, pid, DAY, "2026-12-11"))
    assert [e["stale"] for e in read(db, pid)["items"][0]["history"]] == [False, True, True, False, False]
    assert read(db, pid, filter="worse")["count"] == 1  # The independent assessment remains current.


def test_carryover_is_an_existing_reference_and_never_closed_by_assessment(db, case):
    actor, pid, _, ident = case
    visit = kit.visits.create(db, kit.REGISTRY, {"patient_id": pid, "kind": "pharmacy.home_visit", "visit_date": DAY},
                              actor=actor)
    carry = homecare_carryovers.add(db, visit["visit_id"], {"body": "合成の申し送り"}, actor=actor)["carryover_id"]
    append(db, case, 0, USE, carryover_id=carry)
    append(db, case, 1, REVIEW)
    assert read(db, pid, planned="1")["count"] == 1
    assert read(db, pid, filter="unplanned")["count"] == 0
    assert read(db, pid)["plans"][0]["carryover_id"] == carry
    assert read(db, pid, planned="1", carryovers=str(carry + 1))["count"] == 0
    assert read(db, pid, planned="1", carryovers=str(carry))["count"] == 1
    post(db, actor, "inquiry.answer", id=ident, expected_version=3, answered_at=DAY + "T12:00",
         answer="合成の訂正回答", answer_source="合成医", reason="合成の訂正")
    assert read(db, pid, planned="1", filter="pending")["items"][0]["history"][0]["stale"]
    homecare_carryovers.mark(db, carry, None, {"action": "withdrawn"}, actor=actor)
    assert read(db, pid, planned="1")["count"] == 0
    with pytest.raises(ValueError, match="invalid_fields"):
        append(db, case, 2, USE, carryover_id=carry, inquiry_version=4)


def test_review_date_is_independent_of_postponement_and_completion(db, case):
    actor, pid, _, _ = case
    fields = {"patient_id": pid, "kind": "pharmacy.home_visit", "staff_id": actor}
    origin = kit.visits.create(db, kit.REGISTRY, dict(fields, visit_date=DAY, status="done"), actor=actor)
    carry = homecare_carryovers.add(db, origin["visit_id"], {"body": "合成の確認"}, actor=actor)["carryover_id"]
    upcoming = kit.visits.create(db, kit.REGISTRY, dict(fields, visit_date="2026-12-11"), actor=actor)
    append(db, case, 0, dict(USE, result="unknown", review_on="2026-12-11"), carryover_id=carry)
    assert not read(db, pid, filter="undated")["items"]
    assert not pharmacy_outcomes.pending_reviews(db, set())
    due, = pharmacy_outcomes.pending_reviews(db, {pid})
    assert due["patient_id"] == pid and due["review_on"] == "2026-12-11"
    assert pharmacy_outcomes.pending_reviews(db, None) == [due]
    kit.visits.update(db, kit.REGISTRY, upcoming["visit_id"], {"visit_date": "2026-12-22"},
                      expected_version=upcoming["version"], actor=actor)
    for _ in range(2):
        row, = read(db, pid, planned="1", carryovers=str(carry), filter="pending")["items"]
        event, = row["history"]
        assert (event["result"], event["review_on"], event["observed_at"]) == ("unknown", "2026-12-11", USE["observed_at"])
    assert not db.execute("SELECT 1 FROM visit_carryover_marks WHERE carryover_id=?", (carry,)).fetchone()
    append(db, case, 1, dict(REVIEW, review_on="2026-12-29"))
    assert not pharmacy_outcomes.pending_reviews(db, {pid})
    rows = read(db, pid, planned="1")["items"][0]["history"]
    assert [r["review_on"] for r in rows] == ["2026-12-11", "2026-12-29"]
    assert rows[-1]["observed_at"] == REVIEW["observed_at"] and not rows[-1]["carryover_id"]


def test_previsit_includes_dated_proposals_without_widening_the_handover_scope(db, case):
    actor, pid, rid, ident = case
    visit = kit.visits.create(db, kit.REGISTRY, dict(patient_id=pid, kind="pharmacy.home_visit", visit_date=DAY),
                              actor=actor)
    carry = homecare_carryovers.add(db, visit["visit_id"], {"body": "合成の確認"}, actor=actor)["carryover_id"]
    first = append(db, case, 0, dict(USE, review_on="2026-12-11"))
    linked, both, neither = (proposal(db, actor, pid, rid) for _ in range(3))
    append(db, (actor, pid, rid, linked), 0, USE, carryover_id=carry)
    append(db, (actor, pid, rid, both), 0, dict(USE, review_on="2026-12-23"), carryover_id=carry)
    append(db, (actor, pid, rid, neither), 0, USE)

    def check(expected, plans, **params):
        before = db.total_changes
        data = read(db, pid, **params)
        assert db.total_changes == before
        assert [item["inquiry_id"] for item in data["items"]] == expected
        assert data["count"] == len(expected)
        assert [item["carryover_id"] for item in data["plans"]] == plans

    check([both, linked], [carry], planned="1")
    check([both, ident], [], planned="previsit")
    check([both, ident], [], planned="previsit", carryovers=str(carry + 1))
    check([both, linked, ident], [carry], planned="previsit", carryovers=str(carry))
    check([linked], [carry], planned="previsit", carryovers=str(carry), filter="undated")
    append(db, case, 1, dict(USE, reason="合成の訂正"), supersedes=first["outcome_id"])
    check([both], [], planned="previsit")
    homecare_carryovers.mark(db, carry, None, {"action": "withdrawn"}, actor=actor)
    check([both], [], planned="previsit", carryovers=str(carry))
    post(db, actor, "inquiry.answer", id=both, expected_version=3, answered_at=DAY + "T12:00",
         answer="合成の訂正", answer_source="合成医", reason="合成の訂正")
    check([], [], planned="previsit")


def test_problem_links_require_the_same_proposal_version(db, case):
    actor, pid, _, ident = case
    problem = post(db, actor, "problem.create", patient_id=pid, values=dict(
        title="合成の課題", assessment="合成の評価", precision="unknown", assignee=actor))
    source = dict(kind="inquiry", source_id=ident, row_key=0, source_version="3")
    linked = post(db, actor, "problem.link", patient_id=pid, id=problem["problem_id"], expected_version=1,
                  source=source, relation="action")
    assert read(db, pid)["items"][0]["problems"] == [dict(linked, title="合成の課題")]
    original = pharmacy_api.read(db, "problem-sources", {"patient": pid, "kind": "inquiry", "source_id": ident},
                                 allowed={11})
    assert original["source"]["proposal_id"] == ident
    post(db, actor, "inquiry.answer", id=ident, expected_version=3, answered_at=DAY + "T12:00",
         answer="合成の訂正回答", answer_source="合成医", reason="合成の訂正")
    assert "problems" not in read(db, pid)["items"][0]


def test_filters_count_proposals_not_events_and_leave_unplanned_items_visible(db, case):
    actor, pid, rid, ident = case
    other = proposal(db, actor, pid, rid)
    withdrawn = proposal(db, actor, pid, rid)
    post(db, actor, "inquiry.withdraw", id=withdrawn, expected_version=3, reason="合成の取消")
    append(db, case, 0, USE)
    append(db, case, 1, REVIEW)
    append(db, case, 2, dict(REVIEW, observed_at="2026-12-11T01:00"))
    for selected, ids in [("pending", [other]), ("worse", [ident]), ("withdrawn", [withdrawn]),
                          ("unplanned", [other, ident]), ("answered", [other, ident]),
                          ("all", [withdrawn, other, ident])]:
        data = read(db, pid, filter=selected)
        assert data["count"] == len(ids)
        assert [p["inquiry_id"] for p in data["items"]] == ids
    assert read(db, pid, planned="1")["count"] == 0


def test_wrong_patient_permission_row_or_version_writes_nothing(db, case):
    actor, pid, rid, ident = case
    other = kit.patient(db, actor, name="合成 乙")["patient_id"]
    homecare_links.link(db, other, 12, actor=actor)
    clerk = kit.staff(db, actor)["staff_id"]
    with pytest.raises(ValueError, match="project_not_allowed"):
        read(db, other)
    with pytest.raises(ValueError, match="project_not_allowed"):
        append(db, case, 0, USE, patient=other)
    with pytest.raises(ValueError, match="pharmacist_required"):
        append(db, (clerk, pid, rid, ident), 0, USE)
    with pytest.raises(ValueError, match="version_conflict"):
        append(db, case, 0, USE, inquiry_version=2)
    foreign_rx = rx.create(db, {"patient_id": other, "issued_on": DAY, "lines": [line(days=7)]}, actor=actor)
    with pytest.raises(ValueError, match="invalid_fields"):
        post(db, actor, "outcome.record", id=ident, patient=pid, inquiry_version=3, target_version=1,
             reflection_version=None, expected_version=0, values=dict(USE, prescription_id=foreign_rx["prescription_id"]))
    for invalid in (dict(USE, review_on="2026-02-29"), dict(USE, position=3), dict(USE, informant=""), dict(REVIEW, value=""),
                    dict(USE, observed_at="2026-02-29", precision="day")):
        with pytest.raises(ValueError, match="invalid_fields"):
            append(db, case, 0, invalid)
    assert read(db, pid)["items"][0]["history"] == []


@pytest.mark.parametrize("step", ["intervention_outcomes", "intervention_review_date"])
def test_migration_failure_rolls_back_then_reopens_twice(tmp_path, step):
    core, pharmacy = kit.REGISTRY.modules
    path = tmp_path / "homecare.db"
    before = kit.through(pharmacy, step, tmp_path / "before", before=True)
    with closing(homecare_store.connect(path, [core, before])) as db:
        actor = kit.first_staff(db)["staff_id"]
        pid = kit.patient(db, actor)["patient_id"]
        ident = proposal(db, actor, pid, None)
        if step == "intervention_review_date":
            db.execute("""INSERT INTO pharmacy_intervention_outcomes
                (patient_id,inquiry_id,inquiry_version,drug_name,version,kind,result,observed_at,precision,
                 informant,evidence,item,value,unit,scale,reason,actor,created_at)
                VALUES (?,?,3,'合成薬A',1,'use','unknown','','unknown','本人','合成','','','','','',?,1)""",
                       (pid, ident, actor))
            db.commit()
    broken = kit.through(pharmacy, step, tmp_path / "broken")
    with max(broken.migrations.iterdir()).open("a", encoding="utf-8") as stream:
        stream.write("SELECT * FROM missing_synthetic_table;\n")
    with pytest.raises(sqlite3.OperationalError, match="missing_synthetic_table"):
        homecare_store.connect(path, [core, broken])
    with closing(homecare_store.connect_readonly(path)) as db:
        if step == "intervention_review_date":
            assert "review_on" not in db.execute("SELECT * FROM pharmacy_intervention_outcomes").fetchone().keys()
        else:
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='pharmacy_intervention_outcomes'").fetchone()
    for _ in range(2):
        with closing(homecare_store.connect(path, kit.REGISTRY.modules)) as db:
            row = pharmacy_api.read(db, "outcomes", {"patient": pid})["items"][0]
            assert row["inquiry_id"] == ident
            if step == "intervention_review_date":
                existing, = row["history"]
                assert existing["review_on"] == "" and existing["result"] == "unknown"
            else:
                assert row["history"] == []
            assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_regular_prescription_keeps_each_direct_use_until_its_own_review(db, case):
    actor, pid, _, _ = case
    first = append(db, case, 0, dict(USE, review_on="2026-12-11"))
    later = append(db, case, 1, dict(USE, observed_at="2026-12-11T11:00", review_on="2026-12-12"))
    append(db, case, 2, dict(REVIEW, use_id=first["outcome_id"]))
    append(db, case, 3, dict(REVIEW, observed_at="2026-12-11T12:00"))
    assert read(db, pid, filter="pending")["count"] == 1
    due, = pharmacy_outcomes.pending_reviews(db, {pid})
    assert due["outcome_id"] == later["outcome_id"] and due["review_on"] == "2026-12-12"
    page = homecare_api.read(db, "pharmacy/change-worklist", {"date": due["review_on"], "actor": actor},
                             registry=kit.REGISTRY, allowed={11},
                             actor_context={"staff_id": actor, "auth_method": "session", "resident": True})
    task, = page["items"]
    assert task["kind"] == "assessment" and task["id"] == later["outcome_id"] and task["direct_use"]
    append(db, case, 4, dict(REVIEW, observed_at="2026-12-11T13:00", use_id=later["outcome_id"]))
    assert not read(db, pid, filter="pending")["count"] and not pharmacy_outcomes.pending_reviews(db, {pid})


def test_confirmed_visit_record_anchored_interventions_and_rounds_stay_scoped(db, case):
    import homecare_visits
    import pharmacy_records_reports as records_reports

    actor, pid, _, _ = case
    other_pid = kit.patient(db, actor, name="合成 別患者")["patient_id"]
    with homecare_store.transaction(db):
        visit = homecare_visits.create_tx(db, kit.REGISTRY, {
            "patient_id": pid, "staff_id": actor, "visit_date": DAY,
            "kind": "pharmacy.home_visit", "start_time": "10:00", "status": "done",
        }, actor=actor)
        draft = records_reports.create_tx(db, {
            "patient_id": pid, "visit_id": visit["visit_id"],
            "patient_specific": "合成の初回確認", "guidance": "合成の指導",
        }, actor=actor)
    # 下書きの訪問記録には結べない
    rec_use = dict(kind="use", result="used", source_kind="direct", observed_at=DAY + "T10:30",
                   precision="minute", informant="本人", evidence="合成の直接確認",
                   drug_name="合成外用薬X", review_on="2026-12-15")
    with pytest.raises(ValueError, match="invalid_fields"):
        post(db, actor, "outcome.record", allowed={11}, patient=pid, record_id=draft["record_id"],
             record_version=draft["version"], expected_version=0, values=rec_use)
    with homecare_store.transaction(db):
        confirmed = records_reports.confirm_tx(db, kit.REGISTRY, draft["record_id"],
                                               expected_version=draft["version"], actor=actor)
    # 確定訪問記録に明示的に結ぶ実施確認と再評価
    use = post(db, actor, "outcome.record", allowed={11}, patient=pid, record_id=confirmed["record_id"],
               record_version=confirmed["version"], expected_version=0, values=rec_use)
    assert use["record_id"] == confirmed["record_id"] and use["record_version"] == confirmed["version"]
    listed = read(db, pid, source="record", filter="pending")
    assert listed["count"] == 1 and listed["items"][0]["record_id"] == confirmed["record_id"]
    assert listed["items"][0]["source_kind"] == "visit_record"
    # 別患者スコープでは拒否される
    with pytest.raises(ValueError, match="project_not_allowed"):
        post(db, actor, "outcome.record", allowed={11}, patient=other_pid, record_id=confirmed["record_id"],
             record_version=confirmed["version"], expected_version=1, values=rec_use)
    # 変更ワークリスト・pending_reviews に反映される
    due_rows = [r for r in pharmacy_outcomes.pending_reviews(db, {pid}) if r.get("record_id") == confirmed["record_id"]]
    assert len(due_rows) == 1 and due_rows[0]["review_on"] == "2026-12-15"
    # 再評価追記で pending から外れる
    rec_review = dict(kind="assessment", result="better", source_kind="direct", observed_at="2026-12-15T11:00",
                      precision="minute", informant="本人", evidence="合成の再評価",
                      drug_name="合成外用薬X", item="皮膚症状", value="軽減", use_id=use["outcome_id"])
    assessed = post(db, actor, "outcome.record", allowed={11}, patient=pid, record_id=confirmed["record_id"],
                    record_version=confirmed["version"], expected_version=1, values=rec_review)
    assert assessed["version"] == 2
    assert read(db, pid, source="record", filter="pending")["count"] == 0
    # append-only 保護
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        db.execute("DELETE FROM pharmacy_record_intervention_outcomes")
    # 訪問記録を訂正すると旧版に結んだ履歴は stale（要再確認）になる
    with homecare_store.transaction(db):
        records_reports.correct_tx(db, confirmed["record_id"],
                                   {"patient_specific": "合成の初回確認", "guidance": "合成の訂正指導"},
                                   reason="合成の訂正理由", expected_version=confirmed["version"], actor=actor)
    rechecked = read(db, pid, record=confirmed["record_id"])["items"][0]
    assert all(e["stale"] for e in rechecked["history"])
    with pytest.raises(ValueError, match="version_conflict"):
        post(db, actor, "outcome.record", allowed={11}, patient=pid, record_id=confirmed["record_id"],
             record_version=confirmed["version"], expected_version=2, values=rec_use)
