"""Pure fuel-stop optimization (no Django), so it is easy to unit-test.

Model
-----
The route is a line from mile 0 to mile D. Candidate stations sit at a mile marker with a
price. The tank holds `range_miles` of fuel (500 mi = 50 gal at 10 MPG). We choose where to
stop and how much to buy, minimising

        fuel cost  +  stop_penalty x number_of_stops

stop_penalty = 0 gives the plain cheapest plan. A small penalty (default $10) removes the
stops that save only pennies, and the extra fuel cost is usually under 1%.

Algorithm (exact)
-----------------
Khuller, Malekian & Mestre, "To fill or not to fill: the gas station problem" (ESA 2007):
for a fixed set of stops, an optimal plan either *fills the tank* or buys *just enough to
reach the next stop empty* at every stop. So when you reach a station, its fuel is either
  * 0                       (the previous stop bought just enough), or
  * R - (m_j - m_k)         (the previous stop, k, filled up),
which is a finite set of states. A forward dynamic program over (station, arrival fuel)
is therefore exact. A prefix minimum over the states sorted by fuel keeps each station at
O(w log w), where w is the number of stations within one tank. That is a few ms per
cross-country route.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from routing.exceptions import NoFuelAvailable

EARTH_RADIUS_MILES = 3958.7613
_EPS = 1e-7


# --- Geometry ----------------------------------------------------------------------

def haversine_miles(lat1, lon1, lat2, lon2):
    """Vectorised great-circle distance in miles."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def cumulative_miles(coords: np.ndarray) -> np.ndarray:
    """Cumulative distance along an (N, 2) [lat, lon] polyline; first element is 0."""
    if len(coords) < 2:
        return np.zeros(len(coords))
    seg = haversine_miles(coords[:-1, 0], coords[:-1, 1], coords[1:, 0], coords[1:, 1])
    return np.concatenate(([0.0], np.cumsum(seg)))


def resample(coords: np.ndarray, cum: np.ndarray, step_miles: float) -> tuple[np.ndarray, np.ndarray]:
    """Keep roughly one vertex every `step_miles` (always keeping the last one)."""
    if len(coords) <= 2:
        return coords, cum
    buckets = np.floor(cum / step_miles)
    keep = np.flatnonzero(np.diff(buckets, prepend=-1) > 0)
    if keep[-1] != len(coords) - 1:
        keep = np.append(keep, len(coords) - 1)
    return coords[keep], cum[keep]


# --- Optimization ------------------------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    mile: float          # position along the route
    price: float         # USD per gallon
    ref: Any = None      # caller's station object/id, passed through untouched


@dataclass
class Purchase:
    candidate: Candidate
    gallons: float
    cost: float
    fuel_on_arrival_miles: float


@dataclass
class FuelPlan:
    purchases: list[Purchase] = field(default_factory=list)
    total_miles: float = 0.0
    total_gallons: float = 0.0   # gallons bought
    total_cost: float = 0.0      # fuel only (the stop penalty is never charged)


@dataclass(eq=False)
class _State:
    """Arriving at `station` with `fuel` miles in the tank, having spent `cost` so far."""

    station: int
    fuel: float
    cost: float                  # fuel $ + penalties up to (not including) this station
    prev: _State | None = None   # state we left from
    bought_at_prev: float = 0.0  # miles of fuel bought at prev.station
    pre_billed: float = 0.0      # miles driven before the first stop, paid for here


