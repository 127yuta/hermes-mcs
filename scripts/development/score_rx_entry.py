"""Score anonymous attempts on synthetic prescriptions (#1618, #1648).

Use --template A for a blank observation. Supply one JSON object per line on stdin.
Start at method selection. End at the displayed creation, edit, link, or interruption.
Record elapsed milliseconds, including retries and fallback. Leave missing times null.
Use source=dom for automated DOM runs, browser for synthetic browser trials, device
for physical device tests, prototype for mockups and field for staff observations.
Only field trials qualify for the speed target. Mark estimated times timing=estimated
so they never enter measured statistics. Older measured forms need no timing field.
Use a separate file per test setup (build pair, print conditions and equipment).
"""
from collections import Counter, defaultdict
import json
from statistics import median
import sys

# Match #585's small-sample display. Ten measured correct attempts is a reporting
# threshold for a speed comparison, not the 30-start target for physical QR trials.
SMALL = 10
QR = ("handbook", "paper")
ROUTES = {
    "A": ("handbook", "create"), "B": ("handbook", "create"), "C": ("handbook", "create"),
    "D": ("manual", "create"), "E7": ("copy", "create"), "E14": ("copy", "create"),
    "F": ("handbook", "create"), "G": ("handbook", "create"), "H": ("handbook", "create"),
    "I": ("handbook", "link"), "J": ("manual", "edit"),
}
GROUPS = {
    "source": ("dom", "browser", "prototype", "device", "field"),
    "case": tuple(ROUTES),
    "role": ("clerk", "pharmacist"), "device": ("phone", "tablet", "desktop"),
    "browser": ("chrome", "safari", "none"), "input": ("keyboard", "touch", "mouse", "assistive"),
    "phase": ("first", "practiced"), "order": ("AB", "BA"), "version": ("before", "after"),
    "medium": ("manual", "copy", *QR), "goal": ("create", "link", "edit"),
}
DIMENSIONS = (*GROUPS, "width", "height")
NOT_STARTED = ("unreachable", "not_run")
OUTCOMES = ("correct", "wrong", "interrupted", "failed", *NOT_STARTED)
REASONS = ("camera_denied", "unreadable", "incomplete", "unsupported", "unavailable", "permission", "timeout",
           "network", "unknown_result", "validation", "conflict", "mistake", "cancelled", "interruption", "other")
INCIDENTS = ("wrong_patient", "wrong_drug", "wrong_strength", "wrong_digit", "wrong_quantity", "wrong_unit",
             "omission", "wrong_instruction", "stale_instruction", "duplicate", "lost_edits", "carryover")
TIMES = ("complete_ms", "corrected_ms", "elapsed_ms", "wait_ms")
# Optional in older sheets. Keep pixel distance separate from scroll round trips.
ADDED_COUNTS = ("clicks", "selects", "scroll_px", "tabs", "enters", "drug_searches", "usage_searches",
                "create_requests", "update_requests", "link_requests")
COUNTS = ("retakes", "extra_pages", "corrected_fields", "keys", "characters", "taps", "scrolls", "reentries",
          "hesitations", "reviews", "safety_checks", *ADDED_COUNTS)
FIELDS = {*DIMENSIONS, *COUNTS, *TIMES, "timing", "outcome", "reason", "incidents", "fallback", "matched_after", "fatigue"}


def template(case):
    """Leave unmeasured observations blank. An empty form is never itself a trial."""
    if case not in GROUPS["case"]:
        raise ValueError("unknown case")
    medium, goal = ROUTES[case]
    return {**dict.fromkeys(sorted(FIELDS)), "case": case, "medium": medium,
            "goal": goal, "incidents": [], "fallback": False}


