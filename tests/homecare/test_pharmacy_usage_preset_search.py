"""電子式の用法検索では事業所の番号を検索の手がかりに限定し、旧処方の内訳を持ち込まない。"""
from contextlib import closing

import pytest

from homecare_testkit import REGISTRY, connect, first_staff, patient
import homecare_visits
import pharmacy_api
import pharmacy_usage_master as master
import pharmacy_usage_presets as presets
from rx_testkit import historical


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-20")
    with closing(connect(tmp_path / "synthetic.db")) as ledger:
        yield ledger


def _read(db, **params):
    return pharmacy_api.read(db, "usage-candidates", params, registry=REGISTRY)


def test_master_search_uses_only_active_office_shortcuts_and_never_derives_a_code(db):
    actor = first_staff(db)["staff_id"]
    name = "合成の朝用法"
    rows = [presets.create(db, {"number": number, "text": name, "reading": reading}, actor=actor)
            for number, reading in ((503, "ごうせいえー"), (502, "ごうせいびー"), (501, "ごうせいしー"))]
    presets.remove(db, rows[-1]["preset_id"], expected_version=1, actor=actor)
    expected = [{"number": number, "text": name, "reading": reading}
                for number, reading in ((503, "ごうせいえー"), (502, "ごうせいびー"))]
    for query in ("朝用法", "ごうせい", "ゴウセイ"):
        result = _read(db, master="1", q=query)
        assert result == _read(db, q=query)
        assert result["items"] == expected and result["more"] == 0
        assert result["master"] == {"edition": master.EDITION, "items": master.search(query), "listed": False}
    assert _read(db, master="1", q="００５０２")["items"] == expected[1:]
    assert not _read(db, master="1", q="501")["items"]
    assert not _read(db, master="1", q="せいびー")["items"]


def test_exact_reading_blocks_free_text_even_across_forms(db):
    result = _read(db, master="1", q="１ニチ１カイ　テンガン", form="1")["master"]
    assert result["listed"] is True
    assert result["items"][0]["code"] == "2H71000000000000"
    assert _read(db, master="1", q="テンガン")["master"]["listed"] is False


def test_master_lookup_preserves_the_official_name_and_keeps_history_out(db, monkeypatch):
    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor)["patient_id"]
    historical(db, {"patient_id": pid, "issued_on": "2026-12-19",
                    "lines": [{"drug_name": "合成薬", "usage": "旧記録の自由記載", "per_day": 3}]}, actor=actor)
    params = {"patient_id": str(pid), "rp_index": "1"}

    def unexpected(*args, **kwargs):
        raise AssertionError("electronic search must not read previous lines or usage counts")

    monkeypatch.setattr(presets, "use_counts", unexpected)
    queries = []
    db.set_trace_callback(queries.append)
    try:
        for mode in ({}, {"master": "1"}):
            assert not _read(db, q="旧記録", **mode, **params)["items"]
            assert _read(db, q="", **mode, **params) == _read(db, q="")
            with pytest.raises(ValueError, match="project_not_allowed"):
                pharmacy_api.read(db, "usage-candidates", {**mode, **params}, registry=REGISTRY, allowed=set())
            scoped = pharmacy_api.read(db, "usage-candidates", mode, registry=REGISTRY, allowed=set())
            assert scoped == _read(db, q="")
    finally:
        db.set_trace_callback(None)
    assert queries and not any("pharmacy_prescription" in sql.lower() for sql in queries)
    result = _read(db, master="1", q="1011000400000000", **params)
    assert result["master"]["items"][0] == master.get("1011000400000000")
    assert result["items"] == []
    blank = _read(db, master="1", q="", **params)
    assert blank == _read(db, master="1") == _read(db, master="1", q="　")
    assert blank["master"] == {"edition": master.EDITION, "items": [], "listed": False}
    assert len(blank["items"]) == 20 and blank["more"] == 8
    assert all(set(item) == {"number", "text", "reading"} for item in blank["items"])


@pytest.mark.parametrize("mode", [{}, {"master": "1"}])
def test_query_limit_and_id_checks_are_identical_for_default_and_explicit_master(db, mode):
    assert _read(db, q="合" * 150, **mode)["items"] == []
    for params in ({"q": "合" * 151}, {"q": 1}, {"master": "0"}, {"patient_id": "0"},
                   {"exclude_id": "-1"}, {"rp_index": "x"}):
        with pytest.raises(ValueError, match="^bad_request$"):
            _read(db, **{**mode, **params})
    with pytest.raises(ValueError, match="^not_found$"):
        _read(db, **mode, patient_id="123", rp_index="1")


def test_hour_interval_goto_finds_the_official_master_entry():
    # The preset text "12時間ごと" must surface the official １２時間毎 entry as a candidate;
    # the user still picks it explicitly (no code is ever assigned by the search).
    hits = master.search("12時間ごと")
    assert "1022000000000000" in [hit["code"] for hit in hits]
    assert master.match_name("１日２回　１２時間毎　服用")["code"] == "1022000000000000"
    assert master.is_listed("１日２回　１２時間ごと　服用")
    # Whitespace inside the interval is noise and never hides the official entry,
    # in either the candidates or the listed check that guards free text.
    spaced = "1日2回 12時間 毎 服用"
    assert "1022000000000000" in [hit["code"] for hit in master.search(spaced)]
    assert master.is_listed(spaced)