def plan_fuel_stops(
    candidates: Sequence[Candidate],
    total_miles: float,
    range_miles: float = 500.0,
    mpg: float = 10.0,
    start_full: bool = False,
    start_grace_miles: float = 50.0,
    stop_penalty: float = 0.0,
) -> FuelPlan:
    """Return the plan minimising fuel cost + stop_penalty x stops.

    start_full=False (default): the tank starts empty. The first stop must be within
    `start_grace_miles` of the start, and the fuel used to get there is paid for at that
    first stop, so total gallons bought = total_miles / mpg.
    start_full=True: the trip starts with a full tank, which is not charged.
    """
    if total_miles <= 0:
        return FuelPlan()
    if range_miles <= 0 or mpg <= 0 or stop_penalty < 0:
        raise ValueError("range_miles and mpg must be positive; stop_penalty non-negative")
    R, D = float(range_miles), float(total_miles)

    stations = _dedupe(c for c in candidates if -_EPS <= c.mile <= D + _EPS)
    n = len(stations)
    miles = np.array([c.mile for c in stations], dtype=float)
    per_mile = np.array([c.price for c in stations], dtype=float) / mpg  # $ per mile of fuel

    empty: list[_State | None] = [None] * n        # best "arrive with 0 fuel" state
    carried: list[list[_State]] = [[] for _ in range(n)]  # "previous stop filled up" states
    best_done: tuple[float, _State | None, float] = (np.inf, None, 0.0)  # cost, state, buy at it

    if start_full:
        if D <= R + _EPS:
            return FuelPlan(total_miles=D)          # one tank covers the trip
        for k in np.flatnonzero(miles <= R + _EPS):
            carried[k].append(_State(int(k), R - miles[k], 0.0))
    else:
        for s in np.flatnonzero(miles <= start_grace_miles + _EPS):
            empty[s] = _State(int(s), 0.0, miles[s] * per_mile[s], pre_billed=miles[s])

    window_end = np.searchsorted(miles, miles + R + _EPS, side="right")

    for j in range(n):
        states = carried[j] + ([empty[j]] if empty[j] is not None else [])
        if not states:
            continue
        fuel = np.array([s.fuel for s in states])
        cost = np.array([s.cost for s in states])
        # Cost of a state if all further fuel is bought here: cost - fuel*price + miles*price.
        key = cost - fuel * per_mile[j]
        remaining = D - miles[j]

        # (a) Enough fuel to finish without stopping here.
        can_finish = fuel >= remaining - _EPS
        if can_finish.any():
            i = int(np.flatnonzero(can_finish)[np.argmin(cost[can_finish])])
            if cost[i] < best_done[0] - _EPS:
                best_done = (cost[i], states[i], 0.0)

        # (b) Stop here and buy just enough to finish.
        if remaining <= R + _EPS:
            short = ~can_finish
            if short.any():
                i = int(np.flatnonzero(short)[np.argmin(key[short])])
                total = key[i] + remaining * per_mile[j] + stop_penalty
                if total < best_done[0] - _EPS:
                    best_done = (total, states[i], remaining - fuel[i])

        lo, hi = j + 1, int(window_end[j])
        if lo >= hi:
            continue
        dist = miles[lo:hi] - miles[j]

        # (c) Stop here, buy just enough to arrive empty at station k.
        order = np.argsort(fuel, kind="stable")
        prefix_best = _prefix_argmin(key[order])
        n_below = np.searchsorted(fuel[order], dist - _EPS, side="left")  # states with fuel < dist
        for t in np.flatnonzero(n_below > 0):
            i = int(order[prefix_best[n_below[t] - 1]])
            total = key[i] + dist[t] * per_mile[j] + stop_penalty
            k = lo + int(t)
            if empty[k] is None or total < empty[k].cost - _EPS:
                empty[k] = _State(k, 0.0, total, states[i], dist[t] - fuel[i])

        # (d) Stop here and fill the tank; the fuel carried to each k ahead is R - dist.
        i = int(np.argmin(key))
        if R - fuel[i] > _EPS:
            total = key[i] + R * per_mile[j] + stop_penalty
            bought = R - fuel[i]
            for t in range(hi - lo):
                carried[lo + t].append(_State(lo + t, R - dist[t], total, states[i], bought))

    if best_done[1] is None:
        raise _infeasible(miles, D, R, start_full, start_grace_miles)
    return _reconstruct(best_done, stations, mpg, D)


def _dedupe(candidates) -> list[Candidate]:
    """Sort by mile; of stations at the same mile (same town), keep only the cheapest."""
    best: dict[float, Candidate] = {}
    for c in candidates:
        key = round(c.mile, 3)
        if key not in best or c.price < best[key].price:
            best[key] = c
    return sorted(best.values(), key=lambda c: c.mile)


def _prefix_argmin(values: np.ndarray) -> np.ndarray:
    """out[i] = index of the minimum of values[:i+1]."""
    out = np.empty(len(values), dtype=np.int64)
    best = 0
    for i in range(len(values)):
        if values[i] < values[best]:
            best = i
        out[i] = best
    return out


def _reconstruct(best_done, stations: list[Candidate], mpg: float, D: float) -> FuelPlan:
    _, state, buy_miles = best_done
    raw: list[Purchase] = []
    while state is not None:
        miles_bought = buy_miles + state.pre_billed
        if miles_bought > _EPS:
            c = stations[state.station]
            gallons = miles_bought / mpg
            raw.append(Purchase(c, gallons, gallons * c.price, fuel_on_arrival_miles=state.fuel))
        buy_miles, state = state.bought_at_prev, state.prev
    raw.reverse()
    plan = FuelPlan(purchases=raw, total_miles=D)
    plan.total_gallons = sum(p.gallons for p in raw)
    plan.total_cost = sum(p.cost for p in raw)
    return plan


def _infeasible(miles: np.ndarray, D: float, R: float, start_full: bool, grace: float) -> NoFuelAvailable:
    if not start_full and (miles.size == 0 or miles[0] > grace + _EPS):
        return NoFuelAvailable(f"No fuel station within {grace:g} miles of the start along the route.",
                               at_mile=0.0)
    points = np.concatenate(([0.0], miles, [D]))
    gaps = np.diff(points)
    k = int(np.argmax(gaps > R + _EPS)) if (gaps > R + _EPS).any() else int(np.argmax(gaps))
    return NoFuelAvailable(
        f"No fuel station within {R:g} miles after mile {points[k]:.0f} "
        f"(gap of {gaps[k]:.0f} miles).",
        at_mile=round(float(points[k]), 1),
    )
