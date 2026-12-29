"""時系列の処方パターンの読込契約。画面の実装結果とカタログの整合性は別々に扱う。"""
from datetime import date, datetime
from itertools import product

import rx_timeline_cases as catalog


def test_timeline_ids_and_references():
    assert catalog.COMPLEX["synthetic"] is True
    for table, part in zip(catalog.TABLES, catalog.PARTS, strict=True):
        low, high = part.upper().split("_")
        expected = [f"{chr(letter)}{n:02d}" for letter in range(ord(low), ord(high) + 1) for n in range(1, 7)]
        assert len(expected) == 24
        assert [case["id"] for case in table["cases"]] == expected
        assert table["synthetic"] is True and table["version"] == 1
        assert table["gaps"].keys() <= set(expected)
    for key, case in catalog.CASES.items():
        for variant in case.get("variants", [{"id": None}]):
            row = catalog.replay(key, variant["id"])
            assert row["title"] and 1716 <= row["issue"] <= 1768
            assert row["evidence"] in {"design", "report", "standard"}
            assert row["routes"] and set(row["routes"]) <= {"manual", "do", "paper", "book", "correction"}
            assert row["entry"]["source_text"] in {"present", "missing", "unspecified"}
            boundary = datetime.fromisoformat(row["as_of"])
            for source in (row["previous"], row["entry"]):
                assert source["institution"] and source["department"] and source["kind"]
                assert source["version"] >= 1 and date.fromisoformat(source["issued_on"]) <= boundary.date()
                assert set(source.get("absent", [])) <= row["lines"].keys()
            assert set(row["entry"].get("replace", {})) <= row["lines"].keys()
            assert row["events"] and case["entry"]
            for event in row["events"]:
                assert event["action"] and event["detail"] and set(event["lines"]) <= row["lines"].keys()
                assert datetime.fromisoformat(event["recorded"]) <= boundary
            for item in row["stock"]:
                assert item["id"] and item["state"] and set(item["lines"]) <= row["lines"].keys()
            answer = row["expected"]
            assert all(answer[k] for k in ("preparation", "period", "regimen", "confirmation",
                                           "reason", "destination", "forbidden"))
            targets, fixed = set(answer["targets"]), set(answer["untouched"])
            assert targets and fixed and targets.isdisjoint(fixed)
            assert targets | fixed == row["lines"].keys()
            row["lines"].clear()
            assert catalog.replay(key, variant["id"])["lines"]


def test_independent_event_order_line_identity_and_scope():
    same = catalog.replay("A01")
    assert len(same["lines"]) == 12 and same["expected"]["facts"]["manual_pack_changes"] == 0
    assert same["lines"]["A"]["pack"] == "one_pack" and same["lines"]["Z"]["pack"] == "separate"
    ends = catalog.replay("A02")
    assert ends["effective_order"] == [0, 1] and ends["recorded_order"] == [1, 0]
    assert ends["expected"]["facts"]["starts"] == {"A": "2027-01-01", "B": "2027-01-08"}
    divided = catalog.replay("D01")["lines"]
    assert divided["A"]["name"] == divided["E"]["name"]
    assert divided["A"]["timings"] != divided["E"]["timings"]
    assert divided["E"]["pack"] == "separate"
    change = catalog.replay("D04")
    old, new = change["lines"]["A"], change["entry"]["replace"]["A"]
    assert old["name"] == new["name"] and old["strength"] != new["strength"]
    for key, field, values in (("B02", "includes_visit_day", (True, False)),
                               ("B03", "covers", ("previous", "all"))):
        a, b = catalog.replay(key, "base"), catalog.replay(key, "other")
        assert a["stock"] == b["stock"] and a["stock"][0]["amount"] == 7
        assert a["events"] == b["events"] and a["lines"] == b["lines"]
        assert (a["entry"].pop(field), b["entry"].pop(field)) == values
        assert a["entry"] == b["entry"] and a["entry"]["course_days"] == 28
        assert a["expected"]["facts"] == {
            "counted_end": "2027-01-10", "forecast_end": "2027-02-07", "next": "2027-02-08"}
        if key == "B02":
            assert b["expected"]["facts"] == {
                "counted_end": "2027-01-11", "forecast_end": "2027-02-08", "next": "2027-02-09"}
        else:
            assert b["expected"]["facts"] == {
                "counted_end": "2027-01-10", "forecast_end": "2027-01-10", "next": "2027-01-11"}
    assert catalog.replay("C02")["expected"]["facts"]["days"] == {"A": 21, "B": 28}
    for key, uses in (("C03", 1), ("C04", 0)):
        facts = catalog.replay(key)["expected"]["facts"]
        assert facts == {"prescribed": 28, "delivered": 21, "course": 28, "additional_uses": uses}


