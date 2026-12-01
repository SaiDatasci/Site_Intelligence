"""
ClinicalTrials.gov API v2 client (https://clinicaltrials.gov/data-api/api).

Full records are requested (no ``fields`` filter) because the raw store keeps
complete payloads for later re-parsing. Pagination uses ``nextPageToken``.

Incremental updates filter on the record's last-update post date with an
Essie expression: ``AREA[LastUpdatePostDate]RANGE[YYYY-MM-DD,MAX]``.
Verify this filter on the first live run (``main.py ingest updates --max 5``).
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import date
from typing import Any

from ..models.enums import Registry
from ..models.identifiers import normalize_registry_id
from .transport import Transport, make_transport

CTGOV_API = "https://clinicaltrials.gov/api/v2"
MAX_PAGE_SIZE = 1000


def last_update_filter(since: date) -> str:
    return f"AREA[LastUpdatePostDate]RANGE[{since.isoformat()},MAX]"


class CtgovClient:
    def __init__(self, transport: Transport | None = None, base_url: str = CTGOV_API) -> None:
        self.transport = transport or make_transport("auto")
        self.base_url = base_url.rstrip("/")

    def study_url(self, nct_id: str) -> str:
        return f"{self.base_url}/studies/{normalize_registry_id(Registry.CTGOV, nct_id)}"

    def get_study(self, nct_id: str) -> dict[str, Any]:
        return self.transport.get_json(self.study_url(nct_id))

    def iter_studies(
        self,
        *,
        since: date | None = None,
        condition: str | None = None,
        term: str | None = None,
        extra: Mapping[str, Any] | None = None,
        page_size: int = 200,
        max_records: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        params: dict[str, Any] = {
            "pageSize": max(1, min(page_size, MAX_PAGE_SIZE)),
            "query.cond": condition,
            "query.term": term,
            "filter.advanced": last_update_filter(since) if since else None,
            "sort": "LastUpdatePostDate:asc",
            **(extra or {}),
        }
        yielded = 0
        while True:
            page = self.transport.get_json(f"{self.base_url}/studies", params)
            for study in page.get("studies", []):
                yield study
                yielded += 1
                if max_records is not None and yielded >= max_records:
                    return
            token = page.get("nextPageToken")
            if not token:
                return
            params = {**params, "pageToken": token}
