from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from ...delivery.contracts import AreaResult, MapFeatureCollection, RecommendRequest, RecommendResponse
from .. import services
from ..errors import ERROR_RESPONSES, ApiError
from ..security import require_reader

router = APIRouter(responses=ERROR_RESPONSES, tags=["recommendations"], dependencies=[Depends(require_reader)])


def _limit(request: Request, limit: int | None) -> int:
    api = request.app.state.si.settings.api
    value = limit or api.default_limit
    if value > api.max_limit:
        raise ApiError(422, "limit_too_large", f"limit must be ≤ {api.max_limit}", {"limit": str(value)})
    return value


@router.post("/recommendations", response_model=RecommendResponse,
             summary="Rank candidate sites for an indication (SMAA); returns sites, their areas and a run ID")
def recommend(body: RecommendRequest, request: Request, response: Response,
              limit: int | None = Query(default=None, ge=1, description="Sites returned (default from config)")
              ) -> RecommendResponse:
    result, _map, cached = services.recommend(request.app.state.si, body, _limit(request, limit))
    response.headers["X-Cache"] = "HIT" if cached else "MISS"
    response.headers["X-Run-Id"] = result.run.run_id
    return result


@router.get("/recommendations/{run_id}/map", response_model=MapFeatureCollection,
            summary="GeoJSON (RFC 7946) for a recommendation run: its sites and areas")
def run_map(run_id: str, request: Request) -> MapFeatureCollection:
    cached = request.app.state.si.runs.get(run_id)
    if cached is None:
        raise ApiError(404, "run_not_found", "unknown or expired run — repeat the recommendation request",
                       {"runId": run_id})
    return cached[1]


@router.post("/areas", response_model=list[AreaResult],
             summary="City areas for an indication: activity, competition, sponsors (no ranking)")
def areas(body: RecommendRequest, request: Request,
          limit: int | None = Query(default=None, ge=1),
          sort: str = Query(default="competition", pattern="^(competition|activity|recruiting)$")
          ) -> list[AreaResult]:
    return services.areas(request.app.state.si, body, _limit(request, limit), sort)