def _number(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def _route_valid(row):
    case, medium, reason = row["case"], row["medium"], row["reason"]
    initial, goal = ROUTES[case]
    # Paper can repeat the QR entry tasks. Linking an existing order requires the handbook.
    repeat_on_paper = medium == "paper" and initial == "handbook" and goal == "create"
    if row["goal"] != goal or (medium != initial and not repeat_on_paper):
        return False
    if reason in ("camera_denied", "unreadable", "incomplete") and (medium not in QR or row["outcome"] in NOT_STARTED):
        return False
    if row["outcome"] in NOT_STARTED:
        return (not row["fallback"] and not row["incidents"] and reason is not None
                and all(row[k] is None for k in (*TIMES, *COUNTS, "matched_after", "fatigue")))
    success, fallback = row["outcome"] == "correct", row["fallback"]
    if (not success or fallback) and reason is None:
        return False
    if success:
        target = {"create": "create_requests", "link": "link_requests", "edit": "update_requests"}[goal]
        if row[target] == 0 or (goal != "create" and row["create_requests"]):
            return False
    matched = row["matched_after"]  # 0 = first capture, 1 = after one retake, null = never
    if medium not in QR:
        return not (fallback or matched is not None or row["complete_ms"] is not None
                    or row["retakes"] or row["extra_pages"])
    if success and fallback and case in ("H", "I"):
        return False  # A second entry is neither a retry of the same request nor a link.
    if case == "C" or reason == "camera_denied":
        # Denial occurs after the start. Failure to reach manual entry stays in the denominator.
        return (matched is None and row["complete_ms"] is None and not row["retakes"] and not row["extra_pages"]
                and (not success or (fallback and reason == "camera_denied")))
    if matched is None:
        return row["complete_ms"] is None and (not success or fallback)
    return row["retakes"] is not None and _number(matched, row["retakes"])


def _valid(row):
    if (not isinstance(row, dict) or row.keys() != FIELDS
            or any(row[k] not in choices for k, choices in GROUPS.items())
            or any(not _number(row[k], 16384) or not row[k] for k in ("width", "height"))
            or any(row[k] is not None and not _number(row[k], 86400000) for k in TIMES)
            or row["timing"] not in (None, "measured", "estimated", "unmeasured")
            or any(row[k] is not None and not _number(row[k], 100000) for k in COUNTS)
            or row["fatigue"] is not None and not _number(row["fatigue"], 4)
            or type(row["fallback"]) is not bool or row["outcome"] not in OUTCOMES
            or row["reason"] not in (None, *REASONS)
            or not isinstance(row["incidents"], list) or any(i not in INCIDENTS for i in row["incidents"])
            or len(set(row["incidents"])) != len(row["incidents"])):
        return False
    if not _route_valid(row):
        return False
    if row["timing"] == "unmeasured" and any(row[k] is not None for k in TIMES):
        return False
    if row["timing"] in ("measured", "estimated") and all(row[k] is None for k in TIMES):
        return False
    milestones = [row[k] for k in ("complete_ms", "corrected_ms", "elapsed_ms") if row[k] is not None]
    return milestones == sorted(milestones) and (row["wait_ms"] is None or row["elapsed_ms"] is None
                                                 or row["wait_ms"] <= row["elapsed_ms"])


def _stats(rows, key):
    values = sorted(r[key] for r in rows if r[key] is not None)
    n = len(values)
    result = {"n": n, "missing": len(rows) - n, "median": median(values) if n else None,
              "p90": values[(9 * n + 9) // 10 - 1] if n else None}
    if 0 < n < SMALL:
        result["values"] = values
    return result


def _group(dimensions, rows):
    started = [r for r in rows if r["outcome"] not in NOT_STARTED]
    correct = [r for r in started if r["outcome"] == "correct"]
    other = [r for r in started if r["outcome"] != "correct"]
    outcomes = Counter(r["outcome"] for r in rows)
    n = len(started)
    result = dict(zip(DIMENSIONS, dimensions))
    result.update(started=n, outcomes={s: outcomes[s] for s in OUTCOMES},
                  timing=dict(Counter(r["timing"] for r in started)),
                  correct_rate=len(correct) / n if n else None, fallbacks=sum(r["fallback"] for r in started),
                  reasons=dict(Counter(r["reason"] for r in rows if r["reason"])),
                  incidents=dict(Counter(i for r in started for i in r["incidents"])),
                  correct_ms=_stats(correct, "elapsed_ms"), other_ms=_stats(other, "elapsed_ms"),
                  workload={k: _stats(started, k) for k in (*COUNTS, "fatigue", "wait_ms", "corrected_ms")},
                  qr=None)
    result["safety_stop"] = bool(result["incidents"])
    result["interruptions"] = dict(Counter(r["reason"] for r in other if r["outcome"] == "interrupted"))
    if result["medium"] in QR:
        first = sum(r["matched_after"] == 0 for r in started)
        within_one = sum(r["matched_after"] in (0, 1) for r in started)
        direct = sum(not r["fallback"] and r["matched_after"] is not None for r in correct)
        result["qr"] = {"first": first, "within_one_retake": within_one, "correct_without_fallback": direct,
                        "first_rate": first / n if n else None, "within_one_rate": within_one / n if n else None,
                        "correct_rate": direct / n if n else None, "complete_ms": _stats(started, "complete_ms")}
    if len(rows) < SMALL:
        result["trials"] = [{k: v for k, v in r.items() if k not in DIMENSIONS} for r in rows]
    return result


def summarize(rows):
    """Keep orders, roles, devices, screens, cases and evidence sources in separate groups."""
    groups = defaultdict(list)
    for number, row in enumerate(rows, 1):
        if isinstance(row, dict):
            row = {**dict.fromkeys(ADDED_COUNTS), "timing": None, **row}
        if not _valid(row):
            raise ValueError(f"invalid observation {number}")
        # Keep all outcomes and incidents in their original cohort. No estimate
        # may enter a time distribution, including the per-trial small samples.
        if row["timing"] == "estimated":
            row.update(dict.fromkeys(TIMES))
        elif row["timing"] is None:
            row["timing"] = "measured" if any(row[k] is not None for k in TIMES) else "unmeasured"
        groups[tuple(row[k] for k in DIMENSIONS)].append(row)
    return [_group(key, values) for key, values in sorted(groups.items())]


def _compare(pair):
    """Only the speed target for B and D. No overall acceptance or rollout decision."""
    result = {"reduction_pct": None, "p90_change_ms": None, "speed_target_met": None,
              "safety_stop": any(group["safety_stop"] for group in pair.values())}
    before, after = pair.get("before"), pair.get("after")
    if not before or not after:
        return {**result, "reason": "unpaired"}
    if not before["started"] or not after["started"]:
        blocked = before["outcomes"]["unreachable"] or after["outcomes"]["unreachable"]
        return {**result, "reason": "unreachable" if blocked else "not_started"}
    old, new = before["correct_ms"], after["correct_ms"]
    if not old["n"] or not new["n"] or old["missing"] or new["missing"]:
        return {**result, "reason": "unmeasured"}
    if not old["median"]:
        return {**result, "reason": "zero_baseline"}
    if min(old["n"], new["n"]) < SMALL:
        return {**result, "reason": "small_sample"}
    if before["source"] != "field":
        return {**result, "reason": "not_field"}
    result["reduction_pct"] = 100 * (old["median"] - new["median"]) / old["median"]
    result["p90_change_ms"] = new["p90"] - old["p90"]
    if before["case"] not in ("B", "D"):
        return {**result, "reason": "no_target"}
    if result["safety_stop"]:
        return {**result, "reason": "safety_stop", "speed_target_met": False}
    if after["correct_rate"] < before["correct_rate"]:
        return {**result, "reason": "accuracy_down", "speed_target_met": False}
    if result["p90_change_ms"] > 0:
        return {**result, "reason": "p90_up", "speed_target_met": False}
    return {**result, "reason": "measured", "speed_target_met": result["reduction_pct"] >= 20}


def report(rows):
    groups = summarize(rows)
    keys = tuple(k for k in DIMENSIONS if k != "version")
    pairs = defaultdict(dict)
    for group in groups:
        pairs[tuple(group[k] for k in keys)][group["version"]] = group
    return {"method": {"unit": "ms", "p90": "ceil(0.90*n), ascending, one-based", "small_below": SMALL,
                       "speed_target_source": "field"},
            "groups": groups, "comparisons": [{**dict(zip(keys, k)), **_compare(pair)} for k, pair in pairs.items()]}


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate field")
    return row


def main(argv):
    if argv in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    try:
        if not argv:
            result = report(json.loads(line, object_pairs_hook=_unique) for line in sys.stdin)
        elif len(argv) == 2 and argv[0] == "--template":
            result = template(argv[1])
        else:
            raise ValueError("invalid arguments")
    except (ValueError, RecursionError):
        # Never echo the input, even a malformed observation or an unexpected field name.
        print("Invalid observation or arguments. See --help.", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
