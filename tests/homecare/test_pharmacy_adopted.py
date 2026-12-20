"""Adopted drugs (#1084 group 4): add, remove and re-adopt keep the row and audit each step; CSV import checks a digest.

Fully synthetic: a temporary ledger and a generated medicine dictionary, never a real master or patient.
"""
import hashlib
import json

import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
from homecare_records import InvalidFields
from homecare_store import Conflict
from medications_testkit import _source_document

REGISTRY = homecare_catalog.registry(["pharmacy"])
PRODUCTS = [("900000501", "見本錠J 5mg"), ("900000502", "見本錠J OD 5mg"), ("900000503", "見本錠R 5mg"),
            ("900000504", "見本錠R 10mg"), ("900000505", "見本軟膏L 0.1%")]


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


@pytest.fixture
def adopted():
    # Imported here so a missing module fails each test by name instead of the collection.
    import pharmacy_adopted
    return pharmacy_adopted


def _cfg(tmp_path, products=PRODUCTS, approved=True, name="catalog.json"):
    document = _source_document()
    if not approved:
        document["source"].pop("approved_by")
    document["entries"] = [{
        "id": f"mhlw:medicine:{code}", "kind": "product", "display": label, "aliases": [],
        "codes": {"medicine": code}, "forms": [],
        "source_codes": [{"medicine": code, "drug_price": None, "general_name": None}],
        "products": [{"medicine": code, "name": label, "unit": "錠", "form_code": "1"}]}
        for code, label in products]
    raw = json.dumps(document, ensure_ascii=False).encode()
    path = tmp_path / name
    path.write_bytes(raw)
    path.chmod(0o600)
    return {"drug_map": {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}}


def _people(db):
    admin = records.create(db, "staff", {"name": "合成 管理者", "qualifications": []},
                           actor=None, registry=REGISTRY)["staff_id"]

    def one(name, codes):
        return records.create(db, "staff", {"name": name, "qualifications": list(codes)},
                              actor=admin, registry=REGISTRY)["staff_id"]
    return {"admin": admin, "pharmacist": one("合成 薬剤師", ["pharmacy.pharmacist"]),
            "clerk": one("合成 事務", ["core.clerk"]), "other": one("合成 その他", ["core.other"]),
            "none": one("合成 資格なし", [])}


def _audits(db, kind):
    return [dict(row) for row in db.execute(
        "SELECT kind, entity_id, actor_staff_id FROM audit_events WHERE kind=? ORDER BY event_id", (kind,))]


def _rows(db):
    return [dict(row) for row in db.execute("SELECT * FROM pharmacy_adopted_drugs ORDER BY adopted_id")]


def test_admin_pharmacist_and_clerk_may_edit_but_other_and_unqualified_are_refused(db, adopted, tmp_path):
    import pharmacy_staff
    cfg, people = _cfg(tmp_path), _people(db)
    for who, (code, _) in zip(("admin", "pharmacist", "clerk"), PRODUCTS):
        pharmacy_staff.require_master_editor(db, people[who])
        assert adopted.add(db, cfg, code, actor=people[who])["drug_code"] == code
    for who in ("other", "none"):
        with pytest.raises(ValueError, match="not_qualified"):
            pharmacy_staff.require_master_editor(db, people[who])
        with pytest.raises(ValueError, match="not_qualified"):
            adopted.add(db, cfg, "900000505", actor=people[who])
        with pytest.raises(ValueError, match="not_qualified"):
            adopted.remove(db, 1, expected_version=1, actor=people[who])
        with pytest.raises(ValueError, match="not_qualified"):
            adopted.import_codes(db, cfg, ["900000505"], "0" * 64, actor=people[who])
    assert [row["drug_code"] for row in _rows(db)] == ["900000501", "900000502", "900000503"]
    assert len(_audits(db, "pharmacy.adopted-drug.add")) == 3


