"""Current weather for a Twiggy city, used only to tune suggestions.

The numbers come from Open-Meteo (free, no key). A slow or failed lookup is
never an error for the user: the caller simply gets None and suggestions fall
back to the time of day.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from twiggy.commerce.geo import CITY_CENTRES

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_SECONDS = 900          # weather is looked up at most every 15 minutes per city
FAILURE_CACHE_SECONDS = 120  # do not hammer a service that is down
TIMEOUT_SECONDS = 1.5
HOT_FROM_C, COLD_UP_TO_C = 32, 18
# WMO weather codes for drizzle, rain, showers and thunderstorms.
_RAIN_CODES = set(range(51, 68)) | set(range(80, 83)) | set(range(95, 100))

Fetch = Callable[[float, float], dict]


def classify(temperature_c: float, precipitation_mm: float, code: int) -> str:
    """rainy, hot, cold or pleasant. Rain wins over temperature."""
    if precipitation_mm > 0 or code in _RAIN_CODES:
        return "rainy"
    if temperature_c >= HOT_FROM_C:
        return "hot"
    if temperature_c <= COLD_UP_TO_C:
        return "cold"
    return "pleasant"


_SUMMARY = {"rainy": "It's raining", "hot": "It's hot", "cold": "It's chilly",
            "pleasant": "The weather is pleasant"}


class Weather:
    """`for_city` returns {"condition", "temperature_c", "summary", "city"} or None."""

    def __init__(self, url: str = "", fetch: Fetch | None = None) -> None:
        self.url = url
        self._fetch = fetch or (self._http if url else None)
        self._cache: dict[str, tuple[float, dict | None]] = {}
        self._lock = threading.Lock()

    def _http(self, lat: float, lng: float) -> dict:
        query = urllib.parse.urlencode({
            "latitude": lat, "longitude": lng,
            "current": "temperature_2m,precipitation,weather_code"})
        with urllib.request.urlopen(f"{self.url}?{query}", timeout=TIMEOUT_SECONDS) as response:
            current = json.load(response)["current"]
        return {"temperature_c": current["temperature_2m"],
                "precipitation_mm": current["precipitation"], "code": current["weather_code"]}

    def for_city(self, city: Any) -> dict | None:
        if self._fetch is None or city not in CITY_CENTRES:
            return None
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(city)
            if cached and cached[0] > now:
                return cached[1]
        result: dict | None = None
        try:
            raw = self._fetch(*CITY_CENTRES[city])
            temperature = float(raw["temperature_c"])
            condition = classify(temperature, float(raw.get("precipitation_mm") or 0),
                                 int(raw.get("code") or 0))
            result = {"condition": condition, "temperature_c": round(temperature),
                      "summary": f"{_SUMMARY[condition]} in {city} ({round(temperature)}°C)",
                      "city": city}
        except Exception as error:  # network, timeout, an unexpected body
            logger.warning("weather lookup failed for %s: %s", city, type(error).__name__)
        with self._lock:
            self._cache[city] = (now + (CACHE_SECONDS if result else FAILURE_CACHE_SECONDS), result)
        return result
