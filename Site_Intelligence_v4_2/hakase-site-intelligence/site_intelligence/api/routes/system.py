from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ... import ENGINE_VERSION
from ...storage.database import schema_version_of
from .. import services
from ..errors import ERROR_RESPONSES
from ..schemas import HealthResponse, MetaResponse
from ..security import require_reader

health_router = APIRouter(responses=ERROR_RESPONSES, tags=["system"])   # also mounted at the root, for load balancers
router = APIRouter(responses=ERROR_RESPONSES, tags=["system"])


@health_router.get("/health", response_model=HealthResponse, summary="Liveness and data version (no key needed)")
def health(request: Request) -> HealthResponse:
    state = request.app.state.si
    return HealthResponse(engine_version=ENGINE_VERSION, schema_version=schema_version_of(state.repo.path),
                          data_version=state.repo.data_version())


@router.get("/meta", response_model=MetaResponse, dependencies=[Depends(require_reader)],
            summary="Data freshness per registry, store counts, MeSH version and attribution")
def meta(request: Request) -> MetaResponse:
    return services.meta(request.app.state.si)
