"""H01〜H06。交付日の一致だけで別紙を統合せず、受付や分納から服用期間を作らない。"""
import pytest

import homecare_links
from homecare_records import InvalidFields
from homecare_store import transaction
import homecare_testkit as kit
import homecare_visits as visits
import pharmacy_api as api
import pharmacy_directions as directions
import pharmacy_episodes as episodes
import pharmacy_expected as expected
import pharmacy_fill_basis as basis
import pharmacy_jahis_rx as paper
import pharmacy_paper_lifecycle as lifecycle
import pharmacy_prescriptions as rx
import pharmacy_read_matches as matching
import pharmacy_rx_products as products
import rx_origin_cases as origin
from rx_separate_testkit import create_separate
from rx_testkit import historical, line


def _raw(rows):
    return ("\r\n".join(rows) + "\r\n\x1a").encode("shift_jis")


def _paper_input(patient, mode="ordinary", days=14):
    (data, _), = origin.cases(_raw)["paper"].symbols
    rows = data.decode("shift_jis").split("\r\n")
    start = next(i for i, row in enumerate(rows) if row.startswith("82,"))
    rp = next(i for i, row in enumerate(rows) if row.startswith("101,"))
    head, rest = rows[:start], rows[rp+1:-1]
    extra = {"residual": ["62,2"], "refill": ["64,3"], "both": ["63,2,1", "64,3"], "split": ["63,2,1"], "notice": ["81,1,3,分割の備考"],
             "missing": ["63,2,1"], "invalid": ["63,2,3"]}.get(mode, [])
    amount = ["101,1,1,," + str(days)] + (["102,1,14," + str(days)] if mode in ("split", "both") else [])
    parsed = paper.parse_rx(_raw(head + extra + amount + rest))
    draft, = paper.build(parsed, parsed["patient"], origin.lookup({"690000011"}), {})["drafts"]
    fields = {k: draft["record"][k] for k in ("issued_on", "institution", "department", "prescriber", "lines")}
    return {**fields, "patient_id": patient, "paper_origin": lifecycle.extract_paper_origin(parsed)}


def _previous(db, patient, **kwargs):
    before = db.total_changes
    data = api.read(db, "prescriptions", {"patient": patient, "previous": "1"}, registry=kit.REGISTRY, **kwargs)
    assert before == db.total_changes
    return data["previous"]


def _register(db, actor, values):
    return rx.create(db, values, actor=actor, expected_digest=rx.draft(db, values)["digest"])


@pytest.mark.parametrize("mode,days,limit", [("residual", 28, None), ("split", 14, None),
                                            ("refill", 28, 3), ("both", 14, 3)])
def test_paper_scope_round_trip(db, monkeypatch, mode, days, limit):
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    actor, patient = kit.staff_and_patient(db)
    values = _paper_input(patient, mode, 28)
    saved = _register(db, actor, values)
    candidate, = _previous(db, patient)
    fill = candidate["fill_basis"]
    terms = fill["paper"]
    assert saved["lines"][0]["days"] == fill["doses"][0]["days"] == days
    assert fill["doses"][0]["daily_quantity"] == 2 and fill["doses"][0]["original"] == 1
    assert terms["refill_count"] == limit and terms["current_fill"] is None
    if mode == "residual":
        assert terms["procedure"] == "reduce_inform" and not fill["review"]
    if mode in ("split", "both"):
        assert terms["split"] == {"total": 2, "current": 1}
        assert terms["portions"] == [{"rp_no": 1, "current": 14, "total": 28, "unit": "日分", "positions": [1]}]
    assert fill["review"] == (mode != "residual")
    assert rx.draft(db, values)["matches"][0]["fill"] == terms
    assert _previous(db, patient) == [candidate]


def test_divided_note_and_invalid_number_never_become_days(db, monkeypatch):
    monkeypatch.setattr(products, "_lookup", origin.lookup)
    actor, patient = kit.staff_and_patient(db)
    values = _paper_input(patient, "notice", 28)
    terms = basis.paper_terms(values["paper_origin"])
    assert terms["kind"] == "split" and terms["split"] is None
    assert values["lines"][0]["days"] is None and terms["portions"][0]["current"] is None
    with pytest.raises(InvalidFields):
        _register(db, actor, values)
    for mode in ("invalid", "missing"):
        with pytest.raises(paper.JahisError):
            _paper_input(patient, mode, 28)
    assert _previous(db, patient) == []


