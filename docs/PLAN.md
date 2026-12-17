# AccessAgent - Project Plan

Each phase ends with a working, tested, committed state. Do not start a phase until the previous
phase's definition of done is fully ticked. Architecture and rules: see [`CLAUDE.md`](../CLAUDE.md).

---

## Phase 0 - Setup and planning

**Tasks**
- Check local tooling (Python, Node.js, Git, Docker).
- Create the project structure (`src/accessagent/{agents,crawler,llm,report,api}`, `tests/`, `benchmark/`, `docs/`).
- Write `CLAUDE.md` and this plan.
- Add `pyproject.toml`, `.gitignore`, `.env.example`, `LICENSE` (MIT), placeholder `README.md`.
- Create a virtual environment, install base dependencies, install Playwright Chromium.
- Initialise git, first commit.

**Definition of done**
- [x] Project structure exists and the package imports
- [x] `CLAUDE.md` and `docs/PLAN.md` written
- [x] `pyproject.toml`, `.gitignore`, `.env.example`, `LICENSE`, `README.md` present
- [x] `.venv` created, `pip install -e ".[dev]"` succeeds
- [x] Browser for Playwright: installed Microsoft Edge via `BROWSER_CHANNEL=msedge` (verified: Playwright + axe-core run in Edge 159)
- [ ] Optional: bundled Chromium (`python -m playwright install chromium`; download timed out on a slow connection; Docker/CI install it themselves)
- [x] `pytest` and `ruff check .` pass
- [x] First git commit made
- [ ] Docker Desktop installed (needed from Phase 7)

---

## Phase 1 - Crawler + axe-core audit (CLI, JSON output)

**Tasks**
- `config.py`: settings via `pydantic-settings` (limits, delays, `ALLOW_LOCALHOST`, `BROWSER_CHANNEL`, `HEADLESS`).
- `browser.py`: single helper that launches Playwright with the configured channel (Edge locally, bundled Chromium in Docker/CI), plus `RequestGuard` that checks every browser request and redirect hop.
- `crawler/url_safety.py`: SSRF guard (scheme check, DNS resolve, block private/loopback/link-local/reserved IPv4+IPv6, re-check after redirects); `ALLOW_LOCALHOST` allows loopback only.
- `crawler/robots.py`: robots.txt fetch + check (stdlib `urllib.robotparser`), user agent `AccessAgent`, Crawl-delay honoured (capped).
- `crawler/sitemap.py`: sitemap.xml / sitemap index / gzip discovery (from robots.txt or `/sitemap.xml`).
- `crawler/crawler.py`: async Playwright BFS crawler: same host only (`www.` ignored), URL normalisation (strip fragments, dedupe), links first then sitemap URLs, max pages, crawl delay, per-page timeout, total scan timeout, skip non-HTML.
- `agents/rule_auditor.py`: inject the bundled axe-core 4.14 (no download) and run WCAG 2.0/2.1/2.2 A+AA tags; map results to the `Issue` model.
- `models.py`: Pydantic models `Issue`, `Page`, `SkippedUrl`, `ScanResult`.
- `scanner.py`: orchestration (crawl -> axe -> full-page screenshot per page).
- `cli.py`: `python -m accessagent scan <url> --max-pages N --out results/scan.json` with a terminal summary.
- Tests with a local fixture site (`tests/fixtures/site`) served on 127.0.0.1: crawler, robots, sitemap, SSRF guard, axe mapping, limits, CLI.

**Definition of done**
- [x] `python -m accessagent scan https://example.com --max-pages 5 --out results/scan.json` produces valid JSON
- [x] Crawler stays on domain, respects robots.txt, max pages and delay
- [x] SSRF guard blocks `localhost`, `127.0.0.1`, `10.x`, `192.168.x`, `169.254.169.254`, `::1`, and DNS names resolving to them (also browser sub-requests and redirects)
- [x] axe violations mapped to WCAG criteria with severity
- [x] One failing page does not abort the scan (error recorded in result)
- [x] Full-page screenshot saved per page (for Phase 2)
- [x] Unit + browser tests pass; ruff clean
- [x] README "Usage" section updated

---

## Phase 2 - LLM provider layer + vision auditor + keyboard agent