def test_add_remove_and_readopt_keep_one_row_and_audit_each_step(db, adopted, tmp_path):
    cfg, people = _cfg(tmp_path), _people(db)
    actor = people["clerk"]
    record = adopted.add(db, cfg, "900000501", actor=actor)
    assert record["name"] == "見本錠J 5mg" and record["code_system"] == "mhlw_medicine"
    assert record["removed_at"] is None and record["version"] == 1 and record["adopted_by"] == actor
    assert _audits(db, "pharmacy.adopted-drug.add") == [
        {"kind": "pharmacy.adopted-drug.add", "entity_id": record["adopted_id"], "actor_staff_id": actor}]
    # adding an adopted drug again changes nothing and leaves no second audit row
    assert adopted.add(db, cfg, "900000501", actor=actor)["version"] == 1
    assert len(_audits(db, "pharmacy.adopted-drug.add")) == 1
    removed = adopted.remove(db, record["adopted_id"], expected_version=1, actor=people["pharmacist"])
    assert removed["removed_at"] is not None and removed["removed_by"] == people["pharmacist"]
    assert removed["version"] == 2
    assert _audits(db, "pharmacy.adopted-drug.remove") == [
        {"kind": "pharmacy.adopted-drug.remove", "entity_id": record["adopted_id"],
         "actor_staff_id": people["pharmacist"]}]
    with pytest.raises(Conflict, match="version_conflict"):
        adopted.remove(db, record["adopted_id"], expected_version=1, actor=actor)
    assert len(_rows(db)) == 1, "removing keeps the row"
    again = adopted.add(db, cfg, "900000501", actor=people["admin"])
    assert again["adopted_id"] == record["adopted_id"] and again["removed_at"] is None
    assert again["removed_by"] is None and again["version"] == 3 and again["adopted_by"] == people["admin"]
    assert len(_rows(db)) == 1 and len(_audits(db, "pharmacy.adopted-drug.add")) == 2
    # a code the approved dictionary does not have is refused, and nothing is written
    for cfg_without, code in ((cfg, "999999999"), (_cfg(tmp_path, approved=False, name="other.json"), "900000502")):
        with pytest.raises(InvalidFields):
            adopted.add(db, cfg_without, code, actor=actor)
    assert len(_rows(db)) == 1


def test_single_adoption_checks_the_product_seen_in_search_and_in_the_removed_list(db, adopted, tmp_path, monkeypatch):
    import mcs_util
    cfg, people = _cfg(tmp_path), _people(db)
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    actor = people["clerk"]
    search = pharmacy_api.read(db, "drug-search", {"q": "900000501"}, registry=REGISTRY)
    product, = search["items"]
    code = product["code"]
    expected = {"sha256": search["catalog_sha256"], "name": product["name"], "unit": product["unit"]}

    def add(review):
        return pharmacy_api.write(db, "adopted-drug.add", {"code": code, "expected_product": review},
                                  actor=actor, registry=REGISTRY)["record"]

    for change in ({"unit": "管"}, {"name": "別の合成薬"}, {"sha256": "0" * 64}):
        with pytest.raises(Conflict):
            add({**expected, **change})
    with pytest.raises(InvalidFields):
        add(None)
    assert not _rows(db)
    original = add(expected)
    adopted.remove(db, original["adopted_id"], expected_version=1, actor=actor)
    cfg = _cfg(tmp_path, products=[(code, "合成の新しい品名")], name="newer.json")
    with pytest.raises(Conflict):
        add(expected)
    assert len(_audits(db, adopted.KIND_ADD)) == 1
    page = adopted.listing(db, cfg)
    row, = page["items"]
    assert row["removed_at"] and row["name"] == "合成の新しい品名"
    assert adopted.get(db, row["adopted_id"])["name"] == product["name"]
    current = {"sha256": page["catalog"]["sha256"], "name": row["name"], "unit": row["unit"]}
    active = cfg
    cfg = {}
    with pytest.raises(Conflict):
        add(current)
    cfg = active
    assert add(current)["name"] == row["name"]


