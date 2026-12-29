"""合成の薬の言及を照合し、根拠の版と人の判断を別々に検証する。"""
from contextlib import closing
from types import SimpleNamespace

import pytest

import drug_map
import drug_reconciliation
import drug_timeline
import homecare_api
import homecare_links
import homecare_precheck as check
import homecare_testkit as kit
import patient_post_matching as source
import pharmacy_matching as matching
import pharmacy_prescriptions as rx
from rx_testkit import line


def mention(**values):
    med = {"name": "合成薬Ａ錠5mg", "action": "stop", "status": "current", "workflow_status": "performed",
           "epistemic": "reported", "polarity": "affirmed", "subject": "patient", **values}
    return {"mention": med, "change": drug_timeline.change_details(med, med["subject"], None),
            "subject_bucket": med["subject"]}


@pytest.mark.parametrize("fields", [
    {"subject": "family"}, {"subject": "other"}, {"subject": "unknown"}, {"negated": True},
    {"polarity": "negated"}, {"status": "planned"}, {"status": "past"}, {"workflow_status": "ordered"},
    {"workflow_status": "cancelled"}, {"epistemic": "speculated"}, {"action": "cancelled"},
    {"name_state": "ambiguous"}, {"unverified": True},
])
def test_excludes_other_subjects_plans_withdrawals_and_past(fields):
    assert not source._observed(mention(**fields))


def test_current_valid_time_requires_verified_evidence():
    item = mention(status=None, valid_time="current", validation_status="verified")
    assert source._observed(item)
    item["mention"]["validation_status"] = "unverified"
    assert not source._observed(item)


def test_general_name_with_approved_product_code_and_distinct_strength():
    entry = drug_map.Entry("mhlw:general:GEN000000001", "general_name", "合成一般錠5mg",
                           source_codes=("690000001",))
    dictionary = drug_map.DrugMap("synthetic", "a" * 64, None, {drug_map.fold(entry.display): (entry,)})
    medicine = {"name": "合成薬Ａ錠5mg", "code_system": "mhlw_medicine", "drug_code": "690000001",
                "mark": "period", "start": "2026-01-01", "end": "2026-01-10", "route": "", "dose": "1錠"}
    refs = drug_reconciliation.medicine_references(dictionary, [medicine])
    matches = drug_reconciliation.compare_medicine(dictionary, entry.display, refs)
    assert matches[0]["match_basis"] == "single_identity_candidate"
    assert source._reason({"action": "start"}, matches, "2026-01-05") is None
    assert source._reason({"action": "stop"}, matches, "2026-01-05") == "stop"
    assert source._reason({"action": "stop"}, matches, "2026-01-15") == "period_unknown"
    assert source._reason({"action": "increase", "dose": "2錠"}, matches, "2026-01-05") == "dose"
    assert source._reason({"action": "start"}, [], "2026-01-05") == "not_listed"
    other = drug_reconciliation.compare_medicine(None, "合成薬Ａ錠10mg", refs)
    assert source._reason({"action": "change"}, other, "2026-01-05") == "surface"


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "matching.db")
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    changes = {"binding": "a" * 64, "artifact": 4}
    reads = []

    def read(selected, reader, **options):
        assert selected == patient
        reads.append(options)
        return {"state": "partial", "items": [{"project_id": 11, "post_id": 9, **changes,
                                              "name": "合成薬B", "reason": "not_listed", "matches": []}]}

    context = {"registry": kit.REGISTRY, "allowed": {11}, "care_events": SimpleNamespace(patient_read=read),
               "actor_context": {"staff_id": actor, "auth_method": "session", "resident": True}}

    def fetch():
        return homecare_api.read(db, "pharmacy/matching", {"patient": patient}, **context)

    def save(key, outcome="ledger"):
        return homecare_api.write(db, "pharmacy/matching.review",
                                  {"actor": actor, "patient_id": patient, "key": key, "outcome": outcome}, **context)

    yield db, actor, patient, changes, reads, fetch, save
    db.close()


