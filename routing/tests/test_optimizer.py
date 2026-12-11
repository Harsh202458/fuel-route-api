import random

import numpy as np
from django.test import SimpleTestCase
from scipy.optimize import linprog

from routing.exceptions import NoFuelAvailable
from routing.services.optimizer import (
    Candidate,
    cumulative_miles,
    haversine_miles,
    plan_fuel_stops,
    resample,
)


def lp_optimal_cost(stations, total, range_miles, mpg):
    """Reference optimum via linear programming (start empty; first station at mile 0).

    x_i = gallons bought at station i. With cumulative purchases B_i = mpg * sum(x_0..x_i):
      arrive at i with fuel >= 0:   B_{i-1} >= m_i
      depart i with fuel <= range:  B_i - m_i <= range
      reach the destination:        B_last >= total
    """
    n = len(stations)
    miles = [s.mile for s in stations]
    a_ub, b_ub = [], []
    for i in range(n):
        if i > 0:  # -(mpg * sum_{k<i} x_k) <= -m_i
            a_ub.append([-mpg if k < i else 0 for k in range(n)])
            b_ub.append(-miles[i])
        a_ub.append([mpg if k <= i else 0 for k in range(n)])
        b_ub.append(range_miles + miles[i])
    a_ub.append([-mpg] * n)
    b_ub.append(-total)
    res = linprog([s.price for s in stations], A_ub=a_ub, b_ub=b_ub, bounds=[(0, None)] * n)
    return res.fun if res.success else None


