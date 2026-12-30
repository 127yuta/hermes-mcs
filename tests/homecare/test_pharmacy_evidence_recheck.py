"""中断前後の根拠を、完全合成の2薬と共有群で比較する。"""
from copy import deepcopy

from pharmacy_evidence_recheck import compare_snapshots

Q, P = "current_quantity", "old_packet_impact"
A, B = "drug-A", "drug-B"


def _base(amount=7, **overrides):
    lines = [dict(target_id=k, prescription_id="rx-1", line_no=n, drug_key=k,
                  confirmed_manual_axes=["packaging", "dates"]) for n, k in enumerate((A, B), 1)]
    snap = dict(patient_id=1, staff_id=2, staff_role="pharmacist", authorized=True, source_in_scope=True,
                source_key="s", registered=True, fetch_status="ok", response_seq=10, targets=lines,
                prescriptions=[dict(prescription_id="rx-1", issued_on="2026-12-20", instruction_version=1)],
                counts=dict(state="known", items=[dict(item_key="x", quantity=amount, remaining=amount, target_ids=[A],
                           unit="錠", visit_id="v", storage="居間", scope="full", valid_version=1, uses=[dict(use_id=1)])]),
                observations=[dict(observation_id=1, targets=[dict(item_key="x")], observed_at="2026-12-25",
                                   packet=dict(members=[dict(prescription_id="rx-1", position=1)], packets_per_dose=1))],
                visits=[dict(visit_id="v")], inquiries=[], changes=[], supply=[])
    return {**snap, **overrides}


def _check(old, new, reason, axis=Q, *, single=True):
    saved = deepcopy((old, new))
    result = compare_snapshots(old, new)
    assert (old, new) == saved
    rows = result["targets"]
    assert reason in rows[A]["axes"][axis]["reasons"]
    assert not single or rows[B]["status"] == "unchanged"
    return rows[A]


def test_count_variations_and_adopted_source_isolation():
    for patch, reason in ((dict(quantity=4, remaining=4), "quantity_changed"), (dict(unit="包"), "unit_changed"),
                          (dict(storage="寝室"), "place_changed"), (dict(scope="partial"), "scope_changed"),
                          (dict(uses=[dict(use_id=1, cancelled_at=2)]), "use_cancelled"), (dict(valid_version=2), "version_changed")):
        old = _base(amount=7 if "quantity" in patch else 4)
        new = dict(old, counts=[dict(old["counts"]["items"][0], **patch)])
        assert _check(old, new, reason)["invalidated_axes"] == [Q]
        old["targets"][0]["adopted_sources"] = ["prescriptions"]
        assert compare_snapshots(old, new)["status"] == "unchanged"
    positions = _base(observations=[dict(observation_id=1, targets=[dict(prescription_id="rx-1", position=2)])])
    positions["targets"][0]["position"], positions["targets"][1]["position"] = 2, 3
    _check(positions, dict(positions, observations=[]), "observation_cancelled", P)
    rx = dict(prescription_id="rx-1", lines=[dict(position=2, dose=1), dict(position=3, dose=2)])
    positions["prescriptions"] = [rx]
    changed = dict(rx, lines=[dict(position=2, dose=3), rx["lines"][1]])
    _check(positions, dict(positions, prescriptions=[changed]), "prescription_changed")
    for patch in (dict(issued_on="2026-12-21"), dict(prep_groups=[{"positions": [3]}])):
        assert compare_snapshots(positions, dict(positions, prescriptions=[dict(changed, **patch)]))["targets"][B]["status"] == "changed"
    positions["targets"] = [dict(target_id=A, prescription_id="rx-1", drug_key=A)]
    _check(positions, dict(positions, prescriptions=[changed]), "prescription_changed", single=False)
    for link in (dict(drug_key=A), dict(candidate_lines=[1]), dict(target_ids=[A]), dict(candidate_lines=[])):
        old = _base(prescription_id="rx-1", counts=[dict(item_key="x", quantity=7, **link)])
        if link.get("candidate_lines") == []:
            old["targets"][0]["item_key"] = "x"
        old["targets"][1].update(prescription_id="rx-2", line_no=1)
        _check(old, dict(old, counts=[dict(old["counts"][0], quantity=4)]), "quantity_changed")
        _check(old, dict(old, observations=[]), "observation_cancelled", P)
        _check(old, dict(old, visits=old["visits"] + [dict(visit_id=3, target_ids=[A], status="cancelled")]),
               "evidence_cancelled", P)


