"""Drug candidates for a prescription line (#1084 group 4): adopted first, then recently used, then the rest.

Fully synthetic: a temporary ledger and a generated medicine dictionary, never a real master or patient.
"""
import hashlib
import json
import time
from datetime import date, timedelta

import pytest

import homecare_catalog
import homecare_records as records
import homecare_store
import pharmacy_api
import pharmacy_recent
import pharmacy_prescriptions as prescriptions
from rx_testkit import historical
from medications_testkit import _source_document

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = date(2026, 12, 20)
# Thirty products every "見本 5" hits, named in code order, and two whose strength only contains a 5.
# A letter tag keeps the strength apart: folding drops spaces, so a digit tag would join the strength.
PRODUCTS = [(f"9000006{n:02d}", f"見本錠{chr(97 + n // 26)}{chr(97 + n % 26)} 5mg") for n in range(30)] + [
    ("900000650", "見本錠 2.5mg"), ("900000651", "見本錠 50mg"), ("900000652", "ミホン散 5%")]


def _code(n):
    return f"9000006{n:02d}"


@pytest.fixture
def db(tmp_path):
    connection = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield connection
    connection.close()


@pytest.fixture
def search():
    # Imported here so a missing module fails each test by name instead of the collection.
    import pharmacy_drug_search
    return pharmacy_drug_search


def _cfg(tmp_path, products=PRODUCTS, approved=True, unit="錠"):
    document = _source_document()
    if not approved:
        document["source"].pop("approved_by")
    document["entries"] = [{
        "id": f"mhlw:medicine:{code}", "kind": "product", "display": label, "aliases": [],
        "codes": {"medicine": code}, "forms": [],
        "source_codes": [{"medicine": code, "drug_price": None, "general_name": None}],
        "products": [{"medicine": code, "name": label, "unit": unit, "form_code": "1"}]}
        for code, label in products]
    raw = json.dumps(document, ensure_ascii=False).encode()
    path = tmp_path / "catalog.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    return {"drug_map": {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}}


