"""One JSON error shape for every failure: {"error": {"code", "message", "details"}}."""

import logging

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler

from routing.exceptions import TripError

logger = logging.getLogger("routing")


def api_exception_handler(exc, context):
    if isinstance(exc, TripError):
        return _error(exc.status_code, exc.code, exc.message, exc.details)
    if isinstance(exc, ValidationError):
        return _error(status.HTTP_400_BAD_REQUEST, "invalid_request",
                      "Invalid request parameters.", exc.detail)

    response = exception_handler(exc, context)
    if response is not None:
        data = response.data
        detail = data.get("detail", data) if isinstance(data, dict) else data
        return _error(response.status_code, getattr(exc, "default_code", "error"), str(detail), {})

    logger.exception("Unhandled error in %s", context.get("view"))
    return _error(status.HTTP_500_INTERNAL_SERVER_ERROR, "internal_error", "Unexpected server error.", {})


def _error(status_code: int, code: str, message: str, details) -> Response:
    return Response({"error": {"code": code, "message": message, "details": details}}, status=status_code)
