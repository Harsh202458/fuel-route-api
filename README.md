# Fuel Route Optimizer API

A Django REST API. You give it a start and a finish in the USA, and it returns:
- the driving route (GeoJSON, plus a link to an interactive map),
- the best places to fuel along the way (500-mile range),
- the total fuel cost at 10 MPG, using the prices in the supplied OPIS CSV.

It makes **one external call per request**: a single routing call, and none for a repeated route.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt        # macOS/Linux: .venv/bin/pip
python manage.py migrate
python manage.py load_stations                       # ~6 s, fully offline
python manage.py runserver
```

- API: `GET http://127.0.0.1:8000/api/route/?start=New York, NY&finish=Los Angeles, CA`
- Map: open the returned `map_url`, or go to http://127.0.0.1:8000/
- Postman: import `postman/Fuel-Route-API.postman_collection.json`
- Tests: `python manage.py test routing` (39 tests, offline). Lint: `ruff check .`

No API keys are needed. Routing uses the public OSRM server by default. If `ORS_API_KEY` is set in `.env`, it uses
OpenRouteService instead (see `.env.example`).

## API

`GET /api/route/` (query string) or `POST /api/route/` (JSON body)

| Param | Required | Description |
|---|---|---|
| `start`, `finish` | yes | `"City, ST"` (e.g. `Dallas, TX`, `St. Louis, MO`) or `"lat,lng"`. Other text, such as a street address, falls back to Nominatim (one extra call). |
| `start_full` | no | `true` = start with a full tank, which is not charged. Default `false`: the tank starts empty, so the cost covers the whole trip. |
| `stop_penalty` | no | USD each stop is "worth" when choosing stops (default `10`). `0` = the absolute cheapest plan. It is never added to the reported cost. |
| `include_route` | no | Include the GeoJSON route geometry (default `true`). |

Response (shortened):

```json
{
  "start":  {"lat": 40.662712, "lon": -73.938677, "label": "New York, NY", "resolved_by": "gazetteer"},
  "finish": {"lat": 34.019394, "lon": -118.410825, "label": "Los Angeles, CA", "resolved_by": "gazetteer"},
  "distance_miles": 2810.5, "duration_hours": 50.26,
  "total_gallons": 281.05, "total_fuel_cost": 860.2,
  "fuel_stops": [
    {"stop": 1, "station_id": 8328, "opis_id": 62790, "name": "7-ELEVEN #40084", "address": "US-46/US-1/US-9",
     "city": "Palisades Park", "state": "NJ", "lat": 40.847017, "lon": -73.997061,
     "price_per_gallon": 3.099, "mile_marker": 9.6, "off_route_miles": 8.2,
     "fuel_on_arrival_miles": 0.0, "gallons": 39.6, "cost": 122.73}
  ],
  "route": {"type": "LineString", "coordinates": [[-73.93872, 40.6631], "..."]},
  "map_url": "http://127.0.0.1:8000/map/?start=New+York%2C+NY&finish=Los+Angeles%2C+CA",
  "meta": {"router": "osrm", "external_calls": 1, "stations_considered": 459,
           "timings": {"geocode_ms": 1.8, "routing_ms": 1114.0, "stations_ms": 41.0, "optimize_ms": 70.0}}
}
```

Errors always have the shape `{"error": {"code", "message", "details"}}`:
- `400`: `invalid_request`, `location_not_found`, `location_outside_usa`
- `422`: `route_not_found`, `no_fuel_available`
- `502`: `upstream_service_error`

## How it works

