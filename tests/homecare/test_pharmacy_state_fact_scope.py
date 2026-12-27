"""#1591。確認した薬と同じ投稿にある別の薬を、訂正後も区別する。"""
from state_review_testkit import World, conditions, life_change, observation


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
