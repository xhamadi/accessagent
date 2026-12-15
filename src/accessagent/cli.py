"""Command-line interface: ``python -m accessagent scan <url>``."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from accessagent import __version__
from accessagent.browser import BrowserLaunchError
from accessagent.config import Settings
from accessagent.crawler.url_safety import UnsafeUrlError
from accessagent.models import ScanResult, Severity
from accessagent.report.html import save_report
from accessagent.scanner import run_scan, save_result

app = typer.Typer(
    name="accessagent",
    help="AccessAgent - multi-agent WCAG 2.2 AA accessibility auditor.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()

SEVERITY_STYLE = {
    Severity.CRITICAL: "bold red",
    Severity.SERIOUS: "red",
    Severity.MODERATE: "yellow",
    Severity.MINOR: "cyan",
}


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"accessagent {__version__}")
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version."),
    ] = None,
) -> None:
    """AccessAgent command-line interface."""


@app.command()
def scan(
    url: Annotated[str, typer.Argument(help="Start URL, e.g. https://example.com")],
    max_pages: Annotated[
        int | None, typer.Option("--max-pages", "-n", min=1, help="Maximum pages to scan.")
    ] = None,
    out: Annotated[
        Path, typer.Option("--out", "-o", help="Where to write the JSON result.")
    ] = Path("results/scan.json"),
    timeout: Annotated[
        float | None, typer.Option("--timeout", min=1, help="Time limit for the whole scan (s).")
    ] = None,
    delay: Annotated[
        float | None, typer.Option("--delay", min=0, help="Delay between page loads (s).")
    ] = None,
    browser_channel: Annotated[
        str | None,
        typer.Option("--browser-channel", help='Browser channel, e.g. "msedge". Default: .env'),
    ] = None,
    allow_localhost: Annotated[
        bool,
        typer.Option("--allow-localhost", help="Allow scanning localhost (local testing only)."),
    ] = False,
    screenshots: Annotated[
        bool, typer.Option("--screenshots/--no-screenshots", help="Save full-page screenshots.")
    ] = True,
    no_llm: Annotated[
        bool,
        typer.Option(
            "--no-llm", help="Skip the vision auditor (no LLM calls): axe + keyboard only."
        ),
    ] = False,
    no_keyboard: Annotated[
        bool, typer.Option("--no-keyboard", help="Skip the keyboard agent.")
    ] = False,
    fix: Annotated[
        bool,
        typer.Option("--fix", help="Write a code fix per issue and verify it in the browser."),
    ] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show debug logs.")] = False,
) -> None:
    """Crawl a website and audit every page for WCAG 2.2 A + AA.

    Agents: axe-core rules, a vision LLM (semantic issues) and a keyboard-only walk.
    """
    settings = Settings()
    overrides: dict[str, object] = {"save_screenshots": screenshots}
    if timeout is not None:
        overrides["scan_timeout_seconds"] = timeout
    if delay is not None:
        overrides["crawl_delay_seconds"] = delay
    if browser_channel is not None:
        overrides["browser_channel"] = browser_channel or None
    if allow_localhost:
        overrides["allow_localhost"] = True
    if no_llm:
        overrides["llm_enabled"] = False
    if no_keyboard:
        overrides["keyboard_enabled"] = False
    if max_pages is not None and max_pages > settings.max_pages_per_scan:
        overrides["max_pages_per_scan"] = max_pages
    settings = settings.model_copy(update=overrides)
    _configure_logging("DEBUG" if verbose else settings.log_level)

    out = out.resolve()
    screenshot_dir = out.parent / "screenshots"
    console.print(
        f"Scanning [bold]{url}[/] (max {max_pages or settings.max_pages_per_scan} pages)..."
    )
    try:
        result = asyncio.run(
            run_scan(
                url,
                settings,
                max_pages=max_pages,
                screenshot_dir=screenshot_dir,
                screenshot_base=out.parent,
                fix=fix,
                on_event=_print_progress,
            )
        )
    except UnsafeUrlError as exc:
        console.print(f"[bold red]Refusing to scan:[/] {exc}")
        raise typer.Exit(code=2) from exc
    except BrowserLaunchError as exc:
        console.print(f"[bold red]Browser error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    save_result(result, out)
    report_path = out.with_suffix(".html")
    save_report(result, report_path, evidence_base=out.parent)
    print_summary(result)
    console.print(f"\nFull result: [bold]{out}[/]")
    console.print(f"HTML report: [bold]{report_path}[/]")
    if any(p.screenshot_path for p in result.pages):
        console.print(f"Screenshots: [bold]{screenshot_dir / result.scan_id}[/]")


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Interface to listen on.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 8000,
    allow_localhost: Annotated[
        bool,
        typer.Option("--allow-localhost", help="Allow scanning localhost (local testing only)."),
    ] = False,
) -> None:
    """Start the web UI and API (FastAPI + Uvicorn)."""
    import uvicorn

    from accessagent.api.app import create_app

    settings = Settings()
    if allow_localhost:
        settings = settings.model_copy(update={"allow_localhost": True})
    _configure_logging(settings.log_level)
    console.print(f"AccessAgent web UI: [bold]http://{host}:{port}/[/]")
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning")


TIME_LABELS = {
    "page_load": "page loads",
    "axe": "axe",
    "vision_llm": "vision LLM",
    "keyboard": "keyboard",
    "stage.fix": "fix",
    "stage.verify": "verify",
}


def _time_line(timings: dict[str, float]) -> str:
    """The main steps of ``ScanResult.timings`` in one line (LLM steps overlap browser work)."""
    parts = [f"{label} {timings[key]:.0f}s" for key, label in TIME_LABELS.items() if key in timings]
    return ", ".join(parts)


def print_summary(result: ScanResult) -> None:
    """Print a short, readable overview of a scan."""
    ok_pages = [p for p in result.pages if p.error is None]
    failed = len(result.pages) - len(ok_pages)
    console.print()
    console.rule("[bold]AccessAgent scan summary")
    console.print(f"Target:   {result.target_url}")
    console.print(
        f"Pages:    {len(ok_pages)} scanned"
        + (f", {failed} failed" if failed else "")
        + f"  (stopped: {result.stop_reason.replace('_', ' ')}, {result.duration_seconds:.1f}s)"
    )
    if result.skipped:
        reasons = Counter(s.reason for s in result.skipped)
        detail = ", ".join(f"{n} {r.replace('_', ' ')}" for r, n in reasons.most_common())
        console.print(f"Skipped:  {detail}")
    if result.blocked_requests:
        console.print(f"Blocked:  {len(result.blocked_requests)} unsafe browser requests")

    counts = result.issues_by_severity()
    severity_line = "  ".join(f"[{SEVERITY_STYLE[s]}]{s.value}: {n}[/]" for s, n in counts.items())
    console.print(f"Issues:   {len(result.issues)} total   {severity_line}")
    if result.score is not None:
        after = (
            f"  (with verified fixes: {result.score_after_fixes:.0f})"
            if result.score_after_fixes is not None
            else ""
        )
        console.print(f"Score:    {result.score:.0f}/100{after}")
    console.print(f"Agents:   {', '.join(result.agents) or '-'}")
    if result.timings:
        console.print(
            f"Time:     {result.duration_seconds:.0f}s total   {_time_line(result.timings)}"
        )
    if result.llm is not None:
        _print_llm_usage(result)

    for page in result.pages:
        if page.error:
            console.print(f"[red]  ! {page.url}: {page.error}[/]")
        for note in page.agent_errors:
            console.print(f"[yellow]  ~ {page.url}: {note}[/]")

    if result.duplicates_merged:
        console.print(f"Merged:   {result.duplicates_merged} duplicates reported by several agents")
    for note in result.notes:
        console.print(f"[yellow]  ~ {note}[/]")
    if "fix" in result.agents:
        _print_fix_summary(result)

    if not result.issues:
        return
    _print_source_table(result)
    groups: dict[str, list] = {}
    for issue in result.issues:
        groups.setdefault(issue.rule_id, []).append(issue)
    top = sorted(groups.values(), key=lambda g: (g[0].severity.rank, -len(g)))[:5]

    table = Table(title="Top 5 issues", title_justify="left", show_lines=False)
    table.add_column("Severity")
    table.add_column("Source")
    table.add_column("WCAG")
    table.add_column("Rule")
    table.add_column("Problem")
    table.add_column("Elements", justify="right")
    table.add_column("Pages", justify="right")
    for group in top:
        first = group[0]
        table.add_row(
            f"[{SEVERITY_STYLE[first.severity]}]{first.severity.value}[/]",
            first.source,
            ", ".join(first.wcag_criteria) or "-",
            first.rule_id,
            first.title,
            str(len(group)),
            str(len({i.page_url for i in group})),
        )
    console.print(table)


STAGE_LABELS = {
    "crawl_audit": "Crawling and auditing pages",
    "merge": "Merging duplicates",
    "fix": "Writing fixes",
    "verify": "Verifying fixes in the browser",
    "report": "Building the report",
}


def _print_progress(event: dict) -> None:
    """Short live progress lines for the terminal."""
    kind = event.get("type")
    if kind == "stage" and event.get("stage") in STAGE_LABELS:
        console.print(f"[bold]> {STAGE_LABELS[event['stage']]}[/]")
    elif kind == "page_done":
        console.print(f"  page {event['index']}: {event['url']}  ({event['issues']} issues)")
    elif kind in {"fix_page", "verify_page"}:
        console.print(f"  {event['index']}/{event['total']}: {event['url']}")


def _print_fix_summary(result: ScanResult) -> None:
    counts = result.fix_counts()
    total = len(result.fixes)
    by_method = Counter(f.method for f in result.fixes)
    console.print(
        f"Fixes:    {total} written ({by_method.get('rule', 0)} rule-based, "
        f"{by_method.get('llm', 0)} by LLM)   [green]verified: {counts['verified']}[/]  "
        f"[red]failed: {counts['failed']}[/]  unverifiable: {counts['unverifiable']}"
    )


def _print_llm_usage(result: ScanResult) -> None:
    llm = result.llm
    if llm is None:
        return
    if llm.calls or llm.cache_hits or llm.disabled_reason is None:
        line = (
            f"LLM:      {llm.provider} {llm.vision_model or ''}  "
            f"{llm.calls}/{llm.max_calls} calls, {llm.cache_hits} from cache"
        )
        if llm.budget_exhausted:
            line += "  [yellow](call limit reached)[/]"
        console.print(line)
    if llm.disabled_reason:
        console.print(f"[yellow]Vision auditor off: {llm.disabled_reason}[/]")


def _print_source_table(result: ScanResult) -> None:
    """Issues grouped by the agent that found them, split by severity."""
    table = Table(title="Issues by source", title_justify="left")
    table.add_column("Source")
    for severity in Severity:
        table.add_column(severity.value, justify="right", style=SEVERITY_STYLE[severity])
    table.add_column("Total", justify="right")
    for source in ("axe", "vision", "keyboard"):
        if source not in result.agents:
            continue
        counts = result.issues_by_severity(source)
        table.add_row(source, *(str(counts.get(s, 0)) for s in Severity), str(sum(counts.values())))
    console.print(table)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(message)s",
        handlers=[RichHandler(console=console, show_path=False, show_time=False)],
        force=True,
    )
    for noisy in ("httpx", "httpcore", "asyncio", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