def test_split_without_a_single_unit_does_not_guess_days_or_times():
    item = {"origin_position": 1, "rp_no": 1, "split_current": 7, "split_total": 14}
    for fields in ({}, {"days": 7, "times": 7}):
        terms = basis.paper_terms({"split": {"current": 1, "total": 2}, "lines": [{**item, **fields}]})
        assert terms["portions"][0]["unit"] is None and "registered" not in terms


def test_same_name_with_incomparable_codes_and_legacy_prn_days(db):
    current = {1: ("mhlw_medicine", "690000001", "合成同名薬")}
    assert basis._overlap(current, {2: ("yj", "1234567A1111", "合成同名薬")}) == ([], [1])
    for alternate in (("yj", "000000000000"), ("mhlw_medicine", "000000000"),
                      ("mhlw_medicine", "666660000"), ("unknown", "690000001"), (None, None)):
        peer = {2: (*alternate, "合成同名薬")}
        assert basis._overlap(current, peer) == ([], [1])
        assert basis._overlap(peer, current) == ([], [2])
        assert basis._overlap(peer, peer) == ([], [2])
        assert basis._overlap(peer, {1: (*alternate, "合成別薬")}) == ([], [])
    assert basis._overlap(current, {2: ("mhlw_medicine", "690000002", "合成同名薬")}) == ([], [])
    actor, patient = kit.staff_and_patient(db)
    values = {"patient_id": patient, "issued_on": "2026-01-01", "institution": "合成旧",
              "lines": [{"drug_name": "合成頓用", "days": 10, "line_kind": "prn"}]}
    historical(db, values, actor=actor)
    historical(db, values, actor=actor)
    previous, = _previous(db, patient)
    dose, = previous["fill_basis"]["doses"]
    assert dose["times"] == 10 and dose["days"] is None


@pytest.mark.parametrize("damaged_part", ["line", "group"])
def test_unreadable_legacy_course_is_removed_before_counting_other_sources(db, damaged_part):
    actor, patient = kit.staff_and_patient(db)
    values = {"patient_id": patient, "institution": "合成医院", "issued_on": "2026-12-01",
              "lines": [{"drug_name": "合成旧薬", "days": 7, "code_system": "mhlw_medicine", "drug_code": "690000001"}]}
    older = historical(db, values, actor=actor)["prescription_id"]
    good = historical(db, {**values, "institution": "合成別院", "issued_on": "2026-12-12"}, actor=actor)["prescription_id"]
    damaged = historical(db, {**values, "issued_on": "2026-12-12"}, actor=actor)["prescription_id"]
    with transaction(db):
        if damaged_part == "line":
            db.execute("UPDATE pharmacy_prescription_lines SET timings='[' WHERE prescription_id=? AND rp_no IS NULL",
                       (damaged,))
        else:
            db.execute("INSERT INTO pharmacy_prescription_prep_groups(prescription_id,group_no,kind,timings) "
                       "VALUES(?,1,'separate','[')", (damaged,))
            db.execute("INSERT INTO pharmacy_prescription_prep_members(prescription_id,group_no,position) "
                       "VALUES(?,1,1)", (damaged,))

    def read(expected):
        queries = []
        db.set_trace_callback(queries.append)
        try:
            data = api.read(db, "prescriptions", {"patient": patient, "id": good, "previous": "1"}, registry=kit.REGISTRY)
        finally:
            db.set_trace_callback(None)
        assert [item["prescription_id"] for item in data["items"]] == [good]
        assert data["previous_omitted"] == "latest"
        assert {row["prescription_id"] for row in data["previous"]} == expected
        assert all((row["rp_count"], row["drug_count"]) == (1, 1) for row in data["previous"])
        peer, = data["previous"][0]["fill_basis"]["same_day"]
        assert peer["prescription_id"] == damaged and peer["overlap"] == [1]
        return len(queries)

    single = read({good})
    # The prescription history normally requests the full page, without a selected prescription ID.
    before = db.total_changes
    page = api.read(db, "prescriptions", {"patient": patient, "previous": "1"}, registry=kit.REGISTRY)
    assert db.total_changes == before
    assert [row["prescription_id"] for row in page["items"]] == [damaged, good, older]
    broken, other, prior = page["items"]
    field = "lines.1.timings" if damaged_part == "line" else "prep_groups.1.timings"
    assert broken["unreadable_targets"] == [field]
    assert broken["lines"][0]["timings"] == (None if damaged_part == "line" else [])
    assert all("unreadable_targets" not in item for item in (other, prior))
    assert page["previous_omitted"] == "latest"
    assert [row["prescription_id"] for row in page["previous"]] == [good]
    others = {historical(db, {**values, "institution": f"合成別院{i}"}, actor=actor)["prescription_id"] for i in range(5)}
    assert read({good, *others}) == single


