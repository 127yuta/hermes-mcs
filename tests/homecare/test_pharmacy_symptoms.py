"""頓用の使用を指示や引用と混ぜない（#930）。投稿・提案・処方はすべて合成。"""
from types import SimpleNamespace

import pytest

import homecare_links
import homecare_store
import homecare_testkit as kit
import homecare_visits
import patient_symptom_sources
import pharmacy_api
import pharmacy_prescriptions
import pharmacy_records_reports
from rx_testkit import line

DAY, NEXT = "2026-12-26", "2026-12-27"


def _read(db, patient, start=DAY, end=NEXT, *, care=None, **params):
    return pharmacy_api.read(db, "symptoms", {"patient": patient, "from": start, "to": end, **params},
                             registry=kit.REGISTRY, allowed={11}, care_events=care)


@pytest.fixture
def events(db):
    actor, pid = kit.staff_and_patient(db)
    homecare_links.link(db, pid, 11, actor=actor)
    rx = pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on=DAY,
                                       lines=[line("合成頓用薬", form="2", times=5)]), actor=actor)
    rid = rx["prescription_id"]

    def post(op, **body):
        return pharmacy_api.write(db, op, body, actor=actor, staff_id=actor, registry=kit.REGISTRY)["record"]

    proposal = post("inquiry.save", values=dict(patient_id=pid, prescription_id=rid, kind="proposal",
                    category="other", target_drug="合成頓用薬", content="合成の提案", rationale="合成の根拠",
                    to_whom="合成医", channel="phone"))
    ident = proposal["inquiry_id"]
    post("inquiry.send", id=ident, expected_version=1, sent_at=DAY + "T18:00")

    def append(version, *, supersedes=None, **changes):
        defaults = dict(kind="use", result="used", source_kind="direct", observed_at=DAY + "T23:55",
                        precision="minute", informant="本人", evidence="合成の使用確認", prescription_id=rid, position=1)
        return post("outcome.record", id=ident, patient=pid, inquiry_version=2, target_version=rx["version"],
                    reflection_version=None, expected_version=version, supersedes=supersedes,
                    values=defaults | changes)["outcome_id"]
    return actor, pid, rid, append


def test_p01_p02_medicine_order_and_next_day_quotes_are_not_administrations(db, events):
    actor, pid, _, append = events
    assert _read(db, pid)["summary"] == {
        "confirmed": 0, "days": {}, "precision": {}, "reposted": 0, "review_needed": 0, "excluded": {"instruction": 1}}
    first = append(0)
    append(1, observed_at=NEXT + "T00:01", source_kind="quote", informant="家族", use_id=first)
    append(2, observed_at=NEXT + "T00:30", source_kind="quote", informant="合成看護師", use_id=first)
    append(3, observed_at=NEXT + "T01:10", result="unused")
    append(4, observed_at=NEXT + "T01:15", source_kind="reported")
    answer = _read(db, pid)
    unused, = [r for r in answer["items"] if r["excluded"] == "unused"]
    assert unused["line_kind"] == "prn" and unused["source_kind"] == "direct"
    assert answer["summary"] == {"confirmed": 1, "days": {DAY: 1}, "precision": {"minute": 1},
                                 "reposted": 2, "review_needed": 1,
                                 "excluded": {"instruction": 1, "quote": 2, "unused": 1, "reported": 1}}
    assert _read(db, pid, NEXT, NEXT)["summary"]["confirmed"] == 0
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, other, 12, actor=actor)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, other)
    with pytest.raises(ValueError, match="bad_request"):
        _read(db, pid, "2023-01-01", NEXT)


