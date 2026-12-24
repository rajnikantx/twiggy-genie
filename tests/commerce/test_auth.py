"""Sign-up, login, sessions, profile and API tokens, through the real HTTP routes."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.conftest import bearer
from twiggy.core.security import hash_token


def rows(db, query, params=()):
    with db.connection() as conn:
        return conn.execute(query, params).fetchall()


# --- sign-up ---------------------------------------------------------------

def test_signup_creates_an_account_with_a_profile(client):
    response = client.post("/api/auth/signup", json={
        "email": "Asha@Example.com", "password": "correct-horse-9", "name": "Asha",
        "profile": {"diet": "veg", "allergens": ["peanuts"], "city": "bangalore",
                    "address": "12 MG Road", "budget": 500},
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user"]["email"] == "asha@example.com" and body["user"]["name"] == "Asha"
    assert body["profile"] == {
        "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru",
        "address": "12 MG Road", "lat": None, "lng": None, "budget": 500,
    }
    assert body["token"].startswith("twg_") and body["expires_at"]
    assert "password" not in response.text and "password_hash" not in response.text


def test_profile_fields_can_be_sent_next_to_the_email(client):
    response = client.post("/api/auth/signup", json={
        "email": "flat@example.com", "password": "correct-horse-9", "diet": "jain"})
    assert response.status_code == 201
    assert response.json()["profile"]["diet"] == "jain"


def test_passwords_and_tokens_are_never_stored_readable(signup, db):
    account = signup(password="a-very-secret-pass")
    user = rows(db, "select password_hash from users where email = %s", (account["email"],))[0]
    assert user["password_hash"].startswith("scrypt$")
    assert "a-very-secret-pass" not in user["password_hash"]
    stored = rows(db, "select token_hash, kind from api_tokens")
    assert stored == [{"token_hash": hash_token(account["token"]), "kind": "session"}]
    assert account["token"] not in stored[0]["token_hash"]


def test_the_same_email_cannot_sign_up_twice(client, signup):
    signup(email="dup@example.com")
    response = client.post("/api/auth/signup", json={
        "email": " DUP@example.com ", "password": "another-pass-1"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_TAKEN"


@pytest.mark.parametrize("body, code", [
    ({"email": "not-an-email", "password": "correct-horse-9"}, "INVALID_EMAIL"),
    ({"email": "a b@example.com", "password": "correct-horse-9"}, "INVALID_EMAIL"),
    ({"password": "correct-horse-9"}, "INVALID_EMAIL"),
    ({"email": "x@example.com", "password": "short"}, "INVALID_PASSWORD"),
    ({"email": "x@example.com", "password": "p" * 200}, "INVALID_PASSWORD"),
    ({"email": "x@example.com"}, "INVALID_PASSWORD"),
    ({"email": "x@example.com", "password": "correct-horse-9", "name": 7}, "INVALID_NAME"),
    ({"email": "x@example.com", "password": "correct-horse-9", "diet": "keto"},
     "INVALID_PROFILE"),
    ({"email": "x@example.com", "password": "correct-horse-9", "profile": "veg"},
     "INVALID_PROFILE"),
])
def test_a_bad_signup_is_refused_and_creates_nothing(client, db, body, code):
    response = client.post("/api/auth/signup", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert rows(db, "select count(*) as n from users")[0]["n"] == 0


def test_text_with_quotes_is_stored_as_data(client, db):
    # Would break a query built by joining strings.
    email = "o'brien@example.com"
    name = "Robert'); drop table users;--"
    response = client.post("/api/auth/signup", json={
        "email": email, "password": "correct-horse-9", "name": name})
    assert response.status_code == 201
    assert rows(db, "select name from users where email = %s", (email,)) == [{"name": name}]
    login = client.post("/api/auth/login", json={"email": email, "password": "correct-horse-9"})
    assert login.status_code == 200


def test_signup_cannot_set_internal_fields(client, db):
    client.post("/api/auth/signup", json={
        "email": "plain@example.com", "password": "correct-horse-9",
        "is_eval": True, "id": 999})
    assert rows(db, "select is_eval from users") == [{"is_eval": False}]
    assert rows(db, "select id from users where id = 999") == []


# --- login and sessions ----------------------------------------------------

def test_login_gives_a_working_token(client, signup):
    account = signup(diet="veg")
    response = client.post("/api/auth/login", json={
        "email": account["email"].upper(), "password": account["password"]})
    assert response.status_code == 200
    body = response.json()
    assert body["token"] != account["token"]
    assert body["profile"]["diet"] == "veg"
    me = client.get("/api/auth/me", headers=bearer(body["token"]))
    assert me.status_code == 200 and me.json()["user"]["email"] == account["email"]


def test_wrong_password_and_unknown_email_look_the_same(client, signup):
    account = signup()
    wrong = client.post("/api/auth/login", json={
        "email": account["email"], "password": "not-the-password"})
    unknown = client.post("/api/auth/login", json={
        "email": "nobody@example.com", "password": "not-the-password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.json()["error"]["code"] == "INVALID_CREDENTIALS"


@pytest.mark.parametrize("body", [{}, {"email": "a@example.com"}, {"email": 5, "password": 5}])
def test_login_needs_an_email_and_a_password(client, body):
    assert client.post("/api/auth/login", json=body).status_code == 400


def test_repeated_wrong_passwords_are_slowed_down(client, signup):
    account = signup()
    attempt = {"email": account["email"], "password": "wrong-password"}
    for _ in range(10):
        assert client.post("/api/auth/login", json=attempt).status_code == 401
    blocked = client.post("/api/auth/login", json=attempt)
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"
    assert int(blocked.headers["retry-after"]) > 0
    # another account is not affected
    other = signup()
    ok = client.post("/api/auth/login", json={
        "email": other["email"], "password": other["password"]})
    assert ok.status_code == 200


def test_the_website_session_is_an_http_only_cookie(client):
    response = client.post("/api/auth/signup", json={
        "email": "cookie@example.com", "password": "correct-horse-9"})
    cookie = response.headers["set-cookie"].lower()
    assert "twiggy_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    # the same client is now signed in without sending a header
    me = client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["user"]["email"] == "cookie@example.com"


def test_logout_ends_only_that_session(client, signup):
    account = signup()
    second = client.post("/api/auth/login", json={
        "email": account["email"], "password": account["password"]}).json()["token"]
    assert client.post("/api/auth/logout", headers=bearer(second)).status_code == 200
    assert client.get("/api/auth/me", headers=bearer(second)).status_code == 401
    assert client.get("/api/auth/me", headers=bearer(account["token"])).status_code == 200


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer twg_not-a-real-token"},
    {"Authorization": "Bearer "},
    {"Authorization": "Basic dXNlcjpwYXNz"},
    {"Authorization": "twg_missing-the-scheme"},
    {"Authorization": "Bearer " + "x" * 5000},
])
def test_requests_without_a_valid_token_are_refused(new_client, headers):
    for method, path in [("get", "/api/auth/me"), ("get", "/api/profile"),
                         ("put", "/api/profile"), ("get", "/api/tokens"),
                         ("post", "/api/tokens"), ("post", "/api/auth/logout")]:
        response = getattr(new_client(), method)(path, headers=headers)
        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
        assert response.headers["www-authenticate"] == "Bearer"


def test_an_expired_token_stops_working(client, signup, db):
    account = signup()
    assert client.get("/api/profile", headers=bearer(account["token"])).status_code == 200
    with db.connection() as conn:
        conn.execute("update api_tokens set expires_at = now() - interval '1 minute'")
    assert client.get("/api/profile", headers=bearer(account["token"])).status_code == 401


# --- profile ---------------------------------------------------------------

def test_a_profile_edit_changes_only_what_is_sent(client, signup):
    account = signup(diet="veg", allergens=["peanut"], city="Pune", budget=400)
    auth = bearer(account["token"])
    edited = client.put("/api/profile", headers=auth, json={"budget": 650})
    assert edited.status_code == 200
    assert edited.json() == {"diet": "veg", "allergens": ["peanut"], "city": "Pune",
                             "address": "", "lat": None, "lng": None, "budget": 650}
    patched = client.patch("/api/profile", headers=auth, json={
        "allergens": ["milk", "Peanuts"], "address": "4 Park Street",
        "lat": 18.52, "lng": 73.85})
    assert patched.json()["allergens"] == ["peanut", "dairy"]
    assert client.get("/api/profile", headers=auth).json() == {
        "diet": "veg", "allergens": ["peanut", "dairy"], "city": "Pune",
        "address": "4 Park Street", "lat": 18.52, "lng": 73.85, "budget": 650}


@pytest.mark.parametrize("change", [
    {"diet": "keto"}, {"city": "Atlantis"}, {"budget": -1}, {"allergens": 5}, {"lat": 12.9},
])
def test_a_bad_profile_edit_changes_nothing(client, signup, change):
    account = signup(diet="jain", budget=300)
    auth = bearer(account["token"])
    response = client.put("/api/profile", headers=auth, json=change)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_PROFILE"
    profile = client.get("/api/profile", headers=auth).json()
    assert profile["diet"] == "jain" and profile["budget"] == 300


def test_one_user_cannot_see_or_change_another(client, signup):
    asha = signup(diet="veg", allergens=["peanut"], budget=300)
    ravi = signup(diet="nonveg", budget=900)
    client.put("/api/profile", headers=bearer(asha["token"]),
               json={"diet": "jain", "budget": 111, "user_id": ravi["user"]["id"]})
    assert client.get("/api/profile", headers=bearer(ravi["token"])).json() == {
        "diet": "nonveg", "allergens": [], "city": None, "address": "",
        "lat": None, "lng": None, "budget": 900}
    assert client.get("/api/auth/me", headers=bearer(ravi["token"])).json()["user"]["id"] \
        == ravi["user"]["id"] != asha["user"]["id"]


# --- API tokens ------------------------------------------------------------

def test_an_api_token_can_be_created_listed_and_deleted(client, signup):
    account = signup()
    auth = bearer(account["token"])
    created = client.post("/api/tokens", headers=auth)
    assert created.status_code == 201
    api_token = created.json()["token"]
    assert client.get("/api/profile", headers=bearer(api_token)).status_code == 200

    listed = client.get("/api/tokens", headers=auth)
    assert api_token not in listed.text and account["token"] not in listed.text
    kinds = {row["kind"]: row for row in listed.json()["tokens"]}
    assert set(kinds) == {"session", "api"}
    assert kinds["session"]["current"] is True and kinds["api"]["current"] is False

    assert client.delete(f"/api/tokens/{created.json()['id']}", headers=auth).status_code == 200
    assert client.get("/api/profile", headers=bearer(api_token)).status_code == 401
    assert client.delete(f"/api/tokens/{created.json()['id']}", headers=auth).status_code == 404


def test_a_user_cannot_delete_someone_elses_token(client, signup):
    asha, ravi = signup(), signup()
    ravi_token_id = client.get(
        "/api/tokens", headers=bearer(ravi["token"])).json()["tokens"][0]["id"]
    response = client.delete(f"/api/tokens/{ravi_token_id}", headers=bearer(asha["token"]))
    assert response.status_code == 404
    assert client.get("/api/auth/me", headers=bearer(ravi["token"])).status_code == 200


def test_there_is_a_cap_on_active_api_tokens(client, signup):
    auth = bearer(signup()["token"])
    for _ in range(20):
        assert client.post("/api/tokens", headers=auth).status_code == 201
    capped = client.post("/api/tokens", headers=auth)
    assert capped.status_code == 409 and capped.json()["error"]["code"] == "TOO_MANY_TOKENS"


# --- cross-site and request handling ---------------------------------------

def test_a_change_from_another_website_is_refused_for_cookie_sessions(client):
    client.post("/api/auth/signup", json={
        "email": "site@example.com", "password": "correct-horse-9", "budget": 200})
    evil = client.put("/api/profile", json={"budget": 999},
                      headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert evil.json()["error"]["code"] == "CROSS_SITE_REQUEST"
    assert client.get("/api/profile").json()["budget"] == 200
    own = client.put("/api/profile", json={"budget": 250},
                     headers={"Origin": "http://testserver"})
    assert own.status_code == 200 and own.json()["budget"] == 250


def test_a_bearer_token_works_from_any_origin(client, signup):
    account = signup()
    response = client.put("/api/profile", json={"budget": 321}, headers={
        **bearer(account["token"]), "Origin": "https://some-mcp-client.example"})
    assert response.status_code == 200 and response.json()["budget"] == 321


def test_malformed_requests_get_a_clear_error(client):
    not_json = client.post("/api/auth/login", content=b"{not json",
                           headers={"Content-Type": "application/json"})
    assert not_json.status_code == 400 and not_json.json()["error"]["code"] == "INVALID_JSON"
    a_list = client.post("/api/auth/login", json=[1, 2, 3])
    assert a_list.status_code == 400 and a_list.json()["error"]["code"] == "INVALID_REQUEST"
    huge = client.post("/api/auth/signup", content=b'{"email":"' + b"a" * 70_000 + b'"}')
    assert huge.status_code == 413 and huge.json()["error"]["code"] == "BODY_TOO_LARGE"


def test_unknown_routes_and_methods_use_the_same_error_shape(client):
    missing = client.get("/api/nothing-here")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
    wrong = client.get("/api/auth/login")
    assert wrong.status_code == 405
    assert wrong.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_responses_carry_safe_headers(client):
    response = client.get("/api/auth/me")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_health_checks(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
def test_health_checks_answer_head_requests_from_uptime_monitors(client, path):
    response = client.head(path)
    assert response.status_code == 200
    assert response.content == b""


def test_an_unexpected_failure_does_not_leak_details(app):
    def boom():
        raise RuntimeError("database password is hunter2")

    app.add_api_route("/boom", boom)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "hunter2" not in response.text