def test_combines_current_periods_from_different_sources_without_overwriting_rx(world):
    db, actor, patient, changes, reads, fetch, save = world
    assert fetch()["state"] == "no_prescription"
    assert not reads
    def add(day, site, name, days):
        return rx.create(db, {"patient_id": patient, "issued_on": day, "institution": site,
                              "lines": [line(name, days=days)]}, actor=actor)["prescription_id"]
    add("2025-11-01", "合成医療機関 甲", "合成薬A", 5)
    add("2025-12-10", "合成医療機関 乙", "合成薬長期", 60)
    latest = add("2026-01-10", "合成医療機関 甲", "合成薬C", 7)
    before = rx.prescription(db, latest)
    item = fetch()["items"][0]
    assert reads[-1]["since_day"] == "2026-01-10"
    assert [row["name"] for row in reads[-1]["lines"]] == ["合成薬C", "合成薬長期"]
    assert db.execute("SELECT count(*) FROM suggestions").fetchone()[0] == 0
    save(item["key"], "changed")
    assert fetch()["items"][0]["decision"] == "changed"
    assert rx.prescription(db, latest) == before
    with pytest.raises(ValueError, match="version_conflict"):
        save(item["key"])
    add("2026-01-10", "合成医療機関 丙", "合成薬D", 7)
    assert fetch()["items"][0]["recheck"] == "prescription"
    changes["binding"] = "b" * 64
    fresh = fetch()["items"][0]
    assert fresh["decision"] is None and fresh["key"] != item["key"] and fresh["recheck"] == "source"
    changes["artifact"] += 1
    with pytest.raises(ValueError, match="version_conflict"):
        save(fresh["key"])
    key = fetch()["items"][0]["key"]
    add("2026-01-11", "合成医療機関 乙", "合成薬B", 9)
    with pytest.raises(ValueError, match="version_conflict"):
        save(key)
    assert db.execute("SELECT count(*) FROM suggestions").fetchone()[0] == 1


def test_ledger_link_and_launch_scope_are_checked_again(world):
    db, actor, patient, _, _, fetch, save = world
    rx.create(db, {"patient_id": patient, "issued_on": "2025-12-10", "lines": [line(days=7)]}, actor=actor)
    key = fetch()["items"][0]["key"]
    homecare_links.unlink(db, patient, 11, actor=actor)
    homecare_links.link(db, patient, 11, actor=actor)
    with pytest.raises(ValueError, match="version_conflict"):
        save(key)
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(db, "pharmacy/matching", {"patient": patient}, registry=kit.REGISTRY, allowed={22})
    assert matching._course(db, patient)[1][0]["mark"] == "period"


@pytest.mark.parametrize(("name", "days", "difference", "found"), [
    ("合成薬Ａ錠８ｍｇ", "", "surface", "８ｍｇ"),
    ("合成薬A錠", "2日分", "days", "2日分"),
    ("合成薬Ａ錠５ｍｇ", "７日分", None, None),
])
def test_shared_examples_with_document_precheck_without_sharing_decisions(name, days, difference, found):
    medicine = {"name": "合成薬A錠5mg", "mark": "period", "days": 7, "start": "2026-01-01", "end": "2026-01-07"}
    refs = drug_reconciliation.medicine_references(None, [medicine])
    matches = drug_reconciliation.compare_medicine(None, name, refs)
    assert source._reason({"action": "start", "days": days}, matches, "2026-01-02") == difference
    material = check.Material((check.Drug("合成薬A錠", ("5mg",), days=("7日",)),))
    document = check.compare([check.Text("memo", "メモ", name + days)], material)
    assert [i.found for i in document.issues] == ([found] if found else [])


