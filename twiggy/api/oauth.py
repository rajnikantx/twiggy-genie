"""Google OAuth 2.0 sign-in (Authorization Code + PKCE S256 + CSRF state cookie)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx2
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from twiggy.api.deps import client_ip, set_session_cookie
from twiggy.commerce import accounts
from twiggy.commerce.profile_rules import parse_profile
from twiggy.core.config import Settings
from twiggy.core.errors import ApiError

router = APIRouter()
logger = logging.getLogger("twiggy.oauth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
OAUTH_STATE_COOKIE = "twiggy_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600


def _redirect_uri(request: Request, settings: Settings) -> str:
    if settings.google_redirect_uri:
        return settings.google_redirect_uri
    if settings.is_production:
        return settings.public_base_url.rstrip("/") + "/api/auth/google/callback"
    return str(request.base_url).rstrip("/") + "/api/auth/google/callback"


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _auth_error_redirect(code: str, settings: Settings) -> RedirectResponse:
    response = RedirectResponse(url=f"/?auth_error={code}", status_code=302)
    response.delete_cookie(
        OAUTH_STATE_COOKIE, httponly=True, samesite="lax",
        secure=settings.is_production, path="/api/auth/google",
    )
    return response


async def _default_google_exchange(
    code: str, code_verifier: str, redirect_uri: str, settings: Settings,
) -> dict[str, Any]:
    """Exchange Google's authorization code for verified user identity."""
    async with httpx2.AsyncClient(timeout=10.0) as http:
        token_resp = await http.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
            headers={"Accept": "application/json"},
        )
        if token_resp.status_code != 200:
            logger.warning("Google token exchange failed: HTTP %s", token_resp.status_code)
            raise ApiError(502, "OAUTH_EXCHANGE_FAILED", "Could not complete Google sign-in.")
        access_token = (token_resp.json() or {}).get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ApiError(502, "OAUTH_EXCHANGE_FAILED", "Google did not return an access token.")

        info_resp = await http.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        if info_resp.status_code != 200:
            logger.warning("Google userinfo failed: HTTP %s", info_resp.status_code)
            raise ApiError(502, "OAUTH_USERINFO_FAILED", "Could not read your Google profile.")
        return info_resp.json() or {}


@router.get("/api/auth/providers")
def auth_providers(request: Request) -> dict:
    """Which third-party sign-in buttons the web UI should show."""
    return {"google": request.app.state.settings.google_oauth_enabled}


@router.get("/api/auth/google/start")
def google_start(request: Request) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    request.app.state.limiter.check(f"google-start:{client_ip(request)}", limit=30, window_seconds=600)
    if not settings.google_oauth_enabled:
        return _auth_error_redirect("not_configured", settings)

    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _redirect_uri(request, settings),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    response = RedirectResponse(url=f"{GOOGLE_AUTH_URL}?{urlencode(params)}", status_code=302)
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        f"{state}:{verifier}",
        max_age=OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/api/auth/google",
    )
    return response


@router.get("/api/auth/google/callback")
async def google_callback(request: Request) -> RedirectResponse:
    settings: Settings = request.app.state.settings
    request.app.state.limiter.check(f"google-cb:{client_ip(request)}", limit=30, window_seconds=600)
    if not settings.google_oauth_enabled:
        return _auth_error_redirect("not_configured", settings)

    if request.query_params.get("error"):
        return _auth_error_redirect("cancelled", settings)

    code = (request.query_params.get("code") or "").strip()
    returned_state = (request.query_params.get("state") or "").strip()
    raw_cookie = request.cookies.get(OAUTH_STATE_COOKIE) or ""
    expected_state, sep, verifier = raw_cookie.partition(":")
    if (not code or not returned_state or not sep or not verifier
            or not hmac.compare_digest(returned_state, expected_state)):
        return _auth_error_redirect("invalid_state", settings)

    exchange = getattr(request.app.state, "google_exchange", None) or _default_google_exchange
    try:
        userinfo = await exchange(code, verifier, _redirect_uri(request, settings), settings)
    except Exception:
        logger.warning("Google OAuth callback exchange failed", exc_info=True)
        return _auth_error_redirect("exchange_failed", settings)

    sub = str(userinfo.get("sub") or "").strip()
    email = str(userinfo.get("email") or "").strip().lower()[:254]
    email_verified = userinfo.get("email_verified") is True
    name = str(userinfo.get("name") or "").strip()[:80].replace("\x00", "")
    if not sub or not email or not email_verified:
        return _auth_error_redirect("unverified_email", settings)

    default_profile = parse_profile({"city": "Bengaluru"}, partial=False)

    def _finish_login() -> dict:
        with request.app.state.db.connection() as conn:
            user = accounts.find_or_create_google_user(
                conn, google_sub=sub, email=email, name=name, default_profile=default_profile)
            return accounts.issue_token(conn, user["id"], "session", settings.token_ttl_days)

    try:
        token = await run_in_threadpool(_finish_login)
    except ApiError:
        return _auth_error_redirect("account_conflict", settings)

    response = RedirectResponse(url="/", status_code=302)
    response.delete_cookie(
        OAUTH_STATE_COOKIE, httponly=True, samesite="lax",
        secure=settings.is_production, path="/api/auth/google",
    )
    set_session_cookie(response, token["token"], settings)
    return response
