"""API tests. The routing provider is mocked, so these run offline and fast."""

from unittest import mock

import numpy as np
from django.core.cache import cache
from django.test import TestCase

from routing.exceptions import RouteNotFound
from routing.models import FuelStation
from routing.services import station_index
from routing.services.router import Route


def straight_route(start, end, miles):
    """A fake route: straight line between the two points, `miles` long by road."""
    t = np.linspace(0, 1, 400)[:, None]
    coords = np.array([start.lat, start.lon]) * (1 - t) + np.array([end.lat, end.lon]) * t
    return Route(coords=coords, distance_miles=miles, duration_seconds=miles * 60, provider="mock")


class TripApiTests(TestCase):
    # Kansas City, MO -> Denver, CO is roughly due west along I-70 (~600 mi).
    START, FINISH = "39.0997,-94.5786", "39.7392,-104.9903"

    @classmethod
    def setUpTestData(cls):
        lat = lambda lon: 39.0997 + (lon + 94.5786) / (-104.9903 + 94.5786) * (39.7392 - 39.0997)  # noqa: E731
        stations = [  # (name, lon, price): placed on the straight line between the endpoints
            ("Start Fuel", -94.60, 3.50),
            ("Cheap Mid", -98.00, 2.90),
            ("Pricey Late", -102.00, 3.90),
            ("Far Off Route", -99.00, 1.00),  # moved 1 degree north below, so ~69 mi away
        ]
        for i, (name, lon, price) in enumerate(stations, 1):
            FuelStation.objects.create(
                opis_id=i, name=name, address="I-70", city="X", state="KS", price=price,
                lat=lat(lon) + (1.0 if name == "Far Off Route" else 0.0), lon=lon, geo_source="gazetteer",
            )

    def setUp(self):
        cache.clear()
        station_index.reset_station_index()
        patcher = mock.patch("routing.services.router._osrm_route",
                             side_effect=lambda s, e: straight_route(s, e, 600.0))
        self.osrm = patcher.start()
        self.addCleanup(patcher.stop)

    def test_get_returns_plan_with_cost_stops_route_and_map(self):
        resp = self.client.get("/api/route/", {"start": self.START, "finish": self.FINISH})
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        names = [s["name"] for s in body["fuel_stops"]]
        self.assertEqual(names[0], "Start Fuel")
        self.assertIn("Cheap Mid", names)
        self.assertNotIn("Far Off Route", names)        # outside the corridor
        self.assertAlmostEqual(body["total_gallons"], 60.0, places=1)  # 600 mi / 10 MPG
        self.assertAlmostEqual(body["total_fuel_cost"], sum(s["cost"] for s in body["fuel_stops"]), places=1)
        self.assertEqual(body["route"]["type"], "LineString")
        self.assertIn("/map/?start=", body["map_url"])
        self.assertEqual(body["meta"]["external_calls"], 1)

    def test_post_json_and_options(self):
        resp = self.client.post("/api/route/", {"start": self.START, "finish": self.FINISH,
                                                "start_full": True, "include_route": False},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertNotIn("route", body)
        self.assertTrue(body["assumptions"]["start_with_full_tank"])
        self.assertAlmostEqual(body["total_gallons"], 10.0, places=1)  # 600 - 500 free miles

    def test_repeated_request_uses_cache(self):
        params = {"start": self.START, "finish": self.FINISH}
        self.client.get("/api/route/", params)
        body = self.client.get("/api/route/", params).json()
        self.assertEqual(self.osrm.call_count, 1)
        self.assertEqual(body["meta"]["external_calls"], 0)

    def test_missing_param_is_400(self):
        resp = self.client.get("/api/route/", {"start": self.START})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "invalid_request")

    def test_outside_usa_is_400(self):
        resp = self.client.get("/api/route/", {"start": "48.8566,2.3522", "finish": self.FINISH})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["error"]["code"], "location_outside_usa")

    def test_unroutable_is_422(self):
        self.osrm.side_effect = RouteNotFound("No drivable route between these locations.")
        resp = self.client.get("/api/route/", {"start": self.START, "finish": self.FINISH})
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"]["code"], "route_not_found")

    def test_no_fuel_in_range_is_422(self):
        FuelStation.objects.exclude(name="Start Fuel").delete()
        station_index.reset_station_index()
        resp = self.client.get("/api/route/", {"start": self.START, "finish": self.FINISH})
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["error"]["code"], "no_fuel_available")

    def test_map_page_renders(self):
        resp = self.client.get("/map/", {"start": self.START, "finish": self.FINISH})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "trip-data")
        self.assertContains(resp, "Cheap Mid")

    def test_map_page_shows_errors(self):
        resp = self.client.get("/map/", {"start": "48.8566,2.3522", "finish": self.FINISH})
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "outside the USA", status_code=400)
