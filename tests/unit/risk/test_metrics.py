from nexus.risk.report import Metrics, compute_metrics


def test_metrics_exact() -> None:
    assert compute_metrics({1, 2, 3, 4}, {3, 4, 5}) == Metrics(4, 2, 3, 0.5, 2 / 3)


def test_metrics_nothing_alerted() -> None:
    m = compute_metrics(set(), {1})
    assert m.precision is None
    assert m.recall == 0.0


def test_metrics_nothing_relevant() -> None:
    m = compute_metrics({1}, set())
    assert m.recall is None
    assert m.precision == 0.0
