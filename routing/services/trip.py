"""Ties the pieces together: locations -> one routing call -> stations on route -> optimal stops.

Phase 4's API view is a thin wrapper around `plan_trip`.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

from django.conf import settings

from routing.services.geocode import resolve_location
from routing.services.optimizer import Candidate, cumulative_miles, plan_fuel_stops, resample
from routing.services.router import get_route
from routing.services.station_index import get_station_index

ROUTE_SAMPLE_STEP_MILES = 0.5     # route points used for the corridor search
RESPONSE_GEOMETRY_STEP_MILES = 1.0  # route points returned to the client / map


def plan_trip(start: str, finish: str, start_full: bool = False,
              stop_penalty: float | None = None) -> dict:
    cfg = settings.FUEL
    if stop_penalty is None:
        stop_penalty = cfg["STOP_PENALTY_USD"]
    timings: dict[str, float] = {}
    external_calls = 0

    @contextmanager
    def timed(name: str):
        t0 = time.perf_counter()
        yield
        timings[name] = round((time.perf_counter() - t0) * 1000, 1)

    t_start = time.perf_counter()
    with timed("geocode_ms"):
        origin, n1 = resolve_location(start)
        destination, n2 = resolve_location(finish)
        external_calls += n1 + n2

    with timed("routing_ms"):
        route, n3 = get_route(origin, destination)
        external_calls += n3

    with timed("stations_ms"):
        cum = cumulative_miles(route.coords)
        # Scale the polyline's length to the router's reported road distance.
        scale = route.distance_miles / cum[-1] if cum[-1] > 0 else 1.0
        cum = cum * scale
        sample_coords, sample_cum = resample(route.coords, cum, ROUTE_SAMPLE_STEP_MILES)
        on_route = get_station_index().along_route(sample_coords, sample_cum, cfg["CORRIDOR_MILES"])

    with timed("optimize_ms"):
        candidates = [Candidate(mile=s.mile, price=s.station.price, ref=s) for s in on_route]
        plan = plan_fuel_stops(
            candidates,
            total_miles=route.distance_miles,
            range_miles=cfg["VEHICLE_RANGE_MILES"],
            mpg=cfg["MILES_PER_GALLON"],
            start_full=start_full,
            start_grace_miles=cfg["START_GRACE_MILES"],
            stop_penalty=stop_penalty,
        )

    geometry_coords, _ = resample(route.coords, cum, RESPONSE_GEOMETRY_STEP_MILES)
    timings["total_ms"] = round((time.perf_counter() - t_start) * 1000, 1)

    stops = []
    for n, p in enumerate(plan.purchases, 1):
        rs = p.candidate.ref
        s = rs.station
        stops.append({
            "stop": n,
            "station_id": s.id,
            "opis_id": s.opis_id,
            "name": s.name,
            "address": s.address,
            "city": s.city,
            "state": s.state,
            "lat": round(s.lat, 6),
            "lon": round(s.lon, 6),
            "price_per_gallon": round(s.price, 3),
            "mile_marker": round(rs.mile, 1),
            "off_route_miles": round(rs.off_route_miles, 1),
            "fuel_on_arrival_miles": round(p.fuel_on_arrival_miles, 1),
            "gallons": round(p.gallons, 2),
            "cost": round(p.cost, 2),
        })

    return {
        "start": origin.as_dict(),
        "finish": destination.as_dict(),
        "assumptions": {
            "vehicle_range_miles": cfg["VEHICLE_RANGE_MILES"],
            "miles_per_gallon": cfg["MILES_PER_GALLON"],
            "start_with_full_tank": start_full,
            "corridor_miles": cfg["CORRIDOR_MILES"],
            "stop_penalty_usd": stop_penalty,
        },
        "distance_miles": round(route.distance_miles, 1),
        "duration_hours": round(route.duration_seconds / 3600, 2),
        "total_gallons": round(plan.total_gallons, 2),
        "total_fuel_cost": round(plan.total_cost, 2),
        "fuel_stops": stops,
        "route": {
            "type": "LineString",
            "coordinates": [[round(lon, 5), round(lat, 5)] for lat, lon in geometry_coords.tolist()],
        },
        "meta": {
            "router": route.provider,
            "external_calls": external_calls,
            "stations_considered": len(on_route),
            "timings": timings,
        },
    }
