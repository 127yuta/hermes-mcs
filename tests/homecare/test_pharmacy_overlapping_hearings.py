"""原文の選択をずらしたときも、同じ発言の共有範囲を守る。"""
import pytest

import pharmacy_hearings
import pharmacy_wishes
from homecare_store import Conflict
from test_pharmacy_hearing_delivery import output_entry, write
from test_pharmacy_record_disclosure import QUOTE, TEXT, register, setup_record
from test_pharmacy_reuse import choice, post, read, save, select, sources
from test_pharmacy_visit_report import world as world

START = TEXT.index(QUOTE)
END = START + len(QUOTE)


def put(w, visit, **extra):
    db, patient, key = w.db, w.pid, visit["visit_id"]
    src = next(s for s in sources(db, patient, key)["sources"] if s["field"] == "consultation")
    base = dict(start=START, end=END, purposes=["record", "profile", "doctor", "care_manager"])
    fact, = post(db, w.pharmacist, patient, key, facts=[select(src, **(base | extra))])
    return w.pharmacist, patient, key, fact


def ranges(w, args):
    return [t["ranges"] for t in read(w.db, *args)["targets"] if t["purpose"] == "doctor"]


def whole(w):
    facts = pharmacy_hearings.available(w.db, w.pid, "doctor")
    return pharmacy_wishes.allowed_facts(w.db, w.pid, "doctor", facts)


@pytest.mark.parametrize("mode", ["withdraw", "purpose", "wish"])
def test_shifted_start_and_patient_alias_cannot_release_a_restricted_statement(world, mode):
    visit, _ = setup_record(world)
    if mode == "withdraw":
        args = put(world, visit)
        post(world.db, *args[:3], op="withdraw", id=args[-1], expected_version=1, reason="合成の撤回")
    elif mode == "purpose":
        args = put(world, visit, purposes=["record"])
    else:
        args, _, _ = register(world, visit, None)
    duplicate = put(world, visit, start=START + 1, speaker_name="ご本人")
    world.generate(world.open(visit))
    assert not whole(world) and not ranges(world, duplicate)
    if mode == "purpose":
        replacement = put(world, visit, supersedes=args[-1], expected_version=1, reason="合成の訂正")
        assert whole(world) == {duplicate[-1], replacement[-1]}
        assert ranges(world, duplicate) == [[[0, len(QUOTE) - 1]]]


def test_recheck_only_intersection_on_write_and_preserve_other_sources(world):
    visit, _ = setup_record(world)
    full = put(world, visit, start=0, end=len(TEXT))
    draft = world.generate(world.open(visit))
    pending = choice(world.db, full, "doctor", start=START, end=START + 1)
    restricted, _, wish = register(world, visit, None)
    assert ranges(world, full) == [[[0, START], [END, len(TEXT)]]]
    with pytest.raises(Conflict, match="version_conflict"):
        save(world.db, pending)
    with pytest.raises(ValueError, match="invalid_fields"):
        save(world.db, choice(world.db, full, "doctor", start=START - 1, end=START + 1))
    day = put(world, visit, start=START + 1, observed_on="2026-12-09")
    family = put(world, visit, start=START + 1, speaker="family", speaker_name="合成の家族")
    assert whole(world) == {day[-1], family[-1]}
    save(world.db, choice(world.db, full, "doctor", start=0, end=START))
    confirmed = world.confirm(world.get(draft))
    assert confirmed["values"]["key_message"] == TEXT[:START]
    write(world, "pharmacy/wish.record", patient=world.pid, supersedes=wish, expected_version=wish,
          values=dict(response="stated", fact_id=restricted[-1], fact_version=1, sharing="selected",
                      purposes=["doctor"], reason="合成の再確認"))
    assert whole(world) == {day[-1], family[-1], full[-1], restricted[-1]}
    assert not world.get(draft)["problems"]


def test_same_sentence_at_a_different_position_keeps_its_permission(world):
    visit = world.visit()
    world.coverage()
    world.record(visit, consultation=QUOTE + "。" + QUOTE + "。")
    put(world, visit, start=0, end=len(QUOTE), purposes=["profile"])
    other = put(world, visit, start=len(QUOTE) + 1, end=len(QUOTE) * 2 + 1)
    world.generate(world.open(visit))
    assert whole(world) == {other[-1]} and ranges(world, other) == [[[0, len(QUOTE)]]]


def test_new_restriction_checks_a_previously_adopted_subrange(world):
    visit, _ = setup_record(world)
    shifted = put(world, visit, start=START + 1, speaker_name="合成の別名")
    draft = world.generate(world.open(visit))
    save(world.db, choice(world.db, shifted, "doctor", end=len(QUOTE) - 1))
    confirmed = world.confirm(world.get(draft))
    register(world, visit, None)
    assert any(code == "pharmacy.hearing" for code, _ in world.get(draft)["changed"])
    with pytest.raises(Conflict, match="evidence_missing"):
        write(world, "document.output", **output_entry(confirmed))
