"""Domain errors, each carrying the HTTP status and machine-readable code the API will return."""


class TripError(Exception):
    status_code = 400
    code = "trip_error"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class LocationNotFound(TripError):
    code = "location_not_found"


class LocationOutsideUSA(TripError):
    code = "location_outside_usa"


class RouteNotFound(TripError):
    status_code = 422
    code = "route_not_found"


class NoFuelAvailable(TripError):
    """A stretch of the route longer than the vehicle range has no fuel station."""

    status_code = 422
    code = "no_fuel_available"


class UpstreamServiceError(TripError):
    status_code = 502
    code = "upstream_service_error"
