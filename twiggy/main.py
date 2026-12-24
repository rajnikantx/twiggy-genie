"""The web application. Run with:  uvicorn twiggy.main:app"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from twiggy.commerce.catalogue import load_catalogue
from twiggy.api.commerce import router as commerce_router
from twiggy.core.config import Settings, load_settings
from twiggy.core.db import Database, migrate, open_database
from twiggy.core.errors import ApiError
from twiggy.api.chat import router as genie_router
from twiggy.mcp.server import MCP_PATH, build_mcp
from twiggy.core.ratelimit import RateLimiter
from twiggy.api.auth import router
from twiggy.api.oauth import router as oauth_router
from twiggy.commerce.seed import seed_catalogue
from twiggy.api.voice import router as voice_router
from twiggy.commerce.weather import Weather
from twiggy.api.web import WEB_DIR
from twiggy.api.web import router as web_router

_HTTP_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}


class SecurityHeaders:
    """Adds a few safe-by-default response headers. Plain ASGI, so it does not
    buffer streamed responses."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = scope["path"].startswith(("/api/", MCP_PATH))
        is_static = scope["path"].startswith("/static/")

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
                if is_api:  # these responses can carry tokens
                    headers.setdefault("Cache-Control", "no-store")
                elif is_static:
                    # The page, its styles and its scripts change together. Without this a
                    # browser may keep an old stylesheet next to a new page after a deploy.
                    headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, send_with_headers)


def prepare_database(settings: Settings) -> Database:
    """Open the database, bring its tables up to date and load the dataset."""
    db = open_database(settings)
    migrate(db)
    seed_catalogue(db, settings.data_dir)
    return db


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    """Pass `db` to reuse an already prepared database (tests do). Otherwise the
    app opens, migrates and seeds its own on start-up and closes it on shutdown."""
    settings = settings or load_settings()
    owns_db = db is None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if owns_db:
            app.state.db = await run_in_threadpool(prepare_database, settings)
            app.state.catalogue = await run_in_threadpool(load_catalogue, app.state.db)
        try:
            # The MCP endpoint only answers while its session manager is running.
            async with mcp_server.session_manager.run():
                yield
        finally:
            if owns_db:
                app.state.db.close()

    app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.limiter = RateLimiter()
    app.state.weather = Weather(settings.weather_url)   # tests replace it with a fixed one
    if db is not None:
        app.state.db = db
        app.state.catalogue = load_catalogue(db)
    app.add_middleware(SecurityHeaders)
    app.include_router(router)
    app.include_router(oauth_router)
    app.include_router(commerce_router)
    app.include_router(genie_router)
    app.include_router(voice_router)
    # "/api/orders/{id}/events" has one more path segment than "/api/orders/{id}",
    # so the two never match the same request, whatever the order here.
    app.include_router(web_router)
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    app.state.genie_model = None   # built from the settings on first use; tests set their own
    app.state.google_exchange = None   # tests can replace Google's OAuth exchange cleanly
    # The MCP server reads db, catalogue and settings from app.state on each call.
    # Registered as plain routes (not a mount) so "/mcp" is served without a redirect.
    mcp_server, mcp_endpoint = build_mcp(app.state)
    app.router.routes.append(Route(MCP_PATH, endpoint=mcp_endpoint))
    app.router.routes.append(Route(MCP_PATH + "/", endpoint=mcp_endpoint))

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(exc.to_body(), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse({"error": {"code": code, "message": str(exc.detail)}},
                            status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": "INVALID_REQUEST", "message": "The request is not valid."}},
            status_code=400)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # The details go to the server log, never to the caller.
        return JSONResponse(
            {"error": {"code": "INTERNAL_ERROR", "message": "Something went wrong on our side."}},
            status_code=500)

    return app


app = create_app()
