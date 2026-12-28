"""Shared pieces for the HTTP routes: reading JSON, the signed-in caller, the session cookie."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, Request, Response

from twiggy.commerce import accounts
from twiggy.core.config import Settings
from twiggy.core.errors import ApiError

MAX_BODY_BYTES = 64 * 1024
SESSION_COOKIE = "twiggy_session"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Caller:
    """The signed-in user (and live profile) behind a request."""
    id: int
    email: str
    name: str
    is_eval: bool
    token_id: int
    profile: dict[str, Any]


async def json_body(request: Request) -> Any:
    """The request body as JSON, or None when it is empty.

    Read by hand instead of through a typed model so that a client which
    forgets the Content-Type header still works, and so the body size is capped.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise ApiError(413, "BODY_TOO_LARGE", "The request body is too large.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise ApiError(413, "BODY_TOO_LARGE", "The request body is too large.")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise ApiError(400, "INVALID_JSON", "The request body must be valid JSON.") from None


def json_object(body: Any = Depends(json_body)) -> dict:
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_REQUEST", "The request body must be a JSON object.")
    return body


def _unauthorized() -> ApiError:
    return ApiError(
        401, "UNAUTHORIZED",
        "Sign in, or send a valid token as 'Authorization: Bearer <token>'.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _read_token(request: Request) -> tuple[str, bool]:
    """Returns (token, came_from_cookie). A header always wins over the cookie."""
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise _unauthorized()
        return value.strip(), False
    cookie = request.cookies.get(SESSION_COOKIE)
    if cookie:
        return cookie, True
    raise _unauthorized()


def request_token(request: Request) -> str:
    """The caller's own token (header or session cookie), so Genie can act for
    them through the MCP tools with exactly their permissions."""
    return _read_token(request)[0]


def _check_same_site(request: Request, settings: Settings) -> None:
    """Cookie sign-ins only: refuse a change that another website triggered.

    The cookie is SameSite=Lax, which already stops this in current browsers.
    This is a second check. Bearer-token callers are not affected: another site
    cannot make a browser send that header.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return
    allowed = {request.headers.get("host", ""), urlsplit(settings.public_base_url).netloc}
    netloc = urlsplit(origin).netloc
    if not netloc or netloc not in allowed:
        raise ApiError(403, "CROSS_SITE_REQUEST", "This request came from another website.")


def current_user(request: Request) -> Caller:
    token, from_cookie = _read_token(request)
    state = request.app.state
    with state.db.connection() as conn:
        row = accounts.resolve_token(conn, token)
    if row is None:
        raise _unauthorized()
    if from_cookie and request.method not in _SAFE_METHODS:
        _check_same_site(request, state.settings)
    profile = {field: row[field] for field in accounts.PROFILE_FIELDS}
    return Caller(id=row["id"], email=row["email"], name=row["name"],
                  is_eval=row["is_eval"], token_id=row["token_id"], profile=profile)


def optional_user(request: Request) -> Caller | None:
    """Return the signed-in Caller if present, or None for unauthenticated guests."""
    try:
        token, from_cookie = _read_token(request)
    except ApiError:
        return None
    state = request.app.state
    with state.db.connection() as conn:
        row = accounts.resolve_token(conn, token)
    if row is None:
        return None
    if from_cookie and request.method not in _SAFE_METHODS:
        _check_same_site(request, state.settings)
    profile = {field: row[field] for field in accounts.PROFILE_FIELDS}
    return Caller(id=row["id"], email=row["email"], name=row["name"],
                  is_eval=row["is_eval"], token_id=row["token_id"], profile=profile)


def client_ip(request: Request) -> str:
    """The caller's address, used only as a rate-limit key.

    Behind a hosting proxy the network peer is the proxy, the same for every
    caller. Each proxy appends the address it saw to X-Forwarded-For, so with
    N trusted proxies the Nth entry from the right is the caller. Entries
    further left are whatever the caller chose to send and are never used.
    """
    hops = request.app.state.settings.trusted_proxy_hops
    if hops > 0:
        forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
        chain = [part.strip() for part in forwarded.split(",") if part.strip()]
        if len(chain) >= hops:
            return chain[-hops][:64]
    return request.client.host if request.client else "unknown"


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE, token,
        max_age=settings.token_ttl_days * 24 * 3600,
        httponly=True, samesite="lax", secure=settings.is_production, path="/",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        SESSION_COOKIE, httponly=True, samesite="lax", secure=settings.is_production, path="/",
    )


def sse_event(event: str, data: dict) -> str:
    """Format one Server-Sent Events frame."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
