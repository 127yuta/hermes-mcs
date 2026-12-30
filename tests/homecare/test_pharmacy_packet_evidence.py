"""#1777 の現物観察・実包契約に基づく実包根拠照合・未確認分離・重複排除の一時DB合成試験。"""
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import homecare_links
from homecare_records import InvalidFields
import homecare_testkit as kit
import homecare_visits
import pharmacy_api
import pharmacy_home_observations as home
import pharmacy_packet_evidence as evidence
import pharmacy_prescriptions
from rx_testkit import line

_FIVE = [(f"2026-01-{day:02d}", "evening") for day in range(10, 15)]


def _key():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _read(db, patient):
    return pharmacy_api.read(db, "home-observations", {"patient": str(patient)}, registry=kit.REGISTRY)


def _save(db, request):
    return pharmacy_api.write(db, "home-observation.save", request, actor=request["actor"], staff_id=request["actor"], registry=kit.REGISTRY)["record"]


def _member(row):
    return {k: row.get(k) for k in ("prescription_id", "prescription_version", "position", "instruction_version")}


def _setup(db, *, actor=None, names=("B", "E", "F"), institution="合成医院A"):
    actor, patient = kit.staff_and_patient(db) if actor is None else (actor, kit.patient(db, actor)["patient_id"])
    visit = homecare_visits.create(db, kit.REGISTRY, {"patient_id": patient, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-01-10"}, actor=actor)
    rx = pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-01-09", "institution": institution, "lines": [line("合成薬" + n, i, days=7, started_on="2026-01-10") for i, n in enumerate(names, 1)]}, actor=actor)
    return actor, patient, visit, rx, sorted((t for t in _read(db, patient)["targets"] if t["prescription_id"] == rx["prescription_id"]), key=lambda t: t["position"])


def _obs(actor, patient, visit, targets, *, place_kind="calendar", place="自宅 居間", timing="evening", starts_on="2026-01-10", ends_on="2026-01-14", result="set", source="direct", packet=None):
    values = dict(patient_id=patient, visit_id=visit["visit_id"], visit_version=visit["version"], place_kind=place_kind, place=place, timing=timing, starts_on=starts_on, ends_on=ends_on, result=result, source=source, precision="minute", observed_at="2026-01-10T10:00", targets=[{k: t[k] for k in (*home._IDS, "digest")} for t in targets])
    return dict(actor=actor, request_key=_key(), expected_version=0, values={**values, **({"packet": packet} if packet is not None else {})})


def _packet(*members, packets_per_dose=1, starts_on="2026-01-10", ends_on="2026-01-14"):
    return {"members": [_member(m) for m in members], "packets_per_dose": packets_per_dose, "starts_on": starts_on, "ends_on": ends_on}


def _day_save(db, actor, patient, visit, targets, day, *, pkt=None, count=1, **kw):
    return _save(db, _obs(actor, patient, visit, targets, starts_on=day, ends_on=day, packet=_packet(*pkt, packets_per_dose=count, starts_on=day, ends_on=day) if pkt is not None else None, **kw))


def test_five_evenings_legacy_one_pack_two_packs_and_subset(db):
    actor, patient, visit, _, (b, e, f) = _setup(db)
    legacy = _save(db, _obs(actor, patient, visit, [b, e, f]))
    before = db.total_changes
    res_legacy = evidence.collect(db, patient, [_member(b)], _FIVE)
    assert db.total_changes == before and res_legacy["scheduled_dose_count"] == 5 and res_legacy["candidate_packet_count"] is None and not res_legacy["complete"]
    assert len(res_legacy["unconfirmed"]) == 5 and all(u["reason"] == "legacy_without_packet" and u["observations"][0]["observation_id"] == legacy["observation_id"] for u in res_legacy["unconfirmed"])
    p_be = _save(db, _obs(actor, patient, visit, [b, e, f], packet=_packet(b, e, packets_per_dose=1)))
    _save(db, _obs(actor, patient, visit, [b, e, f], packet=_packet(f, packets_per_dose=1)))
    res_one = evidence.collect(db, patient, [_member(b)], _FIVE)
    assert (res_one["candidate_packet_count"], res_one["confirmed_slot_count"], res_one["complete"], res_one["confirmed_copacked_lines"]) == (5, 5, True, [_member(e)])
    place, = res_one["places"]
    assert all(c["observation_id"] == p_be["observation_id"] and c["version"] == 1 and c["packet_id"] and c["matched_targets"] == [_member(b)] and c["copacked_lines"] == [_member(e)] for c in place["candidates"])
    assert evidence.collect(db, patient, [_member(b), _member(e)], _FIVE)["candidate_packet_count"] == 5
    revised = {**_obs(actor, patient, visit, [b, e, f], packet=_packet(b, e, packets_per_dose=2)), "supersedes": p_be["observation_id"], "expected_version": 1, "reason": "合成の包数訂正"}
    p_two = _save(db, revised)
    res_two = evidence.collect(db, patient, [_member(b)], _FIVE)
    assert res_two["candidate_packet_count"] == 10 and all(c["observation_id"] == p_two["observation_id"] and c["version"] == 2 for c in res_two["places"][0]["candidates"])


def test_morning_evening_nine_doses_resubmission_and_cancellation(db):
    actor, patient, visit, _, (b, e, _) = _setup(db)
    slots = [("2026-01-10", "evening")] + [(f"2026-01-{day:02d}", t) for day in range(11, 15) for t in ("morning", "evening")]
    req_ev = _obs(actor, patient, visit, [b, e], timing="evening", packet=_packet(b, e))
    req_am = _obs(actor, patient, visit, [b, e], timing="morning", starts_on="2026-01-11", ends_on="2026-01-14", packet=_packet(b, e, starts_on="2026-01-11", ends_on="2026-01-14"))
    assert _save(db, req_ev) == _save(db, req_ev)
    _save(db, dict(req_ev, request_key=_key()))
    _save(db, req_am)
    res = evidence.collect(db, patient, [_member(b), _member(e)], slots)
    assert (res["scheduled_dose_count"], res["confirmed_slot_count"], res["candidate_packet_count"]) == (9, 9, 9)
    extra = _day_save(db, actor, patient, visit, [b, e], "2026-01-10", timing="morning", pkt=[b, e])
    _save(db, dict(actor=actor, request_key=_key(), supersedes=extra["observation_id"], expected_version=1, cancelled=True, reason="合成の取消", values={"patient_id": patient, "visit_id": visit["visit_id"], "visit_version": visit["version"]}))
    res_after = evidence.collect(db, patient, [_member(b)], [("2026-01-10", "morning")])
    assert res_after["candidate_packet_count"] is None and res_after["unconfirmed"][0]["reason"] == "no_observation"


def test_place_overlap_conflicts_coexistence_prn_and_unknowns(db):
    actor, patient, visit, _, (b, e, f) = _setup(db)
    _save(db, _obs(actor, patient, visit, [b, e], place="自宅 居間", packet=_packet(b, e)))
    _save(db, _obs(actor, patient, visit, [b, e], place_kind="box", place="施設", starts_on="2026-01-12", packet=_packet(b, e, starts_on="2026-01-12", ends_on="2026-01-14")))
    res_ov = evidence.collect(db, patient, [_member(b)], _FIVE)
    assert (res_ov["confirmed_slot_count"], res_ov["unconfirmed_slot_count"], res_ov["candidate_packet_count"]) == (2, 3, 2)
    assert {u["day"] for u in res_ov["unconfirmed"] if u["reason"] == "place_overlap"} == {"2026-01-12", "2026-01-13", "2026-01-14"}
    assert any(u["reason"] == "partial_target_confirmation" for u in evidence.collect(db, patient, [_member(b), _member(f)], [("2026-01-10", "evening")])["unconfirmed"])

    _, p2, v2, _, (d1, d2, d3) = _setup(db, actor=actor)
    o1 = _day_save(db, actor, p2, v2, [d1, d2], "2026-01-10", place="自宅", pkt=[d1, d2], count=1)
    o2 = _day_save(db, actor, p2, v2, [d1, d3], "2026-01-10", place="自宅", pkt=[d1, d3], count=2)
    o3 = _day_save(db, actor, p2, v2, [d2], "2026-01-10", place_kind="box", place="施設", pkt=[d2], count=1)
    r_ch = evidence.collect(db, p2, [_member(d1), _member(d2), _member(d3)], [("2026-01-10", "evening")])
    assert r_ch["candidate_packet_count"] is None and len(r_ch["unconfirmed"]) == 1 and r_ch["unconfirmed"][0]["reason"] == "place_overlap"
    assert {r["observation_id"] for r in r_ch["unconfirmed"][0]["observations"]} == {o1["observation_id"], o2["observation_id"], o3["observation_id"]}
    r_d23 = evidence.collect(db, p2, [_member(d2), _member(d3)], [("2026-01-10", "evening")])
    assert r_d23["candidate_packet_count"] is None
    places_d23 = {p["place"]: p for p in r_d23["places"]}
    assert places_d23["自宅"]["target_lines"] == [_member(d2), _member(d3)] and places_d23["施設"]["target_lines"] == [_member(d2)]
    r_d3 = evidence.collect(db, p2, [_member(d3)], [("2026-01-10", "evening")])
    assert r_d3["candidate_packet_count"] is None and not r_d3["complete"] and len(r_d3["unconfirmed"]) == 1
    assert r_d3["unconfirmed"][0]["reason"] == "place_overlap" and r_d3["unconfirmed"][0]["target_lines"] == [_member(d3)]
    assert {r["observation_id"] for r in r_d3["unconfirmed"][0]["observations"]} == {o1["observation_id"], o2["observation_id"], o3["observation_id"]}
    places_d3 = {p["place"]: p for p in r_d3["places"]}
    assert places_d3["自宅"]["target_lines"] == [_member(d3)] and places_d3["施設"]["target_lines"] == []
    assert places_d3["施設"]["unconfirmed"][0]["target_lines"] == [] and {r["observation_id"] for r in places_d3["施設"]["unconfirmed"][0]["observations"]} == {o1["observation_id"], o2["observation_id"], o3["observation_id"]}
    for line_row, kw, exp in ((d1, dict(place_kind="box", place="施設", timing="unknown"), "place_overlap"), (d2, dict(place="場所不明", result="unclear"), "place_unknown"), (d3, dict(place="自宅", result="empty", timing="unknown"), "timing_unknown")):
        _day_save(db, actor, p2, v2, [line_row], "2026-01-11", place="自宅", pkt=[line_row])
        _day_save(db, actor, p2, v2, [line_row], "2026-01-11", **kw)
        r = evidence.collect(db, p2, [_member(line_row)], [("2026-01-11", "evening")])
        assert r["candidate_packet_count"] is None and not r["complete"] and r["unconfirmed"][0]["reason"] == exp
    _day_save(db, actor, p2, v2, [d1, d2, d3], "2026-01-12", pkt=[d1, d2])
    _day_save(db, actor, p2, v2, [d1, d2, d3], "2026-01-12", pkt=[d1, d3])
    assert evidence.collect(db, p2, [_member(d1)], [("2026-01-12", "evening")])["unconfirmed"][0]["reason"] == "conflicting_packets"
    _day_save(db, actor, p2, v2, [d2, d3], "2026-01-13", pkt=[d2, d3])
    _day_save(db, actor, p2, v2, [d2, d3], "2026-01-13", result="empty")
    r_ce = evidence.collect(db, p2, [_member(d2), _member(d3)], [("2026-01-13", "evening")])
    assert r_ce["candidate_packet_count"] is None and r_ce["unconfirmed"][0]["reason"] == "empty_packet" and len(r_ce["unconfirmed"][0]["observations"]) == 2
    _day_save(db, actor, p2, v2, [d2], "2026-01-14", pkt=[d2], count=1)
    _day_save(db, actor, p2, v2, [d2], "2026-01-14", pkt=[d2], count=None)
    assert evidence.collect(db, p2, [_member(d2)], [("2026-01-14", "evening")])["candidate_packet_count"] is None
    _day_save(db, actor, p2, v2, [d3], "2026-01-14", place="自宅", result="empty")
    _day_save(db, actor, p2, v2, [d3], "2026-01-14", place="施設", source="family")
    assert {u["reason"] for u in evidence.collect(db, p2, [_member(d3)], [("2026-01-14", "evening")])["unconfirmed"]} == {"empty_packet", "not_direct"}
    _, p3, v3, _, (x1, x2, x3) = _setup(db, actor=actor)
    _save(db, _obs(actor, p3, v3, [x1], starts_on="", ends_on="", timing="evening"))
    assert home.history(db, p3, start="2026-01-10", end="2026-01-14") == []
    assert evidence.collect(db, p3, [_member(x1)], [("2026-01-10", "evening")])["unconfirmed"][0]["reason"] == "period_unknown"
    _day_save(db, actor, p3, v3, [x2], "2026-01-10", timing="prn")
    _save(db, _obs(actor, p3, v3, [x2], timing="prn", starts_on="", ends_on=""))
    assert evidence.collect(db, p3, [_member(x2)], [("2026-01-10", "evening")])["unconfirmed"][0]["reason"] == "no_observation"
    for day, kw, ok in (("2026-01-11", dict(result="unclear"), False), ("2026-01-12", dict(result="unclear", timing="unknown"), False), ("2026-01-13", dict(result="empty"), True)):
        _day_save(db, actor, p3, v3, [x2], day, place="自宅", pkt=[x2])
        _day_save(db, actor, p3, v3, [x2], day, place_kind="box", place="施設", **kw)
        r = evidence.collect(db, p3, [_member(x2)], [(day, "evening")])
        assert (r["candidate_packet_count"] == 1 and r["complete"]) if ok else (r["candidate_packet_count"] is None and not r["complete"])
    _save(db, _obs(actor, p3, v3, [x2], starts_on="", ends_on="", source="family", timing="evening"))
    v3_old = homecare_visits.create(db, kit.REGISTRY, {"patient_id": p3, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-01-13"}, actor=actor)
    _day_save(db, actor, p3, v3_old, [x2], "2026-01-13", place="施設", result="unclear")
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (v3_old["visit_id"],))
    assert evidence.collect(db, p3, [_member(x2)], [("2026-01-13", "evening")])["complete"]
    w_obs = _save(db, _obs(actor, p3, v3, [x1, x3], place="自宅", starts_on="2026-01-11", ends_on="2026-01-13", packet=_packet(x1, starts_on="2026-01-12", ends_on="2026-01-12")))
    _day_save(db, actor, p3, v3, [x1], "2026-01-11", place_kind="box", place="施設", pkt=[x1])
    _day_save(db, actor, p3, v3, [x3], "2026-01-12", place_kind="box", place="施設", pkt=[x3])
    r_wide = evidence.collect(db, p3, [_member(x1)], [(f"2026-01-{d}", "evening") for d in (11, 12, 13)])
    by_day = {u["day"]: u for u in r_wide["unconfirmed"]}
    assert r_wide["candidate_packet_count"] == 1 and by_day["2026-01-11"]["reason"] == "place_overlap" and by_day["2026-01-13"]["observations"][0]["observation_id"] == w_obs["observation_id"]
    r_x3 = evidence.collect(db, p3, [_member(x3)], [(f"2026-01-{d}", "evening") for d in (11, 12, 13)])
    assert r_x3["candidate_packet_count"] is None and {u["day"]: u["reason"] for u in r_x3["unconfirmed"]} == {"2026-01-11": "legacy_without_packet", "2026-01-12": "place_overlap", "2026-01-13": "legacy_without_packet"}
    r_both = evidence.collect(db, p3, [_member(x1), _member(x3)], [("2026-01-12", "evening")])
    assert r_both["candidate_packet_count"] == 1 and any(u["reason"] == "place_overlap" for u in r_both["unconfirmed"])


def test_same_drug_different_prescription_stale_and_patient_scope(db):
    import pytest

    actor, patient, visit, rx1, (b1, e1) = _setup(db, names=("B", "E"), institution="合成医院A")
    rx2 = pharmacy_prescriptions.create(db, {"patient_id": patient, "issued_on": "2026-01-09", "institution": "合成医院B", "lines": [line("合成薬B", 1, days=7, started_on="2026-01-10")]}, actor=actor)
    b2, = [t for t in _read(db, patient)["targets"] if t["prescription_id"] == rx2["prescription_id"]]
    _save(db, _obs(actor, patient, visit, [b1, e1], packet=_packet(b1)))
    assert evidence.collect(db, patient, [_member(b2)], _FIVE)["candidate_packet_count"] is None and evidence.collect(db, patient, [dict(_member(b1), instruction_version=1)], _FIVE)["candidate_packet_count"] is None
    pharmacy_prescriptions.update(db, rx1["prescription_id"], {"note": "合成の版更新"}, expected_version=1, actor=actor)
    b1_v2, _ = sorted((t for t in _read(db, patient)["targets"] if t["prescription_id"] == rx1["prescription_id"]), key=lambda t: t["position"])
    assert evidence.collect(db, patient, [_member(b1_v2)], _FIVE)["unconfirmed"][0]["reason"] == "no_observation"
    for target in (b1, e1):
        res_stale = evidence.collect(db, patient, [_member(target)], _FIVE)
        assert res_stale["candidate_packet_count"] is None and all(u["reason"] == "stale_observation" for u in res_stale["unconfirmed"])
    other = kit.patient(db, actor)["patient_id"]
    homecare_links.link(db, patient, 11, actor=actor)
    homecare_links.link(db, other, 12, actor=actor)
    with pytest.raises(ValueError, match="project_not_allowed"):
        evidence.collect(db, patient, [_member(b1)], _FIVE, allowed={12})
    assert evidence.evaluate(other, home._rows(db, "o.patient_id=?", (patient,), include_old=False, include_packet=True), [_member(b1)], _FIVE)["candidate_packet_count"] is None
    with pytest.raises(InvalidFields):
        evidence.collect(db, patient, [], _FIVE, allowed={11})
    for table in ("pharmacy_residual_items", "pharmacy_residual_uses", "pharmacy_supply_observations", "pharmacy_supply_adjustments", "pharmacy_rx_receipts", "pharmacy_visit_records"):
        assert not db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_copacked_conflict_via_non_target_and_deferred_periodless_union(db):
    actor, patient, visit, _, (b, e, f, g) = _setup(db, names=("B", "E", "F", "G"))
    o_be = _day_save(db, actor, patient, visit, [b, e, f], "2026-01-10", place="自宅", pkt=[b, e], count=1)
    o_ef = _day_save(db, actor, patient, visit, [b, e, f], "2026-01-10", place="自宅", pkt=[e, f], count=1)
    _day_save(db, actor, patient, visit, [g], "2026-01-10", place="自宅", pkt=[g], count=1)
    r_b = evidence.collect(db, patient, [_member(b)], [("2026-01-10", "evening")])
    assert r_b["candidate_packet_count"] is None and not r_b["complete"] and len(r_b["unconfirmed"]) == 1
    assert r_b["unconfirmed"][0]["reason"] == "conflicting_packets" and r_b["unconfirmed"][0]["target_lines"] == [_member(b)]
    assert {r["observation_id"] for r in r_b["unconfirmed"][0]["observations"]} == {o_be["observation_id"], o_ef["observation_id"]}
    r_g = evidence.collect(db, patient, [_member(g)], [("2026-01-10", "evening")])
    assert (r_g["candidate_packet_count"], r_g["complete"], r_g["unconfirmed"]) == (1, True, [])
    _day_save(db, actor, patient, visit, [f], "2026-01-10", place_kind="box", place="施設", pkt=[f], count=1)
    assert evidence.collect(db, patient, [_member(g)], [("2026-01-10", "evening")])["complete"]

    _day_save(db, actor, patient, visit, [b, e], "2026-01-11", place="自宅", pkt=[b, e], count=1)
    _day_save(db, actor, patient, visit, [e, f], "2026-01-11", place="自宅", pkt=[e, f], count=None)
    r_unk = evidence.collect(db, patient, [_member(b)], [("2026-01-11", "evening")])
    assert r_unk["candidate_packet_count"] is None and r_unk["unconfirmed"][0]["reason"] == "packet_count_unknown"

    _day_save(db, actor, patient, visit, [b, e], "2026-01-12", place="自宅", pkt=[b, e], count=1)
    _day_save(db, actor, patient, visit, [e], "2026-01-12", place="自宅", result="empty")
    r_emp = evidence.collect(db, patient, [_member(b)], [("2026-01-12", "evening")])
    assert r_emp["candidate_packet_count"] is None and r_emp["unconfirmed"][0]["reason"] == "empty_packet"

    o_home_u = _day_save(db, actor, patient, visit, [b, e], "2026-01-13", place="自宅", pkt=[b, e], count=1)
    o_fac_u = _day_save(db, actor, patient, visit, [e], "2026-01-13", place_kind="box", place="施設", result="unclear")
    r_u_b = evidence.collect(db, patient, [_member(b)], [("2026-01-13", "evening")])
    places_u_b = {p["place"]: p for p in r_u_b["places"]}
    assert r_u_b["candidate_packet_count"] is None and r_u_b["unconfirmed"][0]["reason"] == "unclear_result"
    assert places_u_b["自宅"]["target_lines"] == [_member(b)] and places_u_b["施設"]["target_lines"] == []
    assert places_u_b["施設"]["unconfirmed"][0]["target_lines"] == [] and {r["observation_id"] for r in places_u_b["施設"]["unconfirmed"][0]["observations"]} == {o_home_u["observation_id"], o_fac_u["observation_id"]}
    r_u_be = evidence.collect(db, patient, [_member(b), _member(e)], [("2026-01-13", "evening")])
    assert {p["place"]: p["target_lines"] for p in r_u_be["places"]} == {"自宅": [_member(b), _member(e)], "施設": [_member(e)]}

    _, p2, v2, _, (x, y) = _setup(db, actor=actor, names=("B", "E"))
    _save(db, _obs(actor, p2, v2, [x, y], starts_on="", ends_on="", source="family", timing="evening"))
    _day_save(db, actor, p2, v2, [x], "2026-01-10", place="自宅", pkt=[x], count=1)
    r_one = evidence.collect(db, p2, [_member(x), _member(y)], [("2026-01-10", "evening")])
    assert r_one["candidate_packet_count"] == 1 and not r_one["complete"] and len(r_one["unconfirmed"]) == 1
    assert r_one["unconfirmed"][0]["reason"] == "period_unknown" and r_one["unconfirmed"][0]["target_lines"] == [_member(y)]
    _day_save(db, actor, p2, v2, [y], "2026-01-11", place="自宅", pkt=[y], count=1)
    r_two = evidence.collect(db, p2, [_member(x), _member(y)], [("2026-01-10", "evening"), ("2026-01-11", "evening")])
    assert r_two["candidate_packet_count"] == 2 and not r_two["complete"] and len(r_two["unconfirmed"]) == 1
    assert r_two["unconfirmed"][0]["reason"] == "period_unknown" and r_two["unconfirmed"][0]["target_lines"] == [_member(x), _member(y)]
    o_fac = _save(db, _obs(actor, p2, v2, [y], starts_on="", ends_on="", place_kind="box", place="施設", source="facility", timing="evening"))
    v2_can = homecare_visits.create(db, kit.REGISTRY, {"patient_id": p2, "staff_id": actor, "kind": "pharmacy.home_visit", "visit_date": "2026-01-10"}, actor=actor)
    o_stale = _save(db, _obs(actor, p2, v2_can, [y], starts_on="", ends_on="", place_kind="box", place="施設", source="direct", timing="evening"))
    db.execute("UPDATE visits SET status='cancelled' WHERE visit_id=?", (v2_can["visit_id"],))
    rows_p2 = home._rows(db, "o.patient_id=?", (p2,), include_old=False, include_packet=True)
    r_fwd = evidence.evaluate(p2, rows_p2, [_member(x), _member(y)], [("2026-01-10", "evening")])
    r_rev = evidence.evaluate(p2, list(reversed(rows_p2)), [_member(x), _member(y)], [("2026-01-10", "evening")])
    assert r_fwd["unconfirmed"] == r_rev["unconfirmed"] and len(r_fwd["unconfirmed"]) == 3
    assert {u["observations"][0]["observation_id"] for u in r_fwd["unconfirmed"]} >= {o_fac["observation_id"], o_stale["observation_id"]}
    assert all(u["target_lines"] == [_member(y)] for u in r_fwd["unconfirmed"])


class PacketImpactTest(TestCase):
    def setUp(self):
        import test_pharmacy_pack_review_scope as sample
        import pharmacy_packet_impact as packets

        self.sample = sample
        self.project = packets.project
        self.old = sample._old()
        self.change = sample._change(sample._stop(timings=[]), sample._stop(2, starts_on=sample.DAYS[2]), key=20)
        self.a, self.b = [dict(prescription_id=11, prescription_version=3, position=n, instruction_version=2)
                          for n in (2, 4)]

    def seen(self, timing="evening", count=1, **fields):
        s = self.sample
        packet = dict(_packet(self.a, self.b, packets_per_dose=count, starts_on=s.START, ends_on=s.END), packet_id="test")
        return s._seen(1 if timing == "evening" else 2, timing, **(dict(targets=[self.a, self.b], packet=packet,
                       visit_id=1, observed_at=s.START, starts_on=s.START) | fields))

    def result(self, *rows):
        return self.project(7, [(self.old, [self.change])], rows)

    def test_link_multiple_changes_by_occurrence_not_drug_name(self):
        s = self.sample
        self.change = dict(s._change(s._stop(2, starts_on=s.DAYS[3]), s._stop(1),
                                     s._stop(1, relation="switch", position=1, starts_on=s.DAYS[2]), key=20),
                           lines=[dict(position=9, drug_name="合成変更薬")])
        result = self.result(self.seen())
        first = result["slots"][0]["changes"]
        self.assertEqual([c["change"]["number"] for c in first], [2])
        self.assertIsNone(first[0]["change"]["current_position"])
        self.assertEqual(first[0]["target"], self.a)
        self.assertIn(dict(self.b, drug_name="B"), result["companion_names"])
        last = result["places"][0]["slots"][-1]["changes"]
        self.assertCountEqual([c["change"]["number"] for c in last], [1, 2, 3])
        after, = [c["change"] for c in last if c["change"]["number"] == 3]
        self.assertEqual((after["current_position"], after["current_drug_name"]), (9, "合成変更薬"))
        self.assertEqual(result["candidate_packet_count"], 5)

    def test_unverified_companion_is_a_reference_only(self):
        row = self.seen()
        row["packet"]["members"].append(dict(self.b, prescription_id=99))
        result = self.result(row)
        self.assertNotIn(99, {c["prescription_id"] for c in result["companion_names"]})
        self.assertTrue(all(c["drug_name"] != "E" for c in result["companion_names"]))

    def test_schedule_independent_of_observations_and_grouped_targets(self):
        for rows, count in [((), None), ((self.seen(packet=None),), None), ((self.seen(),), 5),
                            ((self.seen(), self.seen("morning")), 9), ((self.seen(count=2), self.seen("morning", 2)), 18)]:
            result = self.result(*rows)
            self.assertEqual((result["scheduled_dose_count"], result["candidate_packet_count"]), (9, count))
            self.assertEqual(result["slots"][0]["target_lines"], [self.a])
            self.assertEqual(result["slots"][-1]["target_lines"], [self.a, self.b])
            self.assertEqual(result["slots"][0]["changes"][0]["planned_companions"], [self.b])
        self.assertEqual(self.result(self.seen())["unconfirmed_slot_count"], 4)
        overlap = self.seen(place="施設", ends_on=self.sample.DAYS[2], packet=None)
        overlap["observation_id"] = 3
        result = self.result(self.seen(), self.seen("morning"), overlap)
        self.assertEqual((result["candidate_packet_count"], result["unconfirmed_slot_count"]), (6, 3))

    def test_unverified_and_inactive_records(self):
        for fields in [dict(stale=True), dict(cancelled=True), dict(current=False), dict(patient_id=8),
                       dict(result="empty", packet=None), dict(timing="unknown"), dict(starts_on="", ends_on="")]:
            result = self.result(self.seen(**fields))
            self.assertIsNone(result["candidate_packet_count"])
            self.assertEqual(result["handling"], {})
        self.old["instruction_version"] = 3
        self.assertIsNone(self.result(self.seen())["candidate_packet_count"])
        self.change["voided_at"] = 1
        self.assertEqual(self.result()["scheduled_dose_count"], 0)

    def test_periodless_observation_covers_distinct_groups_once(self):
        row = self.seen("unknown", starts_on="", ends_on="", packet=None)
        other = dict(row, observation_id=8, targets=[self.a], place="施設")
        result = self.result(row, other)
        self.assertEqual(result["unconfirmed_slot_count"], 9)
        self.assertIsNone(result["candidate_packet_count"])
        self.assertEqual(len(result["unconfirmed"]), 2)
        self.assertEqual({u["place"]: u["target_lines"] for u in result["unconfirmed"]},
                         {"自宅": [self.a, self.b], "施設": [self.a]})
        for place in result["places"]:
            self.assertEqual(len(place["unconfirmed"]), 1)
            self.assertEqual(place["unconfirmed"][0]["target_lines"], place["target_lines"])

    def test_pending_skips_prn_and_keeps_partial_period_unconfirmed(self):
        s = self.sample
        self.change = s._change(s._stop(timings=[], relation="hold", ends_on=s.DAYS[2], last_timing="morning"))
        for end in ("", None):
            with self.subTest(end=end):
                row = self.seen("unknown", ends_on=end, packet=None)
                later = dict(row, observation_id=3, starts_on="2027-02-01")
                result = self.result(row, later)
                self.assertTrue(result["pending"])
                self.assertTrue(all(p["observations"] == [evidence._obs_ref(row)] for p in result["pending"]))
                self.assertIsNone(result["candidate_packet_count"])
        self.old["lines"][0]["timings"] = []
        result = self.result(self.seen("prn", packet=None))
        self.assertTrue(result["pending"])
        self.assertTrue(all(p["observations"] == [] for p in result["pending"]))

    def test_sparse_and_unknown_dates(self):
        s = self.sample
        self.change = s._change(s._stop(), key=20)
        for value, days in [(dict(pattern="weekdays", weekdays=["mon"]), [s.DAYS[1]]),
                            (dict(pattern="cycle", on_days=1, off_days=1, phase="on"), s.DAYS[::2]),
                            (dict(pattern="specific_dates", dates=s.DAYS[1::2]), s.DAYS[1::2])]:
            self.old = s._old(dict(s.DAILY, starts_on=s.START, ends_on=s.END, value=value))
            result = self.result(self.seen())
            self.assertEqual([r["day"] for r in result["slots"]], days)
            self.assertEqual(result["candidate_packet_count"], len(days))
        for value in [dict(pattern="daily", start_basis="unknown"), dict(pattern="every_other_day")]:
            self.old = s._old(dict(s.DAILY, value=value))
            result = self.result(self.seen())
            self.assertIsNone(result["scheduled_dose_count"])
            self.assertIsNone(result["candidate_packet_count"])
            self.assertTrue(result["pending"])

    def test_check_whole_schedule_before_intersecting_the_stop(self):
        s = self.sample
        cycle = dict(pattern="cycle", on_days=1, off_days=1, phase="on")
        for value, days, start, count in [
            (dict(pattern="daily", dose_days=2), 1, 0, None),
            (dict(pattern="daily", calendar_days=3), 2, 0, None),
            (dict(pattern="daily", per_day=2), 1, 0, None),
            (dict(cycle, cycles=1), 3, 2, None),
            (dict(cycle, dose_days=3, phase="off"), 5, 0, None),
            (dict(pattern="weekdays", weekdays=["sun", "mon"], dose_days=1), 5, 1, None),
            (dict(pattern="weekdays", weekdays=["fri"]), 2, 0, None),
            (dict(pattern="specific_dates", dates=[s.DAYS[2]]), 2, 0, None),
            (dict(pattern="daily", dose_days=5, per_day=1), 5, 2, 3),
            (dict(cycle, phase="off", off_days=2, cycles=2, dose_days=1), 5, 0, 1),
            (dict(cycle, cycles=3, dose_days=3), 5, 2, 2),
            (dict(pattern="weekdays", weekdays=["sun", "mon"], dose_days=2), 5, 1, 1),
            (dict(pattern="specific_dates", dates=s.DAYS[1::2], dose_days=2), 5, 2, 1),
        ]:
            with self.subTest(value=value):
                self.old = s._old(dict(s.DAILY, value=value))
                self.old["lines"][0].update(started_on=s.START, ended_on=s.DAYS[days - 1], days=days)
                self.change = s._change(s._stop(starts_on=s.DAYS[start]), key=20)
                result = self.result(self.seen())
                self.assertEqual(result["scheduled_dose_count"], count)
                self.assertEqual(result["candidate_packet_count"], count)
                if count is None:
                    self.assertFalse(result["complete"])
                    self.assertEqual(result["slots"], [])
                    pending, = result["pending"]
                    self.assertEqual((pending["reason"], pending["timing"]), ("schedule_unknown", s.PM))
                    self.assertTrue(pending["observations"])
                else:
                    self.assertFalse(result["pending"])

    def test_a_rest_day_needs_a_verified_target_schedule(self):
        s = self.sample
        self.change = s._change(s._stop(starts_on=s.DAYS[1]), key=20)
        for value in (dict(pattern="cycle", on_days=1, off_days=1, phase="on"),
                      dict(pattern="weekdays", weekdays=["sun"]), dict(pattern="specific_dates", dates=[s.START])):
            for case in ("regular", "companion", "interval_days", "supplement", "unreadable_targets", "line_kind"):
                with self.subTest(value=value, case=case):
                    self.old = s._old(dict(s.DAILY, value=value, starts_on=s.START, ends_on=s.DAYS[1]))
                    line = self.old["lines"][0]
                    line.update(started_on=s.START, ended_on=s.DAYS[1], days=2)
                    if case == "interval_days":
                        line["interval_days"] = 2
                    elif case == "supplement":
                        line["direction"] = {"supplements": [{"kind": "3", "text": "隔日"}]}
                    elif case == "unreadable_targets":
                        self.old["unreadable_targets"] = True
                    elif case == "line_kind":
                        line["line_kind"] = ""
                    elif case == "companion":
                        self.old["lines"][1]["interval_days"] = 2
                    result = self.result(self.seen())
                    self.assertEqual(result["slots"], [])
                    if case in ("regular", "companion"):
                        self.assertTrue(result["complete"])
                        self.assertEqual(result["scheduled_dose_count"], 0)
                        self.assertEqual(result["pending"], [])
                    else:
                        self.assertFalse(result["complete"])
                        self.assertIsNone(result["scheduled_dose_count"])
                        held, = result["pending"]
                        self.assertEqual((held["reason"], held["day"], held["timing"], held["target"]),
                                         ("schedule_unknown", s.DAYS[1], s.PM, self.a))

    def test_schedule_conflict_is_scoped_to_its_own_timing(self):
        s = self.sample
        twice = dict(pattern="daily", per_day=2)
        self.old = s._old(dict(s.DAILY, value=twice, timings=[]))
        self.change = s._change(s._stop(), key=20)
        result = self.result()
        self.assertEqual(result["scheduled_dose_count"], 5)
        self.assertEqual({slot["timing"] for slot in result["slots"]}, {s.PM})
        self.old = s._old(dict(s.DAILY, value=twice))
        self.change = s._change(s._stop(timings=[], first_timing=s.AM), key=20)
        result = self.result(self.seen(), self.seen(s.AM))
        self.assertEqual([slot["timing"] for slot in result["slots"]], [s.AM] * 5)
        self.assertIsNone(result["scheduled_dose_count"])
        self.assertEqual(result["candidate_packet_count"], 5)
        self.assertEqual([p["timing"] for p in result["pending"]], [s.PM])

    def test_cross_prescription_packet_and_explicit_end(self):
        s = self.sample
        other = dict(self.old, prescription_id=12)
        b = dict(self.b, prescription_id=12)
        stop = s._stop(previous=dict(prescription_id=12, version=3, position=2))
        change = s._change(s._stop(), stop, key=20)
        row = self.seen(targets=[self.a, b])
        row["packet"]["members"] = [self.a, b]
        result = self.project(7, [(self.old, [change]), (other, [change])], [row, row])
        self.assertEqual(result["candidate_packet_count"], 5)
        self.assertEqual(result["places"][0]["candidates"][0]["matched_targets"], [self.a, b])
        self.assertEqual(self.project(7, [(other, [self.change])], [row])["slots"], [])
        self.change = s._change(s._stop(timings=[], relation="hold", ends_on=s.DAYS[2], last_timing="morning"))
        result = self.result(self.seen(), self.seen("morning"))
        self.assertEqual(len(result["slots"]), 4)
        self.assertEqual(result["candidate_packet_count"], 4)
        self.assertEqual(len(result["pending"]), 5)
        self.assertTrue(all(r["observations"] for r in result["pending"]))

    def test_a_corrected_sparse_prescription_keeps_the_drug_observed_at_the_old_position(self):
        for legacy in (False, True):
            for number in (3, 2):
                with self.subTest(legacy=legacy, number=number):
                    self._sparse_observation(legacy, number)

    def test_partial_observation_of_a_contiguous_prescription_keeps_other_targets(self):
        for number in (2, 3):
            with self.subTest(number=number):
                self._sparse_observation(False, number, sparse=False)

    def test_unverified_planned_companion_does_not_make_the_set_complete(self):
        self.old["_packet_positions"] = [2, None, None, None, None]
        self.change = self.sample._change(self.sample._stop(timings=[]), key=20)
        result = self.result()
        self.assertTrue(result["slots"])
        self.assertEqual(result["slots"][0]["changes"][0]["planned_companions"], [])
        self.assertEqual({item["reason"] for item in result["pending"]}, {"target_unknown"})
        self.assertFalse(result["complete"])

    def _sparse_course(self, *, sparse=True):
        from homecare_store import transaction

        db = kit.connect(Path(self.enterContext(TemporaryDirectory())) / "synthetic.db")
        self.addCleanup(db.close)
        actor, patient = kit.staff_and_patient(db)
        homecare_links.link(db, patient, 11, actor=actor)
        options = dict(registry=kit.REGISTRY, allowed={11}, actor_context=dict(resident=True, auth_method="session", staff_id=actor))
        day = "2026-01-10"
        visit = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor,
                                       kind="pharmacy.home_visit", visit_date=day), actor=actor)
        lines = [line("合成薬" + name, i, days=5, per_day=1, timings=["evening"], started_on=day,
                      drug_code=f"69000000{i}") for i, name in enumerate("ABC", 1)]
        groups = [] if sparse else [dict(kind="one_pack", group_no=1, positions=[2, 3], timings=["evening"])]
        key = pharmacy_prescriptions.create(db, dict(patient_id=patient, issued_on=day, institution="合成医院",
                                                      lines=lines, prep_groups=groups), actor=actor)["prescription_id"]
        if not sparse:
            return db, key, patient, actor, visit, options
        # 旧版の表示は A, B, C。保存位置は 1, 3, 4。訂正後だけ連番になる。
        with transaction(db):
            for pos in (3, 2):
                db.execute("UPDATE pharmacy_prescription_lines SET position=position+1 "
                           "WHERE prescription_id=? AND position=?", (key, pos))
        return db, key, patient, actor, visit, options

    def test_metadata_editions_keep_positions_out_of_the_public_record(self):
        import pharmacy_change_impact as impact
        import pharmacy_pack_review_input as inputs
        import pharmacy_pack_review_scope as scope

        for operation in ("period", "restore"):
            with self.subTest(operation=operation):
                db, key, patient, actor, _, _ = self._sparse_course()
                if operation == "period":
                    old = pharmacy_prescriptions.confirm_periods(db, key, expected_version=1, actor=actor, registry=kit.REGISTRY)
                else:
                    pharmacy_prescriptions.void(db, key, "entry_error", "", actor=actor, expected_version=1)
                    old = pharmacy_prescriptions.restore(db, key, "合成の訂正", expected_version=2, actor=actor)
                current = pharmacy_prescriptions.update(db, key, {"note": "合成訂正"}, expected_version=old["version"], actor=actor)
                editions = inputs.load_editions(db, patient, inputs.load_courses(db, patient, {key}), [])[key]
                self.assertEqual(scope.stored_positions(editions.pop(current["version"])), [1, 2, 3])
                self.assertEqual(sorted(editions), list(range(1, current["version"])))
                for edition in editions.values():
                    self.assertEqual(scope.stored_positions(edition), [1, 3, 4])
                for saved in (old, current, impact._saved_prescription(db, current, old["version"])):
                    self.assertFalse({"instruction_positions", "_prior_positions", "_packet_positions"} & saved.keys())

    def test_archived_positions_need_one_consistent_record_for_the_whole_dispensing_link(self):
        import pharmacy_change_impact as impact
        import pharmacy_dispensing as dispensing
        import pharmacy_dispensing_sources as sources
        import pharmacy_pack_review_input as inputs

        db, key, patient, _, _, _ = self._sparse_course()
        saved = pharmacy_prescriptions.prescription(db, key)
        old = impact.archived_course(saved)
        pairs = [dict(prescription_position=n, prescription_line_digest=sources.line_digest(row))
                 for n, row in zip((1, 3, 4), saved["lines"], strict=True)]
        link = dict(eligible=True, content_digest=dispensing.content_digest(saved), pairs=pairs)
        self.assertEqual(inputs._positions(old, {}, [link], {}, True), [1, 3, 4])
        for invalid in (dict(link, eligible=False), dict(link, content_digest="different"),
                        dict(link, pairs=pairs[1:]), dict(link, pairs=pairs + [pairs[0]]),
                        dict(link, pairs=pairs[:-1] + [dict(pairs[-1], prescription_line_digest="different")])):
            self.assertEqual(inputs._positions(old, {}, [invalid], {}, True), [])
        self.assertEqual(inputs._positions(old, {"_prior_positions": [1, 2, 3]}, [link], {}, False), [])
        self.assertEqual(inputs._positions(old, {}, [], {3: {"unknown"}}, False), [None] * 3)

    def test_partial_set_without_a_packet_retains_unseen_change_details(self):
        self._sparse_observation(False, 3, sparse=False, observed_packet=False)

    def _sparse_observation(self, legacy, number, *, sparse=True, observed_packet=True):
        import homecare_api
        import pharmacy_change_impact as impact
        from unittest.mock import patch

        db, key, patient, actor, visit, options = self._sparse_course(sparse=sparse)
        day = visit["visit_date"]

        def write(op, **body):
            return homecare_api.write(db, "pharmacy/" + op, dict(actor=actor, **body), **options)["record"]

        order = write("dispensing.create", prescription=key, expected_version=1)
        write("dispensing.step", id=order["order_id"], step="input", action="done", expected_version=order["version"])
        target, = [t for t in _read(db, patient)["targets"] if t["position"] == (3 if sparse else 2)]
        _save(db, _obs(actor, patient, visit, [target], packet=_packet(target) if observed_packet else None))
        stop = self.sample._stop(previous=dict(prescription_id=key, version=1, position=number), starts_on=day)
        values = dict(patient_id=patient, issued_on=day, institution="合成変更医院", medication_changes=[stop],
                      lines=[line("合成薬D", days=7, started_on=day, drug_code="690000004")])
        change = pharmacy_prescriptions.create(db, values, actor=actor, expected_digest=pharmacy_prescriptions.draft(db, values)["digest"])
        audit = pharmacy_prescriptions.audit

        def record(connection, who, kind, ref, before, after):
            if legacy:
                before = {k: v for k, v in before.items() if k != "instruction_positions"}
            audit(connection, who, kind, ref, before, after)

        with patch.object(pharmacy_prescriptions, "audit", record):
            corrected = pharmacy_prescriptions.update(db, key, {"note": "合成追記"}, expected_version=1, actor=actor)
        self.assertNotIn("instruction_positions", corrected)
        params = dict(patient=patient, prescription=change["prescription_id"], version=1)
        before, gaps = db.total_changes, set()
        observations = list(impact._observations(db, change, gaps))
        self.assertTrue(all("packet" not in entry for _, entry in observations))
        reviews = [review for row, _ in observations for review in row.get("pack_review", [])]
        self.assertFalse(gaps)
        result = impact.packet_impact(db, params, SimpleNamespace(**options))
        self.assertEqual(db.total_changes, before)
        self.assertIsNone(result["candidate_packet_count"])
        if number == 2:
            self.assertEqual(len(reviews), 5)
            for review in reviews:
                self.assertEqual(review["changed"], [dict(position=2, drug_name="合成薬B")])
                self.assertTrue(review["stale"] and not review["observed_set"])
        elif observed_packet:
            self.assertEqual(reviews, [])
        else:
            self.assertEqual(len(reviews), 5)
            for review in reviews:
                self.assertEqual(review["pending"], [dict(position=3, drug_name="合成薬C")])
                self.assertFalse(review["changed"] or review["observed_set"])
                self.assertIn("target_unknown", review["reasons"])
                detail, = review["medication_changes"]
                self.assertEqual((detail["origin_position"], detail["relation"]), (3, "stop"))
        if legacy and number == 3:
            self.assertFalse(result["slots"])
            self.assertEqual([r["reason"] for r in result["pending"]], ["target_unknown"])
        else:
            stored = number + 1 if sparse else number
            self.assertEqual([slot["changes"][0]["target"]["position"] for slot in result["slots"]], [stored] * 5)
            if not sparse:
                self.assertEqual(result["pending"], [])
                other = 3 if number == 2 else 2
                for slot in result["slots"]:
                    companion, = slot["changes"][0]["planned_companions"]
                    self.assertEqual((companion["prescription_id"], companion["position"]), (key, other))

    def test_read_only_scoped_order_and_observation(self):
        import homecare_api
        from homecare_store import Conflict
        import local_chat_homecare
        import pharmacy_change_impact as impact
        from urllib.parse import urlencode

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = kit.connect(Path(folder.name) / "synthetic.db")
        self.addCleanup(db.close)
        actor, patient = kit.staff_and_patient(db)
        homecare_links.link(db, patient, 11, actor=actor)
        options = dict(registry=kit.REGISTRY, allowed={11}, actor_context=dict(resident=True, auth_method="session", staff_id=actor))
        day = "2026-01-10"
        visit = homecare_visits.create(db, kit.REGISTRY, dict(patient_id=patient, staff_id=actor,
                                       kind="pharmacy.home_visit", visit_date=day), actor=actor)
        old = pharmacy_prescriptions.create(db, dict(patient_id=patient, issued_on=day, institution="合成医院",
            lines=[line("合成薬A", days=5, per_day=1, timings=["evening"], started_on=day)]), actor=actor)
        key = old["prescription_id"]

        def write(op, **body):
            return homecare_api.write(db, "pharmacy/" + op, dict(actor=actor, **body), **options)["record"]

        order = write("dispensing.create", prescription=key, expected_version=1)
        write("dispensing.step", id=order["order_id"], step="input", action="done", expected_version=order["version"])
        target, = _read(db, patient)["targets"]
        stop = self.sample._stop(previous=dict(prescription_id=key, version=1, position=1), starts_on=day)
        values = dict(patient_id=patient, issued_on=day, institution="合成変更医院", medication_changes=[stop],
                      lines=[line("合成薬C", days=7, started_on=day, drug_code="690000003")])
        change = pharmacy_prescriptions.create(db, values, actor=actor, expected_digest=pharmacy_prescriptions.draft(db, values)["digest"])
        params = dict(patient=patient, prescription=change["prescription_id"], version=1)
        route = "pharmacy/change-impact"
        query = urlencode(dict(params, part="packets"))

        def packets(**args):
            return homecare_api.read(db, route, local_chat_homecare._read_params(route, query), **(options | args))

        with self.assertRaisesRegex(ValueError, "bad_arguments"):
            local_chat_homecare._read_params(route, query + "&offset=1")
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            packets(allowed=set())
        with self.assertRaisesRegex(ValueError, "auth_required"):
            packets(actor_context=dict(auth_method="none", staff_id=actor))
        with self.assertRaises(Conflict):
            homecare_api.read(db, route, dict(params, part="packets", version=2), **options)
        self.assertNotIn("slots", homecare_api.read(db, route, params, **options))
        ctx = SimpleNamespace(**options)
        with self.assertRaisesRegex(ValueError, "project_not_allowed"):
            impact.packet_impact(db, params, SimpleNamespace(**(options | dict(allowed=set()))))
        before = db.total_changes
        result = impact.packet_impact(db, params, ctx)
        initial = packets()
        self.assertEqual(initial, dict(result, revision=initial["revision"]))
        self.assertEqual(db.total_changes, before)
        self.assertEqual(result["scheduled_dose_count"], 5)
        self.assertIsNone(result["candidate_packet_count"])
        saved = _save(db, _obs(actor, patient, visit, [target], packet=_packet(target)))
        before = db.total_changes
        result = impact.packet_impact(db, params, ctx)
        self.assertEqual(packets()["candidate_packet_count"], 5)
        with self.assertRaises(Conflict):
            homecare_api.read(db, route, dict(params, part="packets", revision=initial["revision"]), **options)
        self.assertEqual(db.total_changes, before)
        self.assertEqual(result["candidate_packet_count"], 5)
        _save(db, dict(actor=actor, request_key=_key(), supersedes=saved["observation_id"], expected_version=1,
                       cancelled=True, reason="合成の取消", values=dict(patient_id=patient, visit_id=visit["visit_id"],
                                                               visit_version=visit["version"])))
        result = impact.packet_impact(db, params, ctx)
        self.assertEqual(result["scheduled_dose_count"], 5)
        self.assertIsNone(result["candidate_packet_count"])
