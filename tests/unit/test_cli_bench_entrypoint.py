import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_bench_encontra_pacote_sem_pythonpath() -> None:
    # PYTHONSAFEPATH=1 reproduz o entry point `nexus`: cwd fora de sys.path.
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONSAFEPATH"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from nexus.cli import app; app()",
            "bench",
            "nao-existe",
            "--profile",
            "tiny",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    output = result.stdout + result.stderr
    assert "não encontrado" not in output
    assert "benchmark desconhecido: nao-existe" in output
    assert result.returncode == 1
