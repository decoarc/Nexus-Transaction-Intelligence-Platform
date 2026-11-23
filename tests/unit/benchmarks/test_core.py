from collections.abc import Callable, Iterator
from pathlib import Path

from benchmarks.core import Timing, measure, timing_cells, write_profile_section


def _fake_clock(durations: Iterator[float]) -> Callable[[], float]:
    """Cada par de leituras avança a duração seguinte."""
    state = {"now": 0.0, "reads": 0}

    def clock() -> float:
        if state["reads"] % 2 == 1:
            state["now"] += next(durations)
        state["reads"] += 1
        return state["now"]

    return clock


def test_measure_median_and_p95_with_fake_clock() -> None:
    durations = iter([9.0, 3, 1, 2, 5, 4])  # o primeiro é o aquecimento
    clock = _fake_clock(durations)
    calls: list[str] = []
    t = measure(
        lambda: calls.append("fn"),
        repeat=5,
        warmup=1,
        setup=lambda: calls.append("setup"),
        clock=clock,
    )
    assert t == Timing(median=3, p95=5, min=1, max=5, runs=5)
    assert calls == ["setup", "fn"] * 6


def test_timing_cells_single_run() -> None:
    assert timing_cells(Timing(0.0123, 0.0123, 0.0123, 0.0123, 1)) == ["12.3", "—", "—", "—", "1"]


def test_write_profile_section_replaces_only_that_profile(tmp_path: Path) -> None:
    p = tmp_path / "bench-x.md"
    write_profile_section(p, "X", "medium", "m1")
    write_profile_section(p, "X", "large", "l1")
    write_profile_section(p, "X", "medium", "m2")
    text = p.read_text(encoding="utf-8")
    assert text.startswith("# Benchmark — X\n")
    assert "m2" in text and "m1" not in text and "l1" in text
    assert "<!-- profile:medium -->" in text and "<!-- /profile:medium -->" in text
    assert text.index("profile:medium") < text.index("profile:large")
