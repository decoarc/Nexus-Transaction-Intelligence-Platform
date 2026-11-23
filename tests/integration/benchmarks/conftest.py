from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from benchmarks.core import BenchContext, ensure_profile
from nexus.db.engine import make_engine


@pytest.fixture
def bench_ctx(clean_db: Engine, mysql_url: str, tmp_path: Path) -> Iterator[BenchContext]:
    engine = make_engine(mysql_url, local_infile=True, pool_size=8)
    ctx = BenchContext(
        engine=engine,
        profile="tiny",
        seed=7,
        pepper="pepper-de-teste-0123456789",
        repeat=1,
        quick=True,
        cache_dir=tmp_path,
    )
    try:
        ensure_profile(ctx, reset=True)
        yield ctx
    finally:
        with engine.begin() as c:
            tables = (
                c.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = DATABASE() AND table_name LIKE 'bench\\_%'"
                    )
                )
                .scalars()
                .all()
            )
            for name in tables:
                c.execute(text(f"DROP TABLE IF EXISTS `{name}`"))
            hidden = c.execute(
                text(
                    "SELECT table_name, index_name FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() AND is_visible = 'NO'"
                )
            ).all()
            for table, index in hidden:
                c.execute(text(f"ALTER TABLE `{table}` ALTER INDEX `{index}` VISIBLE"))
        engine.dispose()
