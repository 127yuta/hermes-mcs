"""Restricted round writes with synthetic linked and unlinked residents."""
import pytest

import homecare_api
import homecare_catalog
import homecare_links as links
import homecare_records as records
import homecare_store

REGISTRY = homecare_catalog.registry(["pharmacy"])
DAY = "2026-11-24"


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]

    def write(op, allowed=None, **body):
        return homecare_api.write(db, op, {**body, "actor": actor}, registry=REGISTRY, allowed=allowed,
                                  mcs_patients=list)

    facility = write("facility.create", values={"name": "合成施設"})["record"]["facility_id"]
    ids = []
    for project in (11, 12, 13, None):
        pid = records.create(db, "patient", {"name": f"合成 {len(ids)}", "phone": "0"},
                             actor=actor, registry=REGISTRY)["patient_id"]
        if project is not None:
            links.link(db, pid, project, actor=actor)
        write("residency.start", values={"facility_id": facility, "patient_id": pid, "started_on": "2026-01-01"})
        ids.append(pid)
    yield db, write, {"facility_id": facility, "round_date": DAY, "staff_id": actor, "kind": "pharmacy.home_visit"}, ids
    db.close()


def test_default_round_filters_after_full_roster_review(world):
    db, write, values, (inside, second, outside, unlinked) = world

    def review(allowed):
        return homecare_api.read(db, "round-candidates", {"date": DAY, "facility": str(values["facility_id"])},
                                 registry=REGISTRY, allowed=allowed, mcs_patients=list)

    old = review({11})
    assert [row["patient_id"] for row in old["items"]] == [inside]
    write("absence.start", values={"patient_id": outside, "kind": "hospital", "started_on": DAY})
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        write("round.create", {11}, values=values, expected_candidates=old["digest"])
    current = review({11})
    assert current["digest"] == review(None)["digest"]
    write("round.create", values={**values, "start_time": "09:00", "patient_ids": [inside, second, unlinked]})
    answer = write("round.create", {11}, values=values, expected_candidates=current["digest"])
    row = answer["record"]
    assert [v["patient_id"] for v in row["visits"]] == [inside]
    assert row["skipped"] == row["absent"] == []
    assert [w["patient_id"] for w in answer["warnings"] if w["code"] == "patient_has_visit"] == [inside]
    key = {"id": row["round_id"], "expected_version": row["version"]}
    added = write("round.add", {11, 12}, **key, values={"patient_id": second})["record"]
    assert added["added"]["patient_id"] == second
    done = write("round.complete", {11, 12}, id=row["round_id"], expected_version=added["version"])
    assert done["record"]["status"] == "done"


@pytest.mark.parametrize("index", [2, 3])
def test_explicit_and_partial_round_writes_refused(world, index):
    db, write, values, ids = world
    selected = {**values, "patient_ids": [ids[0], ids[index]]}
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        write("round.create", {11}, values=selected)
    row = write("round.create", {11}, values={**values, "patient_ids": [ids[0]]})["record"]
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        write("round.add", {11}, id=row["round_id"], expected_version=row["version"], values={"patient_id": ids[index]})
    mixed = write("round.create", values={**selected, "start_time": "10:00"})["record"]
    for op, fields in (("update", {"note": "変更"}), ("add", {"patient_id": ids[1]}), ("complete", {}), ("cancel", {})):
        with pytest.raises(ValueError, match="^project_not_allowed$"):
            write("round." + op, {11, 12}, id=mixed["round_id"], expected_version=mixed["version"], values=fields)
    assert db.execute("SELECT count(*) FROM visits").fetchone()[0] == 3
    assert db.execute("SELECT count(*) FROM visit_rounds WHERE version=1 AND status='planned'").fetchone()[0] == 2


@pytest.mark.parametrize("unlinked_project", [11, 12])
def test_replayed_round_checks_both_visits_and_skipped_residents(world, unlinked_project):
    db, write, values, ids = world
    write("absence.start", values={"patient_id": ids[1], "kind": "hospital", "started_on": DAY})
    request = {"values": values, "request_key": "synthetic-round-retry-0001"}
    answer = write("round.create", {11, 12}, **request)
    assert [v["patient_id"] for v in answer["record"]["visits"]] == [ids[0]]
    assert [v["patient_id"] for v in answer["record"]["skipped"]] == [ids[1]]
    assert write("round.create", {11, 12}, **request) == answer
    links.unlink(db, ids[unlinked_project - 11], unlinked_project, actor=values["staff_id"])
    with pytest.raises(ValueError, match="^project_not_allowed$"):
        write("round.create", {11, 12}, **request)
    assert db.execute("SELECT count(*) FROM visit_rounds").fetchone()[0] == 1
