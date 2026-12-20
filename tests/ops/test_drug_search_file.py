"""Search-only file contracts over a fictional bundle and dictionary; no network or live data."""
import hashlib
import json
import os

import pytest

import drug_catalog
import drug_search_file
import import_drug_master
import mcs_drug
from test_drug_catalog import _cfg, _products_document
from test_import_drug_master import _row
from test_mcs_drug_bundled import _bundle

LONG_KANA = "ﾐﾎﾝｼﾞｮｳﾅｶﾞｲｶﾅﾉｼﾅﾒｲﾃﾞ"   # 20 characters: the dictionary drops it


def _rows():
    plain = _row("900000501", "見本錠５ｍｇ", kana="ﾐﾎﾝｼﾞｮｳ")
    long = _row("900000502", "見本錠１０ｍｇ", kana=LONG_KANA)
    plain[31], long[31] = "AB12345F1001", "AB12345F2002"
    plain[16], long[16] = "0", "1"
    unknown = _row("900000503", "見本錠２０ｍｇ", kana="ﾐﾎﾝ")
    unknown[16] = "2"
    return [plain, long, unknown]


def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    monkeypatch.setattr(drug_search_file, "HOME", str(home))
    return home


def _dictionary(tmp_path, bundle=None):
    document = _products_document([("900000501", "見本錠5mg"), ("900000502", "見本錠10mg")])
    if bundle is not None:
        manifest = json.loads(next(bundle.glob("*/manifest.json")).read_bytes())
        document["dict_id"] = drug_search_file.dict_id(manifest["edition"], manifest["archive_sha256"])
    return _cfg(tmp_path, document)


def test_build_writes_a_private_file_atomically(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    report = drug_search_file.build(home=str(home), directory=_bundle(tmp_path, _rows()))
    target = drug_search_file.path(str(home))
    assert report["path"] == str(target) and report["rows"] == 3 and report["generic_known"] == 2
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in target.parent.iterdir()) == [drug_search_file.FILENAME]
    hints = drug_search_file.load(target)
    assert hints.rows["900000502"] == ("AB12345F2002", LONG_KANA, True, "0")
    assert hints.rows["900000501"][2] is False and hints.rows["900000503"][2] is None
    assert hints.dict_id == report["dict_id"]
    # a failed rewrite leaves the previous file whole and no staging file behind
    before = target.read_bytes()

    def refused(*args):
        raise OSError("synthetic replace failure")
    monkeypatch.setattr(os, "replace", refused)
    with pytest.raises(OSError):
        drug_search_file.build(home=str(home), directory=_bundle(tmp_path / "again", _rows()[:2]))
    assert target.read_bytes() == before
    assert sorted(p.name for p in target.parent.iterdir()) == [drug_search_file.FILENAME]


