"""Run AccessAgent on the seeded benchmark site and compare it with axe-core alone.

Usage (from the project root):

    .venv\\Scripts\\python.exe benchmark\\evaluate.py --no-llm
    .venv\\Scripts\\python.exe benchmark\\evaluate.py            # with the vision LLM

The site is served on 127.0.0.1 for the run. Results go to benchmark/results/.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import http.server
import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import async_playwright

from accessagent.browser import launch_browser, new_context
from accessagent.config import Settings
from accessagent.evaluation import ToolScore, axe_only, load_ground_truth, resolve_markers, score
from accessagent.scanner import run_scan

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
RESULTS = HERE / "results"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def serve_site() -> tuple[http.server.ThreadingHTTPServer, str]:
    """Serve the benchmark site on a free local port in a background thread."""
    handler = functools.partial(_QuietHandler, directory=str(SITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


def table(scores: list[ToolScore]) -> str:
    """Markdown results table."""
    lines = [
        "| Tool | Issues reported | Matched a seeded bug | Precision | Bugs found | Recall | F1 |",
        "|------|----------------:|---------------------:|----------:|-----------:|-------:|---:|",
    ]
    for s in scores:
        precision = "n/a" if s.precision is None else f"{s.precision:.0%}"
        f1 = "n/a" if s.f1 is None else f"{s.f1:.2f}"
        lines.append(
            f"| {s.tool} | {s.issues_reported} | {s.issues_matched} | {precision} "
            f"| {s.bugs_found}/{s.bugs_total} | {s.recall:.0%} | {f1} |"
        )
    kinds = list(scores[0].recall_by_expected)
    lines += ["", "| Tool | " + " | ".join(f"{k} bugs" for k in kinds) + " |"]
    lines.append("|------|" + "|".join("---:" for _ in kinds) + "|")
    for s in scores:
        lines.append(f"| {s.tool} | " + " | ".join(s.recall_by_expected[k] for k in kinds) + " |")
    return "\n".join(lines)


async def evaluate(use_llm: bool) -> dict:
    """Scan the site once and score axe-only and full AccessAgent on the same run."""
    truth = load_ground_truth(SITE / "ground_truth.json")
    settings = Settings().model_copy(
        update={
            "allow_localhost": True,
            "crawl_delay_seconds": 0.0,
            "max_pages_per_scan": 20,
            "save_screenshots": False,
            "llm_enabled": use_llm and Settings().llm_enabled,
        }
    )
    server, url = serve_site()
    try:
        result = await run_scan(url, settings, max_pages=20)
        async with async_playwright() as pw:
            browser = await launch_browser(pw, settings)
            try:
                context = await new_context(browser, settings)
                markers = await resolve_markers(context, result.issues)
            finally:
                await browser.close()
    finally:
        server.shutdown()
    full_name = (
        "AccessAgent (axe + keyboard + vision LLM)" if use_llm else "AccessAgent (axe + keyboard)"
    )
    scores = [
        score("axe-core only", axe_only(result.issues), truth, markers),
        score(full_name, result.issues, truth, markers),
    ]
    return {
        "created_at": datetime.now(UTC).isoformat(),
        "mode": "llm" if use_llm else "no-llm",
        "pages_scanned": len([p for p in result.pages if not p.error]),
        "agents": result.agents,
        "llm_usage": result.llm.model_dump() if result.llm else None,
        "duration_seconds": result.duration_seconds,
        "scores": [s.model_dump() for s in scores],
        "table": table(scores),
        "issues": [i.model_dump(mode="json") for i in result.issues],
    }


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-llm", action="store_true", help="Skip the vision LLM.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    report = asyncio.run(evaluate(use_llm=not args.no_llm))
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"seeded-{report['mode']}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(report["table"])
    for s in report["scores"]:
        print(f"\n{s['tool']}: missed {', '.join(s['missed']) or '-'}")
        for u in s["unmatched"]:
            print(f"  unmatched: {u['page']} {u['source']} {u['rule_id']} {u['selector'][:60]}")
    print(f"\nWritten: {out}")


if __name__ == "__main__":
    main()
