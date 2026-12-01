"""
CTIS public portal API client (undocumented, read-only, no authentication).

  GET  {base}/retrieve/{ctNumber}   full trial record   — verified on real records
  POST {base}/search                paginated search    — request shape from published
                                                          descriptions; verify on first live run

The API is undocumented and may change without notice: every shape assumption
is isolated here, and unexpected responses raise ``CtisApiError`` instead of
being guessed at.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from ..models.enums import Registry
from ..models.identifiers import normalize_registry_id
from .transport import Transport, TransportError, make_transport

CTIS_API = "https://euclinicaltrials.eu/ctis-public-api"
_LIST_KEYS = ("data", "content", "results", "trials")


class CtisApiError(TransportError):
    pass


def search_body(criteria: Mapping[str, Any], page: int, size: int) -> dict[str, Any]:
    return {
        "pagination": {"page": page, "size": size},
        "sort": {"property": "decisionDate", "direction": "DESC"},
        "searchCriteria": {k: v for k, v in criteria.items() if v not in (None, "")},
    }


class CtisClient:
    def __init__(self, transport: Transport | None = None, base_url: str = CTIS_API) -> None:
        self.transport = transport or make_transport("auto")
        self.base_url = base_url.rstrip("/")

    def retrieve_url(self, ct_number: str) -> str:
        return f"{self.base_url}/retrieve/{normalize_registry_id(Registry.CTIS, ct_number)}"

    def retrieve(self, ct_number: str) -> dict[str, Any]:
        record = self.transport.get_json(self.retrieve_url(ct_number))
        if not isinstance(record, dict) or "ctNumber" not in record:
            raise CtisApiError(f"unexpected retrieve response for {ct_number}", url=self.retrieve_url(ct_number))
        return record

    def search_page(self, criteria: Mapping[str, Any], *, page: int = 1, size: int = 20) -> dict[str, Any]:
        response = self.transport.post_json(f"{self.base_url}/search", search_body(criteria, page, size))
        if not isinstance(response, dict):
            raise CtisApiError("unexpected search response (not an object)", url=f"{self.base_url}/search")
        return response

    @staticmethod
    def _rows(response: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        for key in _LIST_KEYS:
            rows = response.get(key)
            if isinstance(rows, list):
                return [r for r in rows if isinstance(r, Mapping)]
        raise CtisApiError(f"search response has none of {_LIST_KEYS}; keys: {sorted(response)[:10]}")

    @staticmethod
    def _has_more(response: Mapping[str, Any], page: int, rows: int, size: int) -> bool:
        pagination = response.get("pagination")
        if isinstance(pagination, Mapping):
            if isinstance(pagination.get("nextPage"), bool):
                return pagination["nextPage"]
            total_pages = pagination.get("totalPages")
            if isinstance(total_pages, int):
                return page < total_pages
        return rows >= size  # no pagination info: continue while pages are full

    def iter_ct_numbers(
        self,
        *,
        medical_condition: str | None = None,
        extra_criteria: Mapping[str, Any] | None = None,
        page_size: int = 20,
        max_records: int | None = None,
        max_pages: int = 1000,
    ) -> Iterator[str]:
        criteria = {"medicalCondition": medical_condition, **(extra_criteria or {})}
        yielded = 0
        for page in range(1, max_pages + 1):
            response = self.search_page(criteria, page=page, size=page_size)
            rows = self._rows(response)
            for row in rows:
                number = row.get("ctNumber")
                if isinstance(number, str) and number.strip():
                    yield number.strip()
                    yielded += 1
                    if max_records is not None and yielded >= max_records:
                        return
            if not rows or not self._has_more(response, page, len(rows), page_size):
                return
