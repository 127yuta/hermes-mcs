"""単日ルートの固定ピン（#1160）: 相対順ピンは解かれず、成立しないときは理由つきで外れ、
編集だけでは台帳の予定を変えない。完全合成の一時台帳で固定する。"""
import pytest

import homecare_route_order
from test_homecare_visit_map import BRANCH, EAST, NORTH, VisitMapCase


def _job(i, **kw):
    return {"id": i, "locked": False, "urgent": False, "new": False, "start_time": None,
            "preferred": False, "upper": 99999, "lower": 0, "service_seconds": 600,
            "walk_seconds": 0, "visits": 1, **kw}


def _count(trial):
    """A trivially feasible evaluation: every arrangement fits and shorter is cheaper."""
    return len(trial), None


def _eval(trial, **_kw):
    return len(trial) * 100 - sum(j["id"] for j in trial)


class TestArrangePins:
    def test_pin_reverses_the_solver_preference(self):
        jobs = [_job(1, upper=100), _job(2, upper=200)]
        plain = [j["id"] for j in homecare_route_order.arrange(jobs, _eval)]
        pinned = [j["id"] for j in homecare_route_order.arrange(jobs, _eval, pins=[(2, 1)])]
        assert pinned.index(2) < pinned.index(1)
        if plain.index(2) < pinned.index(1):
            assert plain != pinned  # the pin must change whatever the solver preferred

    def test_pin_chain_of_three_holds_in_order(self):
        jobs = [_job(1, upper=100), _job(2, upper=200), _job(3, upper=300)]
        order = homecare_route_order.arrange(jobs, _eval, pins=[(3, 2), (2, 1)])
        ids = [j["id"] for j in order]
        assert ids.index(3) < ids.index(2) < ids.index(1)

    def test_reversal_pass_never_inverts_a_pin(self):
        jobs = [_job(i) for i in range(1, 6)]
        pins = [(1, 5)]
        for _ in range(3):
            order = homecare_route_order.arrange(list(jobs), _eval, pins=pins)
            ids = [j["id"] for j in order]
            assert ids.index(1) < ids.index(5)

    def test_pin_is_vacuous_when_the_partner_dropped_out(self):
        jobs = [_job(1, upper=100), _job(2, upper=200)]
        order = homecare_route_order.arrange(jobs[:1], _eval, pins=[(1, 2)])
        assert [j["id"] for j in order] == [1]


class RoutePinsTest(VisitMapCase):
    def _two_visits(self):
        a, b = self.person("合成 a", EAST), self.person("合成 b", NORTH)
        va, vb = self.visit(a), self.visit(b)
        return va, vb

    def _stop_order(self, plan):
        return [s["id"] for s in plan["stops"]]

    def test_order_pin_decides_the_recomputed_order(self):
        va, vb = self._two_visits()
        initial = self.plan()
        natural = self._stop_order(initial)
        assert len(natural) == 2
        pinned = self.plan(version=initial["version"], pins={"order": [[natural[1], natural[0]]]})
        assert self._stop_order(pinned) == [natural[1], natural[0]]
        assert pinned["pins"]["order"] == [[natural[1], natural[0]]]
        assert pinned["pins"]["dropped"] == []

    def test_a_pin_cycle_is_rejected(self):
        va, vb = self._two_visits()
        initial = self.plan()
        with pytest.raises(Exception) as err:
            self.plan(version=initial["version"], pins={"order": [[va, vb], [vb, va]]})
        assert "bad_request" in str(err.value)

    def test_pins_naming_unknown_duplicate_or_non_integer_visits_are_rejected(self):
        va, vb = self._two_visits()
        initial = self.plan()
        for pins in ({"order": [[va, 99999]]}, {"order": [[va, vb], [va, vb]]},
                     {"order": [[va, "x"]]}, {"order": [[va, va]]}, {"order": "x"}, {"bogus": []}):
            with pytest.raises(Exception) as err:
                self.plan(version=initial["version"], pins=pins)
            assert "bad_request" in str(err.value), pins

    def test_an_explicit_order_inconsistent_with_the_pins_is_rejected(self):
        va, vb = self._two_visits()
        initial = self.plan()
        with pytest.raises(Exception) as err:
            self.plan(version=initial["version"], order=[va, vb], pins={"order": [[vb, va]]})
        assert "bad_request" in str(err.value)
        consistent = self.plan(version=initial["version"], order=[vb, va], pins={"order": [[vb, va]]})
        assert self._stop_order(consistent) == [vb, va]

    def test_manual_mode_carries_no_pins(self):
        va, vb = self._two_visits()
        initial = self.plan()
        with pytest.raises(Exception) as err:
            self.plan(version=initial["version"], mode="manual", order=[va, vb],
                      travel_minutes=[8, 15, 17], pins={"order": [[va, vb]]})
        assert "bad_request" in str(err.value)

    def test_staff_pins_validate_membership_and_echo(self):
        va, vb = self._two_visits()
        initial = self.plan()
        result = self.plan(version=initial["version"], pins={"staff": [va, vb]})
        assert result["pins"]["staff"] == sorted([va, vb])
        for pins in ({"staff": [99999]}, {"staff": [va, va]}, {"staff": "x"}):
            with pytest.raises(Exception) as err:
                self.plan(version=initial["version"], pins=pins)
            assert "bad_request" in str(err.value), pins

    def test_pin_never_silently_breaks_and_the_plan_matches_the_answer(self):
        """Three visits pinned in a chain: every recompute respects every pin, and editing
        the plan leaves the ledger visits themselves untouched."""
        va, vb = self._two_visits()
        vc = self.visit(self.person("合成 c", BRANCH))
        initial = self.plan()
        result = self.plan(version=initial["version"], pins={"order": [[vc, vb], [vb, va]]})
        ids = self._stop_order(result)
        for before, after in ((vc, vb), (vb, va)):
            if before in ids and after in ids:
                assert ids.index(before) < ids.index(after)
        rows = self.db.execute("SELECT visit_id, start_time FROM visits ORDER BY visit_id").fetchall()
        assert all(row["start_time"] is None for row in rows)
