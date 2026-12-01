from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from .. import services
from ..errors import ERROR_RESPONSES
from ..schemas import ConditionSearchResponse
from ..security import require_reader

router = APIRouter(responses=ERROR_RESPONSES, prefix="/conditions", tags=["conditions"],
                   dependencies=[Depends(require_reader)])


@router.get("/search", response_model=ConditionSearchResponse,
            summary="Indication typeahead: text → MeSH concepts (diseases by default)")
def search(request: Request,
           q: str = Query(min_length=2, max_length=200, description="What the user typed"),
           limit: int = Query(default=10, ge=1, le=50),
           all_categories: bool = Query(default=False, alias="allCategories",
                                        description="Also return non-disease concepts")) -> ConditionSearchResponse:
    return services.search_conditions(request.app.state.si, q, limit, all_categories)