def test_p03_p04_reassessment_only_links_an_explicit_current_use(db, events):
    actor, pid, rid, append = events
    first = append(0)
    second = append(1, observed_at=NEXT + "T00:25")
    assessment = dict(kind="assessment", result="better", item="痛み", scale="NRS", value="0", observed_at=NEXT + "T00:40")
    append(2, **assessment)
    append(3, **(assessment | dict(value="1", scale="合成の別尺度", use_id=second)))
    observed = _read(db, pid)
    assert observed["summary"]["confirmed"] == 2
    review = [r for r in observed["items"] if r["kind"] == "assessment"]
    assert [(r["use_id"], r["value"]) for r in review] == [(None, "0"), (second, "1")]
    key = next(r["reference"] for r in observed["items"] if r.get("outcome_id") == first)
    assert _read(db, pid, detail=key)["text"] == "合成の使用確認"
    append(4, supersedes=first, observed_at=NEXT + "T00:01", reason="合成の使用時刻訂正")
    assert _read(db, pid)["summary"]["days"] == {NEXT: 2}
    with pytest.raises(homecare_store.Conflict):
        _read(db, pid, detail=key)
    append(5, supersedes=second, result="unused", reason="合成の使用撤回")
    revised = _read(db, pid)
    assert revised["summary"]["days"] == {NEXT: 1}
    assert not any(r["use_id"] for r in revised["items"] if r["kind"] == "assessment")
    pharmacy_prescriptions.void(db, rid, "duplicate", "", expected_version=1, actor=actor)
    assert _read(db, pid)["items"] == []
    assert not _read(db, pid)["summary"]["review_needed"]
    for day in (DAY, NEXT):
        daily = pharmacy_api.read(db, "life-timeline", dict(patient=pid, day=day), registry=kit.REGISTRY, allowed={11})
        assert not daily["unmatched"] and not any(row["uses"] or row["reports"] for row in daily["items"])
    prior = next(row["reference"] for row in revised["items"] if row["kind"] == "assessment")
    with pytest.raises(homecare_store.Conflict):
        _read(db, pid, detail=prior)
    proposal, = pharmacy_api.read(db, "outcomes", dict(patient=pid, filter="all"), allowed={11})["items"]
    assert proposal["cancelled"] and len(proposal["history"]) == 6
    assert all(event["stale"] for event in proposal["history"])


def test_repeated_prn_uses_stay_pending_until_each_has_an_explicit_assessment(db, events):
    _, pid, _, append = events

    def pending():
        data = pharmacy_api.read(db, "outcomes", {"patient": pid, "filter": "pending"}, allowed={11})
        assert data["count"] == len(data["items"])
        return data["count"]

    first = append(0)
    second = append(1, observed_at=NEXT + "T00:25")
    assessment = dict(kind="assessment", result="better", item="痛み", value="0", observed_at=NEXT + "T00:40")
    append(2, **assessment)
    assert pending() == 1  # No use was specified.
    append(3, **assessment, use_id=second)
    append(4, source_kind="quote", use_id=first, observed_at=NEXT + "T01:05")
    assert pending() == 1
    linked = append(5, **dict(assessment, use_id=first, result="uncertain", value=""))
    assert pending() == 0  # Evaluation was difficult, but it was recorded. A quote is not a third use.
    append(6, **assessment, supersedes=linked, reason="合成の対象訂正")
    assert pending() == 1
    append(7, result="unused", supersedes=first, reason="合成の使用撤回")
    assert pending() == 0
    assert _read(db, pid)["summary"]["confirmed"] == 1


def test_observation_and_post_coverage_are_independent_of_count(db):
    actor, pid = kit.staff_and_patient(db)
    homecare_links.link(db, pid, 11, actor=actor)
    visit = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=pid, staff_id=actor, kind="pharmacy.home_visit",
                                   visit_date=DAY, status="done"), actor=actor)
    with homecare_store.transaction(db):
        record = pharmacy_records_reports.create_tx(db, dict(visit_id=visit["visit_id"], patient_id=pid,
                condition_change="合成の観察", adherence="頓用薬を使った場合は連絡", patient_specific="合成"), actor=actor)
        pharmacy_records_reports.confirm_tx(db, kit.REGISTRY, record["record_id"],
                                            expected_version=record["version"], actor=actor)
    assert _read(db, pid)["coverage"]["state"] == "missing"

    def read_patient(patient, reader, **options):
        assert patient == pid and reader is patient_symptom_sources.reports
        return dict(state="partial", pending=1, attachments=2, as_of=None, items=[
            dict(kind="observation", day=NEXT, precision="day", observed_at=NEXT, recorded_at=1,
                 source="post", text="合成の観察", item="pain", excluded=None, binding="synthetic")])

    result = _read(db, pid, care=SimpleNamespace(patient_read=read_patient))
    assert result["summary"] == {
        "confirmed": 0, "days": {}, "precision": {}, "reposted": 0, "review_needed": 1, "excluded": {"mention": 1}}
    assert result["coverage"]["attachments"] == 2 and result["coverage"]["pending"] == 1
    assert all("binding" not in item for item in result["items"])
    assert [item["source"] for item in result["items"]] == ["record", "record", "post"]


