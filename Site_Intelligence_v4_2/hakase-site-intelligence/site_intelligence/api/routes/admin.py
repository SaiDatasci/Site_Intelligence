from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from .. import services
from ..errors import ERROR_RESPONSES
from ..schemas import ReviewQueueResponse, SiteDecisionRequest, SiteDecisionResponse
from ..security import require_admin

router = APIRouter(responses=ERROR_RESPONSES, prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/site-review", response_model=ReviewQueueResponse,
            summary="Site pairs awaiting a merge decision, most trial links first")
def site_review(request: Request,
                country: str | None = Query(default=None, min_length=2, max_length=2),
                city: str | None = Query(default=None, description='City key, e.g. "ES|barcelona"'),
                min_links: int = Query(default=0, ge=0, alias="minLinks"),
                limit: int = Query(default=50, ge=1, le=500)) -> ReviewQueueResponse:
    return services.review_queue(request.app.state.si, country.upper() if country else None, city, min_links, limit)


@router.post("/site-decisions", response_model=SiteDecisionResponse,
             summary="Approve (merge) or reject a site pair; stored by name and applied immediately")
def site_decision(body: SiteDecisionRequest, request: Request) -> SiteDecisionResponse:
    return services.decide(request.app.state.si, body)