def test_held_mention_can_only_be_reopened(world, monkeypatch):
    db, actor, patient, _, _, _, _ = world
    rx.create(db, {"patient_id": patient, "issued_on": "2026-01-01", "lines": [line(days=7)]}, actor=actor)
    earlier = {**mention(event_time="2025-01-01", action="start"), "source_artifact_id": 14,
               "message_id": 5, "posted_at_ts": 1767337200}
    view = SimpleNamespace(db=None)
    monkeypatch.setattr(drug_map, "active_dictionary", lambda *_: (None, "inactive"))
    monkeypatch.setattr(source, "source_bindings", lambda *args: ["a" * 64])
    monkeypatch.setattr(drug_timeline, "timeline", lambda *args, **kwargs: {
        "items": [earlier], "next_cursor": None, "coverage": {"history_complete": True}})

    def read(selected, reader, **options):
        assert selected == patient
        if reader is source.original:
            return {"project_id": 11, "message_id": options["item"]["post_id"]}
        return reader(view, (11,), cfg={}, **options)

    context = {"registry": kit.REGISTRY, "allowed": {11}, "care_events": SimpleNamespace(patient_read=read),
               "actor_context": {"staff_id": actor, "auth_method": "session", "resident": True}}
    result = homecare_api.read(db, "pharmacy/matching", {"patient": patient}, **context)
    assert result["items"] == []
    (held,) = result["held"]
    assert held["reason"] == "before_issued" and result["latest"]["issued_on"] == "2026-01-01"
    post = homecare_api.read(db, "pharmacy/matching", {"patient": patient, "key": held["key"]}, **context)
    assert post["original"]["message_id"] == 5
    with pytest.raises(ValueError, match="version_conflict"):
        homecare_api.write(db, "pharmacy/matching.review", {"actor": actor, "patient_id": patient,
                           "key": held["key"], "outcome": "ledger"}, **context)
    assert db.execute("SELECT count(*) FROM suggestions").fetchone()[0] == 0


def test_source_selection_and_unreadable_course_are_separate_from_mcs_candidates(world):
    import pharmacy_previsit

    db, actor, patient, _, _, fetch, save = world

    def add(day, institution, name):
        return rx.create(db, {"patient_id": patient, "issued_on": day, "institution": institution,
                              "lines": [line(name, days=7)]}, actor=actor)["prescription_id"]

    def diff():
        return pharmacy_previsit.sheet(db, patient, diff_only=True)["prescription_diff"]

    first = add("2026-01-01", "合成A院", "合成薬A錠5mg")
    middle = add("2026-01-08", "合成B院", "合成薬B錠5mg")
    missing = diff()
    assert missing["state"] == "no_same_source" and missing["items"] == []
    assert missing["unchosen"]["prescription_id"] == first
    latest = add("2026-01-15", "合成A院", "合成薬A錠5mg")
    unchanged = diff()
    assert unchanged["state"] == "no_change" and unchanged["items"] == []
    assert [row["prescription_id"] for row in unchanged["evidence"]] == [latest, first]
    assert all(row["prescription_id"] != middle for row in unchanged["evidence"])
    before = [tuple(r) for r in db.execute("SELECT * FROM pharmacy_prescription_lines ORDER BY prescription_id")]
    candidate, = fetch()["items"]
    assert candidate["reason"] == "not_listed"
    save(candidate["key"], "changed")
    assert [tuple(r) for r in db.execute("SELECT * FROM pharmacy_prescription_lines ORDER BY prescription_id")] == before
    assert diff() == unchanged
    db.execute("UPDATE pharmacy_prescription_lines SET direction=? WHERE prescription_id=?",
               ('{"form":"1","form_name":"","supplements":null}', latest))
    unreadable = diff()
    assert unreadable["state"] == "unreadable_direction" and unreadable["items"] == []
    _, lines = matching._course(db, patient)
    pair = drug_reconciliation.compare_medicine(None, "合成薬A錠5mg", drug_reconciliation.medicine_references(None, lines))
    assert source._reason({"action": "start"}, pair, "2026-01-16") == "unreadable_direction"


