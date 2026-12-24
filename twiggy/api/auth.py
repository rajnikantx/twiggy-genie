"""HTTP routes: sign-up, login, profile, API tokens and the eval token endpoint."""
from __future__ import annotations

import re
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from twiggy.commerce import accounts
from twiggy.core.errors import ApiError
from twiggy.commerce.profile_rules import parse_profile
from twiggy.core.security import hash_password
from twiggy.api.deps import (
    Caller, clear_session_cookie, client_ip, current_user, json_body, json_object,
    set_session_cookie,
)

router = APIRouter()

_PART = r"[^@\s\x00-\x1f\x7f]+"
_EMAIL = re.compile(rf"^{_PART}@{_PART}\.{_PART}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128


def _user_view(user: Any) -> dict:
    return {"id": user["id"], "email": user["email"], "name": user["name"]}


def _signup_fields(body: dict) -> tuple[str, str, str]:
    email, password, name = body.get("email"), body.get("password"), body.get("name")
    if not isinstance(email, str) or len(email) > 254 or not _EMAIL.match(email.strip()):
        raise ApiError(400, "INVALID_EMAIL", "Enter a valid email address.", field="email")
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ApiError(
            400, "INVALID_PASSWORD",
            f"The password must be {MIN_PASSWORD} to {MAX_PASSWORD} characters long.",
            field="password",
        )
    if name is None:
        name = ""
    if not isinstance(name, str) or len(name) > 80 or "\x00" in name:
        raise ApiError(400, "INVALID_NAME", "The name must be text of at most 80 characters.",
                       field="name")
    return email.strip().lower(), password, name.strip()


# HEAD is accepted as well as GET: uptime monitors (UptimeRobot's free plan,
# for one) check with HEAD and would report the service as down on a 405.
@router.api_route("/healthz", methods=["GET", "HEAD"])
def healthz() -> dict:
    """Cheap liveness check: does not touch the database."""
    return {"status": "ok"}


@router.api_route("/readyz", methods=["GET", "HEAD"])
def readyz(request: Request) -> dict:
    with request.app.state.db.connection() as conn:
        conn.execute("select 1")
    return {"status": "ok"}


@router.post("/api/auth/signup", status_code=201)
def signup(request: Request, response: Response, body: dict = Depends(json_object)) -> dict:
    state = request.app.state
    state.limiter.check(f"signup:{client_ip(request)}", limit=30, window_seconds=600)
    email, password, name = _signup_fields(body)
    # Profile fields may be sent nested under "profile" or next to the email.
    profile = parse_profile(body["profile"] if "profile" in body else body, partial=False)
    password_hash = hash_password(password)  # slow on purpose; done before taking a connection
    with state.db.connection() as conn:
        user = accounts.create_user(
            conn, email=email, password_hash=password_hash, name=name, profile=profile)
        token = accounts.issue_token(conn, user["id"], "session", state.settings.token_ttl_days)
    set_session_cookie(response, token["token"], state.settings)
    return {"user": _user_view(user), "profile": profile,
            "token": token["token"], "expires_at": token["expires_at"]}


@router.post("/api/auth/login")
def login(request: Request, response: Response, body: dict = Depends(json_object)) -> dict:
    state = request.app.state
    email, password = body.get("email"), body.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        raise ApiError(400, "INVALID_REQUEST", "Send an email and a password.")
    email = email.strip().lower()[:254]
    state.limiter.check(f"login-ip:{client_ip(request)}", limit=60, window_seconds=600)
    state.limiter.check(f"login-email:{email}", limit=10, window_seconds=600)
    if not _EMAIL.match(email):  # cannot belong to any account
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect.")
    with state.db.connection() as conn:
        found = accounts.find_login(conn, email)
    # The password check runs with no database connection held.
    if len(password) > MAX_PASSWORD or not accounts.password_matches(found, password):
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect.")
    with state.db.connection() as conn:
        token = accounts.issue_token(conn, found["id"], "session", state.settings.token_ttl_days)
        profile = accounts.get_profile(conn, found["id"])
    set_session_cookie(response, token["token"], state.settings)
    return {"user": _user_view(found), "profile": profile,
            "token": token["token"], "expires_at": token["expires_at"]}


@router.post("/api/auth/logout")
def logout(request: Request, response: Response, caller: Caller = Depends(current_user)) -> dict:
    """Ends the session that made this request (its token stops working)."""
    state = request.app.state
    with state.db.connection() as conn:
        accounts.revoke_token(conn, caller.id, caller.token_id)
    clear_session_cookie(response, state.settings)
    return {"ok": True}


@router.get("/api/auth/me")
def me(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        profile = accounts.get_profile(conn, caller.id)
    return {"user": {"id": caller.id, "email": caller.email, "name": caller.name},
            "profile": profile}


@router.get("/api/profile")
def read_profile(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        return accounts.get_profile(conn, caller.id)


@router.put("/api/profile")
@router.patch("/api/profile")
def write_profile(request: Request, caller: Caller = Depends(current_user),
                  body: dict = Depends(json_object)) -> dict:
    """Changes only the fields that are sent; the rest stay as they are."""
    changes = parse_profile(body, partial=True)
    with request.app.state.db.connection() as conn:
        return accounts.update_profile(conn, caller.id, changes)


@router.get("/api/tokens")
def read_tokens(request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        rows = accounts.list_tokens(conn, caller.id)
    return {"tokens": [{**row, "current": row["id"] == caller.token_id} for row in rows]}


@router.post("/api/tokens", status_code=201)
def create_token(request: Request, caller: Caller = Depends(current_user)) -> dict:
    """A long-lived token for an MCP client. The token itself is shown only here."""
    state = request.app.state
    with state.db.connection() as conn:
        if accounts.count_active_api_tokens(conn, caller.id) >= accounts.MAX_ACTIVE_API_TOKENS:
            raise ApiError(409, "TOO_MANY_TOKENS",
                           "You have too many active tokens. Delete one first.")
        token = accounts.issue_token(conn, caller.id, "api", state.settings.token_ttl_days)
    return {"id": token["id"], "token": token["token"], "expires_at": token["expires_at"]}


@router.delete("/api/tokens/{token_id}")
def delete_token(token_id: int, request: Request, caller: Caller = Depends(current_user)) -> dict:
    with request.app.state.db.connection() as conn:
        revoked = accounts.revoke_token(conn, caller.id, token_id)
    if not revoked:
        raise ApiError(404, "NOT_FOUND", "No such token.")
    return {"ok": True}


@router.post("/api/eval/token")
def eval_token(request: Request, body: Any = Depends(json_body)) -> dict:
    """Automated-test entry point: a fresh user with the given profile.

    Body: {"diet": "veg" | "jain" | "eggetarian" | "nonveg", "allergens": [...],
    "city": "...", "budget": 500}. Every field is optional.
    Returns {"token": "..."}, usable as the bearer token for /mcp.
    """
    state = request.app.state
    # Generous on purpose: an automated test may create a user per task.
    state.limiter.check(f"eval:{client_ip(request)}", limit=300, window_seconds=60)
    raw = {} if body is None else body
    if isinstance(raw, dict) and isinstance(raw.get("profile"), dict):
        raw = raw["profile"]
    profile = parse_profile(raw, partial=False)
    email = f"eval-{secrets.token_hex(12)}@eval.twiggy.invalid"
    with state.db.connection() as conn:
        user = accounts.create_user(
            conn, email=email, password_hash=None, name="Eval user", profile=profile, is_eval=True)
        token = accounts.issue_token(conn, user["id"], "eval", state.settings.token_ttl_days)
    return {"token": token["token"]}
