"""単独調製印の差・未読・旧確認契約を完全合成処方で検証する。"""
from copy import deepcopy
from unittest.mock import patch

import pytest
import pharmacy_copy as compare
import pharmacy_entry_summary as summarize
import pharmacy_prescriptions as rx
from rx_testkit import line


@pytest.fixture
def editor():
    from test_pharmacy_prior_instructions import TestPriorInstructions
    c = TestPriorInstructions("test_previous_do_and_history_copy_compare_with_the_selected_partner_only")
    c.setUp()
    try:
        yield c
    finally:
        c.doCleanups()


def read(c, record):
    return rx.prescription(c.db, record["prescription_id"], for_review=True, positions=True,
                           include_instruction_state=True, include_empty_instructions=True)


def compared(a, b):
    return {"previous": {k: a[k] for k in ("prescription_id", "version")}, "comparison_state": "ok",
            **compare.course_details(a, b, generics=None, include_line_pairs=True)}


def computed(a, b):
    payload = compared(a, b)
    snap = deepcopy((a, b, payload))
    result = summarize.summarize_entry(b, comparison=payload)
    assert (a, b, payload) == snap
    return result


def oral(n, **extra):
    return line(f"合成薬{n}", drug_code=str(690000010 + n), days=7, **extra)


def group():
    return {"group_no": 1, "kind": "one_pack", "positions": [1, 2],
            "timings": ["evening"], "note": "", "label": ""}


@pytest.mark.parametrize("key,extra", [("one_pack", {"days": 7}), ("mixing", {"form": "3", "unit": "g"})])
@pytest.mark.parametrize("add", [True, False])
def test_real_standalone_change_counts_once(editor, key, extra, add):
    def values(enabled):
        return [line("合成薬A", drug_code="690000011", **extra, **{key: enabled})]
    a = read(editor, editor.save(lines=values(not add)))
    b = read(editor, editor.save(lines=values(add), issued_on="2026-12-22"))
    assert bool(a["lines"][0][key]) != bool(b["lines"][0][key])
    assert a["prep_groups"] == b["prep_groups"] == a["mixes"] == b["mixes"] == []
    before = editor.db.total_changes
    result = computed(a, b)
    assert editor.db.total_changes == before
    d = result["dispensing"]
    assert (d["total_drugs"], d["changed_count"], d["same_count"], d["uncomparable_count"]) == (1, 1, 0, 0)
    ref, = result["references"]["dispensing_changed"]
    assert ref["position"] == b["lines"][0]["position"]
    assert ref["source"]["prescription_id"] == a["prescription_id"]
    assert ref["source"]["version"] == a["version"]
    assert ref["source"]["position"] == 1


def test_normal_group_removal_not_double_counted(editor):
    rows = [oral(1), oral(2)]
    a = read(editor, editor.save(lines=rows, prep_groups=[group()]))
    b = read(editor, editor.save(lines=rows, issued_on="2026-12-22"))
    plain = compare.course_details(a, b, generics=None)
    assert "line_pairs" not in plain and len(plain["marks"]["groups"]) == 1
    assert "standalone_preparation_comparison" not in compared(a, b)
    d = computed(a, b)
    assert (d["dispensing"]["changed_count"], d["dispensing"]["same_count"]) == (2, 0)
    assert {r["position"] for r in d["references"]["dispensing_changed"]} == {1, 2}


@pytest.mark.parametrize("collection", ["prep_groups", "mixes"])
def test_missing_collection_is_not_proven_same(editor, collection):
    a = read(editor, editor.save(lines=[oral(1)]))
    b = read(editor, editor.save(lines=[oral(1)], issued_on="2026-12-22"))
    del b[collection]
    d = computed(a, b)["dispensing"]
    assert (d["same_count"], d["uncomparable_count"]) == (0, 1)


@pytest.mark.parametrize("null", [False, True])
def test_lost_group_collection_is_not_removal(editor, null):
    rows = [oral(1), oral(2)]
    a = read(editor, editor.save(lines=rows, prep_groups=[group()]))
    b = read(editor, editor.save(lines=rows, prep_groups=[group()], issued_on="2026-12-22"))
    if null:
        b["prep_groups"] = None
    else:
        del b["prep_groups"]
    d = computed(a, b)["dispensing"]
    assert (d["changed_count"], d["same_count"], d["uncomparable_count"]) == (0, 0, 2)


def test_standalone_change_follows_proved_product_after_reorder(editor):
    a = read(editor, editor.save(lines=[oral(1), oral(2)]))
    b = read(editor, editor.save(lines=[oral(2, one_pack=True), oral(1)], issued_on="2026-12-22"))
    result = computed(a, b)
    assert (result["dispensing"]["changed_count"], result["dispensing"]["same_count"]) == (1, 1)
    ref, = result["references"]["dispensing_changed"]
    assert (ref["drug_name"], ref["position"], ref["source"]["position"]) == ("合成薬2", 1, 2)