@pytest.mark.parametrize("action", ["start", "stop"])
def test_a_missing_strength_is_not_a_confirmed_match_or_a_different_strength(action):
    line = {"name": "合成薬A錠5mg", "mark": "period", "start": "2026-01-01", "end": "2026-01-07"}
    refs = drug_reconciliation.medicine_references(None, [line])
    pair = drug_reconciliation.compare_medicine(None, "合成薬A錠", refs)
    assert source._reason({"action": action}, pair, "2026-01-02") == "strength_unknown"


def test_unknown_date_does_not_select_the_course_on_the_posting_day(monkeypatch):
    medicine = dict(name="合成薬Ａ錠5mg", mark="period", route="", dose="", drug_code="",
                    start="2026-01-01", end="2026-01-07")
    earlier = dict(medicine, start="2025-12-01", end="2025-12-07")
    posts = [dict(mention(**args), message_id=mid, posted_at_ts=1767337200, source_artifact_id=mid + 50)
             for mid, args in enumerate([dict(action="stop"), dict(action="start", event_time="先週")], 1)]
    monkeypatch.setattr(drug_map, "active_dictionary", lambda *_: (None, "inactive"))
    monkeypatch.setattr(source, "source_bindings", lambda db, pairs: ["bound"] * len(pairs))
    monkeypatch.setattr(drug_timeline, "timeline", lambda *a, **kw: {
        "items": posts, "next_cursor": None, "coverage": {"history_complete": True}})
    data = source.mentions(SimpleNamespace(db=None), [11], cfg={}, since_day="2026-01-01", lines=[earlier, medicine])
    assert not data["items"]
    unknown, relative = data["held"]
    for item in (unknown, relative):
        assert item["reason"] == "time_unknown" and item["event_day"] is None
        assert item["matches"] == [earlier, medicine]


def _publish_mentions(store, patient, quotes, action):
    import semantic_testkit as sk

    visit = "訪問しました。"

    def answer(prompt):
        text = sk.wire_prompt_text(prompt)
        if "要約器" in text:
            return sk._summary_from_facts(text)
        facts = [dict(sk._med_fact(name, quote, action), epistemic="reported", valid_time="current",
                      event_time="2026-01-02", patient_context=dict(category="medication_management", text=quote,
                      details=[dict(key="drug_name", value=name, evidence=quote)])) for name, quote in quotes]
        facts.append(dict(statement=visit, kind="care_event", subject_role="patient", polarity="affirmed",
                          workflow_status="performed", epistemic="reported", importance="T1", evidence_quote=visit))
        return sk.facts_llm(facts, {"medication": "multiple", "care_event": "one"})(prompt)

    class WithVisit(sk._PassJev):
        def evaluate(self, state, questions, deadline):
            result = super().evaluate(state, questions, deadline)
            if "has_care_event" in result["answers"]:
                result["answers"]["has_care_event"]["choice"] = "present"
            return result

    body = "".join(text for _, text in quotes) + visit
    patient.messages = [sk._message(1, body=body, posted_at="2026-01-03T12:00:00+09:00")]
    store.save_patient(patient, notify={"source": "unread"}, semantic=True)
    assert sk._drain(store, llm=answer, jev=WithVisit())["done"] == 1
    return body


def test_route_review_uses_the_published_facts_own_quote_before_strength(tmp_path):
    import semantic_testkit as sk
    from test_drug_timeline import view_of

    first, second = "合成薬Ａ錠10mg", "合成薬Ｂ錠10mg"
    quotes = [(first, first + "の内服に変更。"), (second, second + "に変更。")]
    with closing(sk._ledger(tmp_path)) as store:
        _publish_mentions(store, sk._patient(store), quotes, "change")
        cfg, view = sk._canonical_cfg(), view_of(store)
        before = store.db.total_changes
        page = drug_timeline.timeline(view, 1, cfg=cfg)
        assert len(page["items"]) == 2
        assert all(item["change"]["implementation"] == "performed_report" and "route" not in item["mention"]
                   for item in page["items"])
        lines = [dict(name=name.replace("10mg", "5mg"), mark="period", route="", dose="", drug_code="",
                      start="2026-01-01", end="2026-01-07") for name, _ in quotes]
        data = source.mentions(view, [1], cfg=cfg, since_day="2026-01-01", lines=lines)
        assert [(r["name"], r["reason"]) for r in data["held"]] == [(first, "route_unknown")]
        assert [(r["name"], r["reason"]) for r in data["items"]] == [(second, "surface")]
        assert store.db.total_changes == before