def test_readoption_checks_removed_row_identity_and_version(db, adopted, tmp_path, monkeypatch):
    import mcs_util
    cfg, actor = _cfg(tmp_path), _people(db)["clerk"]
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    code = PRODUCTS[0][0]
    original = adopted.add(db, cfg, code, actor=actor)
    key = original["adopted_id"]
    adopted.remove(db, key, expected_version=1, actor=actor)

    def submit(**fields):
        return pharmacy_api.write(db, "adopted-drug.add", {"code": code, **fields}, actor=actor, registry=REGISTRY)["record"]

    for invalid in ({"id": key}, {"expected_version": 2}, {"id": True, "expected_version": 2},
                    {"id": key, "expected_version": True}, {"id": None, "expected_version": None}):
        with pytest.raises(InvalidFields):
            submit(**invalid)
    for changed in ({"id": key + 1, "expected_version": 2}, {"code": PRODUCTS[1][0], "id": key, "expected_version": 2}):
        with pytest.raises(Conflict, match="version_conflict"):
            submit(**changed)
    assert len(_rows(db)) == 1
    assert submit(id=key, expected_version=2)["version"] == 3
    with pytest.raises(Conflict, match="version_conflict"):
        submit(id=key, expected_version=3)
    removed = adopted.remove(db, key, expected_version=3, actor=actor)
    with pytest.raises(Conflict, match="version_conflict"):
        submit(id=key, expected_version=2)
    assert adopted.get(db, key) == removed
    assert len(_audits(db, adopted.KIND_ADD)) == 2
    assert submit(id=key, expected_version=4)["version"] == 5


def test_listing_shows_removed_rows_and_marks_a_drug_gone_from_the_master(db, adopted, tmp_path):
    cfg, people = _cfg(tmp_path), _people(db)
    actor = people["clerk"]
    kept = adopted.add(db, cfg, "900000501", actor=actor)
    gone = adopted.add(db, cfg, "900000505", actor=actor)
    adopted.remove(db, kept["adopted_id"], expected_version=1, actor=actor)
    newer = _cfg(tmp_path, products=PRODUCTS[:4], name="newer.json")
    listed = adopted.listing(db, newer)
    by_code = {row["drug_code"]: row for row in listed["items"]}
    assert set(by_code) == {"900000501", "900000505"}
    assert by_code["900000501"]["removed_at"] is not None and by_code["900000501"]["in_master"] is True
    assert by_code["900000501"]["unit"] == "錠" and by_code["900000505"]["unit"] is None
    assert by_code["900000505"]["in_master"] is False and by_code["900000505"]["name"] == "見本軟膏L 0.1%"
    assert by_code["900000505"]["adopted_by_name"] == "合成 事務" and by_code["900000505"]["version"] == gone["version"]
    assert listed["catalog"]["status"] == "active"
    # without an approved dictionary nothing is known to be gone, and the screen is told why
    unknown = adopted.listing(db, _cfg(tmp_path, approved=False, name="unapproved.json"))
    assert {row["in_master"] for row in unknown["items"]} == {None}
    assert {row["unit"] for row in unknown["items"]} == {None}
    assert unknown["catalog"]["status"] == "unapproved"


@pytest.mark.parametrize("prefix_count", [199, 200])
def test_csv_exact_names_are_not_cut_by_the_search_limit(adopted, tmp_path, prefix_count):
    products = [(str(900000000 + i), f"A{i}見本錠" if i < prefix_count else "見本錠") for i in range(201)]
    preview = adopted.preview(_cfg(tmp_path, products), ["見本錠", "見本 錠", "900000000", "", "未登録"])
    assert [row["line"] for row in preview["missing"]] == [5]
    if prefix_count == 199:
        assert preview["codes"] == ["900000000"]
        assert preview["ambiguous"][0]["matching_codes"] == ["900000199", "900000200"]
        assert [(row["line"], row["count"]) for row in preview["ambiguous"]] == [(1, 2), (2, 2)]
    else:
        assert preview["codes"] == ["900000200", "900000000"]
        assert [row["line"] for row in preview["resolved"]] == [1, 2, 3]


