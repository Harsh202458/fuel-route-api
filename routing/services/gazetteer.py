"""Offline place-name geocoding using US Census Gazetteer files.

The fuel price CSV only has City + State, so every station is geocoded against the
Census "places" file (incorporated places and CDPs), with "county subdivisions"
(townships, etc.) as a fallback. The same lookup resolves "City, ST" API inputs, so
no external geocoding call is needed for those.
"""

from __future__ import annotations

import csv
import difflib
import pickle
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_CODES = {name.upper(): code for code, name in STATE_NAMES.items()}

# Legal/statistical area descriptors the Census appends to names ("Abbeville city").
_SUFFIXES = [
    "consolidated government", "metropolitan government", "unified government",
    "metro government", "urban county", "city and borough", "corporation",
    "municipality", "plantation", "comunidad", "zona urbana", "township", "borough",
    "village", "city", "town", "CDP", "CCD", "UT", "gore", "grant", "location",
    "purchase", "reservation", "district", "precinct", "barrio",
]
_SUFFIX_RE = re.compile(r"\s+(?:" + "|".join(re.escape(s) for s in _SUFFIXES) + r")$", re.IGNORECASE)
_WORD_SUBS = [
    (re.compile(r"\bSAINT\b"), "ST"),
    (re.compile(r"\bSAINTE\b"), "STE"),
    (re.compile(r"\bFORT\b"), "FT"),
    (re.compile(r"\bMOUNT\b"), "MT"),
    (re.compile(r"\bMOUNTAIN\b"), "MTN"),
]


def normalize(name: str) -> str:
    """Canonical form for matching: upper case, no punctuation, common abbreviations."""
    s = name.upper().replace("&", " AND ")
    s = re.sub(r"[.'`’]", "", s)
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    for pattern, repl in _WORD_SUBS:
        s = pattern.sub(repl, s)
    return re.sub(r"\s+", " ", s).strip()


def _strip_descriptor(name: str) -> str:
    name = re.sub(r"\s*\(balance\)\s*$", "", name, flags=re.IGNORECASE).strip()
    # Strip exactly one descriptor: "Bay City city" -> "Bay City", "Elk Grove Village village"
    # -> "Elk Grove Village".
    return _SUFFIX_RE.sub("", name).strip() or name


@dataclass(frozen=True)
class Place:
    lat: float
    lon: float
    name: str
    state: str
    land_area: float  # used to prefer the larger of two same-named places


class Gazetteer:
    def __init__(self, files: list[Path]):
        # (state, normalized name) -> Place; earlier files win (places before county subdivisions).
        self._index: dict[tuple[str, str], Place] = {}
        self._names_by_state: dict[str, list[str]] = {}
        self._weak: dict[tuple[str, str], Place] = {}
        for priority, path in enumerate(files):
            self._load(Path(path), primary=priority == 0)
        # Lowest-priority aliases ("Boise City" -> "Boise") only fill gaps.
        for key, place in self._weak.items():
            self._index.setdefault(key, place)
        del self._weak
        for state, name in self._index:
            self._names_by_state.setdefault(state, []).append(name)

    def _load(self, path: Path, primary: bool) -> None:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh, delimiter="\t")
            header = [h.strip() for h in next(reader)]
            col = {h: i for i, h in enumerate(header)}
            for row in reader:
                state = row[col["USPS"]].strip()
                raw = _strip_descriptor(row[col["NAME"]].strip())
                try:
                    place = Place(
                        lat=float(row[col["INTPTLAT"]]),
                        lon=float(row[col["INTPTLONG"]]),
                        name=raw,
                        state=state,
                        land_area=float(row[col["ALAND"]]),
                    )
                except (ValueError, IndexError):
                    continue
                # "Nashville-Davidson", "Louisville/Jefferson County" -> also index each part.
                if primary and raw.endswith(" City"):
                    self._weak.setdefault((state, normalize(raw[: -len(" City")])), place)
                aliases = {raw, *re.split(r"[-/]", raw)}
                for alias in aliases:
                    key = (state, normalize(alias))
                    if not key[1]:
                        continue
                    existing = self._index.get(key)
                    if existing is None:
                        self._index[key] = place
                    elif primary and existing.land_area < place.land_area and alias == raw:
                        self._index[key] = place

    def lookup(self, city: str, state: str, fuzzy: bool = True) -> Place | None:
        state = normalize_state(state)
        if not state:
            return None
        key = normalize(city)
        hit = self._index.get((state, key))
        if hit or not fuzzy:
            return hit
        # Spelling variants such as "Mc Kinney" / "McKinney" or minor typos.
        compact = key.replace(" ", "")
        candidates = self._names_by_state.get(state, [])
        for name in candidates:
            if name.replace(" ", "") == compact:
                return self._index[(state, name)]
        close = difflib.get_close_matches(key, candidates, n=1, cutoff=0.88)
        return self._index[(state, close[0])] if close else None

    def __len__(self) -> int:
        return len(self._index)


def normalize_state(state: str) -> str | None:
    s = state.strip().upper().replace(".", "")
    if s in STATE_NAMES:
        return s
    return STATE_CODES.get(s)


@lru_cache(maxsize=1)
def get_gazetteer() -> Gazetteer:
    """Load the gazetteer, using a pickle cache so startup takes ~0.2s instead of ~3s."""
    from django.conf import settings

    files = [Path(p) for p in settings.FUEL["GAZETTEER_FILES"]]
    cache_path = Path(settings.DATA_DIR) / ".gazetteer.cache.pkl"
    signature = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files]
    if cache_path.exists():
        try:
            with cache_path.open("rb") as fh:
                cached_signature, gazetteer = pickle.load(fh)
            if cached_signature == signature:
                return gazetteer
        except Exception:  # corrupt/stale cache: rebuild below
            pass
    gazetteer = Gazetteer(files)
    try:
        with cache_path.open("wb") as fh:
            pickle.dump((signature, gazetteer), fh, protocol=pickle.HIGHEST_PROTOCOL)
    except OSError:
        pass
    return gazetteer
