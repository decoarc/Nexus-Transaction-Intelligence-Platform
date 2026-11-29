"""Grava o GIF do dashboard (docs/demo.gif) com Playwright, contra a API no ar.

Uso (depois de `uv run poe demo` e `uv run poe api`):
    uv run --group demo playwright install chromium
    uv run --group demo python scripts/demo_gif.py [--base-url URL] [--out docs/demo.gif]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

LIMIT_BYTES = 5 * 1024 * 1024
VIEWPORT = {"width": 1280, "height": 720}
PRESETS = [(10, 960), (8, 800), (6, 720)]


def fetch(base_url: str, path: str, params: dict[str, str | int]) -> dict[str, object]:
    url = f"{base_url}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=30) as response:
        data: dict[str, object] = json.load(response)
    return data


def find_alert(base_url: str, rule: str, states: tuple[str, ...]) -> int | None:
    """Primeiro alerta da regra cujo selo esteja em `states` (na ordem de preferência)."""
    for wanted in states:
        cursor: str | None = None
        while True:
            params: dict[str, str | int] = {"rule": rule, "limit": 200}
            if cursor:
                params["cursor"] = cursor
            page = fetch(base_url, "/alerts", params)
            items = page["items"]
            assert isinstance(items, list)
            for item in items:
                truth = item.get("ground_truth")
                if truth and truth.get("state") == wanted:
                    return int(item["id"])
            next_cursor = page.get("next_cursor")
            if not next_cursor:
                break
            cursor = str(next_cursor)
    return None


def open_alert(page: object, rule: str, alert_id: int) -> None:
    from playwright.sync_api import Page

    assert isinstance(page, Page)
    page.click(f'[data-rule="{rule}"]')
    page.wait_for_timeout(1000)
    target = page.locator(f'[data-alert-id="{alert_id}"]')
    while target.count() == 0:
        more = page.locator("#more")
        if more.is_hidden():
            raise SystemExit(f"alerta {alert_id} não apareceu na lista de {rule}")
        more.click()
        page.wait_for_timeout(600)
    target.scroll_into_view_if_needed()
    page.wait_for_timeout(800)
    target.click()
    page.wait_for_selector("#graph canvas", timeout=15000)
    page.wait_for_timeout(4000)


def record(base_url: str, ring: int, device: int, video_dir: Path, shots: Path | None) -> Path:
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport=VIEWPORT, record_video_dir=str(video_dir), record_video_size=VIEWPORT
        )
        page = context.new_page()
        page.on("console", lambda m: m.type == "error" and problems.append(f"console: {m.text}"))
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.goto(base_url)
        page.wait_for_selector("[data-alert-id]")
        page.wait_for_timeout(3000)
        if shots:
            page.screenshot(path=str(shots / "01-inicial.png"))
        open_alert(page, "circular_transfer", ring)
        if shots:
            page.screenshot(path=str(shots / "02-anel.png"))
        open_alert(page, "shared_device", device)
        if shots:
            page.screenshot(path=str(shots / "03-dispositivo.png"))
        page.wait_for_timeout(1500)
        video = page.video
        assert video is not None
        context.close()
        browser.close()
        path = Path(video.path())
    for problem in problems:
        print(f"AVISO {problem}", file=sys.stderr)
    return path


def to_gif(webm: Path, out: Path) -> None:
    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    for fps, width in PRESETS:
        vf = (
            f"fps={fps},scale={width}:-1:flags=lanczos,split[s0][s1];"
            "[s0]palettegen[p];[s1][p]paletteuse"
        )
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(webm), "-vf", vf, str(out)], check=True
        )
        size = out.stat().st_size
        if size <= LIMIT_BYTES:
            print(f"{out}: {size / 1024 / 1024:.2f} MB (fps={fps}, largura={width})")
            return
        print(f"GIF com {size / 1024 / 1024:.2f} MB passou de 5 MB; reduzindo qualidade.")
    raise SystemExit("não foi possível ficar abaixo de 5 MB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--out", type=Path, default=Path("docs/demo.gif"))
    parser.add_argument("--screenshots", type=Path, default=None)
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")

    ring = find_alert(base_url, "circular_transfer", ("hit",))
    device = find_alert(base_url, "shared_device", ("family", "false_positive"))
    if ring is None or device is None:
        raise SystemExit(
            "não achei um circular_transfer com selo 'hit' e um shared_device com selo "
            "'family' ou 'false_positive'. Rode `uv run poe demo` e tente de novo."
        )
    print(f"anel: alerta {ring}; dispositivo compartilhado: alerta {device}")
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        webm = record(base_url, ring, device, Path(tmp), args.screenshots)
        to_gif(webm, args.out)


if __name__ == "__main__":
    main()
