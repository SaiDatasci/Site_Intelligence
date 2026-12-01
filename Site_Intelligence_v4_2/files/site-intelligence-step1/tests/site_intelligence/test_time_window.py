from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from site_intelligence.models import (
    PartialDate,
    TimeBasis,
    TimeWindow,
    TimeWindowMode,
    UndatedPolicy,
)

ANCHOR = date(2026, 10, 23)


def pd(value: str, precision: str = "DAY") -> PartialDate:
    return PartialDate(value=value, precision=precision)


class TestHardWindow:
    window = TimeWindow(anchor_date=ANCHOR, length_years=5)

    def test_default_is_five_year_hard_window(self):
        default = TimeWindow(anchor_date=ANCHOR)
        assert default.mode is TimeWindowMode.HARD and default.length_years == 5.0

    def test_inside_and_outside(self):
        assert self.window.weight(pd("2023-01-15")) == 1.0
        assert self.window.weight(pd("2019-01-15")) == 0.0

    def test_future_events_get_zero(self):
        assert self.window.weight(pd("2026-11-01")) == 0.0

    def test_month_evaluated_at_period_start(self):
        start = self.window.window_start
        assert self.window.weight(pd(start.replace(day=1).isoformat(), "MONTH")) == (
            1.0 if start.day == 1 else 0.0
        )

    def test_year_requires_whole_year_inside(self):
        assert self.window.weight(pd("2023-01-01", "YEAR")) == 1.0
        assert self.window.weight(pd("2026-01-01", "YEAR")) == 0.0  # year not finished at anchor
        assert self.window.weight(pd("2021-01-01", "YEAR")) == 0.0  # starts before window

    def test_accepts_plain_dates_and_datetimes(self):
        assert self.window.weight(date(2024, 5, 1)) == 1.0
        assert self.window.weight(datetime(2024, 5, 1, tzinfo=UTC)) == 1.0


class TestDecayWindow:
    def test_half_life(self):
        window = TimeWindow(anchor_date=ANCHOR, mode="DECAY", half_life_years=3, length_years=None)
        three_years = date(2023, 10, 23)
        assert window.weight(three_years) == pytest.approx(0.5, abs=0.002)
        assert window.weight(ANCHOR) == pytest.approx(1.0)

    def test_horizon_cutoff(self):
        window = TimeWindow(anchor_date=ANCHOR, mode="DECAY", half_life_years=3, length_years=5)
        assert window.weight(date(2015, 1, 1)) == 0.0

    def test_requires_half_life(self):
        with pytest.raises(ValidationError):
            TimeWindow(anchor_date=ANCHOR, mode="DECAY")


class TestNoneWindowAndUndated:
    def test_all_history(self):
        window = TimeWindow(anchor_date=ANCHOR, mode="NONE")
        assert window.weight(date(1995, 1, 1)) == 1.0
        assert window.weight(date(2027, 1, 1)) == 0.0

    def test_undated_policies(self):
        assert TimeWindow(anchor_date=ANCHOR).weight(None) == 0.0
        all_time = TimeWindow(anchor_date=ANCHOR, mode="NONE", undated_policy=UndatedPolicy.ALL_TIME_ONLY)
        assert all_time.weight(None) == 1.0
        hard = TimeWindow(anchor_date=ANCHOR, undated_policy=UndatedPolicy.ALL_TIME_ONLY)
        assert hard.weight(None) == 0.0

    def test_hard_requires_length(self):
        with pytest.raises(ValidationError):
            TimeWindow(anchor_date=ANCHOR, mode="HARD", length_years=None)


class TestIntervals:
    window = TimeWindow(anchor_date=ANCHOR, length_years=5, basis=TimeBasis.ACTIVE_OVERLAP)

    def test_long_trial_overlapping_window_counts(self):
        assert self.window.weight_interval(pd("2015-01-01"), pd("2023-06-01")) == 1.0

    def test_trial_ended_before_window(self):
        assert self.window.weight_interval(pd("2012-01-01"), pd("2018-06-01")) == 0.0

    def test_ongoing_old_trial_counts(self):
        assert self.window.weight_interval(pd("2012-01-01"), None, ongoing=True) == 1.0

    def test_future_start(self):
        assert self.window.weight_interval(pd("2027-01-01"), None, ongoing=True) == 0.0


class TestTrialBasis:
    def test_start_date_basis(self, ctis_trial):
        assert TimeWindow(anchor_date=ANCHOR).weight_for_trial(ctis_trial) == 1.0
        early = TimeWindow(anchor_date=date(2022, 1, 1))
        assert early.weight_for_trial(ctis_trial) == 0.0  # started after anchor → leakage-safe

    def test_overlap_basis_uses_lifecycle(self, ctis_trial):
        window = TimeWindow(anchor_date=ANCHOR, basis=TimeBasis.ACTIVE_OVERLAP)
        assert window.weight_for_trial(ctis_trial) == 1.0

    def test_describe(self):
        text = TimeWindow(anchor_date=ANCHOR).describe()
        assert text == "last 5 years to 2026-10-23 by start_date"
