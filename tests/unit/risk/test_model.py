from datetime import datetime

import pytest

from nexus.risk.model import Period, day_window


def test_day_window_is_utc_midnight() -> None:
    assert day_window(datetime(2026, 1, 3, 23, 59, 59, 999999)) == (
        datetime(2026, 1, 3),
        datetime(2026, 1, 4),
    )
    assert day_window(datetime(2026, 1, 3)) == (datetime(2026, 1, 3), datetime(2026, 1, 4))


def test_period_rejects_inverted() -> None:
    with pytest.raises(ValueError):
        Period(datetime(2026, 1, 2), datetime(2026, 1, 1))


def test_period_rejects_aware_datetimes() -> None:
    from datetime import UTC

    with pytest.raises(ValueError):
        Period(datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC))


def test_empty_period_is_valid() -> None:
    t = datetime(2026, 1, 1)
    assert Period(t, t).is_empty
    assert not Period(t, datetime(2026, 1, 2)).is_empty
