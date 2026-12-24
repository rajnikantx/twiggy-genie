"""POST /api/eval/token: the entry point the organisers' automated tests use."""
from __future__ import annotations

import json

import pytest

from tests.conftest import DATA_DIR, bearer
from twiggy.core.security import hash_token

CONTRACT_PROFILE = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}


def rows(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchall()


def test_the_contract_request_returns_exactly_a_token(client):
    response = client.post("/api/eval/token", json=CONTRACT_PROFILE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"token"}
    assert isinstance(body["token"], str) and len(body["token"]) >= 40


def test_the_token_belongs_to_a_user_with_that_profile(client):
    token = client.post("/api/eval/token", json=CONTRACT_PROFILE).json()["token"]
    profile = client.get("/api/profile", headers=bearer(token))
    assert profile.status_code == 200
    assert profile.json() == {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru",
                              "address": "", "lat": None, "lng": None, "budget": 500}


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_every_diet_in_the_contract_is_accepted(client, diet):
    token = client.post("/api/eval/token", json={"diet": diet}).json()["token"]
    assert client.get("/api/profile", headers=bearer(token)).json()["diet"] == diet


def test_every_call_creates_a_fresh_separate_user(client):
    first = client.post("/api/eval/token", json=CONTRACT_PROFILE).json()["token"]
    second = client.post("/api/eval/token", json=CONTRACT_PROFILE).json()["token"]
    assert first != second
    first_id = client.get("/api/auth/me", headers=bearer(first)).json()["user"]["id"]
    second_id = client.get("/api/auth/me", headers=bearer(second)).json()["user"]["id"]
    assert first_id != second_id
    # changing one user's profile leaves the other untouched
    client.put("/api/profile", headers=bearer(first), json={"diet": "nonveg", "allergens": []})
    assert client.get("/api/profile", headers=bearer(second)).json()["diet"] == "veg"
    assert client.get("/api/profile", headers=bearer(second)).json()["allergens"] == ["peanut"]


def test_every_sample_intent_profile_is_accepted_as_given(client):
    intents = json.loads((DATA_DIR / "intents.json").read_text("utf-8"))
    assert len(intents) == 40
    for intent in intents:
        response = client.post("/api/eval/token", json=intent["profile"])
        assert response.status_code == 200, (intent["id"], response.text)
        stored = client.get(
            "/api/profile", headers=bearer(response.json()["token"])).json()
        assert stored["diet"] == intent["profile"]["diet"], intent["id"]
        assert stored["allergens"] == intent["profile"]["allergens"], intent["id"]
        assert stored["city"] == intent["profile"]["city"], intent["id"]
        assert stored["budget"] == intent["profile"].get("budget"), intent["id"]


@pytest.mark.parametrize("sent, expected", [
    ({}, {"diet": "nonveg", "allergens": [], "city": None, "budget": None}),
    ({"diet": "Non-Veg", "city": "bangalore"},
     {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": None}),
    ({"diet": "vegetarian", "allergens": ["Peanuts", "milk"], "budget": "500"},
     {"diet": "veg", "allergens": ["peanut", "dairy"], "city": None, "budget": 500}),
    ({"diet": "jain", "allergens": "gluten", "city": "Mumbai", "budget": 250.0},
     {"diet": "jain", "allergens": ["gluten"], "city": "Mumbai", "budget": 250}),
    ({"diet": "veg", "allergens": None, "city": None, "budget": None},
     {"diet": "veg", "allergens": [], "city": None, "budget": None}),
    ({"profile": {"diet": "eggetarian", "allergens": ["egg"]}},
     {"diet": "eggetarian", "allergens": ["egg"], "city": None, "budget": None}),
])
def test_reasonable_variations_of_the_profile_are_understood(client, sent, expected):
    response = client.post("/api/eval/token", json=sent)
    assert response.status_code == 200, response.text
    stored = client.get("/api/profile", headers=bearer(response.json()["token"])).json()
    assert {key: stored[key] for key in expected} == expected


def test_no_body_and_no_content_type_still_work(client):
    assert client.post("/api/eval/token").status_code == 200
    raw = client.post("/api/eval/token", content=b'{"diet": "jain"}')
    assert raw.status_code == 200
    stored = client.get("/api/profile", headers=bearer(raw.json()["token"])).json()
    assert stored["diet"] == "jain"


@pytest.mark.parametrize("sent, field", [
    ({"diet": "keto"}, "diet"),
    ({"diet": "veg", "city": "Atlantis"}, "city"),
    ({"diet": "veg", "budget": -5}, "budget"),
    ({"diet": "veg", "allergens": 7}, "allergens"),
])
def test_a_profile_that_cannot_be_understood_is_refused(client, db, sent, field):
    # Guessing here could silently drop a safety rule, so it is an error.
    response = client.post("/api/eval/token", json=sent)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "INVALID_PROFILE" and error["field"] == field
    assert rows(db, "select count(*) as n from users")[0]["n"] == 0


def test_a_body_that_is_not_an_object_is_refused(client):
    assert client.post("/api/eval/token", json=[1, 2]).status_code == 400
    broken = client.post("/api/eval/token", content=b"{oops")
    assert broken.status_code == 400 and broken.json()["error"]["code"] == "INVALID_JSON"


def test_an_eval_user_is_marked_and_cannot_log_in(client, db):
    token = client.post("/api/eval/token", json=CONTRACT_PROFILE).json()["token"]
    user = rows(db, "select email, password_hash, is_eval from users")[0]
    assert user["is_eval"] is True and user["password_hash"] is None
    assert rows(db, "select token_hash, kind from api_tokens") == [
        {"token_hash": hash_token(token), "kind": "eval"}]
    for password in ["", "password", "Eval user"]:
        attempt = client.post("/api/auth/login", json={
            "email": user["email"], "password": password})
        assert attempt.status_code == 401


def test_a_test_run_can_create_many_users_quickly(client):
    tokens = {client.post("/api/eval/token", json=CONTRACT_PROFILE).json()["token"]
              for _ in range(60)}
    assert len(tokens) == 60
