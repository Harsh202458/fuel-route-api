"""Load the fuel price CSV, geocode each station offline, and store it.

    python manage.py load_stations                      # gazetteer + cached fallback only
    python manage.py load_stations --external-fallback  # also geocode unmatched towns once

Geocoding happens here, once, so the API never geocodes stations per request.
"""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from routing.models import FuelStation
from routing.services.gazetteer import STATE_NAMES, get_gazetteer

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "fuel-route-api/1.0 (one-time station geocoding)"


class Command(BaseCommand):
    help = "Import fuel prices from CSV and geocode stations."

    def add_arguments(self, parser):
        parser.add_argument("--csv", default=str(settings.FUEL["FUEL_PRICES_CSV"]))
        parser.add_argument(
            "--external-fallback",
            action="store_true",
            help="Geocode towns missing from the Census gazetteer via Nominatim (1 req/s), "
            "caching results in data/geocode_fallback.json.",
        )

    def handle(self, *args, **opts):
        csv_path = Path(opts["csv"])
        if not csv_path.exists():
            raise CommandError(f"CSV not found: {csv_path}")

        rows, skipped_non_us = self._read_rows(csv_path)
        gazetteer = get_gazetteer()
        fallback_path = Path(settings.DATA_DIR) / "geocode_fallback.json"
        fallback = json.loads(fallback_path.read_text()) if fallback_path.exists() else {}

        stations, unmatched = [], {}
        for row in rows:
            place = gazetteer.lookup(row["city"], row["state"])
            if place:
                stations.append(self._station(row, place.lat, place.lon, "gazetteer"))
            else:
                unmatched.setdefault(f"{row['city']}|{row['state']}", []).append(row)

        if opts["external_fallback"]:
            self._fill_fallback(unmatched, fallback, fallback_path)

        dropped = 0
        for key, group in unmatched.items():
            coords = fallback.get(key)
            if coords:
                stations.extend(self._station(r, coords[0], coords[1], "fallback") for r in group)
            else:
                dropped += len(group)
                self.stdout.write(self.style.WARNING(f"  no coordinates for {key} ({len(group)} rows)"))

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)

        total = len(rows)
        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded {len(stations)} US stations "
                f"({len(stations) / total:.1%} of {total} unique US rows); "
                f"{dropped} dropped without coordinates; {skipped_non_us} non-US rows skipped."
            )
        )

    def _read_rows(self, csv_path: Path) -> tuple[list[dict], int]:
        """Parse, keep US rows only, and collapse duplicates (same ID + address) to the cheapest."""
        best: dict[tuple, dict] = {}
        skipped_non_us = 0
        with csv_path.open(encoding="utf-8-sig", newline="") as fh:
            for raw in csv.DictReader(fh):
                state = raw["State"].strip().upper()
                if state not in STATE_NAMES:
                    skipped_non_us += 1
                    continue
                try:
                    row = {
                        "opis_id": int(raw["OPIS Truckstop ID"]),
                        "name": raw["Truckstop Name"].strip(),
                        "address": " ".join(raw["Address"].split()),
                        "city": raw["City"].strip(),
                        "state": state,
                        "rack_id": int(raw["Rack ID"]) if raw["Rack ID"].strip() else None,
                        "price": float(raw["Retail Price"]),
                    }
                except (KeyError, ValueError):
                    continue
                key = (row["opis_id"], row["address"].upper(), row["city"].upper(), state)
                if key not in best or row["price"] < best[key]["price"]:
                    best[key] = row
        return list(best.values()), skipped_non_us

    @staticmethod
    def _station(row: dict, lat: float, lon: float, source: str) -> FuelStation:
        return FuelStation(**row, lat=lat, lon=lon, geo_source=source)

    def _fill_fallback(self, unmatched: dict, fallback: dict, path: Path) -> None:
        todo = [k for k in unmatched if k not in fallback]
        if not todo:
            return
        self.stdout.write(f"Geocoding {len(todo)} towns via Nominatim (~{len(todo)}s)...")
        session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
        for i, key in enumerate(todo, 1):
            city, state = key.split("|")
            try:
                resp = session.get(
                    NOMINATIM_URL,
                    params={"city": city, "state": STATE_NAMES[state], "country": "USA",
                            "format": "jsonv2", "limit": 1},
                    timeout=20,
                )
                resp.raise_for_status()
                hits = resp.json()
                fallback[key] = [float(hits[0]["lat"]), float(hits[0]["lon"])] if hits else None
            except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
                self.stdout.write(self.style.WARNING(f"  {key}: {exc}"))
            if i % 20 == 0:
                self.stdout.write(f"  {i}/{len(todo)}")
            time.sleep(1.1)  # Nominatim usage policy: max 1 request/second
        path.write_text(json.dumps(fallback, indent=1, sort_keys=True))
