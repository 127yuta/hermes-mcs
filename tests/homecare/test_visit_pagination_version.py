"""Patient visit pages share a revision across offsets and date filters."""
import contextlib

import homecare_api
import homecare_catalog
import homecare_records as records
import homecare_store
import homecare_visits as visits


def test_visit_pagination_version(tmp_path):
    registry = homecare_catalog.registry(["pharmacy"])
    with contextlib.closing(homecare_store.connect(tmp_path / "homecare.db", registry.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成職員", "qualifications": ["pharmacy.pharmacist"]},
                               actor=None, registry=registry)["staff_id"]
        patient, other = [records.create(db, "patient", {"name": name, "phone": "000-0000-0000"},
                                         actor=actor, registry=registry)["patient_id"] for name in ("合成甲", "合成乙")]
        day = "2026-06-16"

        def create(pid):
            return visits.create(db, registry, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                                "visit_date": day, "status": "planned"}, actor=actor)

        def page(**params):
            return homecare_api.read(db, "visits", {"patient": patient, **params}, registry=registry)

        first = create(patient)
        for _ in range(50):
            create(patient)
        initial = page(on=day)
        assert initial["more"]
        revision = initial["history_revision"]
        create(other)
        assert page(on=day, offset=50)["history_revision"] == revision
        visits.update(db, registry, first["visit_id"], {"visit_date": "2026-06-17"},
                      expected_version=first["version"], actor=actor)
        tail = page(on=day, offset=50)
        assert not tail["items"]
        assert tail["history_revision"] != revision
        create(patient)
        assert page(offset=50)["history_revision"] != tail["history_revision"]
