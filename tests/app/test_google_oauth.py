"""Google OAuth 2.0 web login (PKCE S256, CSRF state cookie, account linking)."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from tests.conftest import make_settings
from twiggy.api.oauth import OAUTH_STATE_COOKIE, _pkce_challenge
from twiggy.main import create_app


def _google_app(db, *, enabled: bool = True, userinfo: dict | None = None):
    settings = make_settings(
        google_client_id="gid-test" if enabled else "",
        google_client_secret="gsec-test" if enabled else "",
    )
    app = create_app(settings, db=db)
    seen: list[dict] = []

    async def fake_exchange(code: str, code_verifier: str, redirect_uri: str, cfg):
        seen.append({"code": code, "verifier": code_verifier, "redirect_uri": redirect_uri})
        return userinfo if userinfo is not None else {
            "sub": "google-sub-123",
            "email": "priya@gmail.com",
            "email_verified": True,
            "name": "Priya Sharma",
        }

    app.state.google_exchange = fake_exchange
    return app, seen


def test_auth_providers_reflects_whether_google_oauth_is_configured(db):
    disabled_app, _ = _google_app(db, enabled=False)
    enabled_app, _ = _google_app(db, enabled=True)
    with TestClient(disabled_app) as c1, TestClient(enabled_app) as c2:
        assert c1.get("/api/auth/providers").json() == {"google": False}
        assert c2.get("/api/auth/providers").json() == {"google": True}
        resp = c1.get("/api/auth/google/start", follow_redirects=False)
        assert resp.status_code == 302 and resp.headers["location"] == "/?auth_error=not_configured"


def test_google_oauth_creates_account_sets_session_cookie_and_verifies_pkce(db):
    app, seen = _google_app(db)
    with TestClient(app) as client:
        start = client.get("/api/auth/google/start", follow_redirects=False)
        assert start.status_code == 302
        target = urlsplit(start.headers["location"])
        assert target.netloc == "accounts.google.com"
        params = parse_qs(target.query)
        assert params["client_id"] == ["gid-test"]
        assert params["code_challenge_method"] == ["S256"]
        assert params["scope"] == ["openid email profile"]
        state = params["state"][0]
        challenge = params["code_challenge"][0]

        # Complete callback with matching state cookie.
        callback = client.get(
            f"/api/auth/google/callback?code=auth-code-1&state={state}",
            follow_redirects=False,
        )
        assert callback.status_code == 302 and callback.headers["location"] == "/"
        assert len(seen) == 1 and seen[0]["code"] == "auth-code-1"
        assert _pkce_challenge(seen[0]["verifier"]) == challenge

        # Session cookie works immediately on /api/auth/me.
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["user"]["email"] == "priya@gmail.com"
        assert body["user"]["name"] == "Priya Sharma"
        assert body["profile"]["city"] == "Bengaluru"


def test_google_oauth_links_to_existing_email_account_and_preserves_profile(db):
    app, _ = _google_app(db, userinfo={
        "sub": "google-sub-existing",
        "email": "Existing@Example.com",
        "email_verified": True,
        "name": "Google Name",
    })
    with TestClient(app) as client:
        created = client.post("/api/auth/signup", json={
            "email": "existing@example.com", "password": "password123",
            "name": "Raj", "diet": "jain", "city": "Pune",
        })
        assert created.status_code == 201
        original_id = created.json()["user"]["id"]
        client.post("/api/auth/logout")

        start = client.get("/api/auth/google/start", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get(
            f"/api/auth/google/callback?code=code-2&state={state}",
            follow_redirects=False,
        )
        assert callback.status_code == 302 and callback.headers["location"] == "/"

        me = client.get("/api/auth/me").json()
        assert me["user"]["id"] == original_id
        assert me["user"]["name"] == "Raj"          # existing name preserved
        assert me["profile"]["diet"] == "jain"      # existing profile preserved
        assert me["profile"]["city"] == "Pune"


def test_google_oauth_rejects_bad_state_and_unverified_email(db):
    app, seen = _google_app(db, userinfo={
        "sub": "google-sub-unverified",
        "email": "unverified@example.com",
        "email_verified": False,
        "name": "No Verify",
    })
    with TestClient(app) as client:
        # Bad CSRF state never calls Google's token exchange.
        bad = client.get("/api/auth/google/callback?code=abc&state=wrong", follow_redirects=False)
        assert bad.status_code == 302 and bad.headers["location"] == "/?auth_error=invalid_state"
        assert seen == []

        # User cancelled on Google's consent screen.
        cancelled = client.get("/api/auth/google/callback?error=access_denied", follow_redirects=False)
        assert cancelled.status_code == 302 and cancelled.headers["location"] == "/?auth_error=cancelled"

        # Unverified Google email is refused.
        start = client.get("/api/auth/google/start", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        unverified = client.get(
            f"/api/auth/google/callback?code=abc&state={state}",
            follow_redirects=False,
        )
        assert unverified.status_code == 302 and unverified.headers["location"] == "/?auth_error=unverified_email"
        assert client.get("/api/auth/me").status_code == 401
        assert OAUTH_STATE_COOKIE not in client.cookies
