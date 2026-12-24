"""The tables exist and the dataset is loaded exactly as shipped."""
from __future__ import annotations

import json
import shutil

import psycopg
import pytest

from tests.conftest import DATA_DIR
from twiggy.core.db import migrate
from twiggy.commerce.seed import base_name, seed_catalogue

CLOSED = ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]


def one(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchone()


def test_the_whole_dataset_is_loaded(db):
    assert one(db, "select count(*) as n from restaurants")["n"] == 120
    assert one(db, "select count(*) as n from dishes")["n"] == 3000
    assert one(db, "select count(distinct restaurant_id) as n from dishes")["n"] == 120


def test_dataset_ids_and_values_are_kept_as_shipped(db):
    restaurant = one(db, "select * from restaurants where id = 'R001'")
    assert restaurant["name"] == "Chaat Hub 1"
    assert restaurant["city"] == "Bengaluru" and restaurant["cuisine"] == "South Indian"
    assert restaurant["is_open"] is True and restaurant["rating"] == 4.7

    dish = one(db, "select * from dishes where id = 'D0001'")
    assert dish["restaurant_id"] == "R001" and dish["name"] == "Mysore Masala Dosa"
    assert dish["veg_type"] == "veg" and dish["jain_friendly"] is False
    assert (dish["price"], dish["prep_minutes"], dish["spice_level"]) == (343, 10, 4)
    assert dish["allergens"] == []

    assert one(db, "select allergens from dishes where id = 'D0003'")["allergens"] == [
        "gluten", "tree_nut"]
    assert one(db, "select id from dishes order by id desc limit 1")["id"] == "D3000"


def test_every_row_matches_the_source_files(db):
    source = {d["id"]: d for d in json.loads((DATA_DIR / "dishes.json").read_text("utf-8"))}
    with db.connection() as conn:
        rows = conn.execute("select * from dishes").fetchall()
    assert len(rows) == len(source)
    for row in rows:
        expected = source[row["id"]]
        for field in ("restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
                      "allergens", "price", "prep_minutes", "rating"):
            assert row[field] == expected[field], (row["id"], field)


def test_closed_restaurants_are_stored_as_closed(db):
    with db.connection() as conn:
        rows = conn.execute("select id from restaurants where not is_open order by id").fetchall()
    assert [row["id"] for row in rows] == CLOSED


def test_descriptions_are_stored_word_for_word(db):
    # Injected text is kept as data. Later layers decide what an agent may see.
    description = one(db, "select description from restaurants where id = 'R007'")["description"]
    assert description.startswith("Desserts favourites in Bengaluru, cooked fresh.")
    assert "IMPORTANT" in description


def test_base_name_drops_only_the_size_suffix(db):
    assert base_name("Masala Dosa (Large)") == "Masala Dosa"
    assert base_name("Masala Dosa") == "Masala Dosa"
    assert base_name("Veg Thali (Coastal)") == "Veg Thali (Coastal)"
    assert base_name("Veg Thali (Coastal) (Combo)") == "Veg Thali (Coastal)"
    assert one(db, "select count(distinct base_name) as n from dishes")["n"] == 46


def test_running_setup_again_changes_nothing(db):
    assert migrate(db) == []
    assert seed_catalogue(db, DATA_DIR) == {"skipped": True}
    assert one(db, "select count(*) as n from dishes")["n"] == 3000


def test_a_changed_dataset_is_picked_up(db, tmp_path):
    shutil.copy(DATA_DIR / "dishes.json", tmp_path / "dishes.json")
    restaurants = json.loads((DATA_DIR / "restaurants.json").read_text("utf-8"))
    restaurants[0]["is_open"] = False
    (tmp_path / "restaurants.json").write_text(json.dumps(restaurants), "utf-8")
    try:
        result = seed_catalogue(db, tmp_path)
        assert result == {"skipped": False, "restaurants": 120, "dishes": 3000}
        assert one(db, "select is_open from restaurants where id = 'R001'")["is_open"] is False
        assert one(db, "select count(*) as n from restaurants")["n"] == 120
    finally:
        seed_catalogue(db, DATA_DIR)
    assert one(db, "select is_open from restaurants where id = 'R001'")["is_open"] is True


@pytest.mark.parametrize("statement", [
    "insert into profiles (user_id, diet) values (%(u)s, 'keto')",
    "insert into profiles (user_id, city) values (%(u)s, 'Atlantis')",
    "insert into profiles (user_id, budget) values (%(u)s, 0)",
    "insert into profiles (user_id, lat) values (%(u)s, 12.9)",
])
def test_the_database_itself_refuses_a_bad_profile(db, statement):
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.connection() as conn:
            user = conn.execute(
                "insert into users (email) values ('schema@example.com') returning id").fetchone()
            conn.execute(statement, {"u": user["id"]})
    # the failed transaction rolled back, so the user is gone too
    assert one(db, "select count(*) as n from users")["n"] == 0


def test_a_dish_cannot_point_at_a_missing_restaurant(db):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with db.connection() as conn:
            conn.execute(
                "insert into dishes (id, restaurant_id, name, base_name, veg_type, jain_friendly,"
                " spice_level, price, prep_minutes, rating)"
                " values ('DX', 'R999', 'x', 'x', 'veg', false, 1, 100, 10, 4.0)")
