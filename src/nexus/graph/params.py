"""Parâmetros das quatro perguntas, iguais para o MySQL (`:nome`) e para o BigQuery (`@nome`)."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from nexus.graph.ddl import SYSTEM_ACCOUNT_ID
from nexus.graph.model import Question
from nexus.risk.catalog import CATALOG
from nexus.risk.model import Period

_Q1_DEFAULT_MIN = 3
_Q1_DEFAULT_MAX = 6
_Q2_DEFAULT_K = 3
_Q3_DEFAULT_HOPS = 2
_Q4_DEFAULT_DEPTH = 4


def _circular_max_hours() -> int:
    for spec in CATALOG:
        if spec.code == "circular_transfer":
            return int(spec.params["max_hours"])
    raise LookupError("regra circular_transfer ausente do catálogo")


def build_params(
    question: Question,
    *,
    start: datetime | None,
    end: datetime | None,
    depth: int | None,
    seeds: Sequence[int] | None,
    account_id: int | None,
    period: Period,
) -> dict[str, Any]:
    """Aplica os padrões do contrato; parâmetro obrigatório ausente vira `ValueError`."""
    if depth is not None and depth < 1:
        raise ValueError("--depth deve ser pelo menos 1")
    window_start = start if start is not None else period.start
    window_end = end if end is not None else period.end
    params: dict[str, Any] = {"sys": SYSTEM_ACCOUNT_ID}
    if question is Question.Q1:
        hours = _circular_max_hours()
        params |= {
            "start": window_start,
            "end": window_end,
            "lookback": window_start - timedelta(hours=hours),
            "hours": hours,
            "min_length": depth if depth is not None else _Q1_DEFAULT_MIN,
            "max_length": depth if depth is not None else _Q1_DEFAULT_MAX,
        }
    elif question is Question.Q2:
        if not seeds:
            raise ValueError("a pergunta q2 exige ao menos uma semente (--seed ID)")
        params |= {
            "start": window_start,
            "end": window_end,
            "k": depth if depth is not None else _Q2_DEFAULT_K,
            "seeds": list(seeds),
        }
    else:
        if account_id is None:
            raise ValueError(f"a pergunta {question.value} exige a conta (--account ID)")
        params["account_id"] = account_id
        if question is Question.Q3:
            params["hops"] = depth if depth is not None else _Q3_DEFAULT_HOPS
        else:
            params["depth"] = depth if depth is not None else _Q4_DEFAULT_DEPTH
    return params
