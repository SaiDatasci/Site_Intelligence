"""Provenance: where a record came from, how, and when."""
from __future__ import annotations

from datetime import UTC, datetime

from pydantic import Field, field_validator, model_validator

from .base import CanonicalModel
from .enums import Registry
from .identifiers import SHA256_HEX_PATTERN, make_trial_uid, normalize_registry_id


class Provenance(CanonicalModel):
    """
    Attached to every canonical trial.

    ``registry`` is the registry of record; ``channel`` names the acquisition
    route (e.g. "ctgov_api_v2", "ctis_public_api"). Changing channel never
    changes the trial's identity.
    """

    registry: Registry
    registry_id: str
    channel: str = Field(min_length=1, max_length=64)
    source_url: str = Field(min_length=1)
    retrieved_at: datetime
    adapter_version: str = Field(min_length=1, max_length=32)
    raw_payload_hash: str = Field(description="sha256 hex of the stored raw payload")
    registry_last_updated: datetime | None = None

    @field_validator("retrieved_at", "registry_last_updated")
    @classmethod
    def _require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return value
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        return value.astimezone(UTC)

    @field_validator("raw_payload_hash")
    @classmethod
    def _check_hash(cls, value: str) -> str:
        lowered = value.lower()
        if not SHA256_HEX_PATTERN.match(lowered):
            raise ValueError("raw_payload_hash must be a 64-character sha256 hex digest")
        return lowered

    @model_validator(mode="after")
    def _canonical_registry_id(self) -> Provenance:
        canonical = normalize_registry_id(self.registry, self.registry_id)
        if canonical != self.registry_id:
            raise ValueError(
                f"registry_id must be in canonical form ({canonical!r}), got {self.registry_id!r}"
            )
        return self

    @property
    def trial_uid(self) -> str:
        return make_trial_uid(self.registry, self.registry_id)