def test_history_copy_and_correction_recheck_every_drug_in_the_rp(db):
    actor, patient = kit.staff_and_patient(db)
    shared = {"usage": "１日１回朝食後　服用", "code": "1011000400000000", "per_day": 1,
              "days": 7, "timings": ["morning"]}
    values = {"patient_id": patient, "institution": "合成医院", "issued_on": "2026-12-12",
              "lines": [line("合成薬甲", **shared), line("合成薬乙", drug_code="690000002", **shared)]}
    saved = rx.create(db, values, actor=actor)
    key = saved["prescription_id"]
    edit = {"lines": saved["lines"], "prep_groups": [], "mixes": []}
    copy = {**values, **edit, "issued_on": "2026-12-31", "copied_from": key}
    checks = {"expected_source_version": saved["version"]}
    shown = rx.draft(db, copy, **checks)
    reviewed = rx.draft(db, edit, prescription_id=key, expected_version=saved["version"])
    assert matching.compare(db, patient, values)["matches"][0]["differences"]["usage"] == "same"
    for raw in ('["morning","BAD"]', '["morning","morning"]', '["morning",null]', '['):
        with transaction(db):
            db.execute("UPDATE pharmacy_prescription_lines SET timings=? WHERE prescription_id=? AND position=2",
                       (raw, key))
        before = db.total_changes
        page = api.read(db, "prescriptions", {"patient": patient, "previous": "1"}, registry=kit.REGISTRY)
        broken, = page["items"]
        assert page["previous"] == [] and page["previous_omitted"] == "latest"
        assert broken["unreadable_targets"] == ["lines.2.timings"]
        first, second = broken["lines"]
        assert first == saved["lines"][0] and second["drug_name"] == "合成薬乙"
        assert second["timings"] is None and second["unreadable_direction"] is True
        assert expected.line_timings(second) == []  # 読めなかった時点を標準用法から補わない。
        assert matching.compare(db, patient, values)["matches"][0]["differences"]["usage"] == "unknown"
        with pytest.raises(directions.UnreadableTimings):
            rx.draft(db, copy, **checks)
        with pytest.raises(directions.UnreadableTimings):
            rx.create(db, copy, actor=actor, expected_digest=shown["digest"], **checks)
        with pytest.raises(InvalidFields) as preview:
            rx.draft(db, edit, prescription_id=key, expected_version=saved["version"])
        with pytest.raises(InvalidFields) as update:
            rx.update(db, key, edit, actor=actor, expected_version=saved["version"], expected_digest=reviewed["digest"])
        assert preview.value.fields == update.value.fields == ["lines.2.timings"]
        assert db.total_changes == before
    # A separate institution's as-needed prescription legitimately has no dosing slots.
    as_needed = {**values, "institution": "合成別院", "lines": [line("合成頓服", form="2", times=4, timings=[])]}
    valid = rx.create(db, as_needed, actor=actor)
    candidate, = _previous(db, patient)
    assert candidate["prescription_id"] == valid["prescription_id"]
    draft = {**as_needed, "issued_on": "2026-12-31", "copied_from": valid["prescription_id"],
             "prep_groups": [], "mixes": []}
    copied = _register(db, actor, draft)
    assert copied["lines"][0]["timings"] == [] and copied["lines"][0]["times"] == 4