def test_same_drug_and_days_only_relation_changes():
    rows = [catalog.replay(key) for key in ("E03", "E04", "E05")]
    for row, relation, total, after in zip(rows, ("add", "total", "replace"), (3, 2, 2),
                                          ("regular", "regular", "hold"), strict=True):
        assert row["entry"].pop("relation") == relation
        assert row["entry"]["days"] == {"A": 28, "T": 3}
        assert row["lines"]["A"]["product"] == row["lines"]["T"]["product"]
        assert row["expected"]["facts"] == {"overlap_daily": total, "after": after}
    for field in ("routes", "previous", "as_of", "lines", "events", "stock", "entry"):
        assert rows[0][field] == rows[1][field] == rows[2][field]
    assert catalog.replay("E01")["expected"]["facts"]["copy"] == ["A"]
    assert catalog.replay("E02")["previous"]["separate"][0]["kind"] == "temporary"
    assert catalog.replay("F02")["entry"]["actual_discharge"] is None
    assert catalog.replay("F04")["entry"]["restart"] is None
    papers = catalog.replay("F06")
    assert papers["events"][0]["detail"]["site"] != papers["entry"]["site"]


def test_calendar_exceptions_and_delivery_sources():
    year_end = catalog.replay("G01")
    assert year_end["lines"]["A"]["directions"]["interval_days"] == 2
    dates = year_end["expected"]["facts"]["dates"]
    assert dates["A"] == ["2026-12-31", "2027-01-02", "2027-01-04"]
    assert dates["B"] == ["2026-12-31", "2027-01-01", "2027-01-03"]
    weekly = catalog.replay("G02")
    assert weekly["lines"]["A"]["schedule"]["weekdays"] == ["mon"]
    assert weekly["expected"]["facts"] == {
        "suggested_days": None, "suggested_end": None, "days_writes": 0, "quantity": 6}
    observed = catalog.pending({})["G02"]
    assert observed["gap"]["kind"] == "reproduced" and observed["ui"] == "not_run"
    assert catalog.replay("G04")["expected"]["facts"] == {"on_days": 3, "off_days": 4}
    assert catalog.replay("G06")["entry"]["source_text"] == "missing"
    for choice, record, code in (("inquire", "62,1", "inquiry"), ("inform", "62,2", "reduce_inform")):
        paper = catalog.replay("H01", choice)
        assert paper["entry"]["records"] == [record] and paper["entry"]["days"] == 28
        assert paper["expected"]["facts"]["procedure"] == code
        assert paper["expected"]["confirmation"] == "62で指定された手順を表示"
    assert catalog.replay("H02", "matched")["expected"]["facts"]["current_days"] == 14
    assert catalog.replay("H02", "conflict")["expected"]["facts"]["current_days"] is None
    assert catalog.replay("H03")["expected"]["facts"]["current_days"] is None
    assert catalog.replay("H04")["expected"]["facts"]["current_fill"] is None
    assert catalog.replay("H05")["expected"]["facts"]["origins"] == ["f1", "f2"]
    assert catalog.replay("H06")["expected"]["facts"] == {"courses": 1, "deliveries": 2}


def test_all_72_ids_and_independent_replay():
    assert list(catalog.CASES) == [f"{group}{n:02d}" for group in "ABCDEFGHIJKL" for n in range(1, 7)]
    inputs = [(key, variant["id"]) for key, case in catalog.CASES.items()
              for variant in case.get("variants", [{"id": None}])]
    snapshots = {pair: catalog.replay(*pair) for pair in inputs}
    assert len(snapshots) == len(inputs) == 83
    for pair in reversed(inputs):
        row = catalog.replay(*pair)
        row["events"][0]["detail"].clear()
        row["entry"].clear()
        row["expected"]["targets"].clear()
        assert catalog.replay(*pair) == snapshots[pair]
    assert set(catalog.GAPS) < catalog.pending({}).keys()
    assert catalog.pending({})["I01"] == {"issue": catalog.CASES["I01"]["issue"], "gap": None, "ui": "not_run"}


