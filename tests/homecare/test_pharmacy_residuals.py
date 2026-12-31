"""合成の残薬、訪問確認と完了証跡。"""
import pytest

import homecare_links
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_records_reports
import homecare_store


@pytest.fixture
def world(tmp_path):
    db = kit.connect(tmp_path / "ledger.db")
    pharmacist = kit.first_staff(db)["staff_id"]
    actor = kit.staff(db, pharmacist)["staff_id"]
    pid, other = [kit.patient(db, actor, name=n)["patient_id"] for n in ("合成 甲", "合成 乙")]
    homecare_links.link(db, pid, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": pid, "visit_date": "2026-12-10",
                                   "kind": "pharmacy.home_visit"}, actor=actor)["visit_id"]
    yield db, actor, pid, other, visit, pharmacist
    db.close()


def write(db, actor, op, row=None, allowed=None, **fields):
    if row:
        fields.update(item_key=row["item_key"], expected_version=row["version"])
    return pharmacy_api.write(db, "residual." + op, fields, actor=actor, allowed=allowed, registry=kit.REGISTRY)["record"]


def test_autosave_does_not_follow_a_visit_to_another_staff_member(world):
    db, actor, pid, _, visit, admin = world
    values = {"patient_id": pid, "visit_id": visit, "drug_name": "合成薬A", "quantity": 0, "unit": "錠"}
    row = write(db, actor, "save", values=values, expected_visit_version=1)
    replacement = kit.staff(db, admin, name="合成 交代", codes=("pharmacy.pharmacist",))["staff_id"]
    homecare_visits.update(db, kit.REGISTRY, visit, {"staff_id": replacement}, actor=actor, expected_version=1)
    for before in (None, row):
        for stale in (1, True, None):
            with pytest.raises(ValueError, match="version_conflict"):
                write(db, actor, "save", before, values=values | {"quantity": 4}, expected_visit_version=stale)
    saved, = pharmacy_api.read(db, "residuals", {"patient": pid, "visit": visit})["items"]
    assert (saved["quantity"], saved["version"]) == (0, 1)
    updated = write(db, replacement, "save", row, values={"quantity": 4}, expected_visit_version=2)
    assert updated["quantity"] == 4 and updated["version"] == 2


def test_explicit_none_zero_and_conflict(world):
    db, actor, pid, _, visit, _ = world
    ids = {"patient_id": pid, "visit_id": visit}

    def state():
        return pharmacy_api.read(db, "residuals", {"patient": pid, "visit": visit})["check"]

    assert state()["state"] == "unchecked"
    row = write(db, actor, "save", values={**ids, "drug_name": "合成薬A", "quantity": 0, "unit": "錠"})
    assert state()["state"] == "unchecked"
    write(db, actor, "check", values={**ids, "state": "none"}, expected_version=0)
    assert state()["state"] == "none"
    for count in (None, 7):
        with pytest.raises(ValueError, match="residual_conflict"):
            write(db, actor, "save", row, values={"quantity": count})
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, actor, "check", values={**ids, "state": "unchecked"}, expected_version=0)
    write(db, actor, "check", values={**ids, "state": "unchecked"}, expected_version=1)
    with homecare_store.transaction(db):
        draft = pharmacy_records_reports.create_tx(db, {**ids, "leftover_none": True, "guidance": "合成"}, actor=actor)
    with pytest.raises(ValueError, match="residual_conflict"):
        write(db, actor, "save", row, values={"quantity": 7})
    with homecare_store.transaction(db):
        pharmacy_records_reports.update_tx(db, draft["record_id"], {"leftover_none": False}, expected_version=1, actor=actor)
    saved = write(db, actor, "save", row, values={"quantity": 7})
    # A legacy conflict remains visible even though new writes cannot create it.
    with homecare_store.transaction(db):
        db.execute("UPDATE pharmacy_visit_records SET leftover_none=1 WHERE visit_id=?", (visit,))
    assert state()["state"] == "present" and state()["conflict"]
    with pytest.raises(ValueError, match="version_conflict"):
        write(db, actor, "save", row, values={"quantity": 6})
    with pytest.raises(ValueError, match="bad_transition"):
        write(db, actor, "check", values={**ids, "state": "none"}, expected_version=2)
    write(db, actor, "remove", saved, reason="合成の訂正")
    assert not pharmacy_api.read(db, "residuals", {"patient": pid})["items"]
    history = pharmacy_api.read(db, "residual.history", {"item_key": row["item_key"]})["items"]
    assert [r["quantity"] for r in history] == [7, 7, 0] and history[0]["removed"]


