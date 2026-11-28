"""FastAPI application factory."""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response

from app.api import delivery, summary
from app.api.errors import problem, register_error_handlers
from app.clients.github import GitHubClient
from app.config import Settings
from app.logs import configure_logging, request_id_var
from app.services.fetch import ClientFactory
from app.services.llm import LLMGateway
from app.services.report_store import make_store

logger = logging.getLogger(__name__)

# The names this service is reached by: on this machine, and as `api` inside compose.
ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "api"})


def _refusal(request: Request) -> str | None:
    """Why a request must not be served. There is no login, so a web page a user visits could
    otherwise read GitHub with their token or spend their model key."""
    # An unknown Host is how another website's name gets pointed at this machine.
    if request.url.hostname not in ALLOWED_HOSTS:
        return "This service only answers to its local host names"
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site") or (
        origin is not None and urlsplit(origin).hostname not in ALLOWED_HOSTS
    ):
        return "Requests made by other websites are refused"
    return None


# Runs around every request: id, refusal check, error safety net, log line.
async def _request_context(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = uuid.uuid4().hex
    context = request_id_var.set(request_id)
    started = time.perf_counter()
    try:
        try:
            refused = _refusal(request)
            response = problem(403, refused) if refused else await call_next(request)
        except Exception:
            logger.exception("unhandled error")
            response = problem(500, "Internal server error")
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response
    finally:
        request_id_var.reset(context)


# Make GitHub clients that carry the configured token.
def _github_factory(settings: Settings) -> ClientFactory:
    # One client with its own connection, closed when the request is done.
    @asynccontextmanager
    async def make_client() -> AsyncIterator[GitHubClient]:
        token = settings.github_token.get_secret_value() if settings.github_token else None
        async with httpx.AsyncClient(timeout=60) as http:
            yield GitHubClient(http, token)

    return make_client


# Build the app and its two routes.
def create_app() -> FastAPI:
    settings = Settings()
    configure_logging(settings.log_level)

    app = FastAPI(title="Delivery Insights")
    app.state.settings = settings
    app.state.github = _github_factory(settings)
    app.state.llm = LLMGateway(settings)
    database = settings.database_url.get_secret_value() if settings.database_url else None
    app.state.reports = make_store(database, settings.sync_window_days)
    app.middleware("http")(_request_context)
    register_error_handlers(app)
    app.include_router(delivery.router)
    app.include_router(summary.router)
    return app
