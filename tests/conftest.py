"""Shared test setup: one real (embedded) PostgreSQL for the whole test run."""
from __future__ import annotations

import itertools

import pytest
from fastapi.testclient import TestClient

from twiggy.core import security
from twiggy.core.config import ROOT_DIR, Settings
from twiggy.core.db import Database, migrate
from twiggy.main import create_app
from twiggy.commerce.seed import seed_catalogue

DATA_DIR = ROOT_DIR / "data"

# The real password-hashing cost, kept for the test that checks it.
PRODUCTION_SCRYPT = (security.SCRYPT_N, security.SCRYPT_R, security.SCRYPT_P)
# Tests create many accounts: use a cheap cost so the suite stays fast.
security.SCRYPT_N, security.SCRYPT_P = 2**10, 1


def make_settings(**overrides) -> Settings:
    values = dict(
        database_url="", pg_data_dir=ROOT_DIR / ".data" / "unused", data_dir=DATA_DIR,
        public_base_url="http://testserver", is_production=False, token_ttl_days=30,
        simulator_speed=1.0, openai_api_key="", openai_model="", port=8000,
    )
    values.update(overrides)
    return Settings(**values)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def database(tmp_path_factory):
    """Starts PostgreSQL once, creates the tables and loads the dataset."""
    import pixeltable_pgserver

    server = pixeltable_pgserver.get_server(
        tmp_path_factory.mktemp("pgdata"), cleanup_mode="delete")
    db = Database(server.get_uri())
    migrate(db)
    seed_catalogue(db, DATA_DIR)
    yield db
    db.close()
    server.cleanup()


@pytest.fixture(scope="session")
def catalogue(database):
    """The read-only catalogue, loaded from the seeded database once."""
    from twiggy.commerce.catalogue import load_catalogue

    return load_catalogue(database)


@pytest.fixture
def db(database):
    """The shared database; accounts created by a test are removed after it."""
    yield database
    with database.connection() as conn:
        conn.execute("truncate users restart identity cascade")


@pytest.fixture
def app(db):
    return create_app(make_settings(), db=db)


@pytest.fixture
def new_client(app):
    """Each call gives a client with its own, empty cookie jar."""
    clients: list[TestClient] = []

    def make() -> TestClient:
        client = TestClient(app)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


@pytest.fixture
def client(new_client):
    return new_client()


@pytest.fixture
def signup(new_client):
    """signup(**fields) -> the JSON body of a successful sign-up (has "token")."""
    counter = itertools.count(1)

    def make(**fields) -> dict:
        body = {"email": f"user{next(counter)}@example.com", "password": "correct-horse-9"}
        body.update(fields)
        response = new_client().post("/api/auth/signup", json=body)
        assert response.status_code == 201, response.text
        return {**response.json(), "email": body["email"], "password": body["password"]}

    return make
