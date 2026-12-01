"""CTIS adapter: public portal API + extractor + vocabulary."""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from ...acquisition.ctis_client import CtisClient
from ...acquisition.files import iter_json_records
from ...models.enums import Registry
from ...models.source_record import SourceRecord
from ...storage.repository import RawPayload
from ..base import AdapterCapabilities, RegistryAdapter
from .extractor import extract_ctis
from .vocabulary import CTIS_VOCABULARY

ADAPTER_VERSION = "1.0.0"


class CtisAdapter(RegistryAdapter):
    registry = Registry.CTIS
    channel = "ctis_public_api"
    adapter_version = ADAPTER_VERSION
    vocabulary = CTIS_VOCABULARY
    capabilities = AdapterCapabilities(
        publishes_site_names=True,          # real organisation names + addresses
        publishes_location_status=False,    # status is per Member State, not per site
        publishes_country_status=True,
        publishes_enrollment_type=True,     # planned participants only
        publishes_secondary_ids=True,
        publishes_coordinates=False,
        coordinate_precision="NONE",
        supports_incremental_fetch=False,   # no documented update filter: content hashes skip unchanged trials
        has_documented_api=False,
        languages=("en", "multi"),
        publishes_primary_completion=False,
    )

    def __init__(self, client: CtisClient | None = None) -> None:
        self.client = client or CtisClient()

    def _payload(self, record: Mapping[str, Any], *, channel: str | None = None) -> RawPayload:
        number = str(record.get("ctNumber") or "").strip()
        if not number:
            raise ValueError("record has no ctNumber")
        return RawPayload.from_json(record, registry=Registry.CTIS, registry_id=number,
                                    source_url=self.client.retrieve_url(number),
                                    channel=channel or self.channel, adapter_version=self.adapter_version)

    def fetch_one(self, registry_id: str) -> RawPayload:
        return self._payload(self.client.retrieve(registry_id))

    def fetch_updates(self, since: date | None, **query: Any) -> Iterator[RawPayload]:
        """
        Search by condition and retrieve every hit. CTIS has no documented update
        filter, so ``since`` cannot narrow the search; unchanged trials are
        recognised by content hash and cost one request each.
        """
        for number in self.client.iter_ct_numbers(medical_condition=query.get("condition"),
                                                  page_size=query.get("page_size") or 20,
                                                  max_records=query.get("max_records")):
            yield self.fetch_one(number)

    def from_files(self, directory: str | Path) -> Iterator[RawPayload]:
        for _, record in iter_json_records(directory, list_key="data"):
            yield self._payload(record, channel="ctis_file_import")

    def extract(self, payload: Mapping[str, Any], raw: RawPayload) -> SourceRecord:
        return extract_ctis(payload, raw)

    def last_updated(self, payload: Mapping[str, Any]) -> str | None:
        value = payload.get("publishDate")
        return str(value)[:10] if value else None

    @staticmethod
    def decode(raw: RawPayload) -> dict[str, Any]:
        return json.loads(raw.canonical_json)