def test_shared_packets_and_one_inquiry_at_both_ends():
    old = _base(inquiries=[dict(inquiry_id=4, status="sent", line_no=1, **link)
                           for link in (dict(prescription_id="rx-1"), dict(reflected_prescription_id="r3"))])
    a, b = old["targets"]
    a["shared_group_ids"] = b["shared_group_ids"] = ["g"]
    b["shared_rp_ids"] = [1]
    old["targets"] += [dict(target_id=3, shared_rp_ids=[1]), dict(target_id=4, prescription_id="r3", line_no=1)]
    new = deepcopy(old)
    packet = new["observations"][0]["packet"]
    packet["members"].append(dict(prescription_id="rx-1", position=2))
    packet["packets_per_dose"] = 2
    result = compare_snapshots(old, new)
    rows = result["targets"]
    assert all(rows[k]["invalidated_axes"] == [P] for k in (A, B, 3)) and rows[4]["status"] == "unchanged"
    assert rows[A]["confirmed_manual_preserved"] == ["packaging", "dates"] and rows[A]["recheck_pending_proposals"]
    assert {"packet_members_changed", "packets_per_dose_changed"} <= set(rows[A]["axes"][P]["reasons"])
    assert not rows[A]["axes"][P]["propagated_from"] and result["shared_rps"][1]["axes"][P]["status"] == "changed"
    answered = [dict(r, answered_at=5) for r in old["inquiries"]]
    cells = {k: v["axes"][Q] for k, v in compare_snapshots(old, dict(old, inquiries=answered))["targets"].items()}
    assert all("inquiry_answered_pending" in cells[k]["reasons"] for k in (A, 4))
    assert cells[A]["evidence_refs"] == [dict(kind="inquiry", id=4)] and not cells[A]["propagated_from"]
    assert cells[B]["propagated_from"] == [A]
    answered[0]["status"] = "withdrawn"
    assert compare_snapshots(old, dict(old, inquiries=answered))["revision_changed"] is None
    broken = [dict(item_key="x", uses="bad", target_ids=[A]), dict(item_key="y", quantity=1, target_ids=[B])]
    cell = compare_snapshots(old, dict(old, counts=broken))["targets"][3]["axes"][Q]
    assert cell["status"] == "uncomparable" and cell["propagated_from"] == [A, B]


