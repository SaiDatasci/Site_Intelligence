"""Every error leaves the API as the Step 1 ``ErrorResponse`` contract — never a stack trace."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..delivery.contracts import ErrorResponse
from ..normalization.terminology.mesh_index import MeshIndexError
from ..scoring.smaa import SmaaError

log = logging.getLogger("site_intelligence.api")


# Documented on every router so the OpenAPI schema describes the error bodies the API really
# returns (ErrorResponse), instead of FastAPI's default HTTPValidationError for 422.
ERROR_RESPONSES: dict[int | str, dict] = {
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    403: {"model": ErrorResponse, "description": "Admin key required"},
    404: {"model": ErrorResponse, "description": "Not found"},
    422: {"model": ErrorResponse, "description": "Invalid request"},
    503: {"model": ErrorResponse, "description": "MeSH index not available"},
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details or {}


def not_found(what: str, ref: str) -> ApiError:
    return ApiError(404, "not_found", f"{what} {ref!r} not found", {"ref": ref})


def _response(status: int, code: str, message: str, details: dict[str, str] | None = None,
              headers: dict[str, str] | None = None) -> JSONResponse:
    body = ErrorResponse(code=code, message=message, details=details or {})
    return JSONResponse(status_code=status, content=body.model_dump(mode="json", by_alias=True), headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
        return _response(exc.status, exc.code, exc.message, exc.details, headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = {".".join(str(p) for p in err.get("loc", ()) if p != "body") or "request": err.get("msg", "invalid")
                   for err in exc.errors()}
        return _response(422, "validation_error", "the request is not valid", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _response(exc.status_code, code, str(exc.detail))

    @app.exception_handler(MeshIndexError)
    async def _mesh(_: Request, exc: MeshIndexError) -> JSONResponse:
        return _response(503, "mesh_index_unavailable", str(exc))

    @app.exception_handler(SmaaError)
    async def _smaa(_: Request, exc: SmaaError) -> JSONResponse:
        return _response(422, "ranking_not_possible", str(exc))

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "-")
        log.exception("unhandled error (request %s)", request_id)
        return _response(500, "internal_error", "unexpected server error", {"requestId": request_id})
