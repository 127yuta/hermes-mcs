"""訪問ルート順序・昼休み高速評価の厳密同値回帰テスト。"""
import json
import math
import random
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import homecare_local_route
import homecare_route_order


def _make_job(vid, pos, *, start_time=None, locked=False, lower=9 * 3600, upper=17 * 3600,
              service_seconds=1200, walk_seconds=180, urgent=False, new=False,
              preferred=False, worked=(), buffer_seconds=None):
    job = {
        "id": vid, "key": f"p:{vid}", "visit_id": vid, "visit_ids": [vid],
        "visits": 1, "round_id": None, "facility_id": None, "patient_id": vid,
        "patient_name": f"患者{vid}", "start_time": start_time,
        "time_confirmed": locked, "lower": lower, "upper": upper,
        "kinds": ["homecare.visit"], "service_seconds": service_seconds,
        "worked": list(worked), "estimated": False, "walk_seconds": walk_seconds,
        "position": pos, "locked": locked, "urgent": urgent, "new": new,
        "preferred": preferred, "preferences": [], "outside_preference": False,
    }
    if buffer_seconds is not None:
        job["buffer_seconds"] = buffer_seconds
    source = {
        "visit_id": vid, "patient_id": vid, "patient_name": f"患者{vid}",
        "kind": "homecare.visit", "start_time": start_time, "time_confirmed": locked,
    }
    return job, source


def _make_random_case(seed):
    rng = random.Random(seed)
    n_stops = rng.randint(5, 25)
    base = (139.7000, 35.6800)
    jobs = []
    sources = {}
    for i in range(n_stops):
        pos = (round(base[0] + rng.uniform(-0.04, 0.04), 5), round(base[1] + rng.uniform(-0.04, 0.04), 5))
        vid = i + 1
        kind_roll = rng.random()
        start_time = None
        locked = False
        lower, upper = 9 * 3600, 17 * 3600
        if kind_roll < 0.15:
            h = rng.randint(9, 16)
            m = rng.choice((0, 15, 30, 45))
            start_time = f"{h:02d}:{m:02d}"
            locked = True
            lower = upper = h * 3600 + m * 60
        elif kind_roll < 0.35:
            h = rng.randint(9, 16)
            m = rng.choice((0, 30))
            start_time = f"{h:02d}:{m:02d}"
            t = h * 3600 + m * 60
            lower, upper = max(9 * 3600, t - 1800), min(17 * 3600, t + 1800)
        buf = rng.choice((0, 300)) if rng.random() < 0.3 else None
        job, src = _make_job(
            vid, pos, start_time=start_time, locked=locked, lower=lower, upper=upper,
            service_seconds=rng.choice((10, 15, 20, 30, 45)) * 60,
            walk_seconds=rng.choice((0, 120, 180, 300)),
            urgent=(i == 0 and rng.random() < 0.25),
            new=rng.random() < 0.2,
            preferred=rng.random() < 0.2,
            buffer_seconds=buf,
        )
        jobs.append(job)
        sources[vid] = src
    busy = []
    for _ in range(rng.randint(0, 3)):
        h = rng.randint(9, 16)
        m = rng.choice((0, 15, 30, 45))
        s = h * 3600 + m * 60
        busy.append((s, s + rng.choice((15, 30, 45, 60)) * 60))
    data = {
        "version": "v1", "jobs": jobs, "excluded": [], "office": base,
        "work": {"start_time": "09:00", "end_time": "18:00"},
        "busy": busy, "commitments": list(busy), "day": "2026-12-25",
        "staff": 1, "total": n_stops,
        "lunch_fallback": rng.choice(("shift_return", "near_stop")),
        "off_duty": [], "sources": sources, "map_version": "m1",
    }
    if rng.random() < 0.2:
        data["start_point"] = (round(base[0] + rng.uniform(-0.02, 0.02), 5),
                               round(base[1] + rng.uniform(-0.02, 0.02), 5))
    automatic = rng.choice((True, True, False))
    options = {
        "mode": "estimate", "fixed": False,
        "start": 9 * 3600, "end": 18 * 3600,
        "rest": (12 * 3600, 13 * 3600), "lunch": True, "automatic_break": automatic,
        "minutes": None, "jobs": jobs, "held": [],
    }
    return data, SimpleNamespace(), options


