"""患者状態の初回表示と原文照合。未解決の項目や比較相手をページ境界で変えない。"""
from types import SimpleNamespace

import pytest

import homecare_store
import patient_state_sources as sources
import pharmacy_state_comparisons as comparisons
from state_review_testkit import World, conditions, observation


def _indexed(world, monkeypatch):
    view = SimpleNamespace(db=world.db, meta=world.snapshot)
    original = world.reader.patient_read

    def read(patient, reader, **options):
        if reader is sources.original:
            return original(patient, reader, **options)
        return reader(view, (11,), cfg={}, **options)

    monkeypatch.setattr(sources, "_room", lambda *_: original(world.patient, sources.reports) | {
        "fresh": world.fresh, "partial": False})
    world.reader.patient_read = read


def test_first_page_keeps_real_neighbours_and_one_detail_skips_comparison(db, monkeypatch):
    world = World(db)
    _indexed(world, monkeypatch)
    world.posts = [dict(observation(mid), recorded_at=1767410000 + mid) for mid in range(1, 122)]
    calls = []
    compare = comparisons.comparisons

    def counted(items, *args, **kw):
        calls.append(len(items))
        return compare(items, *args, **kw)

    monkeypatch.setattr(comparisons, "comparisons", counted)
    first = world.read()
    full = world.read(archive="1")
    assert first["total"] == 121 and first["items"] == full["items"][:20]
    selected = {r["key"] for r in first["items"]}
    assert first["pairs"] == [pair for pair in full["pairs"] if set(pair["rows"]) <= selected]
    key = first["items"][0]["key"]
    assert first["view_key"] == world.read(detail=key)["view_key"] == full["view_key"]
    assert calls == [20, 121]
    world.posts[0] = observation(1, revision=2)
    assert first["view_key"] != world.read(detail=key)["view_key"]
    with pytest.raises(homecare_store.Conflict):
        world.read(detail=full["items"][-1]["key"])


def test_opening_old_evidence_cannot_hide_a_conflict_below_the_first_page(db, monkeypatch):
    world = World(db)
    _indexed(world, monkeypatch)
    world.posts.append(observation(2, text="合成の朝食8割"))
    for mid, value in ((1, "3"), (2, "8")):
        world.confirm(mid, "2026-01-03T08:00", value)
    world.posts.extend(observation(i, "2026-01-04") for i in range(3, 40))
    first = world.read()
    pair, = [p for p in first["pairs"] if p["pending"]]
    row = next(r for r in first["items"] if r["key"] == pair["rows"][0])
    assert len(first["items"]) == 22
    assert world.read(detail=row["key"])["view_key"] == first["view_key"]
    world.write(row, "confirm", "direct", conditions("2026-01-03T08:00", "4"))
    assert world.read(detail=row["key"])["view_key"] != first["view_key"]


def test_current_ocr_correction_reopens_only_the_identifiable_comparison(db):
    world = World(db)

    def page(revision, *, page=1, fact="value"):
        row = observation(1, revision=revision, text="合成の添付資料")
        row["source"].update(kind="attachment_ocr", attachment_id=9, page=page, source_id=f"9:{page}",
                             source_key=f"attachment_ocr:{revision}:{page}", fact_id=fact)
        return row

    world.posts = [page(1), observation(2)]
    pair, = world.read()["pairs"]
    world.write(pair, "resolve", "different_scope", {}, "異なる食事を確認")
    world.posts[0] = page(2)
    revised, = world.read()["pairs"]
    assert revised["pending"] and revised["key"] != pair["key"] and "再確認" in revised["reason"]
    assert "resolution" not in revised
    assert not world.read(history="nutrition")["history"]
    world.posts[0] = page(2, page=2)
    assert not any(p["pending"] for p in world.read()["pairs"])
    world.posts = [page(2), page(2, fact="another"), observation(2)]
    assert not any(p["pending"] for p in world.read()["pairs"])
    world.posts = [observation(2)]
    remaining, = world.read()["items"]
    assert not remaining.get("counterpart_missing")
