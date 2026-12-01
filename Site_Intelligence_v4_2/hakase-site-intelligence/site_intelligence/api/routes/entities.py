from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from ...delivery.contracts import TrialDetailResponse
from .. import services
from ..errors import ERROR_RESPONSES
from ..schemas import SiteProfile
from ..security import require_reader

router = APIRouter(responses=ERROR_RESPONSES, tags=["trials and sites"], dependencies=[Depends(require_reader)])


@router.get("/trials/{trial_ref}", response_model=TrialDetailResponse,
            summary="Trial detail by trial UID (CTGOV:NCT…), NCT number or EU CT number")
def trial(trial_ref: str, request: Request) -> TrialDetailResponse:
    return services.trial_detail(request.app.state.si, trial_ref)


@router.get("/sites/{site_id}", response_model=SiteProfile,
            summary="Canonical site profile: merged name variants and its trials (paginated)")
def site(site_id: str, request: Request, offset: int = Query(default=0, ge=0),
         limit: int = Query(default=25, ge=1, le=200)) -> SiteProfile:
    return services.site_profile(request.app.state.si, site_id, offset, limit)