def test_unpublished_observation_rechecks_its_text_and_records_ocr_gaps(monkeypatch):
    import sqlite3
    from contextlib import closing

    import patient_context_view

    stamp = 1798359000
    text = "合成の呼吸苦について記録"
    ev = dict(project_id=11, as_of=None, unanalysed_posts=[stamp], items=[dict(
        message_id=4, posted_at_ts=stamp, subject="patient", content_hash="fixture", quote=text, category="symptoms")])
    monkeypatch.setattr(patient_context_view, "evidence", lambda *a, **kw: ev)
    monkeypatch.setattr(patient_symptom_sources.mcs_queries, "attachment_ocr_coverage",
                        lambda *a, **kw: dict(mode="on", pending=2, clinical_pending=1, complete=False))
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE patients(project_id, fetch_state, history_floor, last_complete_fetch);
            CREATE TABLE messages(message_id, project_id, body_text, content_hash, body_state, posted_at_ts,
                                  sender_id, sender_name, sender_type, parent_id, profession, organization, posted_at);
            CREATE TABLE message_revisions(message_id, seq);
        """)
        db.execute("INSERT INTO patients VALUES (11,'complete',-1,?)", (stamp,))
        db.execute("INSERT INTO messages(message_id,project_id,body_text,content_hash,body_state,posted_at_ts)"
                   " VALUES (4,11,?,'fixture','full',?)", (text, stamp))
        assert not patient_context_view.state_items(db, ev)["rows"]
        view = SimpleNamespace(db=db)
        result = patient_symptom_sources.reports(view, (11,), cfg={}, start=DAY, end=NEXT)
        assert result["state"] == "partial" and result["pending"] == 1 and result["attachments"] == 3
        assert result["items"][0]["text"] == text and result["items"][0]["precision"] == "unknown"
        db.execute("UPDATE messages SET body_state='deleted'")
        assert not patient_symptom_sources.reports(view, (11,), cfg={}, start=DAY, end=NEXT)["items"]


def test_unknown_day_stays_on_recording_day_outside_confirmed_count(db, events):
    _, pid, _, append = events
    append(0, observed_at="", precision="unknown")
    recorded = db.execute("SELECT date(created_at,'unixepoch','+9 hours') FROM pharmacy_intervention_outcomes").fetchone()[0]
    data = _read(db, pid, recorded, recorded)
    assert data["summary"]["confirmed"] == 0 and data["summary"]["excluded"]["undated"] == 1
    assert not next(r for r in data["items"] if r["source"] == "outcome")["observed_at"]


def test_comparison_uses_only_visible_courses_even_without_proposal_outcomes(db, monkeypatch):
    import homecare_absences
    import pharmacy_symptoms

    actor, pid = kit.staff_and_patient(db)
    homecare_links.link(db, pid, 11, actor=actor)
    for day in ("2026-07-10", "2026-08-05"):
        pharmacy_prescriptions.create(db, dict(patient_id=pid, issued_on=day, institution="合成の処方元",
                                      lines=[line("合成の内服薬", days=14, started_on=day)]), actor=actor)
    homecare_absences.create(db, dict(patient_id=pid, kind="hospital", started_on="2026-08-03",
                                     ended_on="2026-08-05"), actor=actor)
    monkeypatch.setattr(pharmacy_symptoms, "table_exists", lambda db, name: False)
    data = _read(db, pid, "2026-08-01", "2026-08-07")
    assert not data["uses_available"] and not data["items"]
    plot = data["timeline"]
    assert len(plot["prescriptions"]) == 1
    assert plot["absences"][0]["kind"] == "hospital"
    assert plot["rows"][0]["gaps"][0]["to"] == "2026-08-04"
    assert plot["rows"][0]["items"][0]["start"] == "2026-08-05"
    assert not ({"visits", "inquiries", "causes"} & set(plot))


def test_two_routes_and_ambiguous_sources_never_merge_on_drug_name():
    import pharmacy_symptoms

    use = dict(kind="use", result="used", precision="day", day=DAY, source_kind="direct",
               use_id=None, line_kind="prn", drug_name="合成薬")
    rows = [use | detail for detail in (
        dict(route="経口"), dict(route="舌下"), dict(line_kind="regular"), dict(drug_name=""),
        dict(source_kind="unknown"), dict(precision="unknown"))]
    for row in rows:
        row["excluded"] = pharmacy_symptoms._exclude(row)
    assert pharmacy_symptoms._aggregate(rows) == {
        "confirmed": 2, "days": {DAY: 2}, "precision": {"day": 2}, "review_needed": 3, "reposted": 0,
        "excluded": {"not_prn": 1, "unidentified": 1, "unknown": 1, "undated": 1}}


def test_day_only_and_timed_uses_keep_separate_ids_and_reposts_need_a_source(db, events):
    from datetime import datetime

    from site_time import JST

    _, pid, _, append = events
    day_only = append(0, observed_at=DAY, precision="day")
    earlier = append(1, observed_at=DAY + "T16:00")
    late = append(2, observed_at=DAY + "T23:55")
    assessment = append(3, kind="assessment", result="better", item="痛み", value="0", scale="NRS",
                        observed_at=NEXT + "T00:10", use_id=late)
    quote = append(4, source_kind="quote", observed_at=NEXT + "T00:20", use_id=late)
    ambiguous = append(5, source_kind="quote", observed_at=NEXT + "T00:30")
    period = _read(db, pid)
    prior = _read(db, pid, DAY, DAY)
    next_day = _read(db, pid, NEXT, NEXT)
    assert period["summary"]["confirmed"] == prior["summary"]["confirmed"] == 3
    assert period["summary"]["precision"] == {"minute": 2, "day": 1}
    assert period["summary"]["days"] == {DAY: 3}
    assert next_day["summary"]["days"] == {} and next_day["summary"]["confirmed"] == 0
    assert period["summary"]["reposted"] == next_day["summary"]["reposted"] == 1
    assert period["summary"]["review_needed"] == next_day["summary"]["review_needed"] == 1
    rows = {r["outcome_id"]: r for r in period["items"] if r["source"] == "outcome"}
    assert rows[day_only]["observed_at"] == DAY and rows[day_only]["precision"] == "day"
    assert rows[earlier]["observed_at"] == DAY + "T16:00"
    assert rows[late]["observed_at"] == DAY + "T23:55"
    assert rows[ambiguous]["review_needed"] and not rows[ambiguous]["use_id"]
    assert not rows[quote]["review_needed"]
    for r in next_day["items"]:
        assert r["outcome_id"] in (assessment, quote, ambiguous)
        assert r["reference"] == rows[r["outcome_id"]]["reference"]
        assert r["drug_key"] == rows[late]["drug_key"]
        assert r["recorded_day"] == datetime.fromtimestamp(r["recorded_at"], JST).date().isoformat()
        if r["outcome_id"] in (assessment, quote):
            assert r["use_id"] == late and r["use_observed_at"] == rows[late]["observed_at"]
            assert r["use_precision"] == "minute" and r["use_version"] == rows[late]["version"]
    append(6, supersedes=late, result="unused", reason="合成の取消")
    latest = _read(db, pid, NEXT, NEXT)
    assert latest["summary"]["reposted"] == 0 and latest["summary"]["review_needed"] == 2
    assert all(r["use_id"] is None and r["use_observed_at"] is None and r["use_version"] is None for r in latest["items"])


def test_prescriber_correction_keeps_two_uses_apart_from_the_new_edition(db, events):
    import pharmacy_outcomes

    actor, patient, prescription, append = events
    first = append(0, observed_at=DAY + "T18:30")
    old = append(1)
    second = append(2, supersedes=old, observed_at=DAY + "T22:00", reason="合成の時刻訂正")

    def daily():
        return pharmacy_api.read(db, "life-timeline", dict(patient=patient, day=DAY),
                                 registry=kit.REGISTRY, allowed={11})

    before = _read(db, patient)
    assert before["summary"]["confirmed"] == len(daily()["items"][0]["uses"]) == 2
    prior = next(r["reference"] for r in before["items"] if r.get("outcome_id") == first)
    for version, changes in enumerate(({"prescriber": "合成の処方医"},
                                       {"lines": [line("合成別薬", form="2", times=2)], "prep_groups": [], "mixes": []}), 1):
        pharmacy_prescriptions.update(db, prescription, changes, expected_version=version, actor=actor)
        total = db.total_changes
        timeline, data = daily(), _read(db, patient)
        assert not timeline["items"][0]["uses"] and not data["summary"]["confirmed"]
        assert data["summary"]["review_needed"] == 2
        assert not pharmacy_outcomes.live_history(db, patient, DAY, NEXT)
        assert not pharmacy_outcomes.direct_uses(db, patient)
        detached = [e["record"] for e in timeline["unmatched"] if e["kind"] == "outcome"]
        assert [r["outcome_id"] for r in detached] == [first, second]
        assert all(r["stale"] and r["target_version"] == 1 and not r["line_kind"] for r in detached)
        review = [r for r in data["items"] if r["review_needed"]]
        assert [r["outcome_id"] for r in review] == [first, second]
        assert all(r["excluded"] == "stale" and r["drug_name"] == "合成頓用薬" and not r["drug_key"] for r in review)
        assert _read(db, patient, detail=review[0]["reference"])["text"] == "合成の使用確認"
        with pytest.raises(homecare_store.Conflict):
            _read(db, patient, detail=prior)
        assert db.total_changes == total