def test_csv_keeps_separate_numbers_in_product_names(adopted, tmp_path):
    products = [("900000511", "合成A1 5mg"), ("900000512", "合成A15mg")]
    preview = adopted.preview(_cfg(tmp_path, products), ["合成Ａ１　５ｍｇ", "合成A15mg", "合成A1・5mg"])
    assert [(row["line"], row["code"]) for row in preview["resolved"]] == [(1, "900000511"), (2, "900000512")]
    assert adopted.preview(_cfg(tmp_path, products[:1], name="single.json"), ["合成A15mg"])["codes"] == []


def test_csv_preview_resolves_codes_and_names_and_reports_the_rest_without_saving(db, adopted, tmp_path):
    cfg = _cfg(tmp_path)
    lines = ["900000501", "見本錠R", "見本錠Z 1mg", "", "見本軟膏L 0.1%", "900000501", "見本錠J 5mg"]
    preview = adopted.preview(cfg, lines)
    assert preview["status"] == "active"
    assert preview["codes"] == ["900000501", "900000505"], "resolved codes, once each, in file order"
    assert [row["unit"] for row in preview["resolved"]] == ["錠"] * 4
    assert [(row["line"], row["code"]) for row in preview["resolved"]] == [
        (1, "900000501"), (5, "900000505"), (6, "900000501"), (7, "900000501")]
    assert [(row["line"], row["text"]) for row in preview["ambiguous"]] == [(2, "見本錠R")]
    assert sorted(preview["ambiguous"][0]["candidates"]) == ["見本錠R 10mg", "見本錠R 5mg"]
    assert [(row["line"], row["text"]) for row in preview["missing"]] == [(3, "見本錠Z 1mg")]
    assert len(preview["digest"]) == 64 and preview["digest"] == adopted.preview(cfg, lines)["digest"]
    assert preview["digest"] != adopted.preview(_cfg(tmp_path, name="same.json", products=PRODUCTS + [
        ("900000506", "見本錠Q 10mg")]), lines)["digest"], "another dictionary gives another digest"
    assert _rows(db) == []


def test_csv_preview_adopts_only_an_exact_code_or_name_and_names_what_each_line_became(adopted, tmp_path, monkeypatch):
    import drug_catalog
    cfg, searched, search = _cfg(tmp_path), [], drug_catalog.search
    monkeypatch.setattr(drug_catalog, "search", lambda cfg, text, **kw: searched.append(text) or search(cfg, text, **kw))
    preview = adopted.preview(cfg, ["900000505", "見本軟膏", "見本錠J  od 5mg", "", "900000503"])
    # Codes and exact names are each resolved in bulk. Only partial names need a candidate search.
    assert searched == ["見本軟膏"]
    assert [(row["line"], row["code"], row["name"]) for row in preview["resolved"]] == [
        (1, "900000505", "見本軟膏L 0.1%"), (3, "900000502", "見本錠J OD 5mg"), (5, "900000503", "見本錠R 5mg")]
    # one product hit by only part of its name is a candidate to check, never adopted on its own
    assert [(row["line"], row["text"], row["candidates"], row["count"]) for row in preview["ambiguous"]] == [
        (2, "見本軟膏", ["見本軟膏L 0.1%"], 1)]
    assert preview["codes"] == ["900000505", "900000502", "900000503"] and preview["missing"] == []


