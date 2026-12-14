# AccessAgent

> Multi-agent AI accessibility auditor for WCAG 2.2 AA - finds what rule-based tools miss, writes fixes, and verifies them in a real browser.

**Status: early development (Phase 0 - setup).** See [docs/PLAN.md](docs/PLAN.md) for the roadmap.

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
copy .env.example .env   # then add your API key
# Browser: BROWSER_CHANNEL=msedge uses the Edge already installed on Windows.
# To use Playwright's bundled Chromium instead, set BROWSER_CHANNEL= and run:
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
```

## License

[MIT](LICENSE)
