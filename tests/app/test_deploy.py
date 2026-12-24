"""Deployment settings: the config the host supplies, the caller's address
behind a proxy, and the Render blueprint file."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

from tests.conftest import make_settings
from twiggy.core.config import ROOT_DIR, load_settings
from twiggy.core.db import open_database
from twiggy.api.deps import client_ip


# --- settings from the environment ---------------------------------------------

def test_defaults_suit_local_development():
    settings = load_settings({})
    assert settings.database_url == "" and settings.is_production is False
    assert settings.public_base_url == "http://localhost:8000"
    assert settings.trusted_proxy_hops == 0 and settings.db_pool_max == 10


def test_the_hosts_settings_are_read():
    settings = load_settings({
        "APP_ENV": "production", "DATABASE_URL": " postgresql://u:p@host:5432/db ",
        "PORT": "10000", "TRUSTED_PROXY_HOPS": "1", "DB_POOL_MAX": "5",
        "RENDER_EXTERNAL_URL": "https://twiggy-genie.onrender.com/",
    })
    assert settings.is_production is True and settings.port == 10000
    assert settings.database_url == "postgresql://u:p@host:5432/db"
    assert settings.public_base_url == "https://twiggy-genie.onrender.com"
    assert settings.trusted_proxy_hops == 1 and settings.db_pool_max == 5


def test_an_explicit_public_url_wins_over_the_hosts():
    settings = load_settings({"PUBLIC_BASE_URL": "https://genie.example.com",
                              "RENDER_EXTERNAL_URL": "https://x.onrender.com"})
    assert settings.public_base_url == "https://genie.example.com"


@pytest.mark.parametrize("raw", ["-1", "6", "many", "1.5", "", "  "])
def test_a_bad_proxy_or_pool_value_falls_back_to_the_safe_default(raw):
    settings = load_settings({"TRUSTED_PROXY_HOPS": raw, "DB_POOL_MAX": raw})
    assert settings.trusted_proxy_hops == 0     # 0 = never read the forwarded header
    assert settings.db_pool_max == (6 if raw == "6" else 10)


def test_production_refuses_to_start_without_a_database_url():
    with pytest.raises(RuntimeError) as refused:
        open_database(make_settings(is_production=True, database_url=""))
    assert "DATABASE_URL is not set" in str(refused.value)


# --- the caller's address behind a proxy ---------------------------------------

def fake_request(hops: int, forwarded: list[str], peer: str | None = "10.0.0.9"):
    raw = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=make_settings(trusted_proxy_hops=hops))),
        headers=Headers(raw=raw),
        client=SimpleNamespace(host=peer) if peer else None)


def test_with_no_trusted_proxy_the_forwarded_header_is_ignored():
    # Otherwise any caller could pick a fresh "address" per request and dodge the limits.
    assert client_ip(fake_request(0, ["1.2.3.4"])) == "10.0.0.9"
    assert client_ip(fake_request(0, [])) == "10.0.0.9"
    assert client_ip(fake_request(0, [], peer=None)) == "unknown"


def test_with_one_trusted_proxy_the_address_it_added_is_used():
    assert client_ip(fake_request(1, ["203.0.113.7"])) == "203.0.113.7"
    # The caller sent their own header first; the proxy appended the real address.
    assert client_ip(fake_request(1, ["6.6.6.6, 203.0.113.7"])) == "203.0.113.7"
    assert client_ip(fake_request(1, ["6.6.6.6", "7.7.7.7 , 203.0.113.7"])) == "203.0.113.7"


def test_a_spoofed_entry_never_changes_the_callers_key():
    honest = client_ip(fake_request(1, ["203.0.113.7"]))
    for fake in ("1.1.1.1", "2.2.2.2, 3.3.3.3", "unknown", "x" * 500):
        assert client_ip(fake_request(1, [f"{fake}, 203.0.113.7"])) == honest


def test_with_two_trusted_proxies_the_second_entry_from_the_right_is_used():
    assert client_ip(fake_request(2, ["6.6.6.6, 203.0.113.7, 172.16.0.1"])) == "203.0.113.7"


def test_a_missing_or_short_header_falls_back_to_the_network_peer():
    assert client_ip(fake_request(1, [])) == "10.0.0.9"
    assert client_ip(fake_request(1, [" , "])) == "10.0.0.9"
    assert client_ip(fake_request(2, ["203.0.113.7"])) == "10.0.0.9"
    assert len(client_ip(fake_request(1, ["y" * 500]))) == 64


def test_callers_behind_one_proxy_get_separate_rate_limits(db):
    from fastapi.testclient import TestClient

    from twiggy.main import create_app

    app = create_app(make_settings(trusted_proxy_hops=1), db=db)
    with TestClient(app) as client:
        def login(address: str, spoof: str = ""):
            forwarded = f"{spoof}, {address}" if spoof else address
            return client.post("/api/auth/login", headers={"X-Forwarded-For": forwarded},
                               json={"email": f"nobody-{address}-{login.n}@example.com",
                                     "password": "wrong-password"})
        login.n = 0
        codes = []
        for attempt in range(61):                     # the per-address limit is 60 in 10 minutes
            login.n = attempt
            codes.append(login("203.0.113.7", spoof=f"9.9.9.{attempt}").status_code)
        assert codes[:60] == [401] * 60 and codes[60] == 429   # spoofing did not help
        login.n = 999
        assert login("198.51.100.20").status_code == 401       # another caller is unaffected


# --- the Render blueprint -------------------------------------------------------

def test_the_render_blueprint_starts_the_app_the_way_the_host_requires():
    text = (ROOT_DIR / "render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in text and "runtime: python" in text
    assert "buildCommand: pip install -r requirements.txt" in text
    assert "startCommand: uvicorn twiggy.main:app --host 0.0.0.0 --port $PORT" in text
    assert "healthCheckPath: /healthz" in text
    # The connection string is asked for in the dashboard, never written here.
    lines = text.splitlines()
    key_line = next(i for i, line in enumerate(lines) if "key: DATABASE_URL" in line)
    assert "sync: false" in lines[key_line + 1]
    assert "postgres://" not in text and "postgresql://" not in text


def test_the_runtime_requirements_do_not_include_the_local_test_database():
    runtime = (ROOT_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "pgserver" not in runtime and "pytest" not in runtime
    for package in ("fastapi", "uvicorn", "psycopg", "mcp"):
        assert package in runtime
    for line in runtime.splitlines():
        if line.strip() and not line.startswith("#"):
            assert "==" in line, f"not pinned: {line}"


def test_the_python_version_is_pinned_for_the_host():
    version = (ROOT_DIR / ".python-version").read_text(encoding="utf-8").strip()
    assert version.count(".") >= 1 and version.replace(".", "").isdigit()
