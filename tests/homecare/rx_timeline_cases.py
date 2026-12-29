"""時系列の合成入力を、行の並びに依存しないケースIDと薬のキーで読む。製品の計算は呼び出さない。"""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PARTS = ("a_d", "e_h", "i_l")


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("duplicate key in timeline fixture")
    return data


def read(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"), object_pairs_hook=_unique)


COMPLEX = read("rx_complex_cases.json")
TABLES = [read(f"rx_timeline_cases_{part}.json") for part in PARTS]
BASE = TABLES[0]
LINES = _unique([(key, value) for table in TABLES for key, value in table["lines"].items()])
CASES = _unique([(row["id"], row) for table in TABLES for row in table["cases"]])
GAPS = _unique([(key, value) for table in TABLES for key, value in table["gaps"].items()])


def _line(key):
    """Reuse X01 inputs, never its scored results. Keep the original case and line for QR comparisons."""
    row = deepcopy(LINES[key])
    if "reference" in row:
        case = COMPLEX["cases"][row["reference"]]
        manual = COMPLEX["profiles"][case["profile"]]["manual"]
        if not 1 <= row["position"] <= len(manual):
            raise ValueError(key)
        row["source_line"] = deepcopy(manual[row["position"] - 1])
        row["directions"] = deepcopy(case["manual"])
    if isinstance(row.get("pack"), dict):
        case = COMPLEX["cases"][row["pack"]["group_ref"]]
        row["pack"] = case["manual"]["groups"][0][0]
    return row


def replay(case_id, variant=None, *, step=None):
    """Return a fresh scenario. 'missing' means unreadable source and 'unspecified' means no explicit value."""
    row = deepcopy(CASES[case_id])
    variants = _unique([(item["id"], item) for item in row.pop("variants", [])])
    if variants or variant is not None:
        option = variants[next(iter(variants)) if variant is None else variant]
        row["variant"] = option["id"]
        row["entry"].update(option.get("entry", {}))
        row["lines"].update(option.get("lines", {}))
        stock = _unique([(item["id"], item) for item in row["stock"]])
        for lot, update in option.get("stock", {}).items():
            stock[lot].update(update)
        row["expected"].setdefault("facts", {}).update(option["facts"])
    if step is not None:
        steps = _unique([(item["id"], item) for item in row["replays"]])
        change = steps[step]
        order = change["order"]
        if len(order) != len(row["lines"]) or set(order) != row["lines"].keys():
            raise ValueError("invalid line order")
        row["lines"] = {key: row["lines"][key] for key in order}
        row["entry"].update({k: change[k] for k in ("version", "note") if k in change})
    row["as_of"] = row.get("as_of", BASE["as_of"])
    row["previous"] = {**BASE["previous"], **row["previous"]}
    row["entry"] = {**BASE["current"], **row["entry"]}
    for source in (row["previous"], row["entry"]):
        source.update(BASE["sites"][source["site"]])
    row["lines"] = {key: _line(ref) for key, ref in row["lines"].items()}
    if "replace" in row["entry"]:
        row["entry"]["replace"] = {key: _line(ref) for key, ref in row["entry"]["replace"].items()}
    # The two orders are independent. Ties preserve the order on the source.
    for key in ("effective", "recorded"):
        row[key + "_order"] = sorted(range(len(row["events"])),
                                     key=lambda i: datetime.fromisoformat(row["events"][i][key]))
    return row


def pending(ui_results):
    """A catalog check or an isolated reproduction does not settle a UI acceptance result (#1735)."""
    return {key: {"issue": case["issue"], "ui": ui_results.get(key, "not_run"), "gap": deepcopy(GAPS.get(key))}
            for key, case in CASES.items() if ui_results.get(key) != "passed"}
