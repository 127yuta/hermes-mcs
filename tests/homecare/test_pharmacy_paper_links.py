"""紙の訂正、手帳の照合と旧版で保存した対応を、合成台帳の公開経路で検証する。"""
import pytest

from homecare_records import InvalidFields
from homecare_store import Conflict
import pharmacy_dispensing as dispensing
import pharmacy_prescriptions as prescriptions
import test_pharmacy_combined_register as combined
from test_pharmacy_combined_register import world as world
import test_pharmacy_dispensing_api as api
from test_pharmacy_dispensing_lifecycle import _update_paper
import test_pharmacy_dispensing_sources as data
from test_pharmacy_work_instructions import _legacy_digest


def _pairs():
    return [{"source_position": i, "prescription_position": pos}
            for i, pos in enumerate((1, 1, 2, 3), 1)]


def _edit(rx, **values):
    return {"id": rx["prescription_id"], "expected_version": rx["version"], "values": values}


def _split_edit(rx):
    return _edit(rx, paper_origin={**rx["paper_origin"], "split": {"total": 3, "current": 2}})


def _save_edit(w, edit, preview):
    return combined._write(w, "prescription.update", {**edit, "expected_digest": preview["digest"]})["record"]


def test_old_split_edit_needs_a_new_review_without_rewriting_the_sealed_history(world, monkeypatch):
    w, db = world, world["db"]
    original = _update_paper(w, data._prescription(w), 1)
    key = combined._hold_book(w)
    with monkeypatch.context() as previous:
        previous.setattr(dispensing, "content_digest", _legacy_digest)
        data._link(w, key, original, _pairs())
        corrected = _update_paper(w, original, 2)
    saved = data._history(w, key)
    assert (saved["state"], saved["version"]) == ("linked", 2)
    before = db.total_changes
    item, = api._get(w)["items"]
    detail = api._get(w, id=str(key))["record"]
    assert item["state"] == detail["state"] == "stale"
    assert detail["versions"][0]["state"] == "linked" and detail["versions"][0]["pairs"] == _pairs()
    assert "has_linked_dispensing" not in combined._history(w)[0]
    assert not combined._history(w, corrected["prescription_id"])[0]["three_layer"]["dispensing_sources"]
    request = api._existing(w, item, action="link", prescription_id=corrected["prescription_id"],
                            prescription_version=corrected["version"])
    proposal = api._post(w, request)
    assert proposal["source"]["state"] == "stale" and proposal["digest"] is None and not proposal["pairs"]
    with pytest.raises(Conflict, match="version_conflict"):
        api._post(w, {**request, "prescription_version": original["version"], "pairs": _pairs()})
    fresh = _pairs()
    fresh[1]["prescription_position"] = 2
    submit = api._confirm(w, {**request, "pairs": fresh})
    assert db.total_changes == before and data._history(w, key) == saved
    linked = api._save(w, submit)
    assert linked["version"] == 3 and linked["state"] == "linked"
    assert api._save(w, submit) == linked
    history = api._get(w, id=str(key))["record"]["versions"]
    assert history[0]["reason"] == "relinked" and history[0]["pairs"] == fresh
    assert history[0]["prescription_version"] == corrected["version"] and history[1:] == detail["versions"]
    with pytest.raises(Conflict, match="version_conflict"):
        api._post(w, {**request, "expected_version": 3, "pairs": fresh})


def test_reverting_a_split_does_not_approve_an_already_stale_link(world, monkeypatch):
    original = _update_paper(world, data._prescription(world), 1)
    key = combined._hold_book(world)
    with monkeypatch.context() as previous:
        previous.setattr(dispensing, "content_digest", _legacy_digest)
        data._link(world, key, original, _pairs())
        corrected = _update_paper(world, original, 2)
    assert api._get(world)["items"][0]["state"] == "stale"
    restored = _update_paper(world, corrected, 1)
    assert data._history(world, key)["state"] == "stale"
    assert "has_linked_dispensing" not in combined._history(world, restored["prescription_id"])[0]


@pytest.mark.parametrize("change", ["link", "second", "unlink", "relink"])
def test_correction_cannot_use_a_review_from_another_set_of_links(world, change):
    w, db = world, world["db"]
    original = _update_paper(w, data._prescription(w), 1)
    key = combined._hold_book(w)
    if change != "link":
        data._link(w, key, original, _pairs())
    edit = _split_edit(original)
    old = combined._write(w, "prescription.preview", edit)
    if change == "second":
        data._link(w, combined._hold_book(w, date="R081219"), original, _pairs())
    elif change == "link":
        data._link(w, key, original, _pairs())
    else:
        data._append(w, key, 2, "pending")
        if change == "relink":
            data._link(w, key, original, _pairs(), version=3)
    current = combined._write(w, "prescription.preview", edit)
    assert current["digest"] != old["digest"]
    before = db.total_changes
    with pytest.raises(InvalidFields) as error:
        _save_edit(w, edit, old)
    assert error.value.fields == ["expected_digest"] and db.total_changes == before
    assert prescriptions.prescription(db, original["prescription_id"]) == original
    if change != "unlink":
        assert current["three_layer"]["recheck_dispensing"]
        assert all(not doc["pairs"] for doc in current["three_layer"]["dispensing_sources"])
    _save_edit(w, edit, current)
    assert data._history(w, key)["state"] == ("pending" if change == "unlink" else "stale")


@pytest.mark.parametrize("legacy", [True, False])
def test_metadata_correction_shows_the_same_four_edges_before_and_after_saving(world, monkeypatch, legacy):
    w = world
    original = _update_paper(w, data._prescription(w), 1)
    key = combined._hold_book(w)
    with monkeypatch.context() as previous:
        if legacy:
            previous.setattr(dispensing, "content_digest", _legacy_digest)
        data._link(w, key, original, _pairs())
    saved = data._history(w, key)
    rx = original
    for values in ({}, {"note": "合成のメモ"}, {"paper_origin": {**original["paper_origin"], "expires_on": "2026-12-25"}}):
        edit = _edit(rx, **values)
        preview = combined._write(w, "prescription.preview", edit)
        view = preview["three_layer"]
        assert not view.get("recheck_dispensing")
        source, = view["dispensing_sources"]
        assert source["pairs"] == _pairs() and len(source["comparisons"]) == 4
        assert source["prescription_version"] == original["version"]
        rx = _save_edit(w, edit, preview)
        detail, = combined._history(w, rx["prescription_id"])
        assert detail["three_layer"]["dispensing_sources"] == [source]
        assert data._history(w, key) == saved
    changed = _split_edit(rx)
    review = combined._write(w, "prescription.preview", changed)
    assert review["three_layer"]["recheck_dispensing"]
    source, = review["three_layer"]["dispensing_sources"]
    assert not source["pairs"] and not source["comparisons"]
    _save_edit(w, changed, review)
    assert data._history(w, key)["state"] == "stale"