**Tasks**
- `llm/base.py`: `LLMProvider` protocol (`generate(request) -> JSON text`, `model_for(kind)`), `LLMRequest` with Pydantic schema + images, error types.
- `llm/client.py`: `LLMClient` adds Pydantic validation (one repair retry), backoff on 429/5xx, per-scan call budget; `llm/cache.py` on-disk response cache.
- `llm/gemini.py` (default), `llm/groq.py`, `llm/ollama.py`; `llm/factory.py` picks by `LLM_PROVIDER`. Model names from settings only.
- Fake provider for tests; one optional `live` test (`pytest -m live`).
- `agents/vision_auditor.py`: full-page screenshot + extracted DOM snippets (images + alt, links/buttons + accessible name, headings outline, form fields + labels, text over background images); prompts per check; structured JSON output validated by Pydantic; mapped to WCAG criteria (1.1.1, 1.3.1, 1.4.3, 2.4.4, 2.4.6, 3.3.2, 4.1.2 ...).
- Vision input: element crops, downscaled + JPEG-compressed in the browser (canvas), batched per call; elements axe already flagged are skipped.
- `agents/keyboard_agent.py`: Tab / Shift+Tab / Escape only (Enter is not pressed: it would follow links and submit forms on real sites). Records focus order; detects keyboard traps (2.1.2), invisible focus (2.4.7), unreachable controls (2.1.1), missing skip link (2.4.1), positive tabindex (2.4.3), focus that navigates (3.2.1).
- CLI flags `--no-llm`, `--no-keyboard`; summary grouped by source.
- Fixture site: `gallery.html`, `keyboard.html`, `trap.html` with seeded bugs.

**Definition of done**
- [x] Switching `LLM_PROVIDER` between gemini/groq/ollama works without code changes (Gemini tested live; Groq and Ollama only with mocks so far)
- [x] No model name hardcoded in code (grep check)
- [x] Vision auditor finds seeded alt-text / link-text issues on a fixture page (fake provider in tests; also confirmed with real Gemini)
- [x] Keyboard agent detects a focus trap, a missing focus indicator and an unreachable control on fixture pages
- [x] All tests run offline using the fake provider
- [x] ruff clean, docs updated

---

## Phase 3 - LangGraph orchestration + fix agent + verifier

**Tasks**
- `agents/state.py`: typed graph state.
- `agents/graph.py`: LangGraph graph: crawl -> parallel audits (rule, vision, keyboard) -> fix -> verify -> report; error handling per node.
- `agents/fix_agent.py`: per issue, produce `fix_code` (HTML/CSS/ARIA patch), explanation and WCAG criterion; batch issues to save LLM calls.
- `agents/verifier.py`: apply the fix to the live DOM in Playwright (in our session only), re-run the relevant check (axe rule, vision check, or keyboard check); status `verified` / `failed` / `unverifiable`.
- `report/dedup.py`: merge the same problem reported by several agents (pulled forward from Phase 4).
- Rule-based fixes without the LLM wherever possible; the LLM only proposes plain-text values.
- CLI uses the graph end to end; `--fix` adds fix + verify; progress events for a live UI.

**Definition of done**
- [x] Full graph runs end to end from the CLI
- [x] Every fix has a WCAG criterion and a status; only re-tested passing fixes are `verified`
- [x] Graph node tests with fake provider; one integration test on a fixture site
- [x] Graph diagram (Mermaid) added to docs (`docs/ARCHITECTURE.md`)

---

## Phase 4 - Reporter + web UI + scan history

**Tasks**
- `report/dedup.py`: merge duplicates across agents (done in Phase 3); template issues share one fix.
- `report/scoring.py`: documented score (0-100) weighted by severity and page count.
- WCAG 2.2 AA criteria table: `accessagent/wcag.py` (number, name, level, Understanding URL).
- `report/html.py`: Jinja2 HTML report (summary, score, issues by criterion, fixes with verification status); the report itself must be accessible.
- `api/`: FastAPI app: `POST /api/scans`, `GET /api/scans/{id}` (status + result), `GET /api/scans` (history), `GET /api/scans/{id}/events` (SSE), `GET /api/scans/{id}/report.html|.json`; scans run in worker threads; SQLite storage.
- Evidence: a small JPEG crop of every issue's element, embedded in the standalone HTML report.
- Web UI: simple, clean, accessible form + progress + report view; no frontend build step.
- Rate limit scans per client; SSRF guard and limits enforced on the API.

**Definition of done**
- [x] JSON + HTML report generated for every scan
- [x] Score formula documented in docs (`docs/SCORING.md`)
- [x] Web UI can start a scan, show progress and show the report; history lists past scans
- [x] Web UI and HTML report pass AccessAgent's own audit with no serious issues
- [x] API tests (FastAPI TestClient), SQLite tests

---

## Phase 5 - Benchmark and evaluation

**Tasks**
- `benchmark/site/`: local multi-page test site with deliberately seeded bugs across all agent categories; `ground_truth.json` lists each bug.
- `benchmark/sites.txt`: 20-30 real public sites (varied: government, e-shop, university, news, Czech and international).
- `benchmark/evaluate.py` (+ `accessagent/evaluation.py`): runs axe-core only vs. full AccessAgent on the seeded site; stores raw results. `benchmark/real_sites.py`: real-site runner (aggregate-only reporting, daily LLM budget).
- Metrics: precision, recall, F1 on the seeded site; issues found per site, unique issues per tool, fix verification rate, runtime and LLM calls on real sites; manual check of a sample of LLM-reported issues for false positives.
- `docs/EVALUATION.md`: method, results tables/charts, limitations, threats to validity.

