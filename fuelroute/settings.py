"""Django settings for the fuel route optimizer API."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [h for h in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.staticfiles",
    "rest_framework",
    "routing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

# Django's default ("same-origin") strips the Referer from the map's tile requests, and
# OpenStreetMap's tile servers reject requests without one.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

ROOT_URLCONF = "fuelroute.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    },
]

WSGI_APPLICATION = "fuelroute.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

# Route responses are cached so a repeated start/finish pair makes zero external calls.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuelroute",
        "TIMEOUT": 60 * 60 * 24,
        "OPTIONS": {"MAX_ENTRIES": 1000},
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "EXCEPTION_HANDLER": "routing.api_errors.api_exception_handler",
}

# --- Fuel routing configuration -------------------------------------------------
DATA_DIR = BASE_DIR / "data"

FUEL = {
    "FUEL_PRICES_CSV": DATA_DIR / "fuel-prices.csv",
    "GAZETTEER_FILES": [
        DATA_DIR / "2024_Gaz_place_national.txt",
        DATA_DIR / "2024_Gaz_cousubs_national.txt",
    ],
    "VEHICLE_RANGE_MILES": float(os.getenv("VEHICLE_RANGE_MILES", 500)),
    "MILES_PER_GALLON": float(os.getenv("MILES_PER_GALLON", 10)),
    # Stations whose (city-centroid) location is within this distance of the route are candidates.
    "CORRIDOR_MILES": float(os.getenv("CORRIDOR_MILES", 10)),
    # With an empty starting tank, the first stop must be within this many route miles of the start.
    "START_GRACE_MILES": float(os.getenv("START_GRACE_MILES", 50)),
    # Each fuel stop is treated as costing this much (driver time) when choosing stops, so the
    # plan skips stops that save only pennies. Never charged in the reported cost. 0 = cheapest.
    "STOP_PENALTY_USD": float(os.getenv("STOP_PENALTY_USD", 10)),
    # "osrm" (no key, public demo server) or "ors" (OpenRouteService, needs ORS_API_KEY).
    "ROUTER": os.getenv("ROUTER", "ors" if os.getenv("ORS_API_KEY") else "osrm"),
    "ORS_API_KEY": os.getenv("ORS_API_KEY", ""),
    "OSRM_BASE_URL": os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org"),
    "HTTP_TIMEOUT_SECONDS": float(os.getenv("HTTP_TIMEOUT_SECONDS", 15)),
    # Allow a free-text geocoding fallback (Nominatim) when a location isn't "City, ST" or "lat,lng".
    "ALLOW_EXTERNAL_GEOCODING": env_bool("ALLOW_EXTERNAL_GEOCODING", True),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"routing": {"handlers": ["console"], "level": "INFO"}},
}
