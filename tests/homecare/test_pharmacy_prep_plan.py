"""#1723。計画処理と同じ合成例を、保存前の調剤と追加指示の検証に通す。"""
from datetime import date, timedelta
import json
from pathlib import Path

from homecare_records import InvalidFields
import pharmacy_instructions as instructions
import pharmacy_rp as rp


def _line(name, **fields):
    return {"drug_name": name, "rp_no": 1, "timings": ["morning", "evening"], "per_day": 2,
            "pack_exclusion": "", "mix_no": None, **fields}


def _manual(item, scope="line"):
    return {"status": "confirmed", "origin": {"kind": "manual"}, "targets": [{"scope": scope, "number": 1}], **item}


def test_prep_plan_server_contract():
    table = json.loads((Path(__file__).parents[1] / "fixtures/rx_prep_plan.json").read_text(encoding="utf-8"))
    assert table["synthetic"] is True
    for name, case in table["cases"].items():
        scope = case.get("scope", "line")
        mixes, lines = [], [_line("合成錠A", **case.get("line", {}))]
        if scope == "mix":
            lines = [_line(drug, mix_no=1) for drug in ("合成錠A", "合成錠B")]
            mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:1"}]
        raw = [{"group_no": 1, "positions": [1], **case["group"]}] if "group" in case else []
        bad = []
        groups, mixes = rp.clean_prep(raw, mixes, lines, bad)
        assert not bad, name
        items = [_manual(case["prior"])] if "prior" in case else []
        items.append(_manual(case["add"], scope))
        # All origins are manual and there is no pharmacist proof. No DB access is needed.
        try:
            cleaned = instructions.clean(None, items, 1, lines, groups, mixes)
        except InvalidFields as exc:
            assert exc.fields == [case.get("invalid")], name
        else:
            assert "invalid" not in case and cleaned == items, name


def test_prep_plan_server_limits():
    lines = [_line("合成錠" + str(i)) for i in range(1, 22)]
    groups = [{"group_no": i, "kind": "one_pack", "positions": [i]} for i in range(1, 22)]
    for count in (20, 21):
        bad = []
        rp.clean_prep(groups[:count], [], lines, bad)
        assert bad == ([] if count == 20 else ["prep_groups"])
    rules = [_manual({"kind": "schedule", "status": "unknown", "starts_on": (date(2026, 1, 1) + timedelta(days=i)).isoformat()})
             for i in range(240)]
    candidate = _manual({"kind": "packing", "value": {"method": "separate"}})
    assert len(instructions.clean(None, rules[:239] + [candidate], 1, lines, [], [])) == 240
    try:
        instructions.clean(None, rules + [candidate], 1, lines, [], [])
    except InvalidFields as exc:
        assert exc.fields == ["instructions"]
    else:
        raise AssertionError("241件の追加指示が受理された")
