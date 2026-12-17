# AccessAgent

> A multi-agent AI auditor for **WCAG 2.2 level AA**. It finds accessibility problems that
> rule-based tools miss, writes a concrete fix for each one, and checks every fix in a real
> browser before calling it *verified*.

[![CI](https://github.com/xhamadi/accessagent/actions/workflows/ci.yml/badge.svg)](https://github.com/xhamadi/accessagent/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

<!-- TODO(live demo): replace this line with the Hugging Face Space link once it exists,
     e.g. https://huggingface.co/spaces/<hf-user>/accessagent (see docs/DEPLOY.md, step 5). -->
**Live demo:** _coming soon_

<!-- DEMO GIF PLACEHOLDER: record a scan from start to report (about 20 s), save it as
     docs/demo.gif, then replace this comment with:
     ![Demo: a scan from start to the finished report](docs/demo.gif) -->
> _Demo GIF coming soon._

---

## The problem

Since **28 June 2025** the **European Accessibility Act** requires many digital products and
services in the EU (online shops, banking, e-books, transport tickets and more) to be
accessible. In practice that means meeting **WCAG 2.2 AA**.

Automated checkers such as [axe-core](https://github.com/dequelabs/axe-core) are fast and
reliable, but they can only test what has a mechanical rule. They can tell that an image has
*no* alt text, not that `alt="DSC_0042.jpg"` is useless. They cannot tell whether "click here"
is a clear link, or whether a keyboard user can see where the focus is. Those gaps are left to
expensive manual audits. And when a tool does report a problem, it usually leaves the fix to
the developer.

## What AccessAgent does

1. **Crawls** a website (same site only, `robots.txt` respected, rate-limited).
2. **Audits** every page with three independent agents:
   - **Rule auditor:** axe-core, the industry-standard rule engine.
   - **Vision auditor:** a vision LLM looks at small crops of images, links, buttons, form
     fields and text over images, and judges what rules cannot: meaningless alt text, unclear
     link and button text, unreadable text over images, unclear labels.
   - **Keyboard agent:** uses only Tab, Shift+Tab and Escape, like a keyboard user, to find focus
     traps, invisible focus, unreachable controls and missing skip links.
3. **Fixes:** writes a concrete code change for every issue, citing the WCAG criterion it
   addresses. Rule-based where possible; otherwise the LLM proposes plain-text values and
   AccessAgent builds the patch itself, so model-written markup is never inserted.
4. **Verifies:** applies each fix to the page *in AccessAgent's own browser* and runs the
   relevant check again. Only fixes that pass are marked `verified`.
5. **Reports:** deduplicated, prioritised issues mapped to WCAG 2.2 criteria, a score before and
   after fixes, as an HTML report and JSON.

It runs as a command-line tool or as a small web app with live progress and scan history.

## Architecture

The agents are nodes in a [LangGraph](https://github.com/langchain-ai/langgraph) state graph that
share one typed state (scan configuration, pages, issues, fixes, verification results).

```mermaid
flowchart LR
    U([URL]) --> C[Crawler<br/>Playwright, robots.txt,<br/>SSRF guard]
    C --> A
    subgraph A [Per page]
        direction TB
        R[Rule auditor<br/>axe-core]
        V[Vision auditor<br/>vision LLM]
        K[Keyboard agent<br/>Tab / Shift+Tab / Esc]
    end
    A --> M[Merge and<br/>deduplicate]
    M --> F[Fix agent<br/>rules + LLM]
    F --> VR[Verifier<br/>re-test in browser]
    VR --> RP[Reporter<br/>score, WCAG mapping]
    RP --> O[(HTML + JSON report)]
    V -. JSON only, validated .-> L{{LLM provider<br/>Gemini / Groq / Ollama}}
    F -. plain-text values .-> L
```

| Part | Technology |
|------|------------|
| Orchestration | LangGraph |
| Browser | Playwright (Chromium) with a request guard on every request |
| Rules | axe-core |
| LLM | Google Gemini free tier by default; Groq or local Ollama through one provider interface |
| Web app | FastAPI, plain HTML/JS UI, SQLite history |
| Quality | pytest (300+ tests, real browser), ruff, GitHub Actions, pip-audit |

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Results

All numbers are from [docs/EVALUATION.md](docs/EVALUATION.md), which also lists the
limitations.

### Seeded test site (ground truth)

A test site with **50 known accessibility bugs**, some that axe-core is designed to catch and
some that need judgement or keyboard testing. The vision model is `gemini-3.5-flash-lite`.

| Tool | Bugs found | Recall | Precision | F1 |
|------|-----------:|-------:|----------:|---:|
| axe-core alone | 22 / 50 | 44% | 100% | 0.61 |
| AccessAgent without the LLM (axe + keyboard) | 31 / 50 | 62% | 97% | 0.76 |
| **AccessAgent (axe + keyboard + vision)** | **43 / 50** | **86%** | **98%** | **0.92** |

The vision auditor found 13 of the 14 bugs that need judgement; the keyboard agent found all 9
keyboard bugs. *Caveat:* the same person wrote the test site and the tool, so this overstates
performance on real websites.

### 25 real websites (aggregate only)

Government, e-commerce, news, education, NGO and open-source sites, Czech and international,
at most 3 pages each. Sites are never named; only aggregates are published.

| | axe-core alone | AccessAgent |
|---|---:|---:|
| Sites scanned | 16 of 25 | 16 of 25 |
| Issues per site (median) | 9.5 | 36 |
| Extra findings (vision 54, keyboard 270) | - | 324, on all 16 sites |
| Fixes verified in the browser | - | 311 of 361 (86%) |

9 sites were excluded: 4 disallow crawlers in `robots.txt`, 2 block bots, 3 did not load in
time. **Real sites have no ground truth**, so these numbers show that AccessAgent reports more,
not yet that the extra findings are correct; a manual review of a random sample is the next
step.

## Security

AccessAgent loads websites chosen by strangers in a real browser, so it treats every scanned
page and every LLM answer as hostile:

- **SSRF protection** on every request: the start URL, every link, robots.txt and sitemaps, and
  every request the browser makes (including redirects and WebSockets). Internal, private and
  cloud-metadata addresses are refused, including tricks like `http://2130706433/` or IPv4
  hidden in IPv6. WebRTC is removed from scanned pages.
- **Audit integrity:** AccessAgent's own scripts, axe-core included, run in an isolated
  JavaScript world, so a page cannot fake its own results.
- **Sandboxed browser:** no downloads, popups or permissions; streamed size limits; timeouts on
  every script and key press.
- **Prompt-injection-aware prompts:** page content reaches the LLM only as escaped data;
  model output is validated against strict schemas.
- **Abuse limits:** per-IP rate limits, scan-time budgets and a daily LLM budget.

An **independent review** found 10 problems in the first version, and a re-check found 3 more
in the fixes. Each was fixed in its own commit with a regression test that fails without the
fix; what cannot be fully fixed in code (DNS rebinding, cloaking, shared IP addresses) is
documented as a residual risk. See
[SECURITY.md](SECURITY.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) and
[docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).

## Run it locally

Requires Python 3.11+.

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m playwright install chromium   # or set BROWSER_CHANNEL=msedge to use Edge
cp .env.example .env                      # Windows: copy .env.example .env
```

Add a free Gemini API key to `.env` (`GEMINI_API_KEY=`, from
[Google AI Studio](https://aistudio.google.com/apikey)) to enable the vision auditor and LLM
fixes. Without a key, AccessAgent still runs axe-core and the keyboard agent.

```bash
# Command line: scan up to 5 pages, write fixes, and save JSON + HTML reports
python -m accessagent scan https://example.com --max-pages 5 --fix --out results/scan.json

# Web app at http://127.0.0.1:8000/
python -m accessagent serve

# Docker (the same image as the online demo)
docker build -t accessagent .
docker run -p 7860:7860 -e GEMINI_API_KEY=your-key accessagent
```

Try it on the built-in test site, which has known bugs:

```bash
python tests/fixtures/serve_site.py                                      # terminal 1
python -m accessagent scan http://127.0.0.1:8765/ --allow-localhost     # terminal 2
```

Run the tests (they never call a real LLM) and the linter:

```bash
python -m pytest
python -m ruff check .
```

All settings are documented in [.env.example](.env.example). Useful CLI options: `--no-llm`,
`--no-keyboard`, `--fix`, `--max-pages`, `--timeout`, `--browser-channel`.

## Limitations

- **The vision auditor can be wrong or fooled.** It is an LLM: it can miss problems, and a
  hostile page can try to mislead it. Its precision on real websites has not been measured yet.
- **The keyboard agent is heuristic.** "Focus not visible" means it saw no visual change on
  the focused element; some sites show focus in ways it does not detect. Its real-site findings
  have not been manually reviewed yet.
- **Not a full audit.** Many WCAG criteria need a human (captions, reading order, meaningful
  sequence, cognitive load). AccessAgent covers part of WCAG 2.2 AA and says so in its report.
- **The evaluation is small.** The seeded site was written by the same author as the tool, the
  real-site benchmark covers 16 sites and 43 pages, and the LLM results come from one model.
- **A site can treat the scanner differently** from human visitors (cloaking), like any
  automated checker.
- **Free-tier LLM limits** make scans slow (median about 5 minutes for 3 pages with the LLM).
- **Fixes are suggestions.** They are verified in AccessAgent's browser, never applied to a live
  site; a developer still has to review and apply them.

## Project documents

| Document | Contents |
|----------|----------|
| [docs/PLAN.md](docs/PLAN.md) | Phases and their definition of done |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Agents, state, data model |
| [docs/EVALUATION.md](docs/EVALUATION.md) | Benchmark method, results and threats to validity |
| [docs/SCORING.md](docs/SCORING.md) | How the score is computed |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Where scan time goes |
| [SECURITY.md](SECURITY.md) | Security design and how to report a vulnerability |
| [docs/DEPLOY.md](docs/DEPLOY.md) | Publishing to GitHub and Hugging Face Spaces |

## License

[MIT](LICENSE)
