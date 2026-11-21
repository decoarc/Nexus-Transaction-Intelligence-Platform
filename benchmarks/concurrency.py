"""Benchmark 4: `post_transfer` disparado de N threads, com contas espalhadas e contas quentes.

Cada thread repete `post_transfer` até o prazo. Uma tentativa termina em exatamente um destes
estados: posted (201), rejected (422) ou esgotada (erro repetível que sobrou depois dos retries de
`run_transaction`, o 503 da API). Qualquer outra exceção derruba o benchmark. As repetições vêm de
`collect_retries`, que enxerga todas as threads.
"""

import math
import statistics
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from random import Random
from uuid import UUID, uuid4

from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from benchmarks.core import BenchContext, markdown_table
from nexus.db.invariants import check_ledger
from nexus.db.retry import collect_retries, is_retryable
from nexus.transfers.models import TransferRequest
from nexus.transfers.service import post_transfer

__all__ = ["Throughput", "drive", "run", "thread_counts"]

MIN_SPREAD_BALANCE = 10_000
HOT_ACCOUNTS = 10
HEADERS = [
    "Cenário",
    "Threads",
    "transferências/s",
    "posted",
    "rejected",
    "latência mediana (ms)",
    "latência p95 (ms)",
    "retries 1213 / 100",
    "retries 1205 / 100",
    "esgotadas",
]

Pairs = Callable[[Random], tuple[UUID, UUID]]


@dataclass(frozen=True)
class Throughput:
    posted: int
    rejected: int
    exhausted: int
    seconds: float  # tempo de parede do drive inteiro
    latencies: list[float] = field(repr=False)  # uma por tentativa, em segundos
    retries: Counter[int]

    @property
    def attempts(self) -> int:
        return self.posted + self.rejected + self.exhausted

    @property
    def per_second(self) -> float:
        return (self.posted + self.rejected) / self.seconds if self.seconds > 0 else 0.0


def thread_counts(quick: bool) -> tuple[tuple[int, ...], float]:
    """(contagens de threads, segundos por rodada)."""
    return ((1, 4), 1.0) if quick else ((1, 4, 8, 16, 32), 20.0)


# ---------------------------------------------------------------- execução


@dataclass
class _Tally:
    posted: int = 0
    rejected: int = 0
    exhausted: int = 0
    latencies: list[float] = field(default_factory=list)


def _worker(
    engine: Engine, pairs: Pairs, rng: Random, deadline: float, stop: threading.Event, tally: _Tally
) -> None:
    while not stop.is_set() and time.perf_counter() < deadline:
        source, destination = pairs(rng)
        req = TransferRequest(
            source_account_id=source,
            destination_account_id=destination,
            amount_cents=rng.randint(1, 500),
        )
        start = time.perf_counter()
        try:
            outcome = post_transfer(engine, f"bench-{uuid4()}", req)
        except DBAPIError as exc:
            if not is_retryable(exc):
                raise
            tally.exhausted += 1
        else:
            if outcome.status_code == 201:
                tally.posted += 1
            elif outcome.status_code == 422:
                tally.rejected += 1
            else:
                raise RuntimeError(f"status inesperado de post_transfer: {outcome.status_code}")
        tally.latencies.append(time.perf_counter() - start)


def drive(engine: Engine, pairs: Pairs, threads: int, seconds: float, seed: int) -> Throughput:
    """Roda `threads` threads por `seconds` segundos; a primeira exceção de uma thread sobe."""
    tallies = [_Tally() for _ in range(threads)]
    errors: list[BaseException] = []
    stop = threading.Event()

    def guarded(i: int, deadline: float) -> None:
        try:
            _worker(engine, pairs, Random(f"{seed}:{threads}:{i}"), deadline, stop, tallies[i])
        except BaseException as exc:
            errors.append(exc)
            stop.set()

    with collect_retries() as stats:
        start = time.perf_counter()
        deadline = start + seconds
        workers = [
            threading.Thread(target=guarded, args=(i, deadline), name=f"bench-{i}")
            for i in range(threads)
        ]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        elapsed = time.perf_counter() - start
    if errors:
        raise errors[0]
    return Throughput(
        posted=sum(t.posted for t in tallies),
        rejected=sum(t.rejected for t in tallies),
        exhausted=sum(t.exhausted for t in tallies),
        seconds=elapsed,
        latencies=[x for t in tallies for x in t.latencies],
        retries=Counter(stats.retries),
    )


