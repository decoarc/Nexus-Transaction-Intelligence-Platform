from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine

from nexus.risk.catalog import CATALOG
from nexus.risk.model import Hit, Period
from nexus.risk.rules.velocity import destination_concentration, high_frequency
from tests.integration import risk_factories as f
from tests.integration.factories import SYSTEM_ACCOUNT_ID

pytestmark = pytest.mark.integration

DAY = datetime(2026, 1, 3)
PERIOD = Period(DAY, DAY + timedelta(days=1))
T0 = DAY + timedelta(hours=10)
PARAMS = {r.code: r.params for r in CATALOG}


def _hf(engine: Engine, period: Period = PERIOD) -> list[Hit]:
    with engine.connect() as c:
        return high_frequency(c, PARAMS["high_frequency"], period)


def _dc(engine: Engine, period: Period = PERIOD) -> list[Hit]:
    with engine.connect() as c:
        return destination_concentration(c, PARAMS["destination_concentration"], period)


def _sends(engine: Engine, times: list[datetime], status: str = "posted") -> tuple[int, list[int]]:
    with engine.begin() as c:
        src, dst = f.account(c), f.account(c)
        ids = [f.transfer(c, src, dst, t, status=status) for t in times]
    return src, ids


def test_high_frequency_fires_at_threshold(clean_db: Engine) -> None:
    times = [T0 + timedelta(minutes=3 * i) for i in range(20)]  # 20 envios em 57 min
    src, _ = _sends(clean_db, times)
    [hit] = _hf(clean_db)
    assert hit.account_id == src
    assert hit.trigger_at == times[-1]
    assert hit.severity == "low"


def test_high_frequency_ignores_19(clean_db: Engine) -> None:
    _sends(clean_db, [T0 + timedelta(minutes=3 * i) for i in range(19)])
    assert _hf(clean_db) == []


def test_high_frequency_window_edge(clean_db: Engine) -> None:
    # 20 envios cobrindo 61 min: o 1º sai da janela de 1 h do 20º
    times = [T0 + timedelta(minutes=61) * i / 19 for i in range(20)]
    _sends(clean_db, times)
    assert _hf(clean_db) == []


def test_high_frequency_looks_back_before_period(clean_db: Engine) -> None:
    start = DAY - timedelta(minutes=20)
    times = [start + timedelta(minutes=2 * i) for i in range(20)]  # 10 antes, 10 depois de DAY
    src, _ = _sends(clean_db, times)
    [hit] = _hf(clean_db)
    assert hit.account_id == src
    assert hit.trigger_at == times[-1]


def test_high_frequency_trigger_outside_period_ignored(clean_db: Engine) -> None:
    times = [DAY - timedelta(hours=2) + timedelta(minutes=2 * i) for i in range(25)]
    _sends(clean_db, times)
    assert _hf(clean_db) == []


def test_rejected_and_system_transfers_do_not_count(clean_db: Engine) -> None:
    _sends(clean_db, [T0 + timedelta(minutes=i) for i in range(25)], status="rejected")
    with clean_db.begin() as c:
        targets = [f.account(c) for _ in range(10)]
        for i in range(30):
            f.transfer(c, SYSTEM_ACCOUNT_ID, targets[i % 10], T0 + timedelta(minutes=i))
    assert _hf(clean_db) == []
    assert _dc(clean_db) == []


def test_velocity_contents_do_not_depend_on_slicing(clean_db: Engine) -> None:
    morning = [T0 + timedelta(seconds=90 * i) for i in range(20)]  # 20 envios às 10h
    afternoon = [DAY + timedelta(hours=14, seconds=60 * i) for i in range(45)]  # 45 às 14h
    _sends(clean_db, morning + afternoon)
    whole = _hf(clean_db)
    first_half = _hf(clean_db, Period(DAY, DAY + timedelta(hours=12)))
    assert whole == first_half  # mesmo gatilho, severidade, evidência e resumo
    assert whole[0].details == {"count": 20, "sum_cents": 20 * 10_00}
    assert whole[0].severity == "low"


def test_concentration_contents_do_not_depend_on_slicing(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        dst = f.account(c)
        for i in range(8):
            f.transfer(c, f.account(c), dst, T0 + timedelta(minutes=i))
        for i in range(20):
            f.transfer(c, f.account(c), dst, DAY + timedelta(hours=15, minutes=i))
    whole = _dc(clean_db)
    assert whole == _dc(clean_db, Period(DAY, DAY + timedelta(hours=12)))


def _fan_in(engine: Engine, offsets: list[timedelta], *, repeat: int = 1) -> tuple[int, list[int]]:
    with engine.begin() as c:
        dst = f.account(c)
        ids = []
        for off in offsets:
            src = f.account(c)
            ids += [f.transfer(c, src, dst, T0 + off) for _ in range(repeat)]
    return dst, ids


def test_concentration_fires_with_8_distinct_sources(clean_db: Engine) -> None:
    dst, _ = _fan_in(clean_db, [timedelta(hours=i) for i in range(8)])
    [hit] = _dc(clean_db)
    assert hit.account_id == dst
    assert hit.trigger_at == T0 + timedelta(hours=7)
    assert hit.details is not None and hit.details["distinct_sources"] == 8


def test_concentration_counts_distinct_not_transfers(clean_db: Engine) -> None:
    _fan_in(clean_db, [timedelta(minutes=i) for i in range(3)], repeat=5)
    assert _dc(clean_db) == []


def test_concentration_window_is_24h(clean_db: Engine) -> None:
    # 8 origens espalhadas por 25 h (a 1ª fica fora da janela de 24 h da 8ª)
    with clean_db.begin() as c:
        dst = f.account(c)
        start = DAY - timedelta(hours=11)
        for i in range(8):
            f.transfer(c, f.account(c), dst, start + timedelta(hours=25) * i / 7)
    assert _dc(clean_db) == []


def test_evidence_lists_window_transfers(clean_db: Engine) -> None:
    times = [T0 + timedelta(minutes=2 * i) for i in range(21)]
    _, ids = _sends(clean_db, times)
    [hit] = _hf(clean_db)
    refs = [e.ref_id for e in hit.evidence if e.type == "transfer"]
    assert refs == ids[:20]  # janela do gatilho (20º envio), em ordem de tempo
    assert hit.details == {"count": 20, "sum_cents": 20 * 10_00}

    dst, fan_ids = _fan_in(clean_db, [timedelta(minutes=i) for i in range(8)])
    [conc] = _dc(clean_db)
    assert conc.account_id == dst
    assert [e.ref_id for e in conc.evidence if e.type == "transfer"] == fan_ids
    assert conc.details == {
        "distinct_sources": 8,
        "transfers": 8,
        "sum_cents": 8 * 10_00,
    }
