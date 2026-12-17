# AccessAgent

> Multi-agent AI accessibility auditor for WCAG 2.2 AA - finds what rule-based tools miss, writes fixes, and verifies them in a real browser.

**Status: Phase 4 done - CLI and web UI: crawl, audit (axe, vision LLM, keyboard), fix and verify in a browser, score, HTML/JSON report, scan history.** See [docs/PLAN.md](docs/PLAN.md) for the roadmap.

## What it will do

AccessAgent crawls a website and audits it with a team of agents orchestrated by LangGraph:

- **Rule auditor** - axe-core checks on every page
- **Vision auditor** - a vision LLM reviews screenshots for semantic issues (meaningless alt text, unclear link text, poor contrast over images, heading structure, form labels)
- **Keyboard agent** - navigates with the keyboard only to find focus traps, invisible focus and unreachable controls
- **Fix agent + verifier** - proposes code fixes and re-tests each one in a live browser; only passing fixes are marked *verified*
- **Reporter** - deduplicated, prioritised JSON + HTML report mapped to WCAG 2.2 criteria

Motivation: the European Accessibility Act has required WCAG-based accessibility for many digital products and services in the EU since June 2025.

## Development setup

Requires Python 3.11+.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
copy .env.example .env   # then add your API key (.env is git-ignored)
git config core.hooksPath .githooks   # pre-commit secret scan: blocks API keys and .env files
# Browser: BROWSER_CHANNEL=msedge uses the Edge already installed on Windows.
# To use Playwright's bundled Chromium instead, set BROWSER_CHANNEL= and run:
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
```

## Usage

```powershell
.\.venv\Scripts\python.exe -m accessagent scan https://example.com --max-pages 5 --out results/scan.json
```

The scan crawls same-site pages (links and `sitemap.xml`), respects `robots.txt` and waits
`CRAWL_DELAY_SECONDS` between page loads. Every page is checked by three agents:

| Source | What it checks |
|--------|----------------|
| `axe` | axe-core rules (WCAG 2.0/2.1/2.2 A + AA) |
| `vision` | A vision LLM reviews small crops of images, links, buttons, form fields, headings and text over images: meaningless alt text, unclear link/button text, unreadable text over images, unclear labels. Elements axe already flagged are skipped. Needs `GEMINI_API_KEY` (or another provider) in `.env`. |
| `keyboard` | Tab / Shift+Tab / Escape only: keyboard traps, invisible focus, unreachable controls, missing skip link, positive tabindex. |

With `--fix`, every issue gets a concrete fix (rule-based where possible, otherwise proposed by
the LLM), which is applied to the page in AccessAgent's own browser and re-tested: fixes are
`verified`, `failed` or `unverifiable`. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

LLM use is capped by `LLM_MAX_CALLS_PER_SCAN`, retried with backoff on rate limits and cached in
`.cache/llm`, so re-scanning unchanged pages costs no quota. The scan saves a full-page screenshot
of each page (and the crops behind vision findings) under `results/screenshots/<scan-id>/`,
writes the full result as JSON and prints a summary (issues by source and severity, top 5 issues).

| Option | Meaning |
|--------|---------|
| `--max-pages, -n` | Maximum pages to visit (default `MAX_PAGES_PER_SCAN`) |
| `--out, -o` | JSON output path (default `results/scan.json`) |
| `--timeout` | Time limit for the whole scan in seconds |
| `--delay` | Delay between page loads in seconds |
| `--browser-channel` | e.g. `msedge`; default from `BROWSER_CHANNEL` (empty = bundled Chromium) |
| `--allow-localhost` | Allow loopback targets - local testing only |
| `--no-screenshots` | Skip screenshots |
| `--no-llm` | Skip the vision auditor (no LLM calls): axe + keyboard only |
| `--no-keyboard` | Skip the keyboard agent |
| `--fix` | Write a before/after code fix per issue and verify each one in the browser |

Localhost, private and internal addresses are refused (SSRF protection), including redirects and
sub-resources the page tries to load. Try it on the built-in test site, which has known bugs:

```powershell
.\.venv\Scripts\python.exe tests\fixtures\serve_site.py      # terminal 1
.\.venv\Scripts\python.exe -m accessagent scan http://127.0.0.1:8765/ --allow-localhost   # terminal 2
```

### Web UI

```powershell
.\.venv\Scripts\python.exe -m accessagent serve            # http://127.0.0.1:8000/
```

Start a scan, follow its progress live, open the report and browse past scans. The API
(`/api/docs`) enforces the URL safety check and the page, time and LLM limits server-side, and
rate-limits scans per client (`API_SCANS_PER_HOUR_PER_IP`). Every scan writes `result.json` and a
standalone `report.html` (screenshots of each problem embedded) under `DATA_DIR`. The CLI writes
the HTML report next to the JSON file. The score is explained in [docs/SCORING.md](docs/SCORING.md); scan speed and
the `timings` in every result in [docs/PERFORMANCE.md](docs/PERFORMANCE.md).

Tests never call a real LLM. One optional live test checks the configured provider:
`.\.venv\Scripts\python.exe -m pytest -m live`.

## Security

AccessAgent treats every scanned website and every LLM answer as untrusted: SSRF protection on
every browser request, a sandboxed scanner browser, audit scripts isolated from the page,
prompt-injection-aware prompts, escaped output, and rate limits with daily LLM and scan-time
budgets. How to report a vulnerability and the security design are in [SECURITY.md](SECURITY.md);
the full analysis is in [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), and an independent review
with its fixes is in [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).

## License

[MIT](LICENSE)