def test_route_on_a_regular_extraction_does_not_establish_performance(tmp_path):
    import extract_validation
    from common_testkit import make_ledger
    from test_drug_timeline import current, view_of

    body = "本人はキラナを開始し服用しています。"
    med = dict(name="キラナ", evidence=body, route="oral", status="current", subject="patient", negated=False, action="start")
    with closing(make_ledger(tmp_path)) as store:
        store.ensure_patient(1)
        current(store, 1, extract_validation.validate({"meds": [med]}, body)["meds"])
        view = view_of(store)
        item, = drug_timeline.timeline(view, 1)["items"]
        assert item["mention"]["route"] == "oral" and item["change"]["implementation"] == "not_established"
        data = source.mentions(view, [1], cfg={}, since_day="2026-01-01", lines=[])
        assert data["items"] == data["held"] == []


def test_route_review_does_not_borrow_or_infer_an_administration():
    name = "合成薬Ａ注射液"
    fact = dict(name=name, validation_status="verified", name_state="grounded")
    for text in (name + "を変更。", name + "は内服ではありません。", name + "を変更、合成薬Ｂを内服。"):
        assert not source._route_mentioned(dict(fact, evidence_quotes=[text]))
    assert source._route_mentioned(dict(fact, evidence_quotes=[name + "を皮下注射。"]))
    assert not source._route_mentioned(dict(fact, evidence_quotes=[name + "を皮下注射。"], validation_status="unverified"))


def test_explicit_route_comparison_does_not_override_missing_prescription_route():
    med = dict(name="合成薬Ａ錠10mg", route="intravenous", action="start")
    for strength, route, expected in (("5mg", "", "route_unknown"), ("10mg", "", "route_unknown"),
                                      ("10mg", "intravenous", None), ("10mg", "intramuscular", "route")):
        medicine = dict(name="合成薬Ａ錠" + strength, route=route, dose="", mark="period",
                        start="2026-01-01", end="2026-01-07")
        refs = drug_reconciliation.medicine_references(None, [medicine])
        matches = drug_reconciliation.compare_medicine(None, med["name"], refs)
        assert source._reason(med, matches, "2026-01-02") == expected


