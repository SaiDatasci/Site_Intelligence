"""Base configuration shared by all canonical (internal) models."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CanonicalModel(BaseModel):
    """
    Immutable, strict-shape base for internal domain models.

    * ``frozen``: records are values; changes produce new instances.
    * ``extra="forbid"``: unknown fields are a programming error, not data.
    * ``validate_default``: defaults go through the same validators as input.

    Note: validation errors are reserved for *structural* problems. Missing
    registry data is represented with ``None`` / UNKNOWN plus a MissingField
    note, never with an exception.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        validate_default=True,
        str_strip_whitespace=True,
        use_enum_values=False,
    )
