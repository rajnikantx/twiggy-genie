"""Load the dataset (restaurants.json, dishes.json) into Postgres.

Safe to run on every start: it does nothing when the files have not changed.
Dataset ids (R001, D0001) are kept exactly as shipped, because the automated
tests address restaurants and dishes by those ids.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from twiggy.core.db import Database

_VARIANT_SUFFIX = re.compile(r" \((Combo|Large|Regular|Special)\)$")

_RESTAURANT_SQL = """
insert into restaurants
    (id, name, city, cuisine, description, lat, lng, rating, open_hours, is_open, price_band)
values
    (%(id)s, %(name)s, %(city)s, %(cuisine)s, %(description)s, %(lat)s, %(lng)s,
     %(rating)s, %(open_hours)s, %(is_open)s, %(price_band)s)
on conflict (id) do update set
    name = excluded.name, city = excluded.city, cuisine = excluded.cuisine,
    description = excluded.description, lat = excluded.lat, lng = excluded.lng,
    rating = excluded.rating, open_hours = excluded.open_hours,
    is_open = excluded.is_open, price_band = excluded.price_band
"""

_DISH_SQL = """
insert into dishes
    (id, restaurant_id, name, base_name, veg_type, jain_friendly, spice_level,
     allergens, price, prep_minutes, rating)
values
    (%(id)s, %(restaurant_id)s, %(name)s, %(base_name)s, %(veg_type)s, %(jain_friendly)s,
     %(spice_level)s, %(allergens)s, %(price)s, %(prep_minutes)s, %(rating)s)
on conflict (id) do update set
    restaurant_id = excluded.restaurant_id, name = excluded.name,
    base_name = excluded.base_name, veg_type = excluded.veg_type,
    jain_friendly = excluded.jain_friendly, spice_level = excluded.spice_level,
    allergens = excluded.allergens, price = excluded.price,
    prep_minutes = excluded.prep_minutes, rating = excluded.rating
"""


def base_name(name: str) -> str:
    """'Masala Dosa (Large)' -> 'Masala Dosa'. 'Veg Thali (Coastal)' is left alone."""
    return _VARIANT_SUFFIX.sub("", name)


def seed_catalogue(db: Database, data_dir: Path) -> dict:
    restaurants_raw = (data_dir / "restaurants.json").read_bytes()
    dishes_raw = (data_dir / "dishes.json").read_bytes()
    digest = hashlib.sha256(restaurants_raw + b"\0" + dishes_raw).hexdigest()

    with db.connection() as conn:
        row = conn.execute("select value from app_meta where key = 'catalogue_sha256'").fetchone()
        if row and row["value"] == digest:
            return {"skipped": True}

        restaurants = json.loads(restaurants_raw)
        dishes = [{**dish, "base_name": base_name(dish["name"])} for dish in json.loads(dishes_raw)]
        with conn.cursor() as cur:
            cur.executemany(_RESTAURANT_SQL, restaurants)
            cur.executemany(_DISH_SQL, dishes)
        conn.execute(
            "insert into app_meta (key, value) values ('catalogue_sha256', %s) "
            "on conflict (key) do update set value = excluded.value",
            (digest,),
        )
    return {"skipped": False, "restaurants": len(restaurants), "dishes": len(dishes)}
