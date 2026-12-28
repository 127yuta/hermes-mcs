"""患者状態の初回表示と原文照合。未解決の項目や比較相手をページ境界で変えない。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

import homecare_links
import homecare_store
import patient_state_sources as sources
import pharmacy_state_comparisons as comparisons
import pharmacy_state_review as review
from state_review_testkit import World, conditions, home_case, home_save, observation


def _indexed(world, monkeypatch, rooms=(11,)):
    view = SimpleNamespace(db=world.db, meta=world.snapshot)
    original = world.reader.patient_read

    def read(patient, reader, **options):
        if reader is sources.original:
            return original(patient, reader, **options)
        return reader(view, rooms, cfg={}, **options)

    def room(view, project, cfg):
        rows = [deepcopy(row) for row in world.posts if row["source"]["row_key"] == project]
        return {"items": rows, "fresh": world.fresh.copy(), "partial": False}

    monkeypatch.setattr(sources, "_room", room)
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


def _same_page(world, rooms):
    first = world.read()
    full = world.read(archive="1")
    expected = deepcopy(full)
    review._first(expected)
    assert first == expected
    assert first["view_key"] == world.read(detail=first["items"][0]["key"])["view_key"]
    ctx = SimpleNamespace(allowed=world.allowed, care_events=world.reader)
    brief = dict(snapshot=world.snapshot)
    review.supplement(world.db, ctx, world.patient, {"project_ids": rooms}, brief)
    assert full.pop("snapshot") == brief["snapshot"]
    assert brief["state_comparison"] == review._brief(full)
    material, _ = review._material(world.db, world.patient, ctx)
    assert review.summary(world.db, world.patient, ctx) == {
        key: material[key] for key in ("status", "conflicts", "reviews", "changes")}
    return first


@pytest.mark.parametrize("two_rooms", [False, True])
def test_first_page_preserves_old_basis_unchecked_dates_and_changed_evidence(db, monkeypatch, two_rooms):
    world = World(db)
    rooms = [11]
    if two_rooms:
        db.execute("INSERT INTO mcs_patient_channels(project_id,karte_id,project_type,created_at) "
                   "VALUES(11,80,'medical',1),(12,80,'patient',1)")
        world.allowed.add(12)
        rooms.append(12)
    _indexed(world, monkeypatch, rooms)
    world.posts = [observation(i, f"2026-01-0{i}") for i in (1, 2, 3)]
    if two_rooms:
        world.posts[1]["source"].update(row_key=12, project_id=12)
    for i, value in enumerate(("8", "8", "3"), 1):
        world.confirm(i, f"2026-01-0{i}T08:00", value, "self")
    group, = world.read()["baselines"]
    selected = [dict(key=k, version=2) for k in group["candidates"][:2]]
    world.write(group, "baseline", "selected", dict(starts_on="2026-01-01", ends_on="", observations=selected), "合成基準")
    world.posts.extend(dict(observation(i, "2026-01-07", source_kind="quoted"), recorded_at=i) for i in range(5, 115))
    if two_rooms:
        for row in world.posts[4::2]:
            row["source"].update(row_key=12, project_id=12)
    assert _same_page(world, rooms)["changes"][0]["comparison"] == "changed"
    world.confirm(3, "2026-01-03T08:00", "8", "self")
    assert _same_page(world, rooms)["changes"][0]["comparison"] == "same"
    missing = observation(4, None)
    world.posts.append(missing)
    assert _same_page(world, rooms)["changes"][0]["comparison"] == "unconfirmed"
    old = next(r for r in world.read(archive="1")["items"] if r["source"]["message_id"] == 4)
    world.write(old, "confirm", "self", conditions("", "8"))
    assert _same_page(world, rooms)["changes"][0]["undated"] == [old["key"]]
    world.confirm(4, "2026-01-03T08:00", "4", "self")
    conflict, = [pair for pair in _same_page(world, rooms)["pairs"] if pair["pending"]]
    world.write(conflict, "resolve", "corrected", {}, "合成の整理")
    world.posts[-1] = observation(4, None, revision=2)
    home_save(world, home_case(world))
    result = _same_page(world, rooms)
    assert any(row["needs_review"] for row in result["items"])
    rooms.reverse()
    world.posts.reverse()
    assert _same_page(world, rooms) == result
    if two_rooms:
        rooms.remove(12)
        narrow = _same_page(world, rooms)
        assert narrow["view_key"] != result["view_key"] and "合成基準" not in str(narrow)
        assert all(row["source"]["row_key"] != 12 for row in narrow["items"])
        rooms.append(12)
    homecare_links.unlink(db, world.patient, 11, actor=world.actor)
    homecare_links.link(db, world.patient, 11, actor=world.actor)
    relinked = _same_page(world, rooms)
    change, = relinked["changes"]
    assert change["comparison"] == "unconfirmed" and change["delta"] is None
    assert not relinked["baselines"] and change["group"] is None
    assert change["current"] is None and not change["day"]
    assert change["undated"] == [row["key"] for row in relinked["items"] if not row["observed_day"]]
    assert "合成基準" not in str(relinked)


def _count_decodes(monkeypatch):
    calls = []
    loads = sources.json.loads

    def decode(value):
        calls.append(len(value))
        return loads(value)

    monkeypatch.setattr(sources, "json", SimpleNamespace(loads=decode, dumps=sources.json.dumps))
    return calls


def test_first_page_does_not_decode_every_post_for_one_check_or_witness(db, monkeypatch):
    world = World(db)
    _indexed(world, monkeypatch)
    world.confirm(1, "2026-01-03T10:00", "3")
    home_save(world, home_case(world))
    world.posts.extend(observation(i, "2026-01-04") for i in range(2, 1001))
    calls = _count_decodes(monkeypatch)
    for _ in range(2):
        calls.clear()
        data = world.read()
        assert data["total"] == 1001 and len(data["items"]) == 21
        assert len(calls) == sum("witness" not in row for row in data["items"]) == 20
    calls.clear()
    assert len(world.read(archive="1")["items"]) == 1001 and len(calls) == 1000


def test_confirmed_archive_only_decodes_displayed_posts_and_old_disagreement(db, monkeypatch):
    world = World(db)
    _indexed(world, monkeypatch)
    world.posts = [observation(i, f"2026-01-{max(1, i - 1):02}", text=f"合成の食事 {i}") for i in range(1, 32)]
    for row in world.read(archive="1")["items"]:
        value = "8" if row["source"]["message_id"] == 1 else "3"
        world.write(row, "confirm", "self", conditions(row["observed_day"] + "T08:00", value))
    expected = _same_page(world, [11])
    assert len(expected["items"]) == 22 and sum(p["pending"] for p in expected["pairs"]) == 1
    calls = _count_decodes(monkeypatch)
    for _ in range(2):
        calls.clear()
        assert world.read() == expected and len(calls) == 22
    calls.clear()
    assert len(world.read(history="nutrition")["history"]) == 31 and not calls
    ctx = SimpleNamespace(allowed=world.allowed, care_events=world.reader)
    brief = dict(snapshot=world.snapshot)
    review.supplement(db, ctx, world.patient, {"project_id": 11}, brief)
    assert len(calls) == len(brief["state_comparison"]["items"]) == 3
    assert "_display" not in str(brief) and "_display" not in str(expected)


@pytest.mark.parametrize("subject, label", [
    ("patient", "本人"), ("family", "家族"), ("other", "ほかの人"), ("unknown", "未確認"),
])
def test_unchecked_item_survives_page_boundary_and_visit_brief(db, monkeypatch, subject, label):
    world = World(db)
    _indexed(world, monkeypatch)
    world.posts = [dict(observation(1, "2026-01-01", item="medication"), subject=subject, subject_label=label)]
    world.posts.extend(observation(i, source_kind="quoted") for i in range(2, 30))
    page = _same_page(world, [11])
    change, = page["changes"]
    assert change["comparison"] == "unconfirmed" and change["delta"] is None
    assert change["current"] == page["items"][-1]["key"] and change["item"] == "medication"
    assert change["subject"] == subject and change["label"] == f"服薬（対象：{label}）"
    assert not page["baselines"]
