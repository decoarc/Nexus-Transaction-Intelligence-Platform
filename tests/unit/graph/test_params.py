from datetime import datetime, timedelta

import pytest

from nexus.graph.model import Question
from nexus.graph.params import build_params
from nexus.risk.model import Period

P = Period(datetime(2025, 3, 1), datetime(2025, 3, 8))


def _build(question: Question, **kw: object):  # type: ignore[no-untyped-def]
    base: dict[str, object] = {
        "start": None,
        "end": None,
        "depth": None,
        "seeds": None,
        "account_id": None,
    }
    base.update(kw)
    return build_params(question, period=P, **base)  # type: ignore[arg-type]


def test_q2_requires_seeds() -> None:
    with pytest.raises(ValueError, match="--seed"):
        _build(Question.Q2, depth=3)


def test_q2_empty_seeds_rejected() -> None:
    with pytest.raises(ValueError, match="--seed"):
        _build(Question.Q2, seeds=[])


def test_q1_defaults_from_catalog() -> None:
    params = _build(Question.Q1)
    assert params["hours"] == 72
    assert (params["min_length"], params["max_length"]) == (3, 6)
    assert params["start"] == P.start and params["end"] == P.end
    assert params["lookback"] == P.start - timedelta(hours=72)
    assert params["sys"] == 1


def test_q1_depth_fixes_length_and_window_override() -> None:
    start = datetime(2025, 3, 2)
    params = _build(Question.Q1, depth=4, start=start)
    assert (params["min_length"], params["max_length"]) == (4, 4)
    assert params["lookback"] == start - timedelta(hours=72)
    assert params["end"] == P.end


def test_q2_defaults() -> None:
    params = _build(Question.Q2, seeds=[2, 3])
    assert params["k"] == 3 and params["seeds"] == [2, 3] and params["sys"] == 1
    assert _build(Question.Q2, seeds=[2], depth=5)["k"] == 5


@pytest.mark.parametrize(
    ("question", "key", "default"), [(Question.Q3, "hops", 2), (Question.Q4, "depth", 4)]
)
def test_q3_q4_defaults_and_account_required(question: Question, key: str, default: int) -> None:
    with pytest.raises(ValueError, match="--account"):
        _build(question)
    params = _build(question, account_id=9)
    assert params[key] == default and params["account_id"] == 9 and params["sys"] == 1
    assert _build(question, account_id=9, depth=1)[key] == 1


@pytest.mark.parametrize("question", list(Question))
def test_depth_must_be_positive(question: Question) -> None:
    with pytest.raises(ValueError, match="--depth"):
        _build(question, depth=0, seeds=[2], account_id=9)
