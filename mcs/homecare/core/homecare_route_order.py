"""固定枠を残し、同じ移動・待機・帰着判定で挿入場所を比べて訪問順を決める。"""

import homecare_locations as locations
import homecare_proposals as proposals


class Estimates:
    """Only on explicit selection, with the same approximation as the existing office planner."""

    def __init__(self, points):
        self.snaps = {point: point for point in points}
        self.costs = {}
        for origin in set(points):
            for target in set(points):
                km = locations.distance_km(origin[::-1], target[::-1])
                self.costs[origin, target] = (proposals.estimated_minutes(km) * 60, round(km * 1000)) if origin != target else (0, 0)

    def cost(self, start, end):
        return self.costs[start, end]


def _pin_positions(job, order, pins):
    """The insertion positions a pinned job may take: a pin never breaks, so a position that would
    invert a pinned pair is not a position at all (#1160)."""
    if not pins:
        return range(len(order) + 1)
    placed = {other["id"]: j for j, other in enumerate(order)}
    earliest, latest = 0, len(order)
    for before, after in pins:
        if job["id"] == before and after in placed:
            latest = min(latest, placed[after])
        elif job["id"] == after and before in placed:
            earliest = max(earliest, placed[before] + 1)
    return range(earliest, latest + 1)


def _pin_safe(trial, pins):
    positions = {job["id"]: i for i, job in enumerate(trial)}
    return all(positions.get(a, -1) < positions.get(b, -1) or a not in positions or b not in positions
               for a, b in pins)


def _insert(jobs, evaluate, pins=()):
    prepare = getattr(evaluate, "prepare_base", None)
    order = []
    cost = None
    for job in jobs:
        if prepare is not None:
            prepare(order)
        # A new stop may go in any gap. Exact appointments can only be inserted chronologically.
        best = None
        for i in _pin_positions(job, order, pins):
            if job["locked"] and any(other["locked"] and (other["lower"] < job["lower"]) != (j < i)
                                     for j, other in enumerate(order)):
                continue
            trial = order[:i] + [job] + order[i:]
            score = evaluate(trial, reuse_len=i) if prepare is not None else evaluate(trial)
            # Prefer the established order on a tie, e.g. two residents at one entrance.
            if score is not None and (best is None or score <= best[0]):
                best = score, trial
        if best is not None:
            cost, order = best
    return order, cost


def arrange(jobs, evaluate, pins=()):
    """Compare deadline order with a short-first alternative, then improve travel without sacrificing visits.

    The evaluator drives the exact same schedule as the final route, including directed roads, office lunch,
    walks, reserves and unavailable intervals. A route that misses a fixed booking can never be applied.
    A missed booking keeps its slot, so an untimed visit never gains anything by displacing one.
    """
    prepare = getattr(evaluate, "prepare_base", None)

    def priority(job):
        return not job["locked"], not job["urgent"], job["new"], not job["start_time"], not job["preferred"]

    def key(job):
        return priority(job), job["upper"], job["lower"], job["service_seconds"], job["id"]

    def rank(trial, cost):
        return (-sum(j["locked"] for j in trial), -sum(j["urgent"] for j in trial),
                -sum(not j["new"] for j in trial), -sum(bool(j["start_time"]) for j in trial),
                -sum(j["visits"] for j in trial), cost)

    first = sorted(jobs, key=key)
    order, cost = _insert(first, evaluate, pins)
    if len(order) < len(jobs):
        alternate = sorted(jobs, key=lambda j: (priority(j)[:4], j["service_seconds"] + 2 * j["walk_seconds"], key(j)))
        if alternate != first:
            other, other_cost = _insert(alternate, evaluate, pins)
            if rank(other, other_cost) < rank(order, cost):
                order, cost = other, other_cost
    # A bounded reversal pass also tests the asymmetric legs. Never infer a reverse cost.
    for span in range(2, len(order) + 1):
        if prepare is not None:
            prepare(order)
        for i in range(len(order) - span + 1):
            segment = order[i:i + span]
            if sum(j["locked"] for j in segment) > 1:
                continue
            trial = order[:i] + segment[::-1] + order[i + span:]
            if pins and not _pin_safe(trial, pins):
                continue
            score = evaluate(trial, reuse_len=i) if prepare is not None else evaluate(trial)
            if score is not None and score < cost:
                order, cost = trial, score
                if prepare is not None:
                    prepare(order)
    return order
