"""手帳の一部だけを採用できる場合も、原本での位置、出所、旧キーを保つ。すべて合成。"""
from __future__ import annotations

import pytest

import pharmacy_read_mappings as mappings
import pharmacy_read_session as session
import pharmacy_rx_products as products
import pharmacy_techo as techo
from techo_testkit import encode, example, oral_rp, split
from test_pharmacy_read_session import scan, world as world


def mixed_sections():
    # 同日2人の医師、前日の他局、前々日の自局。1人目は患者等が作成した医師の区切り。
    base = example(date="R061203")
    unrelated = oral_rp(1, name="候補外の合成薬", usage="候補外の用法", code="690000099")
    first = [*base[:6], "55,候補外の医師,合成科,2", *unrelated]
    drug, usage = oral_rp(2)
    own = [base[6], drug, "281,2,本文非採用,2", drug, usage, "391,2,本文非採用,1"]
    other = [*example(date="R061202", pharmacy="11,合成薬局,13,4,9000002,,,,1")[2:7], *unrelated]
    last = [*example(date="R061201")[2:7], *oral_rp(1)]
    return [*first, *own, *other, *last]


@pytest.mark.parametrize("cut,reverse", [(None, False), (7, False), (11, True)])
def test_rejected_sections_never_change_original_positions_or_disclose_their_contents(world, cut, reverse):
    rows = mixed_sections()
    data = encode(rows)
    digest = techo.parse(techo.assemble([techo.read_part(data)])["documents"][0])["digest"]
    pieces = split(rows, cut) if cut else [data]
    before = world["db"].total_changes
    result = scan(world, pieces[::-1] if reverse else pieces)
    assert world["db"].total_changes == before
    assert (result["reason"], result["prescription_count"], result["rp_count"], result["line_count"]) == (
        "complete", 4, 4, 5)
    first, own, other, last = result["drafts"]
    assert [first["blocked"], other["blocked"]] == ["creator_unverified", "not_own_pharmacy"]
    assert all(d["read_id"] is d["record"] is None for d in (first, other))
    document, = world["store"]._scans[result["scan_id"]].completed
    assert [entry.read is None for entry in document.drafts] == [True, False, True, False]
    for value in (repr(result), *(entry.shown for entry in document.drafts)):
        assert "候補外" not in value and "本文非採用" not in value
    for draft, position, dispensing, date, original_rps in (
        (own, 2, 1, "2024-12-03", (2, 2)), (last, 4, 3, "2024-12-01", (1,))
    ):
        held = world["store"].read(draft["read_id"], staff_id=world["clerk"], patient_id=world["patient"], allowed=None)
        assert held.read_key == session.read_key(digest, position - 1)
        assert (held.source_position, held.dispensing_no, held.dispensed_on) == (position, dispensing, date)
        assert (held.source_kind, held.source_version, held.own_pharmacy) == ("techo", "08", True)
        assert held.source_institution_code == "1319100001" and held.source_institution == "合成医療法人 合成病院"
        assert tuple(line.rp_no for line in held.source_lines) == original_rps
        assert tuple(line["rp_no"] for line in draft["record"]["lines"]) == (1,) * len(original_rps)
    assert {c["record"] for c in own["checks"] if c["kind"] == "not_transcribed"} == {"281", "391"}
    assert not any(c["kind"] == "not_transcribed" for c in last["checks"])


def test_rejected_sections_do_not_enter_drug_or_usage_lookups(world, monkeypatch):
    codes, queries, texts = set(), [], set()
    get_products, get_mappings = products._lookup, mappings.for_scan

    def lookup(values):
        codes.update(values)
        return get_products(values)

    def usage(db, values):
        texts.update(values)
        return get_mappings(db, values)

    def candidates(by_code, by_name):
        queries.append((by_code, by_name))
        return {}

    monkeypatch.setattr(products, "_lookup", lookup)
    monkeypatch.setattr(mappings, "for_scan", usage)
    monkeypatch.setattr(session, "_candidate_lookup", candidates)
    rows = [*mixed_sections(), "5,R061130,8", *example()[3:7], *oral_rp(1, code_type="1", code=""),
            *oral_rp(2, code_type="4", code="9990000F9999")]
    result = scan(world, [encode(rows)])
    assert result["drafts"][-1]["blocked"] == "creator_unverified"
    assert codes == {"690000001"} and texts == {"【分２ 朝夕食後服用】"} and queries == [(set(), set())]


@pytest.mark.parametrize("broken", ["301,2,用法,7,日分,1,1,,1", "281,1,補足,2", "411,情報,1"])
def test_an_invalid_structure_rejects_every_section(world, broken):
    before = world["db"].total_changes
    answer = scan(world, [encode([*mixed_sections(), broken])])
    assert answer["reason"] == "malformed" and answer["unreadable"] == 1
    assert answer["drafts"] == [] and not world["store"]._reads
    assert world["db"].total_changes == before


def test_even_an_unaccepted_pharmacy_document_must_match_the_patient(world):
    other = example(patient=example()[1].replace("花子", "次郎"), pharmacy="11,合成薬局,13,4,9000002,,,,1")
    before = world["db"].total_changes
    answer = scan(world, [encode(mixed_sections()), encode(other)])
    assert answer["blocked"] == "patient_mismatch" and answer["drafts"] == []
    assert not world["store"]._reads and world["db"].total_changes == before
