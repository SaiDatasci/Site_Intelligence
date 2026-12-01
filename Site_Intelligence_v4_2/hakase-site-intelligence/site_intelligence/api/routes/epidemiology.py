"""
Epidemiology & prevalence endpoint.

Reads only the locally staged tables from migration 0008 — never an upstream service.
That is what keeps a saved ``runId`` reproducible and what makes the panel immune to the
kind of upstream failure observed while this was assessed (WHO GHO returning HTTP 500 on
every path, including /api/$metadata).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query, Request

from ...delivery.contracts import (
    PrevalenceCountry,
    PrevalenceResponse,
    PrevalenceSourceBlock,
    PrevalenceSourceOut,
)
from ...epidemiology.query import prevalence_for
from ..errors import ERROR_RESPONSES, ApiError
from ..security import require_reader

router = APIRouter(responses=ERROR_RESPONSES, prefix="/epidemiology", tags=["epidemiology"],
                   dependencies=[Depends(require_reader)])

MESH_UI = r"^[DCQ]\d{6}$"


@router.get("/{mesh_ui}", response_model=PrevalenceResponse,
            summary="Localized disease burden for a MeSH descriptor, grouped by data source")
def prevalence(
    request: Request,
    mesh_ui: str = Path(description="MeSH descriptor UI, e.g. D000544", pattern=MESH_UI),
    countries: list[str] | None = Query(default=None,
                                        description="ISO alpha-2, repeatable; omit for every "
                                                    "country the staged sources cover"),
    year: int | None = Query(default=None, ge=1900, le=2100,
                             description="Omit for the latest staged year per country"),
) -> PrevalenceResponse:
    state = request.app.state.si
    wanted = [c.strip().upper() for c in (countries or []) if c and c.strip()]
    for code in wanted:
        if len(code) != 2 or not code.isalpha():
            raise ApiError(422, "invalid_country", f"{code!r} is not an ISO alpha-2 code",
                           {"country": code})
    answer = prevalence_for(state.repo, mesh_ui, wanted, year=year)
    return PrevalenceResponse(
        mesh_ui=answer.mesh_ui,
        requested_countries=wanted,
        notes=answer.notes,
        data_version=state.repo.data_version(),
        blocks=[
            PrevalenceSourceBlock(
                source=PrevalenceSourceOut(**block.source.model_dump()),
                cause_code=block.mapping.cause_code,
                icd11_code=block.mapping.icd11_code,
                match_tier=block.mapping.match_tier,
                countries=[
                    PrevalenceCountry(
                        country_iso=e.country_iso, year=e.year, metric=e.metric, value=e.value,
                        prevalence_pct=e.prevalence_pct, lower_bound=e.lower_bound,
                        upper_bound=e.upper_bound, sex=e.sex, age_group=e.age_group,
                    )
                    for e in block.estimates
                ],
            )
            for block in answer.blocks
        ],
    )
