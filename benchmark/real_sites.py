"""Real-website benchmark: scan each site in sites.txt, compare axe-only with AccessAgent.

Results are reported in aggregate only (overall and per category), never per site.
Per-site raw files stay local in benchmark/results/real/ (git-ignored); only the aggregate
summary (no URLs) is meant to be committed.

Usage (from the project root):

    .venv\\Scripts\\python.exe benchmark\\real_sites.py --no-llm             # 0 LLM calls
    .venv\\Scripts\\python.exe benchmark\\real_sites.py --llm --daily-budget 150
    .venv\\Scripts\\python.exe benchmark\\real_sites.py --summarize
    .venv\\Scripts\\python.exe benchmark\\real_sites.py --review-sample 40

Runs can be repeated: sites already scanned in a mode are skipped, so an LLM run can be spread
over several days. A ledger counts LLM calls per day and stops before --daily-budget is used up.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import random
from datetime import date
from pathlib import Path

from playwright.async_api import Error as PlaywrightError

from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError
from accessagent.evaluation import SiteRun, aggregate, parse_sites, summarize_site
from accessagent.models import ScanResult
from accessagent.scanner import run_scan

HERE = Path(__file__).resolve().parent
SITES = HERE / "sites.txt"
RAW = HERE / "results" / "real"
LEDGER = RAW / "ledger.json"

# A site with 3 pages needs about 3 vision calls per page plus a few fix calls; cap it.
MAX_CALLS_PER_SITE = 30


def load_ledger() -> dict[str, int]:
    """LLM calls made per day by this script."""
    return json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}


def add_to_ledger(calls: int) -> None:
    ledger = load_ledger()
    today = date.today().isoformat()
    ledger[today] = ledger.get(today, 0) + calls
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(ledger, indent=2), encoding="utf-8")


def site_file(mode: str, index: int, category: str, suffix: str) -> Path:
    """Raw files are named by position and category, not by domain."""
    return RAW / mode / f"{index:02d}-{category}.{suffix}"


async def scan_site(
    index: int,
    category: str,
    url: str,
    *,
    mode: str,
    max_pages: int,
    fix: bool,
    calls: int,
    page_timeout: float,
) -> SiteRun:
    settings = Settings().model_copy(
        update={
            "max_pages_per_scan": max_pages,
            "llm_enabled": mode == "llm",
            "llm_max_calls_per_scan": calls,
            "scan_timeout_seconds": 600.0,
            "save_screenshots": False,
            "page_timeout_seconds": page_timeout,
        }
    )
    try:
        result = await run_scan(url, settings, max_pages=max_pages, fix=fix)
    except (UnsafeUrlError, PlaywrightError, TimeoutError, RuntimeError, OSError) as exc:
        return SiteRun(
            category=category,
            url=url,
            mode=mode,  # type: ignore[arg-type]
            pages_scanned=0,
            duration_seconds=0.0,
            error=type(exc).__name__,
        )
    site_file(mode, index, category, "scan.json").write_text(
        result.model_dump_json(indent=2), encoding="utf-8"
    )
    return summarize_site(category, result)


def forget_timeouts(mode: str) -> int:
    """Delete per-site results whose start page timed out, so the next run scans them again."""
    removed = 0
    for path in sorted((RAW / mode).glob("*.json")):
        if path.name.endswith(".scan.json"):
            continue
        if _load_run(path).error == "start page timed out":
            path.unlink()
            path.with_name(path.name.replace(".json", ".scan.json")).unlink(missing_ok=True)
            removed += 1
    return removed


async def run(
    mode: str, *, max_pages: int, fix: bool, limit: int, daily_budget: int, page_timeout: float
) -> None:
    sites = parse_sites(SITES.read_text(encoding="utf-8"))
    (RAW / mode).mkdir(parents=True, exist_ok=True)
    scanned = 0
    for index, site in enumerate(sites, start=1):
        out = site_file(mode, index, site.category, "json")
        if out.exists():
            continue
        if scanned >= limit:
            print(f"Stopped after {limit} sites (--limit). Run again to continue.")
            return
        calls = 0
        if mode == "llm":
            used = load_ledger().get(date.today().isoformat(), 0)
            calls = min(MAX_CALLS_PER_SITE, daily_budget - used)
            if calls < MAX_CALLS_PER_SITE:
                print(f"Daily LLM budget nearly used ({used}/{daily_budget}). Continue tomorrow.")
                return
        print(f"[{index}/{len(sites)}] {site.category} ...", flush=True)
        result = await scan_site(
            index,
            site.category,
            site.url,
            mode=mode,
            max_pages=max_pages,
            fix=fix,
            calls=calls,
            page_timeout=page_timeout,
        )
        out.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        if mode == "llm":
            add_to_ledger(result.llm_calls)
            if result.llm_disabled_reason and "quota" in result.llm_disabled_reason.lower():
                print("Daily quota used up. Continue tomorrow (this site will be re-run).")
                out.unlink()
                return
        scanned += 1
    print("All sites scanned in this mode.")


def _load_run(path: Path) -> SiteRun:
    """Per-site numbers, recomputed from the full scan result when it exists."""
    run = SiteRun.model_validate_json(path.read_text(encoding="utf-8"))
    scan = path.with_name(path.name.replace(".json", ".scan.json"))
    if scan.exists():
        result = ScanResult.model_validate_json(scan.read_text(encoding="utf-8"))
        run = summarize_site(run.category, result)
    return run


def summarize() -> None:
    for mode in ("no-llm", "llm"):
        files = [
            f for f in sorted((RAW / mode).glob("*.json")) if not f.name.endswith(".scan.json")
        ]
        runs = [_load_run(f) for f in files]
        if not runs:
            continue
        summary = {"mode": mode, **aggregate(runs)}
        out = HERE / "results" / f"real-summary-{mode}.json"
        out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        overall = summary["overall"]
        print(
            f"{mode}: {overall['sites_scanned']}/{overall['sites']} sites, "
            f"median issues axe-only {overall['median_issues_axe_only']} vs "
            f"AccessAgent {overall['median_issues_accessagent']} -> {out.name}"
        )


def review_sample(size: int, seed: int = 7) -> None:
    """CSV of randomly chosen vision findings for a manual false-positive check (local only)."""
    rows = []
    for path in sorted((RAW / "llm").glob("*.scan.json")):
        category = path.stem.split("-", 1)[1].removesuffix(".scan")
        result = json.loads(path.read_text(encoding="utf-8"))
        for issue in result["issues"]:
            if issue["source"] == "vision":
                rows.append(
                    {
                        "category": category,
                        "page_url": issue["page_url"],
                        "rule_id": issue["rule_id"],
                        "wcag": " ".join(issue["wcag_criteria"]),
                        "selector": issue["selector"],
                        "description": issue["description"],
                        "verdict (real/false positive/unsure)": "",
                    }
                )
    random.Random(seed).shuffle(rows)  # noqa: S311 (sampling, not security)
    out = RAW / "review-sample.csv"
    with out.open("w", newline="", encoding="utf-8") as handle:
        if rows:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows[:size])
    print(f"{min(size, len(rows))} of {len(rows)} vision findings -> {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--llm", action="store_true", help="Use the vision LLM (costs quota).")
    group.add_argument("--no-llm", action="store_true", help="axe + keyboard only (default).")
    group.add_argument("--summarize", action="store_true", help="Write the aggregate summary.")
    group.add_argument("--review-sample", type=int, metavar="N", help="CSV of N vision findings.")
    parser.add_argument("--max-pages", type=int, default=3)
    parser.add_argument("--fix", action="store_true", help="Also write and verify fixes.")
    parser.add_argument("--limit", type=int, default=100, help="Sites to scan in this run.")
    parser.add_argument("--daily-budget", type=int, default=150, help="LLM calls per day.")
    parser.add_argument(
        "--page-timeout", type=float, default=30.0, help="Seconds per page load (slow networks)."
    )
    parser.add_argument(
        "--retry-timeouts", action="store_true", help="Scan sites again whose start page timed out."
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    if args.summarize:
        summarize()
    elif args.review_sample:
        review_sample(args.review_sample)
    else:
        mode = "llm" if args.llm else "no-llm"
        if args.retry_timeouts:
            print(f"{forget_timeouts(mode)} timed-out sites will be scanned again.")
        asyncio.run(
            run(
                mode,
                max_pages=args.max_pages,
                fix=args.fix,
                limit=args.limit,
                daily_budget=args.daily_budget,
                page_timeout=args.page_timeout,
            )
        )


if __name__ == "__main__":
    main()