def test_verified_started_course_reaches_review_without_turning_into_a_prescription(tmp_path):
    import ledger
    import mcs_view
    import semantic_testkit as sk

    first, second = "合成薬Ａ錠5mg", "合成薬Ｂ錠5mg"
    cfg = sk._canonical_cfg()
    with closing(sk._ledger(tmp_path)) as store, closing(kit.connect(tmp_path / "home.db")) as db:
        person = sk._patient(store)
        actor, patient = kit.staff_and_patient(db)
        homecare_links.link(db, patient, 1, actor=actor)
        lines = [dict(line(name, rp_no=i, days=7, single="1"), drug_code=f"69000000{i}")
                 for i, name in enumerate((first, second), 1)]
        ident = rx.create(db, dict(patient_id=patient, issued_on="2026-01-01", lines=lines), actor=actor)["prescription_id"]
        original = rx.prescription(db, ident)

        def read(selected, reader, **options):
            assert selected == patient
            return reader(view, [1], cfg=cfg, **options)

        context = dict(registry=kit.REGISTRY, allowed={1}, care_events=SimpleNamespace(patient_read=read),
                       actor_context=dict(auth_method="session", staff_id=actor, resident=True))

        def fetch(**params):
            return homecare_api.read(db, "pharmacy/matching", dict(patient=patient, **params), **context)

        def save(key):
            body = dict(actor=actor, patient_id=patient, key=key, outcome="ledger")
            homecare_api.write(db, "pharmacy/matching.review", body, **context)

        for i, (days, dose) in enumerate([("２日分", "2錠"), ("３日分", "1錠"), ("７日分", "1錠")]):
            quotes = [(first, first + "を" + days + "で開始しました。"), (second, second + "を1回" + dose + "で開始しました。")]
            text = _publish_mentions(store, person, quotes, "start")
            snapshot = ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / f"snapshot-{i}"))
            with closing(mcs_view.View(snapshot)) as view:
                page = drug_timeline.timeline(view, 1, cfg=cfg)
                assert len(page["items"]) == 2
                assert all(item["mention"]["validation_status"] == "verified" for item in page["items"])
                before = db.total_changes
                result = fetch()
                assert not result["held"] and before == db.total_changes
                if not i:
                    by_reason = {row["reason"]: row for row in result["items"]}
                    assert set(by_reason) == {"dose", "days"}
                    day, amount = by_reason["days"], by_reason["dose"]
                    assert (day["name"], day["days"], day["matches"][0]["days"]) == (first, "２日分", 7)
                    assert (amount["name"], amount["dose"], amount["matches"][0]["dose"]) == (second, "2錠", "1錠")
                    key = day["key"]
                    assert text in fetch(key=key)["original"]["body_text"]
                    context["allowed"] = {2}
                    with pytest.raises(ValueError, match="project_not_allowed"):
                        fetch(key=key)
                    with pytest.raises(ValueError, match="project_not_allowed"):
                        save(key)
                    context["allowed"] = {1}
                    save(key)
                    assert next(r for r in fetch()["items"] if r["key"] == key)["decision"] == "ledger"
                else:
                    with pytest.raises(ValueError, match="version_conflict"):
                        fetch(key=key)
                    with pytest.raises(ValueError, match="version_conflict"):
                        save(key)
                    if i == 1:
                        changed, = result["items"]
                        assert (changed["days"], changed["decision"], changed["recheck"]) == ("３日分", None, "source")
                    else:
                        assert result["items"] == []
                assert rx.prescription(db, ident) == original


@pytest.mark.parametrize("tail", [
    "を1日2錠で開始", "を2錠で開始", "は2日分残っています", "を2日分ではなく7日分で開始",
    "を7日分から2日分に変更", "を１回０錠で開始", "を2日分程度で開始",
])
def test_uncertain_amount_cannot_be_assumed_to_be_a_single_dose_or_prescribed_days(tail):
    name = "合成薬Ａ錠5mg"
    med = dict(name=name, action="start", validation_status="verified", name_state="grounded", evidence_quotes=[name + tail])
    line = dict(name=name, dose="1錠", days=7, mark="period", route="", start="2026-01-01", end="2026-01-07")
    matches = drug_reconciliation.compare_medicine(None, name, drug_reconciliation.medicine_references(None, [line]))
    found = source._course_mention(med)
    assert not found.get("dose") and not found.get("days")
    assert source._reason(found, matches, "2026-01-02") == "details_unknown"


def test_verified_quantity_stays_with_one_drug_and_does_not_override_an_existing_field():
    name = "合成薬Ａ錠5mg"
    fact = dict(name=name, action="start", validation_status="verified", name_state="grounded", quantity="３日分")
    other = name + "を開始。合成薬Ｂ錠5mgを３日分で開始。"
    own = name + "を１回２錠を３日分で開始。"
    for med in (dict(fact, evidence_quotes=[other]), dict(fact, evidence_quotes=[own], validation_status="unverified"),
                dict(fact, evidence_quotes=[own], dose="１錠"), dict(fact, evidence_quotes=[own], name_state="ambiguous")):
        assert source._course_mention(med) == med
    assert source._course_mention(dict(fact, evidence_quotes=[own, name + "を４日分で開始。"]))["course_unknown"]
    found = source._course_mention(dict(fact, evidence_quotes=[own]))
    assert (found["dose"], found["days"]) == ("２錠", "３日分")