@pytest.mark.parametrize("count", [None, 7])
def test_none_cannot_override_an_uncounted_or_positive_item(world, count):
    db, actor, pid, _, visit, admin = world
    pharmacist = kit.staff(db, admin, name="合成 確認者", codes=("pharmacy.pharmacist",))["staff_id"]
    values = {"patient_id": pid, "visit_id": visit, "patient_specific": "合成の確認"}
    saved = write(db, actor, "save", values={"patient_id": pid, "visit_id": visit, "drug_name": "合成薬A",
                                              "quantity": count, "unit": "錠"})
    none = values | {"leftover_none": True}
    with pytest.raises(ValueError, match="residual_conflict"), homecare_store.transaction(db):
        pharmacy_records_reports.create_tx(db, none, actor=actor)
    with homecare_store.transaction(db):
        key = pharmacy_records_reports.create_tx(db, values, actor=actor)["record_id"]
    with pytest.raises(ValueError, match="residual_conflict"), homecare_store.transaction(db):
        pharmacy_records_reports.update_tx(db, key, none, expected_version=1, actor=actor)
    with homecare_store.transaction(db):
        db.execute("UPDATE pharmacy_visit_records SET leftover_none=1 WHERE record_id=?", (key,))
    with pytest.raises(ValueError, match="residual_conflict"), homecare_store.transaction(db):
        pharmacy_records_reports.confirm_tx(db, kit.REGISTRY, key, expected_version=1, actor=pharmacist)
    with homecare_store.transaction(db):
        pharmacy_records_reports.update_tx(db, key, values, expected_version=1, actor=actor)
        pharmacy_records_reports.confirm_tx(db, kit.REGISTRY, key, expected_version=2, actor=pharmacist)
    with pytest.raises(ValueError, match="residual_conflict"), homecare_store.transaction(db):
        pharmacy_records_reports.correct_tx(db, key, none, reason="合成の訂正", expected_version=3, actor=pharmacist)
    assert not pharmacy_records_reports.revisions(db, key)
    write(db, actor, "remove", saved, reason="合成の訂正")
    with homecare_store.transaction(db):
        fixed = pharmacy_records_reports.correct_tx(db, key, none, reason="合成の訂正", expected_version=3, actor=pharmacist)
    assert fixed["leftover_none"] and fixed["version"] == 4


@pytest.mark.parametrize("coded", [True, False])
def test_drug_identity_and_patient_scope(world, coded):
    db, actor, pid, other, visit, _ = world
    values = {"patient_id": pid, "visit_id": visit, "drug_name": "合成薬A"}
    if coded:
        values.update(code_system="synthetic", drug_code="S001")
    row = write(db, actor, "save", values=values)
    assert row["quantity"] is None and not row["reuse"]
    assert pharmacy_api.read(db, "residuals", {"patient": pid, "visit": visit})["check"]["state"] == "present"
    with pytest.raises(ValueError, match="bad_transition"):
        write(db, actor, "check", values={"patient_id": pid, "visit_id": visit, "state": "none"}, expected_version=0)
    with pytest.raises(ValueError, match="residual_duplicate"):
        write(db, actor, "save", values={**values, "drug_name": "合成別名" if coded else "合成薬A"})
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, actor, "save", values={**values, "patient_id": other})
    with pytest.raises(ValueError, match="project_not_allowed"):
        write(db, actor, "save", row, allowed={12}, values={"quantity": 2})
    with pytest.raises(ValueError, match="project_not_allowed"):
        pharmacy_api.read(db, "residual.history", {"item_key": row["item_key"]}, allowed={12})


@pytest.mark.parametrize("disposition", ["returned_to", "disposed", "kept_at_office"])
def test_take_back_requires_all_evidence(world, disposition):
    db, actor, pid, _, _, _ = world
    row = write(db, actor, "save", values={"patient_id": pid, "drug_name": "合成薬A", "quantity": 6, "unit": "錠"})
    values = {"taken_at": "2026-12-10T09:00", "taken_by": actor, "taken_quantity": 6,
              "disposition": disposition, "disposition_to": "合成先"}
    for missing in values:
        with pytest.raises(ValueError, match="invalid_fields"):
            write(db, actor, "take-back", row, values={k: v for k, v in values.items() if k != missing})
    with pytest.raises(ValueError, match="invalid_fields"):
        write(db, actor, "take-back", row, values={**values, "taken_quantity": 7})
    done = write(db, actor, "take-back", row, values=values)
    assert all(done[k] == v for k, v in values.items())
    with pytest.raises(ValueError, match="bad_transition"):
        write(db, actor, "take-back", done, values=values)