def test_csv_import_checks_the_digest_and_writes_one_transaction_with_an_audit_per_drug(db, adopted, tmp_path):
    cfg, people = _cfg(tmp_path), _people(db)
    actor = people["pharmacist"]
    dictionary = open(cfg["drug_map"]["path"], "rb").read()
    preview = adopted.preview(cfg, ["900000501", "900000505"])
    # a list changed after the review, or a dictionary changed meanwhile, is refused as a whole
    with pytest.raises(Conflict, match="version_conflict"):
        adopted.import_codes(db, cfg, preview["codes"] + ["900000503"], preview["digest"], actor=actor)
    with pytest.raises(Conflict, match="version_conflict"):
        adopted.import_codes(db, _cfg(tmp_path, products=PRODUCTS + [("900000506", "見本錠Q 10mg")],
                                      name="changed.json"), preview["codes"], preview["digest"], actor=actor)
    assert _rows(db) == [] and _audits(db, "pharmacy.adopted-drug.add") == []
    result = adopted.import_codes(db, cfg, preview["codes"], preview["digest"], actor=actor)
    assert result == {"added": 2, "readopted": 0, "unchanged": 0}
    added = _audits(db, "pharmacy.adopted-drug.add")
    assert sorted(row["entity_id"] for row in added) == sorted(row["adopted_id"] for row in _rows(db))
    # one adopted, one removed: importing again keeps the first and adopts the second again
    first = next(row for row in _rows(db) if row["drug_code"] == "900000505")
    adopted.remove(db, first["adopted_id"], expected_version=first["version"], actor=actor)
    assert adopted.import_codes(db, cfg, preview["codes"], preview["digest"], actor=actor) == {
        "added": 0, "readopted": 1, "unchanged": 1}
    assert len(_rows(db)) == 2 and len(_audits(db, "pharmacy.adopted-drug.add")) == 3
    assert open(cfg["drug_map"]["path"], "rb").read() == dictionary, "the dictionary file is never written"


@pytest.mark.parametrize("lines", [["900000501"] * 501, ["見" * 101], "900000501", [1], None])
def test_csv_preview_refuses_more_than_500_rows_and_bad_shapes(adopted, tmp_path, lines):
    with pytest.raises(InvalidFields):
        adopted.preview(_cfg(tmp_path), lines)


def test_csv_import_refuses_more_than_500_codes(db, adopted, tmp_path):
    people = _people(db)
    with pytest.raises(InvalidFields):
        adopted.import_codes(db, _cfg(tmp_path), [f"9{n:08d}" for n in range(501)], "0" * 64,
                             actor=people["clerk"])


def test_routes_list_add_remove_preview_and_import_through_the_same_checks(db, tmp_path, monkeypatch):
    import mcs_util
    cfg, people = _cfg(tmp_path), _people(db)
    monkeypatch.setattr(mcs_util, "load_config", lambda: cfg)
    assert pharmacy_api.READS["adopted-drugs"]["actor"] == "none"
    for op in ("adopted-drug.add", "adopted-drug.remove", "adopted-drug.import"):
        assert pharmacy_api.WRITES[op]["actor"] == "required" and pharmacy_api.WRITES[op]["transactional"]
    assert pharmacy_api.WRITES["adopted-drug.preview"]["transactional"] is False
    assert pharmacy_api.WRITES["adopted-drug.preview"]["idempotent"] is True

    def write(op, body, actor=people["clerk"]):
        return pharmacy_api.write(db, op, body, actor=actor, registry=REGISTRY)
    record = write("adopted-drug.add", {"code": "900000501"})["record"]
    with pytest.raises(ValueError, match="not_qualified"):
        write("adopted-drug.add", {"code": "900000502"}, actor=people["other"])
    write("adopted-drug.remove", {"id": record["adopted_id"], "expected_version": 1})
    preview = write("adopted-drug.preview", {"lines": ["900000502", "見本錠R"]}, actor=None)
    assert preview["codes"] == ["900000502"] and len(preview["ambiguous"]) == 1
    imported = write("adopted-drug.import", {"codes": preview["codes"], "digest": preview["digest"]})
    assert imported["record"] == {"added": 1, "readopted": 0, "unchanged": 0}
    listed = pharmacy_api.read(db, "adopted-drugs", {}, registry=REGISTRY)
    assert sorted((row["drug_code"], row["removed_at"] is None) for row in listed["items"]) == [
        ("900000501", False), ("900000502", True)]
    assert listed["catalog"]["status"] == "active"
