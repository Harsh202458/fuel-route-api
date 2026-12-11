from rest_framework import serializers


class TripRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200, trim_whitespace=True,
                                  help_text='"City, ST" (e.g. "Dallas, TX") or "lat,lng".')
    finish = serializers.CharField(max_length=200, trim_whitespace=True)
    start_full = serializers.BooleanField(required=False, default=False,
                                          help_text="Start with a full (free) tank instead of empty.")
    stop_penalty = serializers.FloatField(
        required=False, min_value=0, max_value=1000, default=None, allow_null=True,
        help_text="USD a stop is 'worth' when choosing stops; 0 = cheapest. Default from settings.",
    )
    include_route = serializers.BooleanField(required=False, default=True,
                                             help_text="Include the route GeoJSON geometry.")
