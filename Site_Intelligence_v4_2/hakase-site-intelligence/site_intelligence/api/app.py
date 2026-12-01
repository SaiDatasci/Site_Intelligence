"""
FastAPI application factory.

    uvicorn site_intelligence.api.app:create_app --factory          (or: python main.py serve)

All routes are under /v1; /health is also served at the root for load balancers.
Interactive documentation: /docs · OpenAPI schema: /openapi.json
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from .. import ENGINE_VERSION
from ..config import Settings, load_settings
from ..storage.repository import TrialRepository
from ..storage.sqlite_repository import SqliteTrialRepository
from .errors import install_error_handlers
from .routes import admin, conditions, entities, epidemiology, recommendations, system
from .state import AppState

log = logging.getLogger("site_intelligence.api")


def create_app(settings: Settings | None = None, repository: TrialRepository | None = None,
               mesh_index_path: str | Path | None = None) -> FastAPI:
    settings = settings or load_settings()
    repository = repository or SqliteTrialRepository(settings.db_path, migrate_on_open=False)
    app = FastAPI(
        title="Hakase Site Intelligence API",
        version=ENGINE_VERSION,
        description="Clinical-trial site ranking from ClinicalTrials.gov and EU CTIS (MeSH, SMAA). "
                    "Authenticate with `X-API-Key` or `Authorization: Bearer <key>`.",
    )
    app.state.si = AppState(settings=settings, repo=repository,
                            mesh_index_path=str(mesh_index_path) if mesh_index_path else None)

    if settings.api.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.api.cors_origins),
                           allow_methods=["GET", "POST"], allow_headers=["*"],
                           expose_headers=["X-Request-ID", "X-Cache", "X-Run-Id", "X-Response-Time-ms"])
    app.add_middleware(GZipMiddleware, minimum_size=2048)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time-ms"] = f"{elapsed_ms:.0f}"
        log.info("%s %s → %s in %.0f ms [%s]", request.method, request.url.path, response.status_code,
                 elapsed_ms, request_id)
        return response

    install_error_handlers(app)
    app.include_router(system.health_router)                # /health at the root
    for router in (system.health_router, system.router, conditions.router, recommendations.router,
                   entities.router, epidemiology.router, admin.router):
        app.include_router(router, prefix="/v1")

    if not (settings.api.api_keys or settings.api.admin_keys) and not settings.api.allow_anonymous:
        log.warning("no API keys configured and anonymous access is off: every request will be refused — "
                    "set SITE_INTEL_API_KEYS (and SITE_INTEL_ADMIN_KEYS)")
    return app