def test_affected_evidence_only():
    old = _base(changes=[dict(change_id=1, target_ids=[A])], supply=[dict(adjustment_id=1, target_ids=[A])])
    new = deepcopy(old)
    new.update(revision="new", visits=old["visits"] + [dict(visit_id=12)])
    for row in (new["counts"]["items"][0], *(new[k][0] for k in ("observations", "changes", "supply"))):
        row["confirmed_at"] = 42
    result = compare_snapshots(old, new)
    assert result["revision_changed"] and result["status"] == "unchanged"
    for kind, reason in (("stop", "new_discontinuation"), ("retroactive_correction", "retroactive_correction"),
                         ("future_change", "future_change_added")):
        _check(old, dict(old, changes=old["changes"] + [dict(change_id=2, kind=kind, target_ids=[A])]), reason, "dates")
    _check(old, dict(old, inquiries=[dict(inquiry_id=1, status="partial", target_ids=[A])]), "inquiry_partial_answer")
    _check(old, dict(old, visits=[dict(visit_id="v", leftover_none=True)]), "visit_changed")
    _check(dict(old, visits=[]), old, "visit_changed")
    rx, obs = old["prescriptions"][0], old["observations"][0]
    _check(old, dict(old, prescriptions=[dict(rx, instruction_version=2)]), "receipt_instruction_changed", P, single=False)
    _check(old, dict(old, prescriptions=[rx, dict(rx, prescription_id=3)]), "same_day_sheet_added", "packaging", single=False)
    _check(old, dict(old, observations=[dict(obs, observed_at=2)]), "observed_at_changed", P)
    _check(old, dict(old, observations=[dict(obs, cancelled=True)]), "observation_cancelled", P)
    _check(old, dict(old, observations=[dict(obs, version=2)]), "old_packet_revised", P)
    hist = dict(old, observations=[dict(obs, current=False), dict(obs, observation_id=2, supersedes=1)])
    assert compare_snapshots(hist, deepcopy(hist))["status"] == "unchanged"
    hist["observations"].append(dict(obs, observation_id=3, supersedes=1))
    assert compare_snapshots(old, hist)["status"] == "uncomparable"
    old["supply"].append(dict(observation_id=1, basis_prescription_id="rx-1", meta={1: 1, "1": None}))
    assert compare_snapshots(old, deepcopy(old))["status"] == "unchanged"
    _check(old, dict(old, supply=[old["supply"][0], dict(old["supply"][1], value=12)]), "supply_changed", single=False)


def test_boundaries_and_malformed_source():
    old, secret = _base(), "synthetic-private-note"
    for patch, reason in ((dict(patient_id=9), "patient_changed"), (dict(staff_id=9), "staff_changed"),
                          (dict(staff_role="clerk"), "role_changed"), (dict(authorized=False), "permission_revoked"),
                          (dict(source_in_scope=False), "out_of_source_scope"), (dict(source_key=None), "out_of_source_scope"),
                          (dict(registered=False), "unregistered"), (dict(fetch_status="offline"), "fetch_failed"),
                          (dict(fetch_status=[]), "fetch_failed"), (dict(response_seq=5, min_response_seq=10), "stale_response"),
                          (dict(fetched_at="2026-12-30T01:00+09:00", resumed_at="2026-12-29T17:00Z"), "stale_response")):
        result = compare_snapshots(old, dict(old, inquiries=[dict(inquiry_id=secret, target_ids=[A])], **patch))
        assert result["status"] == "uncomparable" and not result["comparable"] and reason in result["boundary_reasons"]
        assert result["revision_changed"] is None and not result["targets"] and secret not in str(result)
    for patch in (dict(inquiries=dict(state="forbidden", items=[dict(inquiry_id=secret)])),
                  dict(counts=old["counts"]["items"] * 2), dict(inquiries=dict(state=[])),
                  dict(targets=[dict(target_id=A, shared_group_ids="bad")]),
                  dict(targets=[dict(target_id=A, adopted_sources=["count"])])):
        bad = dict(old, **patch)
        result = compare_snapshots(bad, bad)
        assert result["status"] == "uncomparable" and result["revision_changed"] is None and secret not in str(result)
    assert compare_snapshots(_base(targets=[]), _base(targets=[], inquiries=dict(state="forbidden")))["status"] == "uncomparable"
    hidden = _base(counts=dict(state="forbidden"), observations=[dict(observation_id=1, targets=[dict(item_key="x")])])
    hidden["targets"] = [dict(target_id=A, adopted_sources=["observations"])]
    _check(hidden, dict(hidden, observations=[]), "ambiguous_source", P, single=False)
    del old["inquiries"]
    _check(old, old, "source_missing", single=False)
    mixed = _base(targets=[dict(target_id=1, prescription_id=10, line_no=1, drug_key=A)], observations=[])
    other = dict(observation_id=2, targets=[dict(prescription_id=999, line_no=1, drug_key=A)])
    assert compare_snapshots(mixed, dict(mixed, observations=[other]))["status"] == "unchanged"
