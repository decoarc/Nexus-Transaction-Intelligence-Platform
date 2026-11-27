from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Engine

from benchmarks import graph
from benchmarks.core import BenchContext


def _ctx(profile: str) -> BenchContext:
    return BenchContext(
        engine=cast(Engine, object()),
        profile=profile,
        seed=42,
        pepper="pepper-de-teste-0123456789",
        repeat=1,
        quick=True,
        cache_dir=Path(".bench-cache"),
    )


@pytest.mark.parametrize("profile", ["tiny", "large"])
def test_run_rejects_profile_other_than_medium(
    profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client(*_: object) -> None:
        raise AssertionError("não deveria criar cliente do BigQuery")

    monkeypatch.setattr(graph, "make_bq_client", no_client)
    with pytest.raises(ValueError, match=f"só roda no perfil medium.*{profile}"):
        graph.run(_ctx(profile))
