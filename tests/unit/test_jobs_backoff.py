from datetime import timedelta

from nexus.jobs.queue import backoff


def _zero() -> float:
    return 0.0


def test_backoff_doubles_and_caps() -> None:
    delays = [backoff(n, rand=_zero).total_seconds() for n in (1, 2, 3, 7, 20)]
    assert delays == [5, 10, 20, 300, 300]


def test_backoff_jitter_is_at_most_25_percent() -> None:
    assert backoff(1, rand=lambda: 1.0) == timedelta(seconds=6.25)
