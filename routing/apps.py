import logging
import os
import sys
import threading

from django.apps import AppConfig

logger = logging.getLogger("routing")


class RoutingConfig(AppConfig):
    name = "routing"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        # Pre-load the gazetteer and station index in the background when serving, so the
        # first request doesn't pay ~0.3 s for it. Skipped for migrate/test/other commands.
        runserver = "runserver" in sys.argv and (
            os.environ.get("RUN_MAIN") == "true" or "--noreload" in sys.argv  # the serving process
        )
        serving = runserver or any(
            name in os.path.basename(sys.argv[0]) for name in ("gunicorn", "uvicorn", "daphne")
        )
        if serving:
            threading.Thread(target=_warm_up, name="fuel-warmup", daemon=True).start()


def _warm_up():
    from django.db import connection

    from routing.services.gazetteer import get_gazetteer
    from routing.services.station_index import get_station_index

    try:
        get_gazetteer()
        index = get_station_index()
        logger.info("Warm-up done: %d stations indexed.", len(index))
    except Exception:  # e.g. migrations not run yet: requests will report it instead
        logger.warning("Warm-up skipped", exc_info=True)
    finally:
        connection.close()
