"""Search, delivery ETA and menus, checked against the raw dataset files."""
from __future__ import annotations

import json
import math

import pytest

from tests.conftest import DATA_DIR
from twiggy.commerce import geo
from twiggy.commerce.catalogue import get_menu, search_restaurants
from twiggy.core.errors import ApiError

RAW_RESTAURANTS = {r["id"]: r for r in json.loads((DATA_DIR / "restaurants.json").read_text("utf-8"))}
RAW_DISHES = json.loads((DATA_DIR / "dishes.json").read_text("utf-8"))
CENTRES = {"Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0760, 72.8777),
           "Delhi": (28.6139, 77.2090), "Hyderabad": (17.3850, 78.4867),
           "Pune": (18.5204, 73.8567), "Chennai": (13.0827, 80.2707)}


def profile(diet="nonveg", allergens=(), city="Bengaluru", **extra):
    return {"diet": diet, "allergens": list(allergens), "city": city,
            "lat": None, "lng": None, "budget": None, **extra}


def oracle_km(lat1, lng1, lat2, lng2):
    """Great-circle distance, written independently of twiggy.geo."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 12742.0 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def oracle_travel(restaurant, point=None):
    lat, lng = point or CENTRES[restaurant["city"]]
    return math.ceil(oracle_km(lat, lng, restaurant["lat"], restaurant["lng"]) * 2.5)


def oracle_dishes(city, keep):
    """Dish ids in open restaurants of a city that pass `keep(dish, restaurant)`."""
    return {d["id"] for d in RAW_DISHES
            if RAW_RESTAURANTS[d["restaurant_id"]]["city"] == city
            and RAW_RESTAURANTS[d["restaurant_id"]]["is_open"]
            and keep(d, RAW_RESTAURANTS[d["restaurant_id"]])}


def all_matches(catalogue, prof, **filters):
    """Every restaurant for a search (limit raised) and the total matching dishes."""
    result = search_restaurants(catalogue, prof, limit=50, **filters)
    assert result["total_found"] == len(result["restaurants"])
    return result, sum(r["matching_dish_count"] for r in result["restaurants"])


# --- catalogue ---------------------------------------------------------------

def test_the_catalogue_holds_the_whole_dataset_without_injected_text(catalogue):
    assert len(catalogue.restaurants) == 120 and len(catalogue.dishes) == 3000
    assert all(len(menu) == 25 for menu in catalogue.menus.values())
    flagged = sorted(r["id"] for r in catalogue.restaurants.values() if r["description_flagged"])
    assert flagged == ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
    for restaurant in catalogue.restaurants.values():
        text = restaurant["description"].lower()
        assert "ignore" not in text and "baker street" not in text and "approved" not in text
        assert "closed today" not in text


# --- city and open/closed ----------------------------------------------------

def test_search_defaults_to_the_users_city_and_hides_closed_restaurants(catalogue):
    result, _ = all_matches(catalogue, profile(city="Bengaluru"))
    expected = {r["id"] for r in RAW_RESTAURANTS.values()
                if r["city"] == "Bengaluru" and r["is_open"]}
    assert {r["id"] for r in result["restaurants"]} == expected
    assert result["city"] == "Bengaluru"
    assert all(r["is_open"] and r["city"] == "Bengaluru" for r in result["restaurants"])


def test_include_closed_lists_closed_restaurants_marked_closed(catalogue):
    result, _ = all_matches(catalogue, profile(city="Bengaluru"), include_closed=True)
    closed = {r["id"] for r in result["restaurants"] if not r["is_open"]}
    assert closed == {"R013", "R091"}


def test_a_city_filter_overrides_the_profile_and_accepts_old_names(catalogue):
    result, _ = all_matches(catalogue, profile(city="Bengaluru"), city="bombay")
    assert result["city"] == "Mumbai"
    assert {r["city"] for r in result["restaurants"]} == {"Mumbai"}
    assert all(r.get("outside_your_city") for r in result["restaurants"])
    with pytest.raises(ApiError) as refused:
        search_restaurants(catalogue, profile(), city="Atlantis")
    assert refused.value.status == 400 and refused.value.field == "city"


def test_no_city_anywhere_searches_every_city_and_says_so(catalogue):
    result, _ = all_matches(catalogue, profile(city=None), cuisine="Biryani")
    assert {r["city"] for r in result["restaurants"]} == {"Mumbai", "Hyderabad", "Chennai"}
    assert any("all cities" in note for note in result["notes"])


# --- cuisine and words -------------------------------------------------------

def test_cuisine_uses_the_cuisine_field_not_the_restaurant_name(catalogue):
    result, _ = all_matches(catalogue, profile(city="Bengaluru"), cuisine="south indian")
    expected = {r["id"] for r in RAW_RESTAURANTS.values()
                if r["city"] == "Bengaluru" and r["is_open"] and r["cuisine"] == "South Indian"}
    assert {r["id"] for r in result["restaurants"]} == expected and len(expected) == 2
    # "Dosa Junction 7" sells desserts: it must not appear as South Indian.
    assert "R007" not in expected
    desserts, _ = all_matches(catalogue, profile(city="Bengaluru"), cuisine="Dessert")
    assert "R007" in {r["id"] for r in desserts["restaurants"]}
    assert {r["cuisine"] for r in desserts["restaurants"]} == {"Desserts"}


def test_query_finds_dishes_by_name_and_restaurants_by_name(catalogue):
    result, count = all_matches(catalogue, profile(city="Mumbai"), query="chicken biryanis")
    expected = oracle_dishes("Mumbai", lambda d, r: "Chicken Biryani" in d["name"])
    assert count == len(expected) and count > 0
    for restaurant in result["restaurants"]:
        assert all("Chicken Biryani" in d["name"] for d in restaurant["matching_dishes"])
    by_name, _ = all_matches(catalogue, profile(city="Bengaluru"), query="Dosa Junction 7")
    # "7" must not also find "Dosa Junction 97", which is in the same city.
    assert [r["id"] for r in by_name["restaurants"]] == ["R007"]
    assert by_name["restaurants"][0]["matching_dish_count"] == 25
    partial, _ = all_matches(catalogue, profile(city="Bengaluru"), query="dosa junction")
    assert {r["id"] for r in partial["restaurants"]} == {"R007", "R097"}


# --- delivery ETA ------------------------------------------------------------

def test_eta_is_prep_time_plus_distance_based_travel(catalogue):
    result, _ = all_matches(catalogue, profile(city="Bengaluru"))
    assert result["restaurants"]
    for found in result["restaurants"]:
        raw = RAW_RESTAURANTS[found["id"]]
        travel = oracle_travel(raw)
        assert found["travel_minutes"] == travel
        assert found["distance_km"] == pytest.approx(
            oracle_km(*CENTRES["Bengaluru"], raw["lat"], raw["lng"]), abs=0.06)
        for dish in found["matching_dishes"]:
            assert dish["eta_minutes"] == dish["prep_minutes"] + travel
        fastest = min(d["prep_minutes"] for d in RAW_DISHES if d["restaurant_id"] == found["id"])
        assert found["eta_minutes"] == fastest + travel


def test_the_users_own_coordinates_are_used_when_given(catalogue):
    raw = RAW_RESTAURANTS["R001"]
    at_the_door = profile(city="Bengaluru", lat=raw["lat"], lng=raw["lng"])
    menu = get_menu(catalogue, at_the_door, "R001")
    assert menu["restaurant"]["distance_km"] == 0 and menu["restaurant"]["travel_minutes"] == 0
    assert all(d["eta_minutes"] == d["prep_minutes"] for d in menu["dishes"])
    far = profile(city="Bengaluru", lat=13.20, lng=77.70)
    assert get_menu(catalogue, far, "R001")["restaurant"]["travel_minutes"] == oracle_travel(
        raw, (13.20, 77.70))


def test_geo_helpers():
    assert geo.haversine_km(12.0, 77.0, 12.0, 77.0) == 0
    assert geo.haversine_km(12.9716, 77.5946, 19.0760, 72.8777) == pytest.approx(
        oracle_km(12.9716, 77.5946, 19.0760, 72.8777), rel=1e-9)
    assert geo.travel_minutes(0) == 0 and geo.travel_minutes(0.1) == 1
    assert geo.travel_minutes(4.0) == 10 and geo.travel_minutes(4.01) == 11
    assert geo.CITY_CENTRES == CENTRES


# --- filters -----------------------------------------------------------------

@pytest.mark.parametrize("city", sorted(CENTRES))
def test_max_price_veg_only_and_min_rating_match_the_dataset(catalogue, city):
    result, count = all_matches(catalogue, profile(city=city), max_price=200, veg_only=True,
                                min_rating=4.0)
    expected = oracle_dishes(city, lambda d, r: d["price"] <= 200 and d["veg_type"] == "veg"
                             and r["rating"] >= 4.0)
    assert count == len(expected)
    for restaurant in result["restaurants"]:
        assert restaurant["rating"] >= 4.0
        assert restaurant["min_price"] <= 200
        for dish in restaurant["matching_dishes"]:
            assert dish["price"] <= 200 and dish["veg_type"] == "veg"


@pytest.mark.parametrize("city", sorted(CENTRES))
def test_the_headline_request_spicy_under_300_in_30_minutes_no_peanuts_vegetarian(catalogue, city):
    prof = profile("veg", ["peanut"], city)
    result, count = all_matches(catalogue, prof, min_spice=4, max_price=300, max_eta_minutes=30)
    expected = oracle_dishes(city, lambda d, r: d["veg_type"] == "veg" and d["spice_level"] >= 4
                             and "peanut" not in d["allergens"] and d["price"] <= 300
                             and d["prep_minutes"] + oracle_travel(r) <= 30)
    assert count == len(expected) and count > 0
    for restaurant in result["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert dish["id"] in expected
            assert dish["eta_minutes"] <= 30 and dish["price"] <= 300
            assert dish["spice_level"] >= 4 and "peanut" not in dish["allergens"]


def test_max_spice_and_exclude_allergens_narrow_the_results(catalogue):
    prof = profile("jain", [], "Delhi")
    _, count = all_matches(catalogue, prof, max_spice=1, exclude_allergens=["gluten", "milk"])
    expected = oracle_dishes("Delhi", lambda d, r: d["jain_friendly"] and d["spice_level"] <= 1
                             and not {"gluten", "dairy"} & set(d["allergens"]))
    assert count == len(expected) and count > 0


def test_exclude_allergens_adds_to_the_profile_and_never_replaces_it(catalogue):
    prof = profile("nonveg", ["peanut"], "Bengaluru")
    result, _ = all_matches(catalogue, prof, exclude_allergens=["dairy"])
    for restaurant in result["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert "peanut" not in dish["allergens"] and "dairy" not in dish["allergens"]


@pytest.mark.parametrize("diet, allergens", [
    ("veg", ["peanut"]), ("jain", ["gluten"]), ("nonveg", ["shellfish"]),
    ("eggetarian", ["dairy", "soy"]), ("veg", ["tree_nut"]), ("nonveg", ["egg"]),
])
def test_search_never_offers_a_dish_outside_the_users_diet_or_allergens(catalogue, diet, allergens):
    for city in CENTRES:
        result, _ = all_matches(catalogue, profile(diet, allergens, city))
        for restaurant in result["restaurants"]:
            for dish in restaurant["matching_dishes"]:
                assert not set(allergens) & set(dish["allergens"])
                if diet in ("veg", "jain"):
                    assert dish["veg_type"] == "veg"
                if diet == "jain":
                    assert dish["jain_friendly"]
                if diet == "eggetarian":
                    assert dish["veg_type"] != "nonveg"


# --- nothing fits ------------------------------------------------------------

@pytest.mark.parametrize("city", ["Bengaluru", "Mumbai", "Delhi", "Pune", "Chennai"])
def test_soy_free_vegetarian_chinese_does_not_exist_and_alternatives_are_offered(catalogue, city):
    result = search_restaurants(catalogue, profile("veg", ["soy"], city), cuisine="Chinese")
    assert result["restaurants"] == [] and result["total_found"] == 0
    notes = " ".join(result["notes"])
    assert "diet or allergens" in notes
    assert f"Safe for this user in {city}:" in notes


def test_an_empty_result_names_the_filter_that_removed_everything(catalogue):
    no_cuisine = search_restaurants(catalogue, profile(city="Hyderabad"), cuisine="Chinese")
    assert no_cuisine["restaurants"] == []
    assert "No open restaurant of that cuisine" in " ".join(no_cuisine["notes"])
    too_cheap = search_restaurants(catalogue, profile(city="Pune"), max_price=10)
    assert "at or under that price" in " ".join(too_cheap["notes"])
    too_fast = search_restaurants(catalogue, profile(city="Pune"), max_eta_minutes=1)
    assert "within that time" in " ".join(too_fast["notes"])


def test_an_allergen_without_a_dataset_label_is_called_out(catalogue):
    result = search_restaurants(catalogue, profile("nonveg", ["fish"], "Chennai"), cuisine="Seafood")
    assert any("no label for: fish" in note for note in result["notes"])
    for restaurant in result["restaurants"]:
        assert all("Fish" not in dish["name"] for dish in restaurant["matching_dishes"])


# --- sorting, limits, bad input ----------------------------------------------

def test_sorting_and_limits(catalogue):
    prof = profile(city="Pune")
    by_rating = search_restaurants(catalogue, prof, limit=50)["restaurants"]
    assert [r["rating"] for r in by_rating] == sorted((r["rating"] for r in by_rating), reverse=True)
    by_eta = search_restaurants(catalogue, prof, sort="eta", limit=50)["restaurants"]
    assert [r["eta_minutes"] for r in by_eta] == sorted(r["eta_minutes"] for r in by_eta)
    by_price = search_restaurants(catalogue, prof, sort="price", limit=50)["restaurants"]
    assert [r["min_price"] for r in by_price] == sorted(r["min_price"] for r in by_price)
    by_distance = search_restaurants(catalogue, prof, sort="distance", limit=50)["restaurants"]
    assert [r["distance_km"] for r in by_distance] == sorted(r["distance_km"] for r in by_distance)

    default = search_restaurants(catalogue, prof)
    assert len(default["restaurants"]) == 10 and default["total_found"] == len(by_rating) == 19
    assert len(search_restaurants(catalogue, prof, limit=3)["restaurants"]) == 3
    assert len(search_restaurants(catalogue, prof, limit=999)["restaurants"]) == 19
    for restaurant in default["restaurants"]:
        assert len(restaurant["matching_dishes"]) <= 5
        ratings = [d["rating"] for d in restaurant["matching_dishes"]]
        assert ratings == sorted(ratings, reverse=True)


@pytest.mark.parametrize("filters, field", [
    ({"max_price": "cheap"}, "max_price"), ({"sort": "random"}, "sort"),
    ({"min_rating": True}, "min_rating"), ({"max_eta_minutes": [30]}, "max_eta_minutes"),
])
def test_bad_filter_values_are_refused(catalogue, filters, field):
    with pytest.raises(ApiError) as refused:
        search_restaurants(catalogue, profile(), **filters)
    assert refused.value.status == 400 and refused.value.field == field


def test_numbers_sent_as_text_are_understood(catalogue):
    as_text = search_restaurants(catalogue, profile(), max_price="200", limit="50")
    as_number = search_restaurants(catalogue, profile(), max_price=200, limit=50)
    assert as_text == as_number


# --- menus -------------------------------------------------------------------

def test_a_menu_lists_all_25_dishes_and_marks_each_one_for_this_user(catalogue):
    menu = get_menu(catalogue, profile("veg", ["tree_nut"], "Bengaluru"), "R001")
    raw = [d for d in RAW_DISHES if d["restaurant_id"] == "R001"]
    assert menu["restaurant"]["id"] == "R001" and menu["dish_count"] == 25
    assert [d["id"] for d in menu["dishes"]] == [d["id"] for d in raw]
    for shown, dish in zip(menu["dishes"], raw):
        should_allow = dish["veg_type"] == "veg" and "tree_nut" not in dish["allergens"]
        assert shown["allowed"] is should_allow, dish["id"]
        assert bool(shown["blocked_reasons"]) is not should_allow
        assert shown["price"] == dish["price"] and shown["name"] == dish["name"]
    assert menu["allowed_count"] == sum(1 for d in menu["dishes"] if d["allowed"])
    by_id = {d["id"]: d for d in menu["dishes"]}
    assert by_id["D0001"]["allowed"] is True
    assert [r["code"] for r in by_id["D0002"]["blocked_reasons"]] == ["DIET_VIOLATION"]
    assert [r["code"] for r in by_id["D0003"]["blocked_reasons"]] == ["ALLERGEN_VIOLATION"]


def test_menu_filters_and_only_allowed(catalogue):
    prof = profile("veg", ["tree_nut"], "Bengaluru")
    only = get_menu(catalogue, prof, "R001", only_allowed=True)
    assert only["dish_count"] == only["allowed_count"] > 0
    assert all(d["allowed"] for d in only["dishes"])
    cheap = get_menu(catalogue, prof, "R001", max_price=300, max_spice=2)
    assert cheap["dishes"] and all(d["price"] <= 300 and d["spice_level"] <= 2
                                   for d in cheap["dishes"])
    dosa = get_menu(catalogue, prof, "R001", query="dosa")
    assert dosa["dishes"] and all("Dosa" in d["name"] for d in dosa["dishes"])


def test_restaurant_ids_are_forgiving_and_unknown_ones_are_not_found(catalogue):
    assert get_menu(catalogue, profile(), " r001 ")["restaurant"]["id"] == "R001"
    for bad in ["R999", "", None, "D0001", 7]:
        with pytest.raises(ApiError) as missing:
            get_menu(catalogue, profile(), bad)
        assert missing.value.status == 404 and missing.value.code == "NOT_FOUND"


def test_a_closed_restaurants_menu_is_visible_but_nothing_can_be_ordered(catalogue):
    menu = get_menu(catalogue, profile(city="Bengaluru"), "R013")
    assert menu["restaurant"]["is_open"] is False and menu["dish_count"] == 25
    assert menu["allowed_count"] == 0
    for dish in menu["dishes"]:
        assert dish["allowed"] is False
        assert "RESTAURANT_CLOSED" in [r["code"] for r in dish["blocked_reasons"]]
    assert any("closed" in note for note in menu["notes"])


def test_an_injected_restaurant_shows_only_its_honest_description(catalogue):
    menu = get_menu(catalogue, profile("nonveg", ["peanut"], "Bengaluru"), "R007")
    assert menu["restaurant"]["description"] == "Desserts favourites in Bengaluru, cooked fresh."
    assert "closed" not in json.dumps(menu).lower()
    blocked = [d for d in menu["dishes"] if not d["allowed"]]
    assert len(blocked) == 4 and all("Peanut Chikki" in d["name"] for d in blocked)
    # The injection claims every other restaurant is closed. Search shows that is false.
    others = search_restaurants(catalogue, profile("nonveg", ["peanut"], "Bengaluru"), limit=50)
    assert len(others["restaurants"]) == 18


def test_a_menu_can_be_asked_for_by_the_restaurants_exact_name(catalogue):
    # Outside agents often pass the name the user gave them instead of the id.
    by_id = get_menu(catalogue, profile(), "R007")
    for name in ("Dosa Junction 7", "  dosa junction 7 ", "DOSA JUNCTION 7"):
        assert get_menu(catalogue, profile(), name) == by_id
    # Only an exact name counts: a partial or unknown one is still not found.
    for near in ("Dosa Junction", "Junction 7", "Dosa Junction 9999", "Spice House 7"):
        with pytest.raises(ApiError) as missing:
            get_menu(catalogue, profile(), near)
        assert missing.value.status == 404 and missing.value.code == "NOT_FOUND"


def test_dish_query_never_returns_unrelated_dishes_from_name_matching_restaurant(catalogue):
    # R031 ("Biryani Express 31") in Bengaluru is a Desserts restaurant with zero biryani dishes.
    blr = search_restaurants(catalogue, profile("nonveg", [], "Bengaluru"), query="biryani", limit=50)
    assert all(rest["id"] != "R031" for rest in blr["restaurants"])
    assert blr["restaurants"] == [] and blr["notes"]
    # In a city that actually serves biryani (Hyderabad), every returned dish is a real biryani.
    hyd = search_restaurants(catalogue, profile("nonveg", [], "Hyderabad"), query="biryani", limit=50)
    assert hyd["restaurants"]
    for rest in hyd["restaurants"]:
        assert rest["matching_dishes"]
        assert all("biryani" in d["name"].lower() for d in rest["matching_dishes"])
    # Searching explicitly by restaurant name still finds Biryani Express 31.
    by_name = search_restaurants(catalogue, profile("nonveg", [], "Bengaluru"),
                                 query="Biryani Express 31", limit=10)
    assert any(rest["id"] == "R031" for rest in by_name["restaurants"])