def test_same_day_products_require_usable_codes_and_normalize_unconfirmed_names(db, monkeypatch):
    monkeypatch.setattr(products.exclusions, "unavailable_codes", lambda: frozenset({"900000001"}))
    actor, patient = kit.staff_and_patient(db)
    for i, (a, b, uncertain, relation) in enumerate((
        (("mhlw_medicine", "900000001", "合成薬A"), ("mhlw_medicine", "900000001", "合成薬B"), [], "unknown"),
        (("mhlw_medicine", "690000001", "合成薬A５ｍｇ"), ("yj", "1234567A1111", "合成薬A5mg"), [1], "unknown"),
        (("mhlw_medicine", "690000001", "合成薬A"), ("yj", "1234567A1111", "合成薬B"), [], "unknown"),
        (("mhlw_medicine", "690000001", "合成薬A"), ("mhlw_medicine", "690000002", "合成薬B"), [], "different_products"),
    ), 1):
        for system, code, name in (a, b):
            values = {"patient_id": patient, "issued_on": f"2026-01-0{i}", "institution": "合成旧",
                      "lines": [{"drug_name": name, "code_system": system, "drug_code": code, "days": 7}]}
            historical(db, values, actor=actor)
        previous, = _previous(db, patient)
        peer, = previous["fill_basis"]["same_day"]
        assert (peer["overlap"], peer["uncertain"], peer["relation"]) == ([], uncertain, relation)
        matches = matching.compare(db, patient, values)["matches"]
        older, = [row for row in matches if row["id"] == peer["prescription_id"]]
        assert older["differences"]["drug"] == ("different" if relation == "different_products" else "unknown")


def test_zero_filled_codes_cannot_identify_another_departments_drug(db):
    actor, patient = kit.staff_and_patient(db)
    for department, name in (("内科", "合成同名薬"), ("外科", "合成同名薬"), ("眼科", "合成別薬")):
        historical(db, {"patient_id": patient, "institution": "合成旧", "department": department,
                        "issued_on": "2026-01-01", "lines": [{"drug_name": name, "code_system": "mhlw_medicine",
                                                             "drug_code": "000000000", "days": 7}]}, actor=actor)
    choices = {row["department"]: row for row in _previous(db, patient)}
    assert "fill_basis" not in choices["眼科"]
    peer, = choices["内科"]["fill_basis"]["same_day"]
    assert peer["prescription_id"] == choices["外科"]["prescription_id"]
    assert peer["relation"] == "unknown" and peer["uncertain"] == [1] and not peer["overlap"]


@pytest.mark.parametrize("left,right,candidate", [
    ("合成薬A錠５ｍｇ", "合成薬A錠5mg「甲１」", True),
    ("合成薬A錠５ｍｇ「甲１」", "合成薬A錠5mg「甲1」", True),
    ("合成薬A錠５ｍｇ「甲１」", "合成薬A錠5mg「甲2」", False),
    ("合成薬A錠１　５ｍｇ", "合成薬A錠15mg", False),
])
def test_other_departments_compare_strength_and_maker_in_both_directions(db, left, right, candidate):
    actor, patient = kit.staff_and_patient(db)
    for department, system, code, name in (("内科", "mhlw_medicine", "690000001", left),
                                           ("外科", "yj", "9990000F1001", right)):
        historical(db, {"patient_id": patient, "institution": "合成旧", "department": department,
                        "issued_on": "2026-01-01", "lines": [{"drug_name": name, "code_system": system,
                                                             "drug_code": code, "days": 7}]}, actor=actor)
    first, second = _previous(db, patient)
    for choice, other in ((first, second), (second, first)):
        if candidate:
            peer, = choice["fill_basis"]["same_day"]
            assert peer["prescription_id"] == other["prescription_id"] and not peer["same_source"]
            assert (peer["relation"], peer["overlap"], peer["uncertain"]) == ("unknown", [], [1])
        else:
            assert "fill_basis" not in choice


