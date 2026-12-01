"""
Time window — a parameter object, never a hard-coded constant.

Every historical aggregate is a weighted sum  Σ w(t) · f(t). This module
defines w(t). Nothing in storage depends on the window, so changing it
needs no rebuild; the chosen window is recorded in every run's metadata.

Date-precision rules
--------------------
* DAY / MONTH dates are evaluated at the start of their period.
* YEAR-only dates count in a HARD window only if the whole year lies inside it;
  in DECAY mode they are evaluated at mid-year.
* Dates after the anchor get weight 0 (they had not happened yet as of the
  anchor — essential for leakage-free back-testing).

"Recruiting now" competition is a snapshot at ``anchor_date`` and is NOT
weighted by this window.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import Field, model_validator

from .base import CanonicalModel
from .enums import DatePrecision, Lifecycle, TimeBasis, TimeWindowMode, UndatedPolicy
from .values import PartialDate

if TYPE_CHECKING:  # pragma: no cover
    from .trial_record import TrialRecord

DAYS_PER_YEAR = 365.2425
DEFAULT_LENGTH_YEARS = 5.0


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _as_partial(value: PartialDate | date | datetime | None) -> PartialDate | None:
    if value is None or isinstance(value, PartialDate):
        return value
    if isinstance(value, datetime):
        value = value.date()
    return PartialDate(value=value, precision=DatePrecision.DAY)


class TimeWindow(CanonicalModel):
    anchor_date: date = Field(default_factory=_utc_today)
    basis: TimeBasis = TimeBasis.START_DATE
    mode: TimeWindowMode = TimeWindowMode.HARD
    length_years: float | None = Field(
        default=DEFAULT_LENGTH_YEARS,
        gt=0,
        description="Window length (HARD) or optional horizon cut-off (DECAY); ignored for NONE",
    )
    half_life_years: float | None = Field(default=None, gt=0, description="Required for DECAY")
    undated_policy: UndatedPolicy = UndatedPolicy.EXCLUDE

    @model_validator(mode="after")
    def _mode_requirements(self) -> TimeWindow:
        if self.mode is TimeWindowMode.HARD and self.length_years is None:
            raise ValueError("HARD mode requires length_years")
        if self.mode is TimeWindowMode.DECAY and self.half_life_years is None:
            raise ValueError("DECAY mode requires half_life_years")
        return self

    # -- window bounds -----------------------------------------------------------
    @property
    def window_start(self) -> date | None:
        """Earliest date that can receive weight; None means unbounded."""
        if self.mode is TimeWindowMode.NONE or self.length_years is None:
            return None
        return self.anchor_date - timedelta(days=self.length_years * DAYS_PER_YEAR)

    def _age_years(self, point: date) -> float:
        return (self.anchor_date - point).days / DAYS_PER_YEAR

    # -- single-date weighting ---------------------------------------------------
    def weight(self, event: PartialDate | date | datetime | None) -> float:
        """Weight of a dated event under this window."""
        pdate = _as_partial(event)
        if pdate is None:
            return self._undated_weight()

        start, end = pdate.period_start, pdate.period_end
        if start > self.anchor_date:
            return 0.0

        if self.mode is TimeWindowMode.NONE:
            return 1.0

        lower = self.window_start
        if self.mode is TimeWindowMode.HARD:
            if pdate.precision is DatePrecision.YEAR:
                inside = end <= self.anchor_date and (lower is None or start >= lower)
            else:
                inside = lower is None or start >= lower
            return 1.0 if inside else 0.0

        # DECAY
        point = start
        if pdate.precision is DatePrecision.YEAR:
            point = min(date(start.year, 7, 1), self.anchor_date)
        if lower is not None and point < lower:
            return 0.0
        assert self.half_life_years is not None  # guaranteed by validator
        return float(2.0 ** (-self._age_years(point) / self.half_life_years))

    # -- interval weighting (ACTIVE_OVERLAP) -------------------------------------
    def weight_interval(
        self,
        start: PartialDate | date | None,
        end: PartialDate | date | None,
        *,
        ongoing: bool = False,
    ) -> float:
        """
        Weight of a trial *period*. ``end=None`` with ``ongoing=True`` means
        still running at the anchor. A period counts if it overlaps the window.
        """
        pstart, pend = _as_partial(start), _as_partial(end)
        if pstart is None:
            return self._undated_weight()
        if pstart.period_start > self.anchor_date:
            return 0.0

        if pend is not None:
            period_end = pend.period_end
        elif ongoing:
            period_end = self.anchor_date
        else:
            period_end = pstart.period_end
        period_end = min(period_end, self.anchor_date)

        if self.mode is TimeWindowMode.NONE:
            return 1.0
        lower = self.window_start
        if lower is not None and period_end < lower:
            return 0.0
        if self.mode is TimeWindowMode.HARD:
            return 1.0
        assert self.half_life_years is not None
        return float(2.0 ** (-self._age_years(period_end) / self.half_life_years))

    # -- trial-level convenience -------------------------------------------------
    def weight_for_trial(self, trial: TrialRecord) -> float:
        """Apply the configured ``basis`` to a canonical trial."""
        if self.basis is TimeBasis.START_DATE:
            return self.weight(trial.start_date)
        if self.basis is TimeBasis.PRIMARY_COMPLETION:
            return self.weight(trial.primary_completion_date)
        if self.basis is TimeBasis.LAST_UPDATE:
            return self.weight(trial.provenance.registry_last_updated)
        end = trial.primary_completion_date or trial.completion_date
        ongoing = trial.status.lifecycle in (Lifecycle.ONGOING, Lifecycle.HALTED)
        return self.weight_interval(trial.start_date, end, ongoing=ongoing)

    def _undated_weight(self) -> float:
        if self.undated_policy is UndatedPolicy.ALL_TIME_ONLY and self.mode is TimeWindowMode.NONE:
            return 1.0
        return 0.0

    def describe(self) -> str:
        """Human-readable summary for run metadata and UI footers."""
        if self.mode is TimeWindowMode.NONE:
            span = "all history"
        elif self.mode is TimeWindowMode.HARD:
            span = f"last {self.length_years:g} years"
        else:
            horizon = f", horizon {self.length_years:g} years" if self.length_years else ""
            span = f"decay half-life {self.half_life_years:g} years{horizon}"
        return f"{span} to {self.anchor_date.isoformat()} by {self.basis.value.lower()}"
