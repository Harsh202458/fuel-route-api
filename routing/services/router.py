"""Driving route from a single call to a free routing API.

Providers:
  * OSRM public server (default; no API key)
  * OpenRouteService (used when ORS_API_KEY is set)

Results are cached per (provider, start, end), so repeating a request makes no external call.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache

from routing.exceptions import RouteNotFound, UpstreamServiceError
from routing.services.geocode import Location

METERS_PER_MILE = 1609.344


@dataclass
class Route:
    coords: np.ndarray  # (N, 2) array of [lat, lon]
    distance_miles: float
    duration_seconds: float
    provider: str


def get_route(start: Location, end: Location) -> tuple[Route, int]:
    """Return (route, external_calls_made). external_calls is 0 on a cache hit."""
    provider = settings.FUEL["ROUTER"]
    key = f"route:{provider}:{start.lat:.5f},{start.lon:.5f}:{end.lat:.5f},{end.lon:.5f}"
    if (cached := cache.get(key)) is not None:
        return cached, 0
    route = _ors_route(start, end) if provider == "ors" else _osrm_route(start, end)
    cache.set(key, route)
    return route, 1


def _osrm_route(start: Location, end: Location) -> Route:
    base = settings.FUEL["OSRM_BASE_URL"].rstrip("/")
    url = f"{base}/route/v1/driving/{start.lon},{start.lat};{end.lon},{end.lat}"
    data = _request("GET", url, params={"overview": "full", "geometries": "polyline6", "steps": "false"})
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RouteNotFound("No drivable route between these locations.", provider_code=data.get("code"))
    r = data["routes"][0]
    return Route(
        coords=decode_polyline(r["geometry"], precision=6),
        distance_miles=r["distance"] / METERS_PER_MILE,
        duration_seconds=r["duration"],
        provider="osrm",
    )


def _ors_route(start: Location, end: Location) -> Route:
    data = _request(
        "POST",
        "https://api.openrouteservice.org/v2/directions/driving-car/geojson",
        json={"coordinates": [[start.lon, start.lat], [end.lon, end.lat]]},
        headers={"Authorization": settings.FUEL["ORS_API_KEY"]},
    )
    features = data.get("features") or []
    if not features:
        raise RouteNotFound("No drivable route between these locations.")
    feat = features[0]
    lonlat = np.asarray(feat["geometry"]["coordinates"], dtype=float)
    summary = feat["properties"]["summary"]
    return Route(
        coords=lonlat[:, ::-1].copy(),
        distance_miles=summary["distance"] / METERS_PER_MILE,
        duration_seconds=summary["duration"],
        provider="ors",
    )


def _request(method: str, url: str, **kwargs) -> dict:
    try:
        resp = requests.request(method, url, timeout=settings.FUEL["HTTP_TIMEOUT_SECONDS"], **kwargs)
    except requests.RequestException as exc:
        raise UpstreamServiceError("Routing service unavailable.", reason=str(exc)) from exc
    if resp.status_code in (400, 404):
        # Both providers answer 400/404 for unroutable points (e.g. Hawaii -> mainland).
        raise RouteNotFound("No drivable route between these locations.", provider_status=resp.status_code)
    if not resp.ok:
        raise UpstreamServiceError("Routing service error.", provider_status=resp.status_code)
    try:
        return resp.json()
    except ValueError as exc:
        raise UpstreamServiceError("Routing service returned invalid JSON.") from exc


def decode_polyline(encoded: str, precision: int = 5) -> np.ndarray:
    """Decode a Google-encoded polyline into an (N, 2) array of [lat, lon]."""
    factor = 10.0**precision
    values: list[int] = []
    result = shift = 0
    for ch in encoded:
        b = ord(ch) - 63
        result |= (b & 0x1F) << shift
        shift += 5
        if b < 0x20:
            values.append(~(result >> 1) if result & 1 else result >> 1)
            result = shift = 0
    deltas = np.asarray(values, dtype=np.int64).reshape(-1, 2)
    return np.cumsum(deltas, axis=0) / factor