**Definition of done**
- [x] Seeded site with >= 30 documented bugs, ground truth in JSON (50 bugs, 8 pages)
- [x] Benchmark reproducible with one command (seeded site)
- [x] Precision/recall/F1 reported for axe-only vs AccessAgent (seeded site; full LLM run with gemini-3.5-flash-lite)
- [x] Real-site comparison over 20-30 sites (25 listed; 18 scanned without and 16 with the LLM; manual review of samples still open)
- [ ] `docs/EVALUATION.md` written with honest limitations (real sites added; open until the manual review samples are done)

---

## Phase 6 - Security hardening (before any public deployment)

The deployed app scans arbitrary websites and sends their content to an LLM, so hostile pages are
part of the threat model.

**Tasks**
- Prompt-injection defense: website content is always data, never instructions. Page text goes to
  the LLM only inside clearly delimited, JSON-encoded data blocks; system prompts say to ignore
  instructions inside them; model output is validated against a strict Pydantic schema (no free-form
  actions, no tool use); fix code from the LLM is never executed outside our own sandboxed browser
  session. Adversarial fixture pages ("ignore previous instructions...") with tests.
- HTML escaping of all scanned content (selectors, snippets, descriptions, fix code, page titles,
  URLs) in the HTML report and web UI: Jinja2 autoescape on, no `|safe` on scanned data, a strict
  Content-Security-Policy; tests with `<script>` payloads.
- Per-IP rate limiting on the API (scans per hour, concurrent scans), plus the existing
  server-side page, time and LLM-call limits.
- Dependency audit with `pip-audit`; fix or document every finding; run it in CI.
- Independent security review by a fresh Claude Code session (no shared context) against
  `docs/` and the code: SSRF, injection, XSS, DoS, secrets. Record findings and fixes.
- `SECURITY.md`: supported versions, how to report a vulnerability, threat model summary,
  known residual risks (e.g. DNS rebinding).

Also done: `docs/THREAT_MODEL.md`, SSRF hardening of every browser request (WebSockets, IPv6
embeddings, IP number forms), scanner browser sandbox (downloads, popups, WebRTC, caps).

**Definition of done**
- [x] Prompt-injection fixtures do not change agent behaviour or report content beyond the issue itself (axe/keyboard unaffected; vision can still be fooled: documented residual risk)
- [x] XSS payloads in scanned pages are rendered inert in report and UI (tests)
- [x] Rate limiting tested (plus per-IP queue limit and daily LLM budgets)
- [x] `pip-audit` clean or findings documented
- [x] Independent review done, findings fixed or documented (`docs/SECURITY_REVIEW.md`: 10 findings, all fixed with regression tests; limits documented)
- [x] `SECURITY.md` published

---

## Phase 7 - Docker, CI, GitHub Pages showcase, README

Hugging Face Docker Spaces now need a paid plan, so the public part is a free static showcase
on GitHub Pages; the scanner runs locally or self-hosted with Docker.

**Tasks**
- `Dockerfile` (slim + `playwright install --with-deps chromium`), non-root user, port 7860, health check; for self-hosting.
- `.dockerignore`, healthcheck endpoint.
- GitHub Actions: ruff, pytest (with Playwright Chromium), secret scan, pip-audit, Docker build and smoke test.
- Static showcase in `site/` (plain HTML/CSS, no build step): overview, example reports of our own test sites, benchmark charts, security summary; audited with AccessAgent itself.
- `.github/workflows/pages.yml` deploys `site/` to GitHub Pages.
- Demo video (MP4, under 2 minutes) and README GIF (under 5 MB), recorded with `scripts/record_demo.py` and `scripts/make_demo_gif.py`.
- Professional README: badges, what/why, Mermaid architecture diagram, demo GIF, quick start, evaluation summary, security notes, limitations, license.
- `docs/DEPLOY.md`: Pages setup, updating the showcase, self-hosting with Docker (proxy check).

**Definition of done**
- [x] Docker image builds and runs in CI (health check, private targets refused, non-root)
- [x] CI green on main
- [ ] Showcase live on GitHub Pages and passing AccessAgent's own audit
- [x] README complete with diagram and demo GIF

---

## Phase 8 (optional) - GitHub pull requests with fixes

**Tasks**
- Given a GitHub repository of the scanned site, map verified fixes to source files (best effort, static sites first).
- Create a branch and open a PR with the changes and a report summary, using the user's own token; dry-run mode by default.

**Definition of done**
- [ ] Dry run shows the planned diff
- [ ] PR created on a test repository with verified fixes only
- [ ] Token handled only via `.env`, never logged
