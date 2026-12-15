# Architecture

## Scan graph (LangGraph)

A scan is a LangGraph `StateGraph` (`src/accessagent/agents/graph.py`). The graph state holds only
plain data (pages, issues, fixes). Resources with a lifetime (browser, request guard, HTTP and LLM
clients, agents) live in a `ScanSession` (`src/accessagent/session.py`) that every node receives as
its runtime context.

```mermaid
graph TD
    start([start]) --> crawl_audit
    crawl_audit["crawl_audit<br/>crawler + axe, vision, keyboard per page"] --> merge
    merge["merge<br/>deduplicate across agents"] -. "--fix" .-> fix
    merge -. "no --fix" .-> report
    fix["fix<br/>rule-based or LLM fix per issue"] --> verify
    verify["verify<br/>apply fix in browser, re-test that issue"] --> report
    report["report<br/>ScanResult"] --> done([end])
```

| Node | What it does |
|------|--------------|
| `crawl_audit` | Crawls same-site pages (robots.txt, limits, SSRF guard). While each page is open, runs axe-core, takes a screenshot, runs the vision auditor and the keyboard agent, in that order. Audits run during the crawl visit so each page is downloaded once (slow connections, rate limits); they run one after another because the keyboard agent moves focus and may navigate. |
| `merge` | Groups issues by page, element and WCAG criterion. If several agents reported the same problem, the most severe report wins and the others are listed in `also_found_by`. |
| `fix` | Writes a fix per issue (`agents/fix_agent.py`). Deterministic rules first (`agents/fix_rules.py`: contrast colour, lang, labels, focus outline, tabindex, skip link, ...). Otherwise the vision LLM proposes values (alt text, link text, label text) for a short allow-list of attributes; AccessAgent builds and escapes the patch itself. Identical markup on several pages (templates) gets one fix. |
| `verify` | Loads each page once in our own browser session, applies all fixes to the DOM, and re-tests each issue with the agent that found it: axe (only that rule, only that element), the keyboard agent (walks the page again), or the vision model (one batched call). |
| `report` | Assembles the `ScanResult` (JSON). |

Every node sends progress events (`stage`, `page_done`, `fix_page`, `verify_page`, ...) through
`ScanSession.emit`; the CLI prints them and the web UI streams them.

## Fix statuses

| Status | Meaning |
|--------|---------|
| `verified` | The fix was applied to the live DOM and the re-test of that issue passed. |
| `failed` | The fix was applied but the problem is still detected. |
| `unverifiable` | The fix could not be applied or re-tested: the element was not found after reload, the change needs a script edit (keyboard traps), axe could not decide, or no LLM was available for a vision re-check. |

Fixes are only ever applied inside AccessAgent's own Playwright session, never to the website.

## Safety of LLM output

The LLM never writes HTML, CSS or JavaScript that gets executed. Fix proposals are limited to
plain-text values for `alt`, `aria-label`, `title`, `lang`, visible text and label text. Values are
stripped of control characters and length-limited; AccessAgent builds the DOM patch and escapes
everything it renders. Page content in prompts sits inside `<elements>` / `<issues>` JSON blocks
and the system prompts say it is untrusted data.

## Concurrency

Browser work is sequential (one page at a time, one agent at a time per page). LLM calls are not:
the vision auditor and the fix agent crop their elements while the page is open, then send the
LLM requests from background tasks, capped by `LLM_CONCURRENCY`. The crawl continues meanwhile,
and the graph waits for the remaining answers at the end of each stage. See
[PERFORMANCE.md](PERFORMANCE.md).
