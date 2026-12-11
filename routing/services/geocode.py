"""Resolve user-supplied start/finish strings to coordinates.

Accepted formats, cheapest first:
  1. "lat,lng"            e.g. "40.7128,-74.0060"     -> no external call
  2. "City, ST" / "City, State[, USA]"                 -> offline Census gazetteer, no external call
  3. anything else (e.g. a street address)             -> one Nominatim call (optional fallback)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import requests
from django.conf import settings

from routing.exceptions import LocationNotFound, LocationOutsideUSA, UpstreamServiceError
from routing.services.gazetteer import get_gazetteer, normalize_state

_LATLNG_RE = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
_COUNTRY_SUFFIX_RE = re.compile(r",?\s*(?:USA|U\.S\.A\.|US|U\.S\.|United States(?: of America)?)\s*$", re.I)
_ZIP_RE = re.compile(r"\s+\d{5}(?:-\d{4})?$")

# Rough bounding boxes: contiguous US, Alaska, Hawaii (lat_min, lat_max, lon_min, lon_max).
_US_BOXES = [
    (24.0, 49.6, -125.0, -66.5),
    (51.0, 71.6, -180.0, -129.0),
    (18.5, 22.5, -160.5, -154.5),
]

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


@dataclass(frozen=True)
class Location:
    lat: float
    lon: float
    label: str
    source: str  # "coordinates" | "gazetteer" | "nominatim"

    def as_dict(self) -> dict:
        return {"lat": round(self.lat, 6), "lon": round(self.lon, 6), "label": self.label,
                "resolved_by": self.source}


def in_usa(lat: float, lon: float) -> bool:
    return any(a <= lat <= b and c <= lon <= d for a, b, c, d in _US_BOXES)


def resolve_location(text: str) -> tuple[Location, int]:
    """Return (location, number_of_external_calls_made)."""
    text = (text or "").strip()
    if not text:
        raise LocationNotFound("Location is empty.")

    if m := _LATLNG_RE.match(text):
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise LocationNotFound(f"Invalid coordinates: {text!r}.")
        _require_usa(lat, lon, text)
        return Location(lat, lon, f"{lat:.5f},{lon:.5f}", "coordinates"), 0

    if location := _from_gazetteer(text):
        return location, 0

    _reject_non_us_region(text)

    if settings.FUEL["ALLOW_EXTERNAL_GEOCODING"]:
        return _from_nominatim(text), 1

    raise LocationNotFound(
        f"Could not resolve {text!r}. Use 'City, ST' (e.g. 'Dallas, TX') or 'lat,lng'.", query=text
    )


def _from_gazetteer(text: str) -> Location | None:
    cleaned = _ZIP_RE.sub("", _COUNTRY_SUFFIX_RE.sub("", text)).strip().rstrip(",")
    if "," in cleaned:
        city, state = (p.strip() for p in cleaned.rsplit(",", 1))
    else:
        # "Dallas TX" -> split off a trailing 2-letter state code.
        parts = cleaned.rsplit(" ", 1)
        if len(parts) != 2 or len(parts[1]) != 2:
            return None
        city, state = parts
    state_code = normalize_state(state)
    if not city or not state_code:
        return None
    place = get_gazetteer().lookup(city, state_code)
    if not place:
        return None
    return Location(place.lat, place.lon, f"{place.name}, {place.state}", "gazetteer")


_CANADIAN_PROVINCES = {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}


def _reject_non_us_region(text: str) -> None:
    """'Toronto, ON' or 'Springfield, ZZ': a two-letter region that isn't a US state."""
    cleaned = _COUNTRY_SUFFIX_RE.sub("", text).strip()
    m = re.search(r",\s*([A-Za-z]{2})\.?$", cleaned)
    if not m or normalize_state(m.group(1)):
        return
    region = m.group(1).upper()
    if region in _CANADIAN_PROVINCES:
        raise LocationOutsideUSA(f"{text!r} is outside the USA.", query=text)
    raise LocationNotFound(f"Unknown US state code {region!r} in {text!r}.", query=text)


def _from_nominatim(text: str) -> Location:
    try:
        resp = requests.get(
            NOMINATIM_URL,
            # No country filter: a foreign place must come back foreign, not as a US look-alike.
            params={"q": text, "format": "jsonv2", "limit": 1, "addressdetails": 1},
            headers={"User-Agent": "fuel-route-api/1.0"},
            timeout=settings.FUEL["HTTP_TIMEOUT_SECONDS"],
        )
        resp.raise_for_status()
        hits = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise UpstreamServiceError("Geocoding service unavailable.", reason=str(exc)) from exc
    if not hits:
        raise LocationNotFound(f"Could not find {text!r} in the USA.", query=text)
    lat, lon = float(hits[0]["lat"]), float(hits[0]["lon"])
    if (hits[0].get("address") or {}).get("country_code", "us") != "us":
        raise LocationOutsideUSA(f"{text!r} is outside the USA.", lat=lat, lon=lon)
    _require_usa(lat, lon, text)
    return Location(lat, lon, hits[0].get("display_name", text), "nominatim")


def _require_usa(lat: float, lon: float, text: str) -> None:
    if not in_usa(lat, lon):
        raise LocationOutsideUSA(f"{text!r} is outside the USA.", lat=lat, lon=lon)