@pytest.mark.parametrize("size", [0, 1, 5, 6, 57])
def test_previsit_residual_pages_count_only_current_items_and_keep_the_legacy_list(world, size):
    db, actor, pid, other, _, _ = world
    rows = [write(db, actor, "save", values={"patient_id": pid, "drug_name": f"合成薬{i}", "quantity": i,
                                           "unit": "錠"})["item_key"] for i in range(size)]
    write(db, actor, "save", values={"patient_id": other, "drug_name": "合成薬0"})
    # Nothing on the newest raw history page is still at hand.
    for i in range(50 if size == 57 else 1):
        row = write(db, actor, "save", values={"patient_id": pid, "drug_name": f"合成持帰{i}", "quantity": 1, "unit": "錠"})
        write(db, actor, "take-back", row, values={"taken_at": "2026-12-10T10:00", "taken_by": actor,
             "taken_quantity": 1, "disposition": "returned_to", "disposition_to": "合成先"})

    def read(part="previsit", **extra):
        return pharmacy_api.read(db, "residuals", {"patient": pid, "part": part, **extra}, allowed={11})

    changes = db.total_changes
    first = read()
    assert len(first["items"]) == min(size, 5) and first["more"] == (size > 5)
    assert all(item["patient_id"] == pid and "uses" not in item for item in first["items"])
    total = read("previsit-count")
    assert total["total"] == size and "items" not in total
    keys = [item["item_key"] for item in first["items"]]
    page = first
    while page["more"]:
        page = read(before=str(keys[-1]))
        assert page["revision"] == first["revision"] == total["revision"]
        assert 0 < len(page["items"]) <= 50
        keys.extend(item["item_key"] for item in page["items"])
    assert keys == rows[::-1] and db.total_changes == changes
    legacy = pharmacy_api.read(db, "residuals", {"patient": pid})
    assert legacy["items"][0]["taken_at"] and "uses" in legacy["items"][0]
    for part in ("previsit", "previsit-count"):
        with pytest.raises(ValueError, match="project_not_allowed"):
            pharmacy_api.read(db, "residuals", {"patient": pid, "part": part}, allowed={12})
    for params in ({"before": 0}, {"before": True}, {"offset": 1}, {"id": 1}, {"part": "previsit-count", "before": 2}):
        with pytest.raises(ValueError, match="bad_request"):
            read(**params)


def test_previsit_residual_recount_by_date_code_and_name_and_page_changes(world):
    db, actor, pid, _, visit, _ = world
    early = homecare_visits.create(db, kit.REGISTRY, {"patient_id": pid, "visit_date": "2026-12-01",
                                    "kind": "pharmacy.home_visit"}, actor=actor)["visit_id"]

    def save(name, code="", day=visit):
        return write(db, actor, "save", values={"patient_id": pid, "visit_id": day, "drug_name": name,
                     "code_system": "synthetic" if code else "", "drug_code": code, "quantity": 1, "unit": "錠"})

    newer = save("合成薬A", "A")
    save("合成薬A", "B")  # Different codes, same name: neither count replaces the other.
    save("合成別名", "A", early)
    save("合成薬A", "", early)
    save("合成薬C")
    save("合成薬C", "C", early)
    save("合成薬D", "", early)

    def compare():
        legacy = pharmacy_api.read(db, "residuals", {"patient": pid})["items"]
        expected = [r["item_key"] for r in legacy if not (r["taken_at"] or r["recounted_on"] or r["visit_cancelled"])]
        items, before, revision = [], None, None
        while True:
            params = {"patient": pid, "part": "previsit"}
            if before is not None:
                params["before"] = before
            page = pharmacy_api.read(db, "residuals", params)
            revision = page["revision"] if revision is None else revision
            assert page["revision"] == revision
            items.extend(page["items"])
            if not page["more"]:
                break
            assert page["items"]
            before = page["items"][-1]["item_key"]
        assert [r["item_key"] for r in items] == expected
        assert all(r["quantity"] == 1 for r in items)
        count = pharmacy_api.read(db, "residuals", {"patient": pid, "part": "previsit-count"})
        assert count["total"] == len(expected) and count["revision"] == revision
        return count

    first = compare()
    assert first["total"] == 4
    write(db, actor, "save", newer, values={"note": "合成の訂正"})
    changed = compare()
    assert changed["revision"] != first["revision"] and changed["total"] == 4
    homecare_visits.update(db, kit.REGISTRY, visit, {"status": "cancelled"}, expected_version=1, actor=actor)
    assert compare()["revision"] != changed["revision"]
