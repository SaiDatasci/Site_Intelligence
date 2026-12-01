"""
Small value objects reused across canonical records and API contracts.

* PartialDate   a registry date with its real precision (day / month / year)
* MissingField  why a field is absent (a state, never a zero)
* GeoPoint      a coordinate with an explicit precision and source
"""
from __future__ import annotations

import calendar
from datetime import date

from pydantic import Field, model_validator

from .base import CanonicalModel
from .enums import DatePrecision, GeoPrecision, GeoSource, MissingReason


class PartialDate(CanonicalModel):
    """
    A date that may only be known to month or year precision.

    ``value`` is always normalised to the *first day* of its period, so
    ``2021-03`` is stored as 2021-03-01 with precision MONTH. Use
    ``period_end`` when an interval comparison needs the last possible day.
    """

    value: date
    precision: DatePrecision
    raw: str | None = Field(default=None, description="Text exactly as the registry gave it")

    @model_validator(mode="before")
    @classmethod
    def _normalise_to_period_start(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        raw_value, raw_precision = data.get("value"), data.get("precision")
        if raw_value is None or raw_precision is None:
            return data  # field validation reports the missing field
        try:
            value = date.fromisoformat(raw_value) if isinstance(raw_value, str) else raw_value
            precision = DatePrecision(raw_precision)
        except ValueError:
            return data  # field validation produces a proper ValidationError
        if isinstance(value, date):
            if precision is DatePrecision.MONTH:
                value = value.replace(day=1)
            elif precision is DatePrecision.YEAR:
                value = value.replace(month=1, day=1)
        return {**data, "value": value, "precision": precision}

    @property
    def period_start(self) -> date:
        return self.value

    @property
    def period_end(self) -> date:
        if self.precision is DatePrecision.DAY:
            return self.value
        if self.precision is DatePrecision.MONTH:
            last = calendar.monthrange(self.value.year, self.value.month)[1]
            return self.value.replace(day=last)
        return self.value.replace(month=12, day=31)

    def iso(self) -> str:
        """ISO text at the date's own precision: YYYY-MM-DD, YYYY-MM or YYYY."""
        if self.precision is DatePrecision.DAY:
            return self.value.isoformat()
        if self.precision is DatePrecision.MONTH:
            return f"{self.value.year:04d}-{self.value.month:02d}"
        return f"{self.value.year:04d}"


class MissingField(CanonicalModel):
    """Records that a field was absent and why. Shown to users as 'Not reported (reason)'."""

    field: str = Field(min_length=1, description="Dotted path of the canonical field")
    reason: MissingReason
    detail: str | None = None


class GeoPoint(CanonicalModel):
    """
    A WGS84 coordinate.

    ``precision`` tells the map whether this is a real site position
    (registry geoPoint), a city centroid or a country centroid. Masked
    locations must never be given SITE precision.
    """

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    precision: GeoPrecision
    source: GeoSource
    source_version: str | None = Field(
        default=None, description="e.g. gazetteer release used for a centroid"
    )

    def geojson_coordinates(self) -> tuple[float, float]:
        """GeoJSON (RFC 7946) order is [longitude, latitude]."""
        return (self.lon, self.lat)
