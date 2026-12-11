import numpy as np
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from routing.exceptions import LocationNotFound, LocationOutsideUSA
from routing.services.geocode import resolve_location
from routing.services.router import decode_polyline
from routing.services.station_index import StationIndex, StationRecord

NO_EXTERNAL = override_settings(FUEL={**settings.FUEL, "ALLOW_EXTERNAL_GEOCODING": False})


@NO_EXTERNAL
class ResolveLocationTests(SimpleTestCase):
    def test_lat_lng(self):
        loc, calls = resolve_location("40.7128, -74.0060")
        self.assertEqual((loc.lat, loc.lon, calls), (40.7128, -74.006, 0))

    def test_city_state_variants_resolve_offline(self):
        for text in ["Dallas, TX", "dallas, texas", "Dallas TX", "St. Louis, MO, USA", "Saint Louis, MO"]:
            loc, calls = resolve_location(text)
            self.assertEqual(calls, 0, text)
            self.assertEqual(loc.source, "gazetteer", text)

    def test_coordinates_outside_usa(self):
        with self.assertRaises(LocationOutsideUSA):
            resolve_location("51.5,-0.12")

    def test_canadian_province(self):
        with self.assertRaises(LocationOutsideUSA):
            resolve_location("Toronto, ON")

    def test_unknown_state_code(self):
        with self.assertRaises(LocationNotFound):
            resolve_location("Springfield, ZZ")

    def test_unresolvable_without_external_geocoding(self):
        with self.assertRaises(LocationNotFound):
            resolve_location("somewhere over the rainbow")


class PolylineTests(SimpleTestCase):
    def test_decode_google_example(self):
        # Example from Google's polyline algorithm documentation.
        coords = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", precision=5)
        np.testing.assert_allclose(coords, [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])


class StationIndexTests(SimpleTestCase):
    def test_finds_stations_near_route_with_mile_markers(self):
        records = [
            StationRecord(1, 1, "on route", "", "", "KS", 3.0, 39.0, -99.0),
            StationRecord(2, 2, "near", "", "", "KS", 3.0, 39.05, -98.5),    # ~3.5 mi off
            StationRecord(3, 3, "far", "", "", "KS", 3.0, 40.0, -98.0),      # ~69 mi off
        ]
        index = StationIndex(records)
        coords = np.array([[39.0, -99.0 + i * 0.01] for i in range(101)])  # due east, ~54 miles
        cum = np.linspace(0, 53.7, 101)
        found = {s.station.name: s for s in index.along_route(coords, cum, corridor_miles=10)}
        self.assertEqual(set(found), {"on route", "near"})
        self.assertAlmostEqual(found["on route"].mile, 0.0, delta=0.6)
        self.assertAlmostEqual(found["near"].mile, 26.9, delta=1.0)
        self.assertAlmostEqual(found["near"].off_route_miles, 3.5, delta=0.3)
