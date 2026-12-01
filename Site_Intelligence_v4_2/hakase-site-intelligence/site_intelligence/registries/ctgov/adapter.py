"""ClinicalTrials.gov adapter: API v2 client + extractor + vocabulary."""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from ...acquisition.ctgov_client import CtgovClient
from ...acquisition.files import iter_json_records
from ...models.enums import Registry
from ...models.source_record import SourceRecord
from ...storage.repository import RawPayload
from ..base import AdapterCapabilities, RegistryAdapter
from .extractor import extract_ctgov
from .vocabulary import CTGOV_VOCABULARY

ADAPTER_VERSION = "1.0.0"


def _nct_id(payload: Mapping[str, Any]) -> str:
    nct = (payload.get("protocolSection") or {}).get("identificationModule", {}).get("nctId")
    if not nct:
        raise ValueError("record has no protocolSection.identificationModule.nctId")
    return str(nct).strip().upper()


class CtgovAdapter(RegistryAdapter):
    registry = Registry.CTGOV
    channel = "ctgov_api_v2"
    adapter_version = ADAPTER_VERSION
    vocabulary = CTGOV_VOCABULARY
    capabilities = AdapterCapabilities(
        publishes_site_names=True,          # but sponsors often mask them
        publishes_location_status=True,     # only for some trials
        publishes_country_status=False,
        publishes_enrollment_type=True,
        publishes_secondary_ids=True,
        publishes_coordinates=True,
        coordinate_precision="CITY",        # geoPoint is the city centroid, verified on real records
        supports_incremental_fetch=True,
        has_documented_api=True,
    )

    def __init__(self, client: CtgovClient | None = None) -> None:
        self.client = client or CtgovClient()

    def _payload(self, record: Mapping[str, Any], *, channel: str | None = None) -> RawPayload:
        nct = _nct_id(record)
        return RawPayload.from_json(
            record,
            registry=Registry.CTGOV,
            registry_id=nct,
            source_url=self.client.study_url(nct),
            channel=channel or self.channel,
            adapter_version=self.adapter_version,
        )

    def fetch_one(self, registry_id: str) -> RawPayload:
        return self._payload(self.client.get_study(registry_id))

    def fetch_updates(self, since: date | None, **query: Any) -> Iterator[RawPayload]:
        for record in self.client.iter_studies(since=since, **query):
            yield self._payload(record)

    def from_files(self, directory: str | Path) -> Iterator[RawPayload]:
        """Saved API responses (single records or search pages) — offline ingestion and tests."""
        for _, record in iter_json_records(directory):
            yield self._payload(record, channel="ctgov_file_import")

    def extract(self, payload: Mapping[str, Any], raw: RawPayload) -> SourceRecord:
        return extract_ctgov(payload, raw)

    def last_updated(self, payload: Mapping[str, Any]) -> str | None:
        status = (payload.get("protocolSection") or {}).get("statusModule") or {}
        value = (status.get("lastUpdatePostDateStruct") or {}).get("date")
        return str(value) if value else None

    @staticmethod
    def decode(raw: RawPayload) -> dict[str, Any]:
        return json.loads(raw.canonical_json)
