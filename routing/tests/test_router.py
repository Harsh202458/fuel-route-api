"""Routing provider tests with HTTP mocked, so they need no API key or network."""

from unittest import mock

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from routing.exceptions import RouteNotFound, UpstreamServiceError
from routing.services.geocode import Location
from routing.services.router import METERS_PER_MILE, get_route

START = Location(39.0997, -94.5786, "Kansas City, MO", "gazetteer")
END = Location(39.7392, -104.9903, "Denver, CO", "gazetteer")

ORS = override_settings(FUEL={**settings.FUEL, "ROUTER": "ors", "ORS_API_KEY": "test-key"})
OSRM = override_settings(FUEL={**settings.FUEL, "ROUTER": "osrm"})

# Shape of a real ORS /v2/directions/driving-car/geojson response (trimmed).
ORS_RESPONSE = {
    "type": "FeatureCollection",
    "features": [{
        "type": "Feature",
        "properties": {"summary": {"distance": 966_000.0, "duration": 32_400.0}},
        "geometry": {"type": "LineString",
                     "coordinates": [[-94.5786, 39.0997], [-99.3, 38.9], [-104.9903, 39.7392]]},
    }],
}


def fake_response(status=200, payload=None):
    resp = mock.Mock(status_code=status, ok=200 <= status < 300)
    resp.json.return_value = payload if payload is not None else {}
    return resp


@ORS
class OpenRouteServiceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("routing.services.router.requests.request",
                             return_value=fake_response(payload=ORS_RESPONSE))
        self.http = patcher.start()
        self.addCleanup(patcher.stop)

    def test_parses_geometry_distance_and_duration(self):
        route, calls = get_route(START, END)
        self.assertEqual((route.provider, calls), ("ors", 1))
        # ORS returns [lon, lat]; the app works in [lat, lon].
        np.testing.assert_allclose(route.coords[0], [39.0997, -94.5786])
        np.testing.assert_allclose(route.coords[-1], [39.7392, -104.9903])
        self.assertAlmostEqual(route.distance_miles, 966_000 / METERS_PER_MILE)
        self.assertEqual(route.duration_seconds, 32_400)

    def test_sends_one_authorized_post_with_lon_lat_order(self):
        get_route(START, END)
        self.http.assert_called_once()
        method, url = self.http.call_args.args
        kwargs = self.http.call_args.kwargs
        self.assertEqual(method, "POST")
        self.assertIn("/v2/directions/driving-car/geojson", url)
        self.assertEqual(kwargs["headers"]["Authorization"], "test-key")
        self.assertEqual(kwargs["json"]["coordinates"], [[-94.5786, 39.0997], [-104.9903, 39.7392]])

    def test_second_call_is_cached(self):
        get_route(START, END)
        _, calls = get_route(START, END)
        self.assertEqual(calls, 0)
        self.http.assert_called_once()

    def test_unroutable_points_raise_route_not_found(self):
        self.http.return_value = fake_response(404)
        with self.assertRaises(RouteNotFound):
            get_route(START, END)

    def test_empty_feature_list_raises_route_not_found(self):
        self.http.return_value = fake_response(payload={"type": "FeatureCollection", "features": []})
        with self.assertRaises(RouteNotFound):
            get_route(START, END)

    def test_server_error_raises_upstream_error(self):
        self.http.return_value = fake_response(503)
        with self.assertRaises(UpstreamServiceError):
            get_route(START, END)


@OSRM
class OsrmTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    @mock.patch("routing.services.router.requests.request")
    def test_parses_polyline_response(self, http):
        http.return_value = fake_response(payload={
            "code": "Ok",
            # polyline6 encoding of (39.0997,-94.5786) -> (39.7392,-104.9903)
            "routes": [{"geometry": "grmqiAnyrksDw_`f@fjnzR", "distance": 966_000.0, "duration": 32_400.0}],
        })
        route, calls = get_route(START, END)
        self.assertEqual((route.provider, calls), ("osrm", 1))
        np.testing.assert_allclose(route.coords, [[39.0997, -94.5786], [39.7392, -104.9903]], atol=1e-6)
        self.assertEqual(http.call_args.args[0], "GET")