def _run_both(data, settings, options, *, timeout=30.0):
    try:
        with patch.object(homecare_local_route, "_build_cost_matrix", return_value=(None, {})):
            legacy_res = homecare_local_route.calculate(data, settings, options, time.monotonic() + timeout)
        legacy_err = None
    except Exception as exc:
        legacy_res, legacy_err = None, (type(exc).__name__, str(exc))
    try:
        fast_res = homecare_local_route.calculate(data, settings, options, time.monotonic() + timeout)
        fast_err = None
    except Exception as exc:
        fast_res, fast_err = None, (type(exc).__name__, str(exc))
    return (legacy_res, legacy_err), (fast_res, fast_err)


class FastRouteEvalEquivalenceTests(unittest.TestCase):
    def _assert_identical(self, data, settings, options, msg=""):
        (legacy_res, legacy_err), (fast_res, fast_err) = _run_both(data, settings, options)
        self.assertEqual(legacy_err, fast_err, msg=msg)
        if legacy_err is None:
            self.assertEqual(
                json.dumps(legacy_res, sort_keys=True, ensure_ascii=False),
                json.dumps(fast_res, sort_keys=True, ensure_ascii=False),
                msg=msg,
            )

    def test_fuzz_100_seeds_exact_match(self):
        for seed in range(100):
            data, settings, options = _make_random_case(seed)
            self._assert_identical(data, settings, options, msg=f"seed={seed}")

    def test_max_stops_40_dense_appointments_exact_match(self):
        base = (139.7000, 35.6800)
        jobs, sources = [], {}
        for i in range(40):
            angle = i * 2.39996
            r = 0.008 + (i % 7) * 0.006
            pos = (round(base[0] + r * math.cos(angle), 5), round(base[1] + r * math.sin(angle), 5))
            start_time, locked, lower, upper = None, False, 9 * 3600, 17 * 3600
            if i == 0:
                start_time, locked, lower, upper = "11:45", True, 11 * 3600 + 45 * 60, 11 * 3600 + 45 * 60
            elif i == 1:
                start_time, locked, lower, upper = "13:15", True, 13 * 3600 + 15 * 60, 13 * 3600 + 15 * 60
            elif i % 5 == 0:
                h = 9 + (i // 5) % 7
                start_time, lower, upper = f"{h:02d}:30", h * 3600, (h + 1) * 3600
            job, src = _make_job(i + 1, pos, start_time=start_time, locked=locked,
                                 lower=lower, upper=upper, service_seconds=15 * 60)
            jobs.append(job)
            sources[i + 1] = src
        busy = [(11 * 3600 + 50 * 60, 12 * 3600 + 10 * 60)]
        data = {
            "version": "v1", "jobs": jobs, "excluded": [], "office": base,
            "work": {"start_time": "09:00", "end_time": "18:00"},
            "busy": busy, "commitments": list(busy), "day": "2026-12-25",
            "staff": 1, "total": 40, "lunch_fallback": "shift_return",
            "off_duty": [], "sources": sources, "map_version": "m1",
        }
        options = {
            "mode": "estimate", "fixed": False, "start": 9 * 3600, "end": 18 * 3600,
            "rest": (12 * 3600, 13 * 3600), "lunch": True, "automatic_break": True,
            "minutes": None, "jobs": jobs, "held": [],
        }
        self._assert_identical(data, SimpleNamespace(), options, msg="MAX_STOPS=40")

    def test_shift_return_office_shortcut_boundary(self):
        # Returning to office after stop 1 makes stop 2 reachable before its upper bound,
        # whereas direct travel from stop 1 to stop 2 misses stop 2's window.
        base = (139.7000, 35.6800)
        far_west = (139.5500, 35.6800)
        near_office = (139.7050, 35.6800)
        j1, s1 = _make_job(1, far_west, start_time="10:00", locked=True,
                           lower=10 * 3600, upper=10 * 3600, service_seconds=30 * 60, walk_seconds=0)
        j2, s2 = _make_job(2, near_office, start_time="13:05", locked=True,
                           lower=13 * 3600 + 5 * 60, upper=13 * 3600 + 5 * 60, service_seconds=20 * 60, walk_seconds=0)
        busy = [(11 * 3600 + 50 * 60, 12 * 3600 + 10 * 60)]
        jobs = [j1, j2]
        data = {
            "version": "v1", "jobs": jobs, "excluded": [], "office": base,
            "work": {"start_time": "09:00", "end_time": "18:00"},
            "busy": busy, "commitments": list(busy), "day": "2026-12-25",
            "staff": 1, "total": 2, "lunch_fallback": "shift_return",
            "off_duty": [], "sources": {1: s1, 2: s2}, "map_version": "m1",
        }
        options = {
            "mode": "estimate", "fixed": False, "start": 9 * 3600, "end": 18 * 3600,
            "rest": (12 * 3600, 13 * 3600), "lunch": True, "automatic_break": True,
            "minutes": None, "jobs": jobs, "held": [],
        }
        self._assert_identical(data, SimpleNamespace(), options, msg="shift_return shortcut")

    def test_non_monotonic_return_times_and_distinct_start_point(self):
        # Stop 1 is far from office (return_time > 12:00) while stop 2 is right next to office
        # (return_time < 12:00 if visited after stop 1), plus start_point != office.
        base = (139.7000, 35.6800)
        start_pt = (139.6200, 35.6800)
        far = (139.5000, 35.6800)
        near = (139.7010, 35.6800)
        j1, s1 = _make_job(1, far, start_time="11:10", locked=True,
                           lower=11 * 3600 + 10 * 60, upper=11 * 3600 + 10 * 60,
                           service_seconds=15 * 60, walk_seconds=0)
        j2, s2 = _make_job(2, near, lower=9 * 3600, upper=17 * 3600, service_seconds=10 * 60, walk_seconds=0)
        j3, s3 = _make_job(3, (139.7200, 35.6900), lower=13 * 3600, upper=15 * 3600, service_seconds=15 * 60)
        busy = [(11 * 3600 + 55 * 60, 12 * 3600 + 5 * 60)]
        jobs = [j1, j2, j3]
        data = {
            "version": "v1", "jobs": jobs, "excluded": [], "office": base, "start_point": start_pt,
            "work": {"start_time": "09:00", "end_time": "18:00"},
            "busy": busy, "commitments": list(busy), "day": "2026-12-25",
            "staff": 1, "total": 3, "lunch_fallback": "shift_return",
            "off_duty": [], "sources": {1: s1, 2: s2, 3: s3}, "map_version": "m1",
        }
        options = {
            "mode": "estimate", "fixed": False, "start": 9 * 3600, "end": 18 * 3600,
            "rest": (12 * 3600, 13 * 3600), "lunch": True, "automatic_break": True,
            "minutes": None, "jobs": jobs, "held": [],
        }
        self._assert_identical(data, SimpleNamespace(), options, msg="non-monotonic return_times")

    def test_worked_spans_fallback_exact_match(self):
        base = (139.7000, 35.6800)
        j1, s1 = _make_job(1, (139.7100, 35.6850), urgent=True, service_seconds=15 * 60, buffer_seconds=300)
        j2, s2 = _make_job(2, (139.7200, 35.6750), service_seconds=15 * 60,
                           worked=[(10 * 3600, 10 * 3600 + 600)], buffer_seconds=300)
        busy = [(9 * 3600, 12 * 3600)]
        jobs = [j1, j2]
        data = {
            "version": "v1", "jobs": jobs, "excluded": [], "office": base,
            "work": {"start_time": "09:00", "end_time": "18:00"},
            "busy": busy, "commitments": list(busy), "day": "2026-12-25",
            "staff": 1, "total": 2, "lunch_fallback": "shift_return",
            "off_duty": [], "sources": {1: s1, 2: s2}, "map_version": "m1",
        }
        options = {
            "mode": "estimate", "fixed": False, "start": 9 * 3600, "end": 18 * 3600,
            "rest": (12 * 3600, 13 * 3600), "lunch": True, "automatic_break": True,
            "minutes": None, "jobs": jobs, "held": [],
        }
        self._assert_identical(data, SimpleNamespace(), options, msg="worked spans fallback")

    def test_short_deadline_raises_route_timeout(self):
        data, settings, options = _make_random_case(0)
        with self.assertRaisesRegex(ValueError, "route_timeout"):
            homecare_local_route.calculate(data, settings, options, time.monotonic() - 1.0)

    def test_arrange_plain_callable_compatibility(self):
        base = (139.7000, 35.6800)
        j1, _ = _make_job(1, base)
        j2, _ = _make_job(2, base)
        seen = []

        def plain_eval(trial):
            seen.append(tuple(j["id"] for j in trial))
            return (len(trial), tuple(j["id"] for j in trial))

        ordered = homecare_route_order.arrange([j1, j2], plain_eval)
        self.assertEqual([j["id"] for j in ordered], [1, 2])
        self.assertTrue(seen)


if __name__ == "__main__":
    unittest.main()