def test_hints_add_codes_kana_and_the_generic_mark_only_to_dictionary_products(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    bundle = _bundle(tmp_path, _rows())
    cfg = _dictionary(tmp_path, bundle)
    assert drug_catalog.search(cfg, "ナガイカナ") == []
    assert drug_catalog.search(cfg, "ab12345") == []
    drug_search_file.build(home=str(home), directory=bundle)
    assert [item["code"] for item in drug_catalog.search(cfg, "ナガイカナ")] == ["900000502"]
    assert [item["code"] for item in drug_catalog.search(cfg, "AB12345F2")] == ["900000502"]
    page = drug_catalog.search_page(cfg, "見本")
    assert {item["code"]: item["generic"] for item in page["items"]} == {
        "900000501": False, "900000502": True}
    # 900000503 is in the file but not in the dictionary: never a candidate
    assert drug_catalog.search(cfg, "20") == []


def test_another_edition_cannot_match_a_different_strength_by_kana_or_price_code(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    bundle = _bundle(tmp_path, _rows())
    cfg = _dictionary(tmp_path, bundle)
    drug_search_file.build(home=str(home), directory=bundle)
    assert drug_catalog.search(cfg, "AB12345F1")[0]["name"] == "見本錠5mg"
    target = drug_search_file.path(str(home))
    hints = json.loads(target.read_bytes())
    hints["edition"] = "20200101"
    hints["dict_id"] = drug_search_file.dict_id(hints["edition"], hints["source_sha256"])
    hints["rows"]["900000501"][:2] = ["OLD12345F001", "ミホン15mg"]
    target.write_bytes(json.dumps(hints).encode())
    for query in ("ミホン15mg", "OLD12345F001", "old123", "AB12345F1", "ナガイカナ"):
        assert drug_catalog.search(cfg, query) == []
        assert drug_catalog.search_page(cfg, query, preferred={}) == {"items": [], "more": 0}
    assert drug_catalog.search(cfg, "900000501")[0]["name"] == "見本錠5mg"
    assert drug_catalog.search_page(cfg, "見本 5")["items"][0]["generic"] is False


@pytest.mark.parametrize("damage", ["missing", "garbage", "shared", "foreign"])
def test_search_works_without_a_usable_or_current_file(tmp_path, monkeypatch, damage):
    home = _home(tmp_path, monkeypatch)
    cfg = _dictionary(tmp_path)
    target = drug_search_file.path(str(home))
    if damage != "missing":
        drug_search_file.build(home=str(home), directory=_bundle(tmp_path, _rows()))
    if damage == "garbage":
        target.write_bytes(b"{not json")
    elif damage == "shared":
        target.chmod(0o644)
    elif damage == "foreign":
        document = json.loads(target.read_bytes())
        document["edition"], document["source_sha256"] = "20200101", "0" * 64
        document["dict_id"] = drug_search_file.dict_id("20200101", "0" * 64)
        target.write_bytes(json.dumps(document).encode())
    items = drug_catalog.search_page(cfg, "見本 10")["items"]
    assert [item["code"] for item in items] == ["900000502"]
    # another edition still marks the products whose codes match; a broken file marks nothing
    assert items[0]["generic"] is (True if damage == "foreign" else None)
    expected = {"missing": "missing", "garbage": "invalid", "shared": "invalid", "foreign": "stale"}
    bundled_id = drug_search_file.dict_id(import_drug_master.EDITION, "f" * 64)
    assert drug_search_file.state(bundled_id, target)["state"] == expected[damage]


def test_the_dictionary_file_is_never_rewritten(tmp_path, monkeypatch):
    home = _home(tmp_path, monkeypatch)
    cfg = _dictionary(tmp_path)
    dictionary = cfg["drug_map"]["path"]
    before = open(dictionary, "rb").read()
    drug_search_file.build(home=str(home), directory=_bundle(tmp_path, _rows()))
    drug_catalog.search_page(cfg, "見本", preferred={"adopted": {"900000501"}})
    after = open(dictionary, "rb").read()
    assert after == before and hashlib.sha256(after).hexdigest() == cfg["drug_map"]["sha256"]
    assert not (home / "data" / "drug-map").exists()


def test_cli_builds_and_status_reports_the_search_file(tmp_path, monkeypatch, capsys):
    home = _home(tmp_path, monkeypatch)
    bundle = _bundle(tmp_path, _rows())
    monkeypatch.setattr(mcs_drug, "BUNDLE", bundle)
    monkeypatch.setattr(mcs_drug, "HOME", str(home))
    monkeypatch.setattr(mcs_drug, "load_config", lambda: {})
    assert mcs_drug.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["search_file"]["state"] == "missing"
    assert mcs_drug.main(["build-search", "--json"]) == 0
    built = json.loads(capsys.readouterr().out)
    assert built["rows"] == 3
    assert mcs_drug.main(["status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["search_file"]["state"] == "active"
    assert status["search_file"]["dict_id"] == status["bundled"]["dict_id"] == built["dict_id"]
    assert mcs_drug.main(["status"]) == 0
    assert "検索専用ファイル:" in capsys.readouterr().out
