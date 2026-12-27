"""Score anonymous observations for #585, without collecting free text, names or screen content."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median
import sys

CASES = Path(__file__).resolve().parents[2] / "evaluation/previsit_handoff.json"
COUNTS = ("round_trips", "taps", "scrolls", "wrong_patient", "misclicks", "hesitations",
          "lost_edits", "return_failures")
GROUPS = {"role": ("assigned", "cover"), "experience": ("new", "experienced"),
          "device": ("phone", "tablet", "desktop"), "case": ("A", "B"),
          "order": ("AB", "BA"), "version": ("before", "after"), "guided": (True, False)}
STATES = ("correct", "wrong", "missed", "timeout", "abandoned", "not_run", "unavailable")
FIRST = ("patient", "reference_day", "next_action")
MEASURES = (*COUNTS, "wait_ms", "reading_ms")
FIELDS = {*GROUPS, *MEASURES, "first_view", "results"}


def summarize(rows):
    """One row per attempt. Keep missing measurements and failures in the denominator."""
    tasks = len(json.loads(CASES.read_text(encoding="utf-8"))["questions"])
    groups = defaultdict(list)
    for number, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or row.keys() != FIELDS
                or any(row[key] not in options for key, options in GROUPS.items())
                or type(row["guided"]) is not bool
                or not isinstance(row["first_view"], dict) or row["first_view"].keys() != set(FIRST)
                or any(state not in STATES for state in row["first_view"].values())
                or not isinstance(row["results"], list) or len(row["results"]) != tasks
                or any(state not in STATES for state in row["results"])
                or any(row[key] is not None and (type(row[key]) is not int or row[key] < 0) for key in MEASURES)):
            raise ValueError(f"invalid observation {number}")
        groups[tuple(row[key] for key in GROUPS)].append(row)
    for key, attempts in groups.items():
        # Even a contradictory legacy row reporting a safety incident still needs review.
        incident = any(row["wrong_patient"] or row["lost_edits"] or row["return_failures"] for row in attempts)
        # Earlier forms required counts even for a case that could not be run. Keep its outcomes,
        # including any independently scored first view, but never report placeholders as measurements.
        attempts = [row if any(s not in ("not_run", "unavailable") for s in row["results"])
                    else row | dict.fromkeys(MEASURES) for row in attempts]
        totals = Counter(state for row in attempts for state in row["results"])
        result = dict(zip(GROUPS, key))
        result.update(attempts=len(attempts), questions=len(attempts) * tasks,
                      results={state: totals[state] for state in STATES}, count_samples={})
        result["by_question"] = [dict(Counter(row["results"][i] for row in attempts)) for i in range(tasks)]
        result["first_view"] = {}
        for item in FIRST:
            states = Counter(row["first_view"][item] for row in attempts)
            tested = len(attempts) - states["not_run"] - states["unavailable"]
            result["first_view"][item] = {"counts": dict(states), "tested": tested,
                                          "correct_rate": states["correct"] / tested if tested else None}
        result["review_required"] = bool(incident or totals["missed"] or totals["wrong"]
                                         or any(value in ("wrong", "missed") for row in attempts
                                                for value in row["first_view"].values()))
        for metric in MEASURES:
            values = [row[metric] for row in attempts if row[metric] is not None]
            samples = {"n": len(values), "missing": len(attempts) - len(values)}
            if metric in COUNTS:
                result[metric] = sum(values) if values else None
                result["count_samples"][metric] = samples
            else:
                values.sort()
                result[metric] = dict(samples, median=median(values) if values else None,
                                      p90=values[math.ceil(.9 * len(values)) - 1] if values else None)
        if len(attempts) < 10:
            result["trials"] = [{k: v for k, v in row.items() if k not in GROUPS} for row in attempts]
        yield result


if __name__ == "__main__":
    print(json.dumps(list(summarize(json.loads(line) for line in sys.stdin)), indent=2))
