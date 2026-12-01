"""
API-key authentication.

Keys arrive as ``X-API-Key: <key>`` or ``Authorization: Bearer <key>``. Read endpoints
accept read or admin keys; /v1/admin/* accepts admin keys only. Comparison is
constant-time. With no keys configured every request is refused, unless anonymous
access was switched on explicitly (development).
"""
from __future__ import annotations

import hmac

from fastapi import Request

from .errors import ApiError


def _presented_key(request: Request) -> str | None:
    key = request.headers.get("x-api-key")
    if key:
        return key.strip()
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _matches(key: str | None, allowed: frozenset[str]) -> bool:
    if not key:
        return False
    return any(hmac.compare_digest(key.encode(), candidate.encode()) for candidate in allowed)


def require_reader(request: Request) -> None:
    api = request.app.state.si.settings.api
    if api.allow_anonymous and not (api.api_keys or api.admin_keys):
        return
    key = _presented_key(request)
    if _matches(key, api.api_keys | api.admin_keys) or (api.allow_anonymous and key is None):
        return
    raise ApiError(401, "unauthorized", "a valid API key is required (X-API-Key or Authorization: Bearer)")


def require_admin(request: Request) -> None:
    api = request.app.state.si.settings.api
    key = _presented_key(request)
    if _matches(key, api.admin_keys):
        return
    if key is None and not (api.api_keys or api.admin_keys) and api.allow_anonymous:
        return  # local development without any keys configured
    raise ApiError(403 if key else 401, "forbidden" if key else "unauthorized",
                   "an admin API key is required for this endpoint")
