"""Settings, read once from environment variables (and a local .env file)."""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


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
        public_base_url=(text("PUBLIC_BASE_URL") or f"http://localhost:{port}").rstrip("/"),
        is_production=text("APP_ENV").lower() == "production",
        token_ttl_days=int(_positive(env.get("TOKEN_TTL_DAYS"), 30)),
        simulator_speed=_positive(env.get("SIMULATOR_SPEED"), 1.0),
        openai_api_key=text("OPENAI_API_KEY"),
        openai_model=text("OPENAI_MODEL"),
        port=port,
    )