def _ledger(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    patient = records.create(db, "patient", {"name": "合成 花子", "phone": "000"}, actor=actor,
                             registry=REGISTRY)["patient_id"]
    return actor, patient


def _adopt(db, actor, code, removed=False):
    now = time.time()
    db.execute("INSERT INTO pharmacy_adopted_drugs(code_system,drug_code,name,adopted_at,adopted_by,removed_at,"
               "removed_by,created_at,updated_at) VALUES('mhlw_medicine',?,?,?,?,?,?,?,?)",
               (code, "合成の採用薬", now, actor, now if removed else None, actor if removed else None, now, now))
    db.commit()


def _prescribe(db, actor, patient, codes, days_ago, system="mhlw_medicine"):
    lines = [{"drug_name": f"合成薬{code}", "code_system": system, "drug_code": code} for code in codes]
    return historical(db, {"patient_id": patient, "issued_on": (TODAY - timedelta(days=days_ago)).isoformat(),
                           "lines": lines}, actor=actor)


def _codes(result):
    return [item["code"] for item in result["items"]]


def test_prescription_search_matches_display_and_dictionary_units(db, search, tmp_path):
    code = "622007102"
    cfg = _cfg(tmp_path, [(code, "合成薬"), (_code(0), "合成薬")], unit="瓶")
    page = search.search(db, cfg, "合成薬 キット", today=TODAY, prescription=True)
    assert _codes(page) == [code]
    assert page["items"][0]["unit"] == "キット"
    item = page["items"][0]
    assert item["selection_digest"] == search.products.selection_digest(
        "mhlw_medicine", code, dict(item, unit="瓶"))
    assert "selection_digest" not in search.search(db, cfg, "合成薬", today=TODAY)["items"][0]
    assert not page["items"][0]["ambiguous"]
    assert set(_codes(search.search(db, cfg, "合成薬 瓶", today=TODAY, prescription=True))) == {code, _code(0)}
    assert not search.search(db, cfg, "合成薬 キット", today=TODAY)["items"]


def test_prescription_exclusions_apply_before_cut_but_not_to_adoption(db, search, tmp_path, monkeypatch):
    import pharmacy_rx_exclusions
    cfg = _cfg(tmp_path)
    actor, _patient = _ledger(db)
    _adopt(db, actor, _code(29))
    monkeypatch.setattr(pharmacy_rx_exclusions, "unavailable_codes", lambda: frozenset({_code(29), _code(0)}))
    monkeypatch.setattr(search, "config", lambda: cfg)
    raw = pharmacy_api.read(db, "drug-search", {"q": "見本 5"}, registry=REGISTRY)
    assert raw["more"] == 10 and _codes(raw)[:2] == [_code(29), _code(0)]
    page = pharmacy_api.read(db, "drug-search", {"q": "見本 5", "prescription": "1"}, registry=REGISTRY)
    assert _codes(page) == [_code(n) for n in range(1, 21)]
    assert page["more"] == 8


def test_adopted_then_recent_by_count_then_the_rest_and_adopted_stay_first_past_the_cut(db, search, tmp_path):
    cfg = _cfg(tmp_path)
    actor, patient = _ledger(db)
    _adopt(db, actor, _code(29))
    _adopt(db, actor, _code(28), removed=True)
    for _ in range(3):
        _prescribe(db, actor, patient, [_code(27)], days_ago=10)
    _prescribe(db, actor, patient, [_code(25), _code(25)], days_ago=89)
    _prescribe(db, actor, patient, [_code(26)], days_ago=90)              # today and the 89 days before are the 90 days
    _prescribe(db, actor, patient, [_code(26)], days_ago=91)              # outside the 90 days
    _prescribe(db, actor, patient, [_code(19)], days_ago=-1)              # still to come: not counted (#1149)
    _prescribe(db, actor, patient, [_code(23)], days_ago=5, system="demo")  # another code system
    voided = _prescribe(db, actor, patient, [_code(24)], days_ago=3)
    prescriptions.void(db, voided["prescription_id"], "entry_error", "合成", expected_version=voided["version"],
                       actor=actor)
    preferred = search.preferred(db, today=TODAY)
    assert preferred["adopted"] == frozenset({_code(29)}), "a removed adopted drug is not adopted"
    assert preferred["recent"] == {_code(27): 3, _code(25): 1}, "counted by prescription, effective ones only"
    result = search.search(db, cfg, "見本 5", today=TODAY)
    codes = _codes(result)
    assert codes[:3] == [_code(29), _code(27), _code(25)]
    assert len(codes) == 20 and result["more"] == 10, "2.5mg and 50mg never match the word 5"
    assert _code(28) not in codes, "a removed adopted drug falls back to the name order, past the cut"
    first, second = result["items"][:2]
    assert first["adopted"] is True and first["recent"] is False
    assert second["adopted"] is False and second["recent"] is True
    assert {"code", "code_system", "name", "generic_name", "unit", "form_code", "adopted", "recent",
            "generic"} <= set(first)
    assert result["status"] == "active"


def test_recent_covers_ninety_calendar_days_through_today(db, search):
    actor, patient = _ledger(db)
    for index, days in enumerate((-1, 0, 89, 90)):
        _prescribe(db, actor, patient, [_code(index)], days_ago=days)
    assert search.preferred(db, today=TODAY)["recent"] == {_code(1): 1, _code(2): 1}
    assert search.preferred(db, today=TODAY + timedelta(days=1))["recent"] == {_code(0): 1, _code(1): 1}


def test_recent_marks_and_preset_usage_follow_the_launch_even_after_reorder_or_unlink(db, search, tmp_path, monkeypatch):
    import homecare_links
    import homecare_visits
    import pharmacy_usage_presets

    actor, patient = _ledger(db)
    other = records.create(db, "patient", {"name": "合成 別室", "phone": "000"}, actor=actor,
                           registry=REGISTRY)["patient_id"]
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(search, "config", lambda: cfg)
    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY.isoformat())
    _adopt(db, actor, _code(3))
    usage = "合成 用法"
    pharmacy_usage_presets.create(db, {"number": 755, "text": usage, "reading": ""}, actor=actor)
    for pid, code in ((patient, _code(1)), (other, _code(2)), (other, _code(2))):
        line = {"drug_name": "合成薬", "code_system": "mhlw_medicine", "drug_code": code, "usage": usage}
        historical(db, {"patient_id": pid, "issued_on": TODAY.isoformat(), "lines": [line]}, actor=actor)

    def check(allowed, codes, count):
        found = pharmacy_api.read(db, "drug-search", {"q": "見本 5"}, registry=REGISTRY, allowed=allowed)
        assert found["items"][0]["adopted"]
        assert {row["code"] for row in found["items"] if row["recent"]} == codes
        listed = pharmacy_api.read(db, "usage-presets", {}, registry=REGISTRY, allowed=allowed)
        ids = [row["preset_id"] for row in listed["items"] if row["active"]]
        reordered = pharmacy_api.write(db, "usage-preset.reorder", {"ids": ids[::-1], "digest": listed["digest"]},
                                       actor=actor, registry=REGISTRY, allowed=allowed)["record"]
        for result in (listed, reordered):
            assert next(row["use_count"] for row in result["items"] if row["number"] == 755) == count

    check(None, {_code(1), _code(2)}, 3)
    check({11}, {_code(1)}, 1)
    check({12}, {_code(2)}, 2)
    check(set(), set(), 0)
    check(None, {_code(1), _code(2)}, 3)
    check({11}, {_code(1)}, 1)
    homecare_links.unlink(db, patient, 11, actor=actor)
    check({11}, set(), 0)


