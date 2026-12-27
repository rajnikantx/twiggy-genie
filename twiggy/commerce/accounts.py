"""Users, profiles and tokens. Every function works on the caller's transaction."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import psycopg
from psycopg import sql

from twiggy.core.errors import ApiError
from twiggy.core.security import MAX_TOKEN_LENGTH, hash_password, hash_token, new_token, verify_password

PROFILE_FIELDS = ("diet", "allergens", "city", "address", "lat", "lng", "budget")
MAX_ACTIVE_API_TOKENS = 20

_USER_COLUMNS = "id, email, name, is_eval"


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """Checked when the email is unknown, so a login attempt takes the same
    time whether or not the account exists."""
    return hash_password("not-a-real-password")


def create_user(
    conn: psycopg.Connection, *, email: str, password_hash: str | None, name: str,
    profile: dict[str, Any], is_eval: bool = False,
) -> dict:
    """`password_hash=None` creates an account that can never log in (eval users).

    The caller hashes the password first, so the slow hash never runs while a
    database connection is held.
    """
    try:
        user = conn.execute(
            f"insert into users (email, password_hash, name, is_eval) "
            f"values (%s, %s, %s, %s) returning {_USER_COLUMNS}",
            (email, password_hash, name, is_eval),
        ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise ApiError(409, "EMAIL_TAKEN", "An account with this email already exists.",
                       field="email") from None
    conn.execute(
        "insert into profiles (user_id, diet, allergens, city, address, lat, lng, budget) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s)",
        (user["id"], *(profile[field] for field in PROFILE_FIELDS)),
    )
    return user


def find_login(conn: psycopg.Connection, email: str) -> dict | None:
    """The account for an email, including its password hash. None if unknown."""
    return conn.execute(
        f"select {_USER_COLUMNS}, password_hash from users where email = %s", (email,)
    ).fetchone()


def find_or_create_google_user(
    conn: psycopg.Connection, *, google_sub: str, email: str, name: str,
    default_profile: dict[str, Any],
) -> dict:
    """Sign in or sign up a user verified by Google OAuth.

    Matches by stable `google_sub` first, then links an existing non-eval account
    with the same verified email, or creates a new account with default profile.
    """
    existing = conn.execute(
        f"select {_USER_COLUMNS} from users where google_sub = %s and not is_eval",
        (google_sub,),
    ).fetchone()
    if existing is not None:
        if name and not existing["name"]:
            existing = conn.execute(
                f"update users set name = %s where id = %s returning {_USER_COLUMNS}",
                (name, existing["id"]),
            ).fetchone()
        return existing

    by_email = conn.execute(
        f"select {_USER_COLUMNS}, google_sub from users where email = %s and not is_eval",
        (email,),
    ).fetchone()
    if by_email is not None:
        if by_email["google_sub"] and by_email["google_sub"] != google_sub:
            raise ApiError(409, "OAUTH_ACCOUNT_CONFLICT",
                           "This email is already linked to a different Google account.")
        updated_name = by_email["name"] or name
        return conn.execute(
            f"update users set google_sub = %s, name = %s where id = %s returning {_USER_COLUMNS}",
            (google_sub, updated_name, by_email["id"]),
        ).fetchone()

    user = create_user(conn, email=email, password_hash=None, name=name, profile=default_profile)
    return conn.execute(
        f"update users set google_sub = %s where id = %s returning {_USER_COLUMNS}",
        (google_sub, user["id"]),
    ).fetchone()


def password_matches(login: dict | None, password: str) -> bool:
    """Always runs one full hash, even for an unknown email or an account with
    no password, so the response time does not reveal which emails exist."""
    stored = login["password_hash"] if login and login["password_hash"] else _dummy_hash()
    matches = verify_password(password, stored)
    return bool(login and login["password_hash"] and matches)


def issue_token(conn: psycopg.Connection, user_id: int, kind: str, ttl_days: int) -> dict:
    """Returns the raw token. Only its hash is stored, so it cannot be shown again."""
    token = new_token()
    expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
    row = conn.execute(
        "insert into api_tokens (user_id, token_hash, kind, expires_at) "
        "values (%s, %s, %s, %s) returning id, kind, created_at, expires_at",
        (user_id, hash_token(token), kind, expires_at),
    ).fetchone()
    return {**row, "token": token}


def resolve_token(conn: psycopg.Connection, token: str) -> dict | None:
    """The user and live profile a token belongs to, or None if unknown/expired/revoked."""
    if not token or len(token) > MAX_TOKEN_LENGTH:
        return None
    return conn.execute(
        "select u.id, u.email, u.name, u.is_eval, t.id as token_id, "
        "p.diet, p.allergens, p.city, p.address, p.lat, p.lng, p.budget "
        "from api_tokens t "
        "join users u on u.id = t.user_id "
        "join profiles p on p.user_id = u.id "
        "where t.token_hash = %s and t.revoked_at is null and t.expires_at > now()",
        (hash_token(token),),
    ).fetchone()


def list_tokens(conn: psycopg.Connection, user_id: int) -> list[dict]:
    return conn.execute(
        "select id, kind, created_at, expires_at from api_tokens "
        "where user_id = %s and revoked_at is null and expires_at > now() order by id",
        (user_id,),
    ).fetchall()


def count_active_api_tokens(conn: psycopg.Connection, user_id: int) -> int:
    return conn.execute(
        "select count(*) as n from api_tokens where user_id = %s and kind = 'api' "
        "and revoked_at is null and expires_at > now()",
        (user_id,),
    ).fetchone()["n"]


def revoke_token(conn: psycopg.Connection, user_id: int, token_id: int) -> bool:
    """Revokes one of the user's OWN tokens. False if it is not theirs."""
    row = conn.execute(
        "update api_tokens set revoked_at = now() "
        "where id = %s and user_id = %s and revoked_at is null returning id",
        (token_id, user_id),
    ).fetchone()
    return row is not None


def get_profile(conn: psycopg.Connection, user_id: int) -> dict:
    return conn.execute(
        "select diet, allergens, city, address, lat, lng, budget from profiles where user_id = %s",
        (user_id,),
    ).fetchone()


def update_profile(conn: psycopg.Connection, user_id: int, changes: dict[str, Any]) -> dict:
    fields = [field for field in PROFILE_FIELDS if field in changes]
    if fields:
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(field), sql.Placeholder()) for field in fields
        )
        conn.execute(
            sql.SQL("update profiles set {}, updated_at = now() where user_id = {}").format(
                assignments, sql.Placeholder()
            ),
            (*(changes[field] for field in fields), user_id),
        )
    return get_profile(conn, user_id)