def test_source_scope_and_replacement_do_not_duplicate_a_course(db):
    actor, patient = kit.staff_and_patient(db)
    homecare_links.link(db, patient, 11, actor=actor)
    old = historical(db, {"patient_id": patient, "institution": "合成旧", "issued_on": "2026-01-01",
                          "lines": [{"drug_name": "合成薬旧", "days": 7}]}, actor=actor)
    values = {"patient_id": patient, "institution": "合成医院", "department": "合成内科", "issued_on": "2026-01-05",
              "lines": [line(days=28)]}
    first = rx.create(db, values, actor=actor)
    current = create_separate(db, {**values, "lines": [line(days=14),
                               line("合成薬B", 2, days=14, drug_code="690000002")]}, actor=actor)
    latest, legacy = _previous(db, patient, allowed={11})
    assert legacy["prescription_id"] == old["prescription_id"] and "fill_basis" not in legacy
    item = latest["fill_basis"]
    assert item["decision"] == "distinct" and item["same_day"][0]["overlap"] == [1]
    assert item["same_day"][0]["same_source"] and item["same_day"][0]["relation"] == "possible_duplicate"
    with pytest.raises(ValueError, match="project_not_allowed"):
        _previous(db, patient, allowed={12})
    other = kit.patient(db, actor)["patient_id"]
    rx.create(db, {**values, "patient_id": other}, actor=actor)
    assert _previous(db, patient) == [latest, legacy]
    rx.void(db, first["prescription_id"], "duplicate", "", superseded_by=current["prescription_id"],
            expected_version=first["version"], actor=actor)
    changed = _previous(db, patient)[0]["fill_basis"]
    assert changed["revision"] != item["revision"] and not changed["same_day"]
    assert changed["replaces"] == [{"prescription_id": first["prescription_id"], "version": 2}]
    rx.create(db, {**values, "department": "合成外科"}, actor=actor)
    other_dept = _previous(db, patient)[0]["fill_basis"]["same_day"]
    assert len(other_dept) == 1 and other_dept[0]["overlap"] == [1] and not other_dept[0]["same_source"]


def test_two_receipts_and_delivery_work_never_infer_another_fill(db):
    actor, patient = kit.staff_and_patient(db)
    record = rx.create(db, {"patient_id": patient, "issued_on": "2026-12-10",
                            "lines": [line(days=28)]}, actor=actor)
    ident = record["prescription_id"]
    seen = visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor,
                         "kind": "pharmacy.home_visit", "visit_date": "2026-12-27"}, actor=actor)
    episode = episodes.create_episode(db, {"visit_id": seen["visit_id"]}, actor=actor)["episode_id"]
    for channel in ("fax", "original"):
        receipt = api.write(db, "receipt.record", {"values": {"patient_id": patient, "channel": channel,
                            "received_at": "2026-12-10T09:00"}}, actor=actor)["record"]
        api.write(db, "receipt.link", {"id": receipt["receipt_id"], "expected_version": receipt["version"],
                                       "prescription": ident}, actor=actor)
    fresh = rx.prescription(db, ident)
    api.write(db, "dispensing.create", {"prescription": ident, "expected_version": fresh["version"],
              "episode_id": episode, "kind": "partial"}, actor=actor, registry=kit.REGISTRY)
    revisions = set()
    for phase in ("done", None, "cancelled"):
        work = episodes.create_work_item(db, {"episode_id": episode, "kind": "delivery", "title": "合成分納"}, actor=actor)
        if phase:
            episodes.transition_work_item(db, kit.REGISTRY, work["work_item_id"], phase, expected_version=work["version"],
                                          actor=actor, reason="合成取消" if phase == "cancelled" else "")
        choice, = _previous(db, patient)
        info = choice["fill_basis"]
        revisions.add(info["revision"])
        assert info["paper"] is None and info["doses"][0]["days"] == 28
        assert len(info["orders"]) == 1 and info["orders"][0]["kind"] == "partial"
        assert [r["channel"] for r in info["receipts"]] == ["fax", "original"]
    assert [r["status"] for r in info["delivery_work"]] == ["done", "open", "cancelled"]
    assert len(revisions) == 3 and not info["same_day"] and not info["review"]
    assert rx.prescription(db, ident) == fresh
    assert not db.execute("SELECT count(*) FROM pharmacy_residual_uses").fetchone()[0]
