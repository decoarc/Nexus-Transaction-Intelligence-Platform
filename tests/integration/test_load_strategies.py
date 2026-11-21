from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from nexus.cli import app
from nexus.config import get_settings
from nexus.db.engine import make_engine
from nexus.db.invariants import check_ledger
from nexus.db.schema import metadata
from nexus.generator.config import config_for
from nexus.generator.csvio import write_csv
from nexus.generator.dataset import build_dataset
from nexus.generator.loader import (
    DatabaseNotEmptyError,
    dump_dataset_csv,
    load_csv_dir,
    load_dataset,
    truncate_all,
)

pytestmark = pytest.mark.integration

P = "pepper-de-teste-0123456789"


def _digest(engine: Engine) -> dict[str, tuple[int, int]]:
    """Por tabela: (contagem, XOR dos CRC32 das linhas), sem `updated_at` (vem do servidor)."""
    out: dict[str, tuple[int, int]] = {}
    with engine.connect() as c:
        for table in metadata.sorted_tables:
            # CONCAT_WS pula NULLs sem deixar separador: cada coluna vira texto não nulo.
            parts = [
                "COALESCE("
                + (
                    f"HEX(`{col.name}`)"
                    if type(col.type).__name__ in ("BINARY", "VARBINARY")
                    else f"`{col.name}`"
                )
                + ", '<NULL>')"
                for col in table.columns
                if col.name != "updated_at"
            ]
            row = c.execute(
                text(
                    "SELECT COUNT(*), "
                    f"COALESCE(BIT_XOR(CRC32(CONCAT_WS('|', {', '.join(parts)}))), 0) "
                    f"FROM `{table.name}`"
                )
            ).one()
            out[table.name] = (int(row[0]), int(row[1]))
    return out


@pytest.fixture
def infile_engine(mysql_url: str):  # type: ignore[no-untyped-def]
    eng = make_engine(mysql_url, local_infile=True)
    yield eng
    eng.dispose()


@pytest.mark.parametrize("profile", ["tiny", "small"])
def test_load_data_matches_executemany(
    clean_db: Engine, infile_engine: Engine, profile: str
) -> None:
    cfg = config_for(profile, seed=7, pepper=P)
    load_dataset(infile_engine, cfg, reset=True, strategy="executemany")
    first = _digest(infile_engine)
    load_dataset(infile_engine, cfg, reset=True, strategy="load-data")
    assert _digest(infile_engine) == first
    with infile_engine.connect() as c:
        assert check_ledger(c) == []


def test_load_data_refuses_non_empty_without_reset(clean_db: Engine, infile_engine: Engine) -> None:
    cfg = config_for("tiny", seed=7, pepper=P)
    load_dataset(infile_engine, cfg, reset=False)
    with pytest.raises(DatabaseNotEmptyError, match="--reset"):
        load_dataset(infile_engine, cfg, reset=False, strategy="load-data")


def test_load_csv_dir_executemany_matches_load_data(
    clean_db: Engine, infile_engine: Engine, tmp_path: Path
) -> None:
    cfg = config_for("tiny", seed=7, pepper=P)
    dump_dataset_csv(cfg, tmp_path)
    load_csv_dir(infile_engine, tmp_path, strategy="executemany")
    first = _digest(infile_engine)
    with infile_engine.begin() as c:
        truncate_all(c)
    report = load_csv_dir(infile_engine, tmp_path, strategy="load-data")
    assert _digest(infile_engine) == first
    assert set(report.table_seconds) == set(report.counts)
    with infile_engine.connect() as c:
        assert check_ledger(c) == []


def test_load_csv_dir_restores_session_checks(
    clean_db: Engine, infile_engine: Engine, tmp_path: Path
) -> None:
    dump_dataset_csv(config_for("tiny", seed=7, pepper=P), tmp_path)
    load_csv_dir(
        infile_engine,
        tmp_path,
        strategy="load-data",
        session_sql=["SET unique_checks = 0, foreign_key_checks = 0"],
    )
    with infile_engine.connect() as c:
        assert c.execute(text("SELECT @@unique_checks, @@foreign_key_checks")).one() == (1, 1)


def test_awkward_text_roundtrips_through_load_data(
    clean_db: Engine, infile_engine: Engine, tmp_path: Path
) -> None:
    cfg = config_for("tiny", seed=7, pepper=P)
    dump_dataset_csv(cfg, tmp_path)
    awkward = 'a,"b"\\c\nd 😀'
    customers = build_dataset(cfg).customers
    customers[0] = replace(customers[0], full_name=awkward)
    customers[1] = replace(customers[1], full_name="\\N")
    cols = list(customers[0].__dataclass_fields__)
    write_csv(tmp_path / "customers.csv", cols, customers)
    load_csv_dir(infile_engine, tmp_path, strategy="load-data")
    with infile_engine.connect() as c:
        names = c.execute(text("SELECT full_name FROM customers ORDER BY id LIMIT 2")).all()
    assert names[0][0] == awkward
    assert names[1][0] == "\\N"


def test_cli_seed_load_data(
    clean_db: Engine, mysql_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXUS_DATABASE_URL", mysql_url)
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(
            app,
            ["seed", "--profile", "tiny", "--seed", "7", "--reset", "--strategy", "load-data"],
        )
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 0, result.output
    assert "ledger consistente" in result.output


def test_digest_detects_a_value_turned_null(clean_db: Engine) -> None:
    load_dataset(clean_db, config_for("tiny", seed=7, pepper=P), reset=True)
    before = _digest(clean_db)
    check = "ALTER TABLE accounts ALTER CHECK ck_accounts_customer_owner"
    with clean_db.begin() as c:
        account_id, owner = c.execute(
            text("SELECT id, customer_id FROM accounts WHERE customer_id IS NOT NULL LIMIT 1")
        ).one()
        c.execute(text(f"{check} NOT ENFORCED"))
        c.execute(text("UPDATE accounts SET customer_id = NULL WHERE id = :i"), {"i": account_id})
    try:
        changed = _digest(clean_db)
    finally:
        with clean_db.begin() as c:
            c.execute(
                text("UPDATE accounts SET customer_id = :o WHERE id = :i"),
                {"o": owner, "i": account_id},
            )
            c.execute(text(f"{check} ENFORCED"))
    assert changed != before
    assert _digest(clean_db) == before