| Step | Code | External calls |
|---|---|---|
| **Station data, once at load time.** The CSV has only city and state, so each station is matched against the US Census Gazetteer files (places, then county subdivisions) to get coordinates. | `management/commands/load_stations.py`, `services/gazetteer.py` | 0 at request time |
| **Inputs.** `lat,lng` and `City, ST` are resolved offline from the same gazetteer. | `services/geocode.py` | 0 |
| **Route.** One OSRM (or ORS) call returns the full polyline. Results are cached per start/finish pair. | `services/router.py` | **1** (0 when cached) |
| **Stations on the route.** A KD-tree over all stations, stored as 3-D unit vectors so distances are exact on the sphere, finds those within `CORRIDOR_MILES` (10). Each one gets a route mile marker. | `services/station_index.py` | 0 |
| **Optimal stops.** An exact dynamic program (below). | `services/optimizer.py` | 0 |

### The optimizer
The goal is to minimise **fuel cost + `stop_penalty` × number of stops**, given a 500-mile tank.
- **The key fact** (Khuller et al., *"To fill or not to fill"*): in an optimal plan, every stop either fills the tank or
  buys just enough to reach the next stop empty.
- **What that means:** the fuel in the tank on arrival at a station can only take a small, finite set of values, so a
  forward dynamic program over (station, fuel on arrival) finds the true optimum.
- **Speed:** a prefix minimum keeps it fast, about 70 ms for a cross-country trip.
- **Checked by tests:** with `stop_penalty=0`, the results match a linear-programming solver exactly on random instances.

Why the stop penalty: the cheapest plan for New York → Los Angeles uses 17 stops, some of them 1-gallon top-ups that
save less than a cent per gallon. With the default $10 penalty the same trip takes **7 stops** (6 is the minimum
possible) and costs **0.9% more** ($860.20 vs $852.51).

### Data notes
- 8,151 CSV rows. 620 Canadian rows are skipped, and 905 duplicates (same ID and address) are collapsed, keeping the
  cheapest price. That leaves **6,626 unique US stations, of which 6,621 have coordinates (99.9%)**.
- 164 stations are in towns that aren't in the Census files. They were geocoded once via Nominatim, and the results
  are saved in `data/geocode_fallback.json`, so loading never calls out again (`--external-fallback` refreshes it).
- Stations are placed at their town's centre, so `mile_marker` is approximate. `off_route_miles` is reported, and
  detours aren't added to the distance.

### Assumptions
- The tank starts empty, so total gallons = distance / 10.
  - The first stop is chosen within `START_GRACE_MILES` (50) of the start.
  - The fuel used to drive to that first stop is paid for there.
- The full 500-mile range is used, with no safety reserve, as the brief specifies.

## Performance
Measured on a laptop with a warm server:

| Request | Time | External calls |
|---|---|---|
| New route | ~1 s, of which ~0.9–1.1 s is the OSRM call itself (the app's own work is ~40–120 ms) | 1 |
| Repeated route | ~130 ms (cached) | 0 |

- The station index and gazetteer are loaded once at startup in a background thread (`routing/apps.py`), so no
  database query runs per request.

## Configuration (`.env`)
`ORS_API_KEY`, `ROUTER` (`osrm`/`ors`), `VEHICLE_RANGE_MILES`, `MILES_PER_GALLON`, `CORRIDOR_MILES`,
`START_GRACE_MILES`, `STOP_PENALTY_USD`, `ALLOW_EXTERNAL_GEOCODING`. See `fuelroute/settings.py`.

## Layout
```
fuelroute/settings.py            config (FUEL dict)
routing/
  models.py                      FuelStation
  management/commands/           load_stations, plan_trip (CLI)
  services/gazetteer.py          offline city/state -> lat/lon
  services/geocode.py            parse/resolve start & finish
  services/router.py             one routing call (OSRM / ORS) + cache
  services/station_index.py      KD-tree corridor search
  services/optimizer.py          exact fuel-stop DP
  services/trip.py               orchestration + timings
  views.py serializers.py api_errors.py urls.py
  templates/routing/map.html     Leaflet map
  tests/                         optimizer (LP-verified), services, routers (mocked), API
data/                            fuel prices CSV, Census gazetteer, fallback geocodes
postman/                         Postman collection
```
