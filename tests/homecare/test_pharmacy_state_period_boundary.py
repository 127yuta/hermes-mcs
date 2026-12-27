"""#1592。今回の観察期間も普段の根拠と同じ療養期間に収まるか確かめる。"""
import pharmacy_api
from state_review_testkit import REGISTRY, World, observation


def test_current_observation_across_discharge_even_without_entered_dates(db):
    w = World(db)
    pharmacy_api.write(db, "discharge.save", dict(values=dict(patient_id=w.patient, hospital="合成病院",
                       discharged_on="2026-12-03"), expected_version=0), actor=w.actor, registry=REGISTRY,
                       allowed=w.allowed)
    w.posts = [observation(1, "2026-12-04", "合成の朝食は8割"),
               dict(observation(2, "2026-12-05"), observed_from="2026-12-01")]
    w.confirm(1, "2026-12-04", "8", "self")
    w.confirm(2, "2026-12-05", "3", "self")
    data = w.read()
    group, = data["baselines"]
    ref = next(r for r in data["items"] if r["source"]["message_id"] == 1)
    w.write(group, "baseline", "reported", dict(starts_on="2026-12-03", ends_on="",
            observations=[dict(key=ref["key"], version=ref["version"])]), "合成の退院後の普段")
    for data in (w.read(), w.read(archive="1")):
        assert data["baselines"][0]["active"]
        change, = data["changes"]
        assert change["comparison"] == "not_comparable" and change["delta"] is None
        assert change["current"] and "対象期間" in change["reason"]
    w.posts[1] = observation(2, "2026-12-05", revision=2)
    w.confirm(2, "2026-12-05", "3", "self")
    change, = w.read()["changes"]
    assert change["comparison"] == "changed" and change["delta"] == "-5割"
