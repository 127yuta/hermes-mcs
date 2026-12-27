"""#1591。確認した薬と同じ投稿にある別の薬を、訂正後も区別する。"""
import pytest

from state_review_testkit import World, conditions, home_case, home_save, life_change, observation


def _drug(name, revision=1):
    row = observation(1, text="合成薬" + name, item="medication", revision=revision)
    row["source"]["fact_id"] = name
    return row


def _confirmed(db, names):
    world = World(db)
    world.posts = [_drug(name) for name in names]
    a = next(row for row in world.read()["items"] if row["source"]["fact_id"] == "A")
    world.write(a, "confirm", "direct", conditions("2026-01-03", "持参", target="合成薬A", role="carry",
                                                 scene="daycare", scale="", unit="", denominator=""))
    life_change(world, "closed")
    assert len(world.read()["reviews"]) == 1
    assert "single_fact" not in str(world.read(history="medication"))
    return world


def test_the_only_confirmation_is_not_the_only_drug_in_a_post(db):
    world = _confirmed(db, "AB")
    world.posts = [_drug("B", 2)]
    for data in (world.read(), world.read(archive="1")):
        row, = data["items"]
        assert not row["confirmation"] and not row["needs_review"] and not data["reviews"]
        assert "合成薬A" not in str(data)
    world.posts = [_drug("A", 3)]
    assert world.read()["reviews"][0]["status"] == "stale"


def test_a_single_revised_fact_retains_the_reason_only(db):
    world = _confirmed(db, "A")
    world.posts = [_drug("訂正", 2)]
    data = world.read()
    row, = data["items"]
    assert not row["confirmation"] and row["needs_review"]
    assert data["reviews"][0]["rows"] == [row["key"]]
    assert "合成薬A" not in str(data)


def _resolve_drug_pair(db, names, *, physical=False):
    world = World(db)
    world.posts = [_drug(name) for name in names]
    if physical:
        home_save(world, home_case(world))
    else:
        world.posts.append(observation(2, text="別の資料の合成薬A", item="medication"))
    for row in world.read()["items"]:
        if "witness" in row or row["source"]["fact_id"] == "B":
            continue
        value = "あり" if row["source"]["fact_id"] == "A" else "なし"
        world.write(row, "confirm", "direct", conditions("2026-01-03T08:00", value, target="合成薬A",
                                                         scale="", unit="", denominator=""))
    data = world.read()
    keys = {r["key"] for r in data["items"] if r["source"]["fact_id"] != "B"}
    pair, = [p for p in data["pairs"] if set(p["rows"]) == keys]
    if not physical:
        assert pair["pending"] and pair["relation"] == "conflict"
    world.write(pair, "resolve", "corrected", {}, "合成の整理")
    history = world.read(history="medication")["history"]
    assert any(e["kind"] == "resolve" for e in history) and "single_rows" not in str(history)
    return world


@pytest.mark.parametrize("physical", [False, True])
def test_resolution_does_not_reopen_on_an_unrelated_surviving_drug(db, physical):
    world = _resolve_drug_pair(db, "AB", physical=physical)
    other = world.posts[2:]
    world.posts = [_drug("B", 2), *other]
    for result in (world.read(), world.read(archive="1")):
        assert not any(p["pending"] for p in result["pairs"])
        remaining, = [r for r in result["items"] if r.get("counterpart_missing")]
        assert remaining["source"]["kind"] == ("observation" if physical else "post")
        assert remaining["source"]["fact_id"] != "B" and "合成の整理" not in str(result)
    world.state = "partial"
    assert not any(r.get("counterpart_missing") for r in world.read()["items"])
    world.state = "ok"
    world.posts = [_drug("A", 3), *other]
    revised = world.read()
    reopened, = [p for p in revised["pairs"] if p["pending"]]
    assert "再確認" in reopened["reason"] and "resolution" not in reopened
    assert not any(r.get("counterpart_missing") for r in revised["items"])


def test_resolution_tracks_a_changed_fact_only_when_both_editions_are_unambiguous(db):
    world = _resolve_drug_pair(db, "A")
    world.posts[0] = _drug("訂正", 2)
    revised, = world.read()["pairs"]
    assert revised["pending"] and "再確認" in revised["reason"] and "resolution" not in revised
    world.posts.append(_drug("B", 2))
    assert not any(p["pending"] for p in world.read()["pairs"])
