"""Regenerate statistics-hud-text-widths.json from Chromium in the worker image.

Panel sizes are estimated from these widths, and the widths depend on the Noto fonts of
the worker image, so rerun this after a font or base image change. From the repo root:

    pnpm --filter @trip-animator/web exec vite --host 127.0.0.1 --port 5199 &
    docker run --rm --network host -v "$PWD":/repo -w /repo \\
        trip-animator-v2-worker:local python apps/web/scripts/hud-text-widths/measure.py

Stop the dev server afterwards. Pass a URL and an output path to override the defaults.
"""

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

DEFAULT_URL = "http://127.0.0.1:5199/scripts/hud-text-widths/index.html"
DEFAULT_OUT = Path("apps/web/src/test/fixtures/statistics-hud-text-widths.json")
SOURCE = (
    "Chromium in the worker image (Noto Sans, Noto Mono): widest drawn metric cell and "
    "activity chip per text size, over both unit modes, every month, every activity and the "
    "widest realistic values"
)
TEXT_SIZES = list(range(12, 73))
RENDER_TIMEOUT_MS = 30 * 60 * 1000


def measure(url: str) -> dict[str, Any]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 2000, "height": 1000}, device_scale_factor=1)
        page.goto(url, wait_until="commit", timeout=120_000)
        page.wait_for_function(
            "window.__RESULTS__ !== undefined", timeout=RENDER_TIMEOUT_MS, polling=1000
        )
        results: dict[str, Any] = page.evaluate("window.__RESULTS__")
        browser.close()
    return results


def widest_per_text_size(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, list[float]], list[float]]:
    cells: dict[str, dict[int, float]] = {}
    chips: dict[int, float] = {}
    for row in rows:
        text_size = row["textSize"]
        for metric, measured in row["cells"].items():
            widths = cells.setdefault(metric, {})
            widths[text_size] = max(widths.get(text_size, 0.0), measured[0])
        chip = row["chip"]
        if chip is not None:
            chips[text_size] = max(chips.get(text_size, 0.0), chip)
    return (
        {m: [round(w[size], 2) for size in TEXT_SIZES] for m, w in cells.items()},
        [round(chips[size], 2) for size in TEXT_SIZES],
    )


def write_fixture(path: Path, cells: dict[str, list[float]], chip: list[float]) -> None:
    def row(values: Sequence[float]) -> str:
        return "[" + ", ".join(f"{value:g}" for value in values) + "]"

    lines = [
        "{",
        f'  "source": {json.dumps(SOURCE)},',
        f'  "textSizes": {row(TEXT_SIZES)},',
        '  "cells": {',
    ]
    items = list(cells.items())
    for index, (metric, widths) in enumerate(items):
        comma = "," if index < len(items) - 1 else ""
        lines.append(f"    {json.dumps(metric)}: {row(widths)}{comma}")
    lines += ["  },", f'  "chip": {row(chip)}', "}", ""]
    path.write_text("\n".join(lines))


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_OUT
    results = measure(url)
    cells, chip = widest_per_text_size(results["out"])
    write_fixture(out, cells, chip)
    print(f"wrote {out} from {len(results['out'])} renders, fonts {results['fonts']}")


if __name__ == "__main__":
    main()
