from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from nexus.cli import app
from nexus.config import get_settings
from nexus.db.invariants import check_ledger
from nexus.generator import loader
from nexus.generator.config import GeneratorConfig, config_for
from nexus.generator.dataset import build_dataset, iter_transfer_batches
from nexus.generator.loader import DatabaseNotEmptyError, load_dataset

pytestmark = pytest.mark.integration

P = "pepper-de-teste-0123456789"


@pytest.fixture
def cfg() -> GeneratorConfig:
    return config_for("tiny", seed=7, pepper=P)


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as c:
        return int(c.scalar(text(f"SELECT COUNT(*) FROM {table}")) or 0)


def _checksums(engine: Engine) -> Any:
    with engine.connect() as c:
        return c.execute(text("CHECKSUM TABLE transfers, ledger_entries")).all()


def test_seed_tiny_loads_consistent_ledger(clean_db: Engine, cfg: GeneratorConfig) -> None:
    report = load_dataset(clean_db, cfg, reset=False)
    with clean_db.connect() as c:
        assert check_ledger(c) == []
    assert report.counts["ground_truth_cases"] == 5


def test_counts_match_dataset(clean_db: Engine, cfg: GeneratorConfig) -> None:
    report = load_dataset(clean_db, cfg, reset=False)
    ds = build_dataset(cfg)
    expected = {name: len(rows) for name, rows in ds.rows().items()}
    batches = list(iter_transfer_batches(ds))
    expected["transfers"] = sum(len(t) for t, _ in batches)
    expected["ledger_entries"] = sum(len(e) for _, e in batches)
    for table, n in expected.items():
        assert _count(clean_db, table) == n == report.counts[table], table


def test_second_load_without_reset_refuses(clean_db: Engine, cfg: GeneratorConfig) -> None:
    load_dataset(clean_db, cfg, reset=False)
    with pytest.raises(DatabaseNotEmptyError, match="--reset"):
        load_dataset(clean_db, cfg, reset=False)


def test_partial_load_then_rerun_without_reset_refuses(
    clean_db: Engine, cfg: GeneratorConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = iter_transfer_batches

    def failing(ds: Any) -> Iterator[Any]:
        for i, batch in enumerate(real(ds)):
            if i == 1:
                raise RuntimeError("queda simulada")
            yield batch

    monkeypatch.setattr(loader, "iter_transfer_batches", failing)
    with pytest.raises(RuntimeError, match="queda simulada"):
        load_dataset(clean_db, cfg, reset=False)
    monkeypatch.setattr(loader, "iter_transfer_batches", real)

    with pytest.raises(DatabaseNotEmptyError):
        load_dataset(clean_db, cfg, reset=False)
    load_dataset(clean_db, cfg, reset=True)
    with clean_db.connect() as c:
        assert check_ledger(c) == []


def test_reset_reload_is_identical(clean_db: Engine, cfg: GeneratorConfig) -> None:
    load_dataset(clean_db, cfg, reset=False)
    first = _checksums(clean_db)
    load_dataset(clean_db, cfg, reset=True)
    assert _checksums(clean_db) == first


def test_check_ledger_detects_balance_divergence(clean_db: Engine, cfg: GeneratorConfig) -> None:
    load_dataset(clean_db, cfg, reset=False)
    with clean_db.begin() as c:
        c.execute(text("UPDATE accounts SET balance_cents = balance_cents + 1 WHERE id = 2"))
    with clean_db.connect() as c:
        violations = check_ledger(c)
    assert len(violations) == 1
    assert "2" in violations[0]


def test_check_ledger_detects_unbalanced_transfer(clean_db: Engine, cfg: GeneratorConfig) -> None:
    load_dataset(clean_db, cfg, reset=False)
    with clean_db.begin() as c:
        c.execute(text("DELETE FROM ledger_entries WHERE transfer_id = 1 AND amount_cents > 0"))
    with clean_db.connect() as c:
        violations = check_ledger(c)
    assert any("transferências posted" in v for v in violations)


def test_cli_seed_exit_code(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["seed", "--profile", "tiny", "--seed", "7", "--reset"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 0, result.output
    assert "transfers" in result.output
    assert _count(clean_db, "ground_truth_cases") == 5


def test_invalid_config_with_reset_keeps_existing_data(
    clean_db: Engine, cfg: GeneratorConfig
) -> None:
    load_dataset(clean_db, cfg, reset=False)
    before = _count(clean_db, "transfers")
    with pytest.raises(ValueError, match="não comporta"):
        load_dataset(clean_db, replace(cfg, customers=5, cycles=3), reset=True)
    assert _count(clean_db, "transfers") == before


def test_cli_reports_invalid_config_without_traceback(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nexus.cli

    bad = replace(config_for("tiny", 1, P), customers=5, cycles=3)
    monkeypatch.setattr(nexus.cli, "config_for", lambda *a, **k: bad)
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["seed", "--profile", "tiny", "--reset"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 1
    assert not isinstance(result.exception, ValueError)
    assert "não comporta" in result.output


def test_check_ledger_detects_entry_on_wrong_account(
    clean_db: Engine, cfg: GeneratorConfig
) -> None:
    """Crédito na conta errada: 2 partidas somando zero e saldos coerentes, mas destino errado."""
    load_dataset(clean_db, cfg, reset=False)
    with clean_db.begin() as c:
        t = c.execute(
            text(
                "SELECT id, destination_account_id, amount_cents FROM transfers"
                " WHERE status = 'posted' AND source_account_id <> 1 ORDER BY id LIMIT 1"
            )
        ).one()
        wrong = c.scalar(
            text(
                "SELECT id FROM accounts WHERE kind = 'customer' AND id <> :d"
                " AND id NOT IN (SELECT account_id FROM ledger_entries WHERE transfer_id = :t)"
                " ORDER BY id LIMIT 1"
            ),
            {"d": t.destination_account_id, "t": t.id},
        )
        c.execute(
            text(
                "UPDATE ledger_entries SET account_id = :w"
                " WHERE transfer_id = :t AND amount_cents > 0"
            ),
            {"w": wrong, "t": t.id},
        )
        for acc, delta in ((t.destination_account_id, -t.amount_cents), (wrong, t.amount_cents)):
            c.execute(
                text("UPDATE accounts SET balance_cents = balance_cents + :d WHERE id = :a"),
                {"d": delta, "a": acc},
            )
    with clean_db.connect() as c:
        violations = check_ledger(c)
    assert any("transferências posted" in v and str(t.id) in v for v in violations)
