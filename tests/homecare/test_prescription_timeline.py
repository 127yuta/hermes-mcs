"""処方の時系列と個別の比較結果が一致することを合成履歴で確かめる。"""
import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_copy as copying
import pharmacy_prescriptions as prescriptions
import pharmacy_sources as sources
from rx_separate_testkit import create_separate
from rx_testkit import line


def test_effective_timeline_matches_detail_across_page_boundary(tmp_path):
    registry = homecare_catalog.registry(["pharmacy"])
    db = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    try:
        actor = records.create(db, "staff", {"name": "合成", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=registry)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成", "phone": "000"},
                                 actor=actor, registry=registry)["patient_id"]

        def add(day, institution, kind="regular", *, copied_from=None, create=prescriptions.create):
            return create(db, {
                "copied_from": copied_from, "prep_groups": [], "mixes": [],
                "patient_id": patient, "issued_on": f"2026-11-{day:02}", "institution": institution,
                "prescription_kind": kind, "lines": [line(f"合成薬{day}", days=7)]}, actor=actor)

        assert prescriptions.effective_history(db, patient, 14) == (0, [])
        first = add(1, "合成A院")
        cancelled = add(2, "合成A院")
        prescriptions.void(db, cancelled["prescription_id"], "duplicate", "",
                           expected_version=cancelled["version"], actor=actor)
        second = add(3, "合成B院", copied_from=cancelled["prescription_id"])
        add(3, "合成B院", create=create_separate)
        add(4, "合成B院", "temporary")
        prior_c = add(5, "合成C院")
        add(6, "")
        for day in range(7, 16):
            add(day, "合成B院")
        sources.merge(db, second["source_id"], first["source_id"], "合成", expected_version=1, actor=actor)
        newest = add(16, "合成C院")
        prescriptions.void(db, newest["prescription_id"], "wrong_patient", "",
                           expected_version=newest["version"], actor=actor)
        queries = []
        db.set_trace_callback(queries.append)
        page = copying.timeline_events(db, patient)
        db.set_trace_callback(None)
        assert len(queries) <= 9
        assert page["total"] == 15 and page["truncated"]
        expected = prescriptions.effective_for_patient(db, patient, limit=14)
        assert len(page["items"]) == len(expected) == 14
        assert page["items"][-1]["previous"] == copying.reference(first)
        for item, rx in zip(page["items"], expected):
            selected = copying.select_comparison(db, rx)
            prior = selected["previous"]
            assert item["prescription_id"] == rx["prescription_id"]
            assert item["comparison_state"] == selected["state"]
            assert item["previous"] == copying.reference(prior)
            assert item["unchosen"] == selected["unchosen"]
            diff = copying.compare_course(prior, rx) if prior else []
            assert item["differences"] == diff[:8] and item["difference_count"] == len(diff)

        # Same-day ties use descending IDs. Both partners lie outside this page.
        current_b = add(17, "合成B院")
        current_c = add(17, "合成C院")
        queries.clear()
        db.set_trace_callback(queries.append)
        recent = copying.timeline_events(db, patient, limit=2)
        db.set_trace_callback(None)
        assert len(queries) <= 9
        assert recent["total"] == 17 and recent["truncated"]
        assert [(item["prescription_id"], item["previous"]) for item in recent["items"]] == [
            (current_c["prescription_id"], copying.reference(prior_c)),
            (current_b["prescription_id"], copying.reference(expected[0])),
        ]
    finally:
        db.close()
