"""Distance and travel time.

Delivery ETA = the dish's prep time + travel time from the restaurant to the
user. Travel is straight-line distance at a fixed city speed.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

#: Minutes of travel per straight-line kilometre (about 24 km/h door to door).
MINUTES_PER_KM = 2.5

#: Where a user is assumed to be when the profile has a city but no coordinates.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Pune": (18.5204, 73.8567),
    "Chennai": (13.0827, 80.2707),
}

_EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (math.sin(d_lat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2)
    return 2 * _EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def user_point(profile: Mapping[str, Any], restaurant: Mapping[str, Any]) -> tuple[float, float]:
    """The user's position: their own coordinates when the profile has them,
    otherwise the centre of the restaurant's city.

    For a user in the same city that is their city centre. For a user with no
    city, or one looking at a restaurant in another city, it still gives a
    sensible in-city delivery time instead of a cross-country one.
    """
    if profile.get("lat") is not None and profile.get("lng") is not None:
        return profile["lat"], profile["lng"]
    return CITY_CENTRES[restaurant["city"]]


def distance_km(profile: Mapping[str, Any], restaurant: Mapping[str, Any]) -> float:
    lat, lng = user_point(profile, restaurant)
    return haversine_km(lat, lng, restaurant["lat"], restaurant["lng"])


def travel_minutes(km: float) -> int:
    return math.ceil(km * MINUTES_PER_KM)
