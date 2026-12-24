"""Settings, read once from environment variables (and a local .env file)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent

#: The model Genie uses when OPENAI_MODEL is not set, so the key alone is enough.
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"
#: Open-Meteo: free, no key. Used only to tune suggestions.
DEFAULT_WEATHER_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True)
class Settings:
    #: Postgres connection string. Empty means "use the embedded local database".
    database_url: str
    #: Folder for the embedded local database (development only).
    pg_data_dir: Path
    #: Folder holding restaurants.json, dishes.json and intents.json.
    data_dir: Path
    public_base_url: str
    is_production: bool
    #: How long a login or API token stays valid.
    token_ttl_days: int
    #: 1 = an order goes PLACED to DELIVERED in about 2 minutes. Higher is faster.
    simulator_speed: float
    openai_api_key: str
    openai_model: str
    port: int
    #: How many proxies in front of the app add the caller's address to the
    #: X-Forwarded-For header. 0 = none: use the network peer address.
    trusted_proxy_hops: int = 0
    #: Most database connections kept open at once.
    db_pool_max: int = 10
    #: Where current weather comes from. Empty = no weather lookups (tests).
    weather_url: str = ""
    #: Optional Google OAuth 2.0 credentials for "Continue with Google" on the web app.
    google_client_id: str = ""
    google_client_secret: str = ""
    #: Optional override; defaults to "<public_base_url>/api/auth/google/callback".
    google_redirect_uri: str = ""

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)


def _read_dotenv(path: Path) -> dict[str, str]:
    """Tiny KEY=VALUE reader, so local development needs no extra package."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _positive(raw: str | None, fallback: float) -> float:
    try:
        value = float(raw) if raw is not None else fallback
    except ValueError:
        return fallback
    return value if value > 0 else fallback


def _whole(raw: str | None, fallback: int, *, low: int, high: int) -> int:
    """A whole number within [low, high]; anything else gives the fallback."""
    try:
        value = int(raw) if raw is not None and raw.strip() else fallback
    except ValueError:
        return fallback
    return value if low <= value <= high else fallback


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Real environment variables win over the .env file."""
    if env is None:
        env = {**_read_dotenv(ROOT_DIR / ".env"), **os.environ}

    def text(key: str) -> str:
        return (env.get(key) or "").strip()

    port = int(_positive(env.get("PORT"), 8000))
    return Settings(
        database_url=text("DATABASE_URL"),
        pg_data_dir=Path(text("PG_DATA_DIR") or ROOT_DIR / ".data" / "pg"),
        data_dir=Path(text("DATA_DIR") or ROOT_DIR / "data"),
        # RENDER_EXTERNAL_URL is set by the Render host to the service's public address.
        public_base_url=(text("PUBLIC_BASE_URL") or text("RENDER_EXTERNAL_URL")
                         or f"http://localhost:{port}").rstrip("/"),
        is_production=text("APP_ENV").lower() == "production",
        token_ttl_days=int(_positive(env.get("TOKEN_TTL_DAYS"), 30)),
        simulator_speed=_positive(env.get("SIMULATOR_SPEED"), 1.0),
        openai_api_key=text("OPENAI_API_KEY"),
        openai_model=text("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL,
        port=port,
        trusted_proxy_hops=_whole(env.get("TRUSTED_PROXY_HOPS"), 0, low=0, high=5),
        db_pool_max=_whole(env.get("DB_POOL_MAX"), 10, low=1, high=50),
        # WEATHER_API_URL=off turns weather-based suggestions off.
        weather_url=("" if text("WEATHER_API_URL").lower() == "off"
                     else text("WEATHER_API_URL") or DEFAULT_WEATHER_URL),
        google_client_id=text("GOOGLE_CLIENT_ID"),
        google_client_secret=text("GOOGLE_CLIENT_SECRET"),
        google_redirect_uri=text("GOOGLE_REDIRECT_URI"),
    )
