"""In-memory spatial index of fuel stations.

Loaded from the database once per process. Station positions are stored as 3-D unit
vectors so a KD-tree's Euclidean (chord) distance maps exactly to great-circle distance,
with no distortion near the poles or at the antimeridian.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from routing.services.optimizer import EARTH_RADIUS_MILES


def to_unit_vectors(lat, lon) -> np.ndarray:
    lat, lon = np.radians(lat), np.radians(lon)
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def chord_to_miles(chord):
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2.0, 0.0, 1.0))


@dataclass(frozen=True)
class StationRecord:
    id: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    price: float
    lat: float
    lon: float


@dataclass(frozen=True)
class RouteStation:
    station: StationRecord
    mile: float               # distance along the route of the nearest route point
    off_route_miles: float    # straight-line distance from the route


class StationIndex:
    def __init__(self, records: list[StationRecord]):
        self.records = records
        self.lat = np.array([r.lat for r in records], dtype=float)
        self.lon = np.array([r.lon for r in records], dtype=float)
        self.tree = cKDTree(to_unit_vectors(self.lat, self.lon)) if records else None

    def __len__(self) -> int:
        return len(self.records)

    def along_route(
        self, coords: np.ndarray, cum_miles: np.ndarray, corridor_miles: float
    ) -> list[RouteStation]:
        """Stations within `corridor_miles` of the route, each tagged with its route mile."""
        if self.tree is None or len(coords) == 0:
            return []
        route_vecs = to_unit_vectors(coords[:, 0], coords[:, 1])
        # 1) Candidate stations: one batched ball query against the station tree.
        hits = self.tree.query_ball_point(route_vecs, r=miles_to_chord(corridor_miles))
        idx = np.unique(np.fromiter((j for row in hits for j in row), dtype=np.int64))
        if idx.size == 0:
            return []
        # 2) Project each candidate onto the route (nearest route point).
        dist, nearest = cKDTree(route_vecs).query(to_unit_vectors(self.lat[idx], self.lon[idx]))
        off = chord_to_miles(dist)
        return [
            RouteStation(self.records[i], float(cum_miles[k]), float(o))
            for i, k, o in zip(idx.tolist(), nearest.tolist(), off.tolist(), strict=True)
        ]


_index: StationIndex | None = None
_lock = threading.Lock()


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = _build_from_db()
    return _index


def reset_station_index() -> None:
    """Drop the cached index (after re-running load_stations, or in tests)."""
    global _index
    with _lock:
        _index = None


def _build_from_db() -> StationIndex:
    from routing.models import FuelStation

    rows = FuelStation.objects.values_list(
        "id", "opis_id", "name", "address", "city", "state", "price", "lat", "lon"
    )
    return StationIndex([StationRecord(*row) for row in rows])
