"""旧包の確認先は旧行・時点・現物を取り違えない。完全合成。"""
import pharmacy_order_packet_links as links


def test_return_to_each_verified_packet_and_each_unobserved_dose():
    target = dict(prescription_id=4, prescription_version=2, position=7, instruction_version=3)
    change = dict(number=1, relation="replace")
    previous = dict(prescription_id=4, version=2, position=1)
    item = dict(position=2, relation="replace", confirmation="confirmed", previous=previous)
    day = "2026-12-09"
    observed = dict(day=day, timing="evening", packets=1, matched_targets=[target], place="合成の居間",
                    place_kind="calendar", observation_id=8, version=2)
    other = dict(observed, observation_id=9, place="合成の寝室")
    slot = dict(day=day, timing="evening", target=target, change=change,
                evidence=dict(state="confirmed", candidates=[observed, other], unconfirmed=[]))
    missing = dict(slot, timing="morning", evidence=dict(state="unconfirmed", candidates=[],
                   unconfirmed=[dict(reason="no_observation", target_lines=[target])]))
    scope = dict(origin="packet_impact", prescription_id=7, prescription_version=1, incomplete_history=False,
                 complete=False, indefinite_unconfirmed=[], pending=[], slots=[missing, slot])
    proofs = {("line:2", 1, "replace", ("versioned", 4, 2, 1), (4, 2, 7, 3), day, when)
              for when in ("morning", "evening")}

    def read():
        return links.references(scope, "line:2", {"prescription_id": 7}, 1, [item], proofs)

    morning, one, two = read()
    assert morning == dict(day=day, timing="morning", number=1, target=target, state="unconfirmed")
    assert [(r["timing"], r["observation_id"], r["observation_version"], r["place"]) for r in (one, two)] == [
        ("evening", 8, 2, "合成の居間"), ("evening", 9, 2, "合成の寝室")]
    other["observation_id"] = 8
    assert read() == [morning]
    target["instruction_version"] = 4
    assert read() == []