def test_preparation_external_and_injection_contrasts():
    assert catalog.replay("I01")["stock"][0]["lines"] == ["A", "B"]
    split = catalog.replay("I02")["lines"]
    assert split["A"]["source_line"][2] == split["E"]["product"]
    assert split["A"]["directions"]["groups"] == [["crush", [1]]] and split["E"]["pack"] == "separate"
    assert catalog.replay("I06")["stock"][0]["state"] == "collection_unknown"
    assert catalog.replay("J01")["expected"]["facts"]["starts"] == {"A": "2027-01-04", "T": None}
    prn = catalog.replay("J02")["entry"]
    assert prn["minimum_minutes"] == {"A": 90, "B": 180} and prn["times"] == {"A": 3, "B": 2}
    assert catalog.replay("J04")["expected"]["facts"]["times"] == {"A": "noon", "B": "evening"}
    tea = catalog.replay("J06")
    assert tea["lines"]["A"]["quantity"] == "7" and tea["entry"]["days"] is None
    assert catalog.replay("K01")["expected"]["facts"]["administration_date"] is None
    rate = catalog.replay("K03")
    assert rate["events"][1]["effective"] < rate["entry"]["at"] < rate["events"][1]["recorded"] <= rate["as_of"]
    assert rate["expected"]["facts"] == {"rate": 2, "since": "2027-01-04T14:30"}
    assert catalog.replay("K04")["lines"]["T"]["source_line"][0] == 2
    assert catalog.replay("K05")["expected"]["facts"]["comparable"] is False


def test_four_drugs_keep_their_keys_through_correction_and_reread():
    contrasts = set()
    for variant in catalog.CASES["L01"]["variants"]:
        key = variant["id"]
        original = catalog.replay("L01", key)
        lines, entry = original["lines"], original["entry"]
        assert entry["prescribed_days"]["A"] == 28 and entry["delivered_days"]["A"] == 21
        assert entry["timing"] == {"B": "evening"} and lines["B"]["timings"] == ["morning"]
        assert entry["role"] == {"C": "temporary"} and lines["C"]["days"] == 3
        old, counted = original["stock"]
        assert counted["id"] == entry["stock_source"] and counted["amount"] == 7
        assert old["id"] == original["events"][1]["detail"]["old_pack"]
        same = lines["A"]["rp"] == lines["B"]["rp"]
        shared = lines["A"]["group"] == lines["B"]["group"]
        assert old["lines"] == (["A", "B"] if shared else ["B"])
        contrasts.add((old["state"], same, shared))
        for step, version, order in (("reorder", 2, "DCBA"), ("correct", 3, "BDAC"), ("reread", 3, "CADB")):
            row = catalog.replay("L01", key, step=step)
            assert row["entry"]["version"] == version
            assert row["entry"].get("note") == ("合成の注記訂正" if version == 3 else None)
            assert row["lines"] == lines and list(row["lines"]) == list(order)
            assert row["stock"] == original["stock"]
            assert row["expected"] == original["expected"]
            assert row["expected"]["targets"] == ["A", "B", "C"] and row["expected"]["untouched"] == ["D"]
            assert row["expected"]["facts"] == {
                "same_rp": same, "shared_pack": shared, "carry": ["A", "B", "D"],
                "inspect": old["lines"] if old["state"] == "present" else []}
    assert contrasts == set(product(("present", "collected"), (True, False), (True, False)))


def test_recovery_after_previous_omission_and_repeated_input():
    omitted = catalog.replay("L02")
    assert omitted["previous"]["absent"] == omitted["entry"]["absent"] == ["A"]
    assert omitted["events"][1]["detail"]["reason"] == "residual"
    assert catalog.replay("L03")["expected"]["facts"] == {"original": 28, "answered": 21, "book": 28}
    assert catalog.replay("L04")["expected"]["facts"]["writes"] == 0
    assert catalog.replay("L05")["expected"]["facts"]["writes"] == 0
    duplicate = catalog.replay("L06")
    assert {event["detail"]["request"] for event in duplicate["events"]} == {duplicate["entry"]["request"]}
    assert duplicate["expected"]["facts"]["registrations"] == 1


def test_pending_ui_results_are_not_catalog_expectations():
    rows = catalog.pending({})
    assert rows.keys() == catalog.CASES.keys()
    assert all(row["ui"] == "not_run" for row in rows.values())
    assert rows["A01"]["gap"]["kind"] == "reported"
    assert "A01" not in catalog.pending({"A01": "passed"})
    assert catalog.pending({"A01": "failed"})["A01"]["ui"] == "failed"
    assert not any("gap" in row["expected"] or "ui" in row["expected"] for row in catalog.CASES.values())


def test_original_entry_and_rework_baselines_are_separate():
    sheet = catalog.read("../../evaluation/rx_entry_cases.json")
    display = catalog.read("rx_display_cases.json")
    assert len(catalog.COMPLEX["cases"]) == 25
    assert len(display["cases"]) == 16 and len(display["rework_scenarios"]) == 6
    assert sheet["conditions"]["field_trials"] is None
    baseline = [run for case in sheet["cases"].values() for run in case["baseline"]]
    assert len(sheet["cases"]) == 11 and len(baseline) == 14
    assert all(run.get("elapsed_ms") is None for run in baseline)
    assert set(sheet["cases"]).isdisjoint(catalog.CASES)