def test_unnamed_ledgers_do_not_share_recent_counts(db, search, monkeypatch):
    monkeypatch.setattr(pharmacy_recent, "_ledger_file", lambda connection: "")
    actor, patient = _ledger(db)
    assert search.preferred(db, today=TODAY)["recent"] == {}
    _prescribe(db, actor, patient, [_code(1)], days_ago=0)
    assert search.preferred(db, today=TODAY)["recent"] == {_code(1): 1}


def test_the_recent_set_is_kept_for_five_minutes_but_adoption_shows_at_once(db, search, tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    actor, patient = _ledger(db)
    clock = [1000.0]
    monkeypatch.setattr(pharmacy_recent, "_clock", lambda: clock[0])
    _prescribe(db, actor, patient, [_code(20)], days_ago=1)
    assert _codes(search.search(db, cfg, "見本 5", today=TODAY))[0] == _code(20)
    _adopt(db, actor, _code(21))
    _prescribe(db, actor, patient, [_code(22)], days_ago=1)
    _prescribe(db, actor, patient, [_code(22)], days_ago=1)
    codes = _codes(search.search(db, cfg, "見本 5", today=TODAY))
    assert codes[:2] == [_code(21), _code(20)], "adoption shows at once; the recent set is still the kept one"
    clock[0] += 301
    codes = _codes(search.search(db, cfg, "見本 5", today=TODAY))
    assert codes[:3] == [_code(21), _code(22), _code(20)], "after five minutes the recent set is read again"


@pytest.mark.parametrize("case", ["unconfigured", "unapproved"])
def test_no_approved_dictionary_gives_no_candidates_and_says_why(db, search, tmp_path, case):
    cfg = {} if case == "unconfigured" else _cfg(tmp_path, approved=False)
    assert search.search(db, cfg, "見本 5", today=TODAY) == {"status": case, "items": [], "more": 0}


@pytest.mark.parametrize("content", [None, b"{broken", b'{"schema": "mcs-drug-search/1", "rows": []}'])
def test_a_missing_or_broken_search_file_still_searches(db, search, tmp_path, monkeypatch, content):
    import drug_search_file
    where = tmp_path / "drug-search" / "drug-search.json"
    if content is not None:
        where.parent.mkdir(mode=0o700)
        where.write_bytes(content)
        where.chmod(0o600)
    monkeypatch.setattr(drug_search_file, "path", lambda home=None: where)
    result = search.search(db, _cfg(tmp_path), "見本 5", today=TODAY)
    assert len(result["items"]) == 20 and result["more"] == 10
    assert {item["generic"] for item in result["items"]} == {None}, "no generic mark without the file"


def test_the_route_answers_marks_and_more_and_folds_kana_and_width(db, tmp_path, monkeypatch):
    import mcs_util
    monkeypatch.setattr(mcs_util, "load_config", lambda: _cfg(tmp_path))
    assert pharmacy_api.READS["drug-search"]["actor"] == "none"
    result = pharmacy_api.read(db, "drug-search", {"q": "見本 5"}, registry=REGISTRY)
    assert len(result["items"]) == 20 and result["more"] == 10 and result["status"] == "active"
    for query in ("みほん ５", "ﾐﾎﾝ 5", "ミホン　５％"):
        found = pharmacy_api.read(db, "drug-search", {"q": query}, registry=REGISTRY)
        assert _codes(found) == ["900000652"], query
    for bad in ({}, {"q": "  "}, {"q": "見" * 101}):
        with pytest.raises(ValueError, match="bad_request"):
            pharmacy_api.read(db, "drug-search", bad, registry=REGISTRY)


def test_api_drugs_never_carries_ledger_marks(db, tmp_path, monkeypatch):
    import local_chat_view
    import mcs_util
    actor, _ = _ledger(db)
    _adopt(db, actor, _code(29))
    monkeypatch.setattr(mcs_util, "load_config", lambda: _cfg(tmp_path))
    answer = local_chat_view.drugs("見本 5")
    assert set(answer) == {"status", "items"}
    assert answer["items"] and all(set(item) == set(local_chat_view.DRUG_FIELDS) for item in answer["items"])
    assert _codes(answer)[0] == _code(0), "the name order: the adopted drug is not moved for api/drugs"


def test_summary_catalog_search_counts_the_candidates_beyond_the_cut(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import local_chat_view
    import notify_drug_views

    cfg = _cfg(tmp_path)
    monkeypatch.setattr(local_chat_view, "_settings", lambda: (cfg, None))
    monkeypatch.setattr(notify_drug_views, "drug_search_view", lambda *args: {"head": [], "empty": "切替中"})
    answer = local_chat_view.drug_search(SimpleNamespace(db=None), "見本 5")
    assert _codes(answer) == [_code(i) for i in range(20)]
    assert answer["more"] == 10
    assert all(set(item) == set(local_chat_view.DRUG_FIELDS) for item in answer["items"])


def test_hidden_duplicate_blocks_only_within_current_search(db, search, tmp_path):
    products = PRODUCTS[:19] + [("900000691", "見本錠zz 5mg"), ("900000692", "見本錠zz 5mg")]
    cfg = _cfg(tmp_path, products)
    page = search.search(db, cfg, "見本", today=TODAY)
    assert page["more"] == 1
    assert [item["code"] for item in page["items"] if item["ambiguous"]] == ["900000691"]
    narrowed = search.search(db, cfg, "900000691", today=TODAY)
    assert narrowed["items"][0]["ambiguous"] is False


def test_display_keys_keep_separate_numbers_but_fold_width(db, search, tmp_path):
    cfg = _cfg(tmp_path, [("900000691", "合成錠１　５mg"), ("900000692", "合成錠15mg"),
                          ("900000693", "合成錠1  5ｍｇ")])
    page = search.search(db, cfg, "合成錠", today=TODAY, prescription=True)
    assert {item["code"]: item["ambiguous"] for item in page["items"]} == {
        "900000691": True, "900000692": False, "900000693": True}


def test_candidates_and_status_share_one_dictionary_read(db, search, tmp_path, monkeypatch):
    import drug_catalog

    cfg = _cfg(tmp_path)
    snapshots = iter([drug_catalog._dictionary(cfg), (None, "invalid")])
    monkeypatch.setattr(drug_catalog, "_dictionary", lambda cfg: next(snapshots))
    page = search.search(db, cfg, "見本 5", today=TODAY)
    assert page["status"] == "active" and len(page["items"]) == 20
    assert page["catalog_sha256"] == cfg["drug_map"]["sha256"]
    assert search.search(db, cfg, "見本 5", today=TODAY) == {"status": "invalid", "items": [], "more": 0}
