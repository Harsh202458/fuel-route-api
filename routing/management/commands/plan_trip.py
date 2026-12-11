"""Run the trip planner from the command line (handy before the HTTP API exists).

    python manage.py plan_trip "New York, NY" "Los Angeles, CA"
    python manage.py plan_trip "Chicago, IL" "Houston, TX" --start-full --json
"""

import json

from django.core.management.base import BaseCommand, CommandError

from routing.exceptions import TripError
from routing.services.trip import plan_trip


class Command(BaseCommand):
    help = "Plan the cheapest fuel stops between two US locations."

    def add_arguments(self, parser):
        parser.add_argument("start")
        parser.add_argument("finish")
        parser.add_argument("--start-full", action="store_true", help="Start with a full tank.")
        parser.add_argument("--json", action="store_true", help="Print the full JSON result.")

    def handle(self, *args, **opts):
        try:
            result = plan_trip(opts["start"], opts["finish"], start_full=opts["start_full"])
        except TripError as exc:
            raise CommandError(f"[{exc.code}] {exc.message}") from exc

        if opts["json"]:
            self.stdout.write(json.dumps(result, indent=2))
            return

        out = self.stdout.write
        out(f"{result['start']['label']} -> {result['finish']['label']}: "
            f"{result['distance_miles']} mi, {result['duration_hours']} h")
        for s in result["fuel_stops"]:
            out(f"  #{s['stop']:<2} mile {s['mile_marker']:>7}  {s['name'][:34]:<34} "
                f"{s['city']}, {s['state']:<3} ${s['price_per_gallon']:.3f}  "
                f"{s['gallons']:>6.1f} gal  ${s['cost']:>8.2f}  (arrive w/ {s['fuel_on_arrival_miles']} mi)")
        out(f"Total: {result['total_gallons']} gal, ${result['total_fuel_cost']}")
        out(f"meta: {result['meta']}")