def test_standalone_change_outside_same_rp_existing_group(editor):
    a = read(editor, editor.save(lines=[oral(1), oral(2), oral(3)], prep_groups=[group()]))
    b = read(editor, editor.save(lines=[oral(1), oral(2), oral(3, one_pack=True)],
                             prep_groups=[group()], issued_on="2026-12-22"))
    result = computed(a, b)
    assert (result["dispensing"]["changed_count"], result["dispensing"]["same_count"]) == (1, 2)
    ref, = result["references"]["dispensing_changed"]
    assert ref["position"] == 3


def test_legacy_preview_and_digest_unchanged(editor):
    a = read(editor, editor.save(lines=[oral(1, one_pack=True)]))
    values = editor.values(lines=[oral(1)])
    before = editor.db.total_changes
    shown = editor.preview(values)
    with patch.object(compare, "_standalone_preparation_comparison", return_value={}):
        legacy = editor.preview(values)
    assert editor.db.total_changes == before
    assert shown == legacy and shown["digest"] == legacy["digest"]
    assert "standalone_preparation_comparison" not in shown
    b = read(editor, editor.save(lines=[oral(1)], issued_on="2026-12-22"))
    old = compare.course_details(a, b, generics=None)
    now = compare.course_details(a, b, generics=None, include_line_pairs=True)
    assert old == {"differences": now["differences"], "marks": now["marks"]}
    assert now["standalone_preparation_comparison"]["items"] == [
        {"kind": "one_pack", "status": "different", "before": True, "after": False,
         "previous_positions": [1], "current_positions": [1]}]


def test_missing_mix_collection_keeps_known_pack_change(editor):
    a = read(editor, editor.save(lines=[oral(1, one_pack=True)]))
    b = read(editor, editor.save(lines=[oral(1)], issued_on="2026-12-22"))
    del b["mixes"]
    addon = compared(a, b)["standalone_preparation_comparison"]
    assert addon["unavailable_collections"] == ["mixes"]
    assert [(x["kind"], x["status"]) for x in addon["items"]] == [
        ("one_pack", "different"), ("mixing", "uncomparable")]
    result = computed(a, b)
    assert result["dispensing"]["uncomparable_count"] == 1
    ref, = result["references"]["dispensing_uncomparable"]
    assert {"one_pack", "mixing_uncomparable"} <= set(ref["basis_kinds"])


def test_mixture_membership_not_double_counted(editor):
    rows = [line("合成外用薬A", drug_code="690000021", form="3", unit="g"),
            line("合成外用薬B", drug_code="690000022", form="3", unit="g")]
    mix = {"mix_no": 1, "rp_no": 1, "ratio_text": "1:1", "note": ""}
    a = read(editor, editor.save(lines=[dict(r, mix_no=1) for r in rows], mixes=[mix]))
    b = read(editor, editor.save(lines=rows, issued_on="2026-12-22"))
    comp = compared(a, b)
    assert "standalone_preparation_comparison" not in comp
    assert len(comp["marks"]["mixes"]) == 1
    assert computed(a, b)["dispensing"]["changed_count"] == 2


def test_no_additional_preparation_evidence_for_another_patient(editor):
    a = read(editor, editor.save(lines=[oral(1, one_pack=True)]))
    b = read(editor, editor.save(lines=[oral(1)], issued_on="2026-12-22"))
    b["patient_id"] = a["patient_id"] + 1
    assert "standalone_preparation_comparison" not in compared(a, b)

def test_unproved_correspondence_does_not_link_a_different_product(editor):
    a = read(editor, editor.save(lines=[oral(1)]))
    b = read(editor, editor.save(lines=[dict(oral(1), drug_code="690000099", one_pack=True)],
                                issued_on="2026-12-22"))
    payload = compared(a, b)
    assert not payload["line_pairs"]
    item, = payload["standalone_preparation_comparison"]["items"]
    assert item["status"] == "uncomparable" and item["previous_positions"] == []
    result = summarize.summarize_entry(b, comparison=payload)
    ref, = result["references"]["dispensing_uncomparable"]
    assert ref["source"] is None


def test_unread_mixture_collection_null_is_not_removal(editor):
    rows = [line("合成外用薬A", drug_code="690000021", form="3", unit="g"),
            line("合成外用薬B", drug_code="690000022", form="3", unit="g")]
    mix = {"mix_no": 1, "rp_no": 1, "ratio_text": "1:1", "note": ""}
    a = read(editor, editor.save(lines=[dict(r, mix_no=1) for r in rows], mixes=[mix]))
    b = read(editor, editor.save(lines=[dict(r, mix_no=1) for r in rows], mixes=[mix], issued_on="2026-12-22"))
    b["mixes"] = None
    d = computed(a, b)["dispensing"]
    assert (d["changed_count"], d["same_count"], d["uncomparable_count"]) == (0, 0, 2)
