from urllib.parse import urlencode

from django.shortcuts import render
from django.urls import reverse
from rest_framework.response import Response
from rest_framework.views import APIView

from routing.exceptions import TripError
from routing.serializers import TripRequestSerializer
from routing.services.trip import plan_trip


class TripView(APIView):
    """Plan the cheapest fuel stops between two US locations.

    GET  /api/route/?start=New York, NY&finish=Los Angeles, CA
    POST /api/route/  {"start": "...", "finish": "...", "start_full": false, "stop_penalty": 10}
    """

    authentication_classes: list = []
    permission_classes: list = []

    def get(self, request):
        return self._handle(request, request.query_params)

    def post(self, request):
        return self._handle(request, request.data)

    def _handle(self, request, data):
        serializer = TripRequestSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data

        result = plan_trip(params["start"], params["finish"], start_full=params["start_full"],
                           stop_penalty=params["stop_penalty"])

        map_query = {"start": params["start"], "finish": params["finish"]}
        if params["start_full"]:
            map_query["start_full"] = "true"
        if params["stop_penalty"] is not None:
            map_query["stop_penalty"] = params["stop_penalty"]
        result["map_url"] = request.build_absolute_uri(f"{reverse('trip-map')}?{urlencode(map_query)}")
        if not params["include_route"]:
            result.pop("route")
        return Response(result)


def map_view(request):
    """Leaflet map of the route and fuel stops (same inputs as the API)."""
    context = {"start": request.GET.get("start", ""), "finish": request.GET.get("finish", "")}
    if not (context["start"] and context["finish"]):
        return render(request, "routing/map.html", context)

    serializer = TripRequestSerializer(data=request.GET)
    if not serializer.is_valid():
        context["error"] = "; ".join(f"{k}: {' '.join(map(str, v))}" for k, v in serializer.errors.items())
        return render(request, "routing/map.html", context, status=400)
    params = serializer.validated_data
    try:
        context["trip"] = plan_trip(params["start"], params["finish"], start_full=params["start_full"],
                                    stop_penalty=params["stop_penalty"])
    except TripError as exc:
        context["error"] = exc.message
        return render(request, "routing/map.html", context, status=exc.status_code)
    return render(request, "routing/map.html", context)