class OptimizerTests(SimpleTestCase):
    def test_short_trip_buys_only_what_is_needed(self):
        plan = plan_fuel_stops([Candidate(0, 3.0, "a")], total_miles=120, range_miles=500, mpg=10)
        self.assertEqual(len(plan.purchases), 1)
        self.assertAlmostEqual(plan.total_gallons, 12.0)
        self.assertAlmostEqual(plan.total_cost, 36.0)

    def test_buys_just_enough_to_reach_cheaper_station(self):
        stations = [Candidate(0, 4.0, "pricey"), Candidate(100, 3.0, "cheap")]
        plan = plan_fuel_stops(stations, total_miles=400, range_miles=500, mpg=10)
        self.assertEqual([p.candidate.ref for p in plan.purchases], ["pricey", "cheap"])
        self.assertAlmostEqual(plan.purchases[0].gallons, 10.0)   # 100 miles to the cheap one
        self.assertAlmostEqual(plan.purchases[1].gallons, 30.0)   # remaining 300 miles
        self.assertAlmostEqual(plan.total_cost, 10 * 4 + 30 * 3)

    def test_fills_up_when_nothing_cheaper_in_range(self):
        stations = [Candidate(0, 3.0, "cheap"), Candidate(450, 4.0, "pricey")]
        plan = plan_fuel_stops(stations, total_miles=700, range_miles=500, mpg=10)
        self.assertAlmostEqual(plan.purchases[0].gallons, 50.0)  # full tank at the cheap station
        self.assertAlmostEqual(plan.purchases[1].gallons, 20.0)  # 250 to go, 50 left in tank
        self.assertAlmostEqual(plan.total_gallons, 70.0)

    def test_total_gallons_equals_distance_over_mpg_when_starting_empty(self):
        stations = [Candidate(m, 3 + (m % 7) / 10) for m in range(0, 2000, 37)]
        plan = plan_fuel_stops(stations, total_miles=1990, range_miles=500, mpg=10)
        self.assertAlmostEqual(plan.total_gallons, 199.0)
        self.assertAlmostEqual(plan.total_cost, sum(p.gallons * p.candidate.price for p in plan.purchases))

    def test_never_runs_dry_or_overfills(self):
        rng = random.Random(7)
        stations = [Candidate(rng.uniform(0, 3000), rng.uniform(2.5, 4.5)) for _ in range(300)]
        stations.append(Candidate(0, 3.5))
        plan = plan_fuel_stops(stations, total_miles=3000, range_miles=500, mpg=10)
        # The first purchase also pays for the miles driven to reach it (the tank starts
        # empty), so that part of it is not in the tank: simulate from the first station.
        first, *rest = plan.purchases
        pos = first.candidate.mile
        fuel = first.gallons * 10 - pos
        self.assertLessEqual(fuel, 500 + 1e-6)
        for p in rest:
            fuel -= p.candidate.mile - pos
            self.assertGreaterEqual(fuel, -1e-6, "ran dry before a stop")
            fuel += p.gallons * 10
            self.assertLessEqual(fuel, 500 + 1e-6, "overfilled the tank")
            pos = p.candidate.mile
        self.assertGreaterEqual(fuel - (3000 - pos), -1e-6, "ran dry before the destination")

    def test_matches_linear_programming_optimum(self):
        rng = random.Random(42)
        for _ in range(40):
            total = rng.uniform(300, 2500)
            stations = [Candidate(0.0, rng.uniform(2.5, 4.5))] + [
                Candidate(rng.uniform(1, total), rng.uniform(2.5, 4.5)) for _ in range(rng.randint(5, 60))
            ]
            stations.sort(key=lambda c: c.mile)
            gaps = np.diff([c.mile for c in stations] + [total])
            if gaps.max() > 500:
                continue  # infeasible instance
            # Only the mile-0 station may be inside the start window, so both models start alike.
            stations = [stations[0]] + [c for c in stations[1:] if c.mile > 1]
            plan = plan_fuel_stops(stations, total, range_miles=500, mpg=10, start_grace_miles=0.5)
            expected = lp_optimal_cost(stations, total, 500, 10)
            self.assertIsNotNone(expected)
            self.assertAlmostEqual(plan.total_cost, expected, places=4)

    def test_stop_penalty_skips_stops_that_save_pennies(self):
        # Station B is 1 cent cheaper; stopping there saves ~$0.30 on 30 gal.
        stations = [Candidate(0, 3.00, "A"), Candidate(100, 2.99, "B")]
        cheapest = plan_fuel_stops(stations, total_miles=400)
        practical = plan_fuel_stops(stations, total_miles=400, stop_penalty=5)
        self.assertEqual([p.candidate.ref for p in cheapest.purchases], ["A", "B"])
        self.assertEqual([p.candidate.ref for p in practical.purchases], ["A"])
        self.assertAlmostEqual(practical.total_gallons, 40.0)
        self.assertLess(practical.total_cost - cheapest.total_cost, 5)

    def test_stop_penalty_keeps_stops_that_save_real_money(self):
        stations = [Candidate(0, 4.00, "A"), Candidate(100, 3.00, "B")]
        plan = plan_fuel_stops(stations, total_miles=400, stop_penalty=5)
        self.assertEqual([p.candidate.ref for p in plan.purchases], ["A", "B"])  # saves $30

    def test_penalty_never_beats_optimum_and_reduces_stops(self):
        rng = random.Random(3)
        for _ in range(20):
            stations = [Candidate(0.0, rng.uniform(2.5, 4.5))] + [
                Candidate(rng.uniform(1, 2500), rng.uniform(2.5, 4.5)) for _ in range(150)
            ]
            try:
                best = plan_fuel_stops(stations, 2500)
            except NoFuelAvailable:
                continue
            fewer = plan_fuel_stops(stations, 2500, stop_penalty=10)
            self.assertGreaterEqual(fewer.total_cost, best.total_cost - 1e-6)
            self.assertLessEqual(len(fewer.purchases), len(best.purchases))
            # Penalised objective of the penalised plan can't be worse than of the cheapest plan.
            self.assertLessEqual(fewer.total_cost + 10 * len(fewer.purchases),
                                 best.total_cost + 10 * len(best.purchases) + 1e-6)
            self.assertAlmostEqual(fewer.total_gallons, 250.0)

    def test_gap_longer_than_range_raises(self):
        with self.assertRaises(NoFuelAvailable):
            plan_fuel_stops([Candidate(0, 3.0), Candidate(600, 3.0)], total_miles=900)

    def test_no_station_near_start_raises(self):
        with self.assertRaises(NoFuelAvailable):
            plan_fuel_stops([Candidate(80, 3.0)], total_miles=300, start_grace_miles=50)

    def test_start_full_short_trip_costs_nothing(self):
        plan = plan_fuel_stops([Candidate(10, 3.0)], total_miles=300, start_full=True)
        self.assertEqual(plan.purchases, [])
        self.assertEqual(plan.total_cost, 0)

    def test_start_full_long_trip_buys_only_the_remainder(self):
        stations = [Candidate(200, 3.0), Candidate(450, 4.0)]
        plan = plan_fuel_stops(stations, total_miles=800, start_full=True)
        # Arrive at mile 200 with 300 mi left; fill up there ($3, 20 gal) but a full tank only
        # reaches mile 700, so 10 gal must still be bought at the $4 station.
        self.assertAlmostEqual(plan.total_gallons, 30.0)  # 800 - 500 miles already in the tank
        self.assertAlmostEqual(plan.total_cost, 100.0)


class GeometryTests(SimpleTestCase):
    def test_haversine_known_distance(self):
        # New York -> Los Angeles is ~2,445 miles great-circle.
        self.assertAlmostEqual(float(haversine_miles(40.7128, -74.006, 34.0522, -118.2437)), 2445, delta=5)

    def test_cumulative_and_resample(self):
        coords = np.array([[40.0, -100.0 + i * 0.01] for i in range(200)])
        cum = cumulative_miles(coords)
        self.assertEqual(cum[0], 0)
        self.assertTrue(np.all(np.diff(cum) > 0))
        sub, sub_cum = resample(coords, cum, step_miles=5)
        self.assertLess(len(sub), len(coords))
        self.assertEqual(sub_cum[-1], cum[-1])