# ---------------------------------------------------------------- cenários e relatório


def _accounts(engine: Engine, sql: str) -> list[UUID]:
    with engine.connect() as conn:
        ids = [UUID(bytes=b) for b in conn.execute(text(sql)).scalars()]
    if len(ids) < 2:
        raise RuntimeError(f"contas insuficientes para o cenário: {len(ids)}")
    return ids


def _pairs(ids: list[UUID]) -> Pairs:
    def pick(rng: Random) -> tuple[UUID, UUID]:
        a, b = rng.sample(ids, 2)
        return a, b

    return pick


def _scenarios(engine: Engine) -> list[tuple[str, Pairs]]:
    spread = _accounts(
        engine,
        "SELECT public_id FROM accounts WHERE kind = 'customer' AND status = 'active' "
        f"AND balance_cents >= {MIN_SPREAD_BALANCE} ORDER BY id",
    )
    hot = _accounts(
        engine,
        "SELECT public_id FROM accounts WHERE kind = 'customer' AND status = 'active' "
        f"ORDER BY balance_cents DESC, id LIMIT {HOT_ACCOUNTS}",
    )
    return [("espalhadas", _pairs(spread)), ("quentes", _pairs(hot))]


def _ms(values: list[float], q: float) -> str:
    """Quantil `q` em ms (mediana para 0,5; ranque mais próximo, como `core.measure`, no resto)."""
    if not values:
        return "—"
    ordered = sorted(values)
    v = statistics.median(ordered) if q == 0.5 else ordered[math.ceil(q * len(ordered)) - 1]
    return f"{v * 1000:.1f}"


def _row(scenario: str, threads: int, r: Throughput) -> list[str]:
    def per_100(code: int) -> str:
        return f"{100 * r.retries[code] / r.attempts:.2f}" if r.attempts else "—"

    return [
        scenario,
        str(threads),
        f"{r.per_second:.1f}",
        str(r.posted),
        str(r.rejected),
        _ms(r.latencies, 0.5),
        _ms(r.latencies, 0.95),
        per_100(1213),
        per_100(1205),
        str(r.exhausted),
    ]


def run(ctx: BenchContext) -> str:
    counts, seconds = thread_counts(ctx.quick)
    rows = [
        _row(name, n, drive(ctx.engine, pairs, n, seconds, ctx.seed))
        for name, pairs in _scenarios(ctx.engine)
        for n in counts
    ]
    with ctx.engine.connect() as conn:
        violations = check_ledger(conn)
    if violations:
        raise RuntimeError("ledger inconsistente depois da concorrência: " + "; ".join(violations))
    minimum = f"{MIN_SPREAD_BALANCE:,}".replace(",", ".")
    return (
        "### Concorrência\n\n"
        f"`post_transfer` disparado de N threads por {seconds:g} s em cada rodada, valores de 1 a "
        "500 centavos. **Espalhadas:** pares aleatórios entre contas `customer` ativas com saldo "
        f"≥ {minimum} centavos. **Quentes:** pares entre as {HOT_ACCOUNTS} contas "
        "`customer` ativas de maior saldo.\n\n"
        "transferências/s = (posted + rejected) / tempo de parede. Retries por 100 tentativas "
        "(posted + rejected + esgotadas), por código MySQL: 1213 = deadlock, 1205 = lock wait "
        "timeout. Esgotadas = erro repetível que sobrou depois dos retries (o 503 da API).\n\n"
        f"{markdown_table(HEADERS, rows)}\n\n"
        "`check_ledger` depois de todas as rodadas: sem violações.\n"
    )
