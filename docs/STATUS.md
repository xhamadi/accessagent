# Status log

## GitHub Pages showcase instead of Hugging Face (2026-12-18)

Hugging Face Docker Spaces now need a paid plan, so the public part is a static showcase on
GitHub Pages (https://xhamadi.github.io/accessagent); the scanner runs locally or self-hosted
with Docker.
- `site/`: plain HTML/CSS, no build step, light and dark mode. Pages: overview (problem, what it
  does, SVG architecture diagram with a text description, demo video with a text description),
  example reports, benchmark (seeded and real-site aggregate numbers from `docs/EVALUATION.md`,
  bar charts with values written next to every bar plus data tables; chart colours checked for
  colour-blind separation and 3:1 contrast), security (design + independent review summary).
- Example reports: scans of our own test sites only (seeded benchmark site and fixture site,
  served on 127.0.0.1) with `gemini-3.5-flash-lite` and `--fix`. Seeded: 48 issues, 31 of 36
  fixes verified, score 52 -> 85. Fixture: 11 issues, 11 of 11 verified, 4 internal-address
  requests blocked. A first try with `gemini-3.8-flash` got 503/504 errors and the circuit
  breaker switched vision off, so it was redone with flash-lite (mostly cache hits).
- **Self-audit:** AccessAgent scanned the site (7 pages incl. both reports). Our pages had 0
  issues; the reports had 36 (vision): bare-URL link text and generic screenshot alt text,
  both from AccessAgent's own report template. **Fixed in the template** (regression tests in
  `test_report.py`): page links use the page title (URL shown next to it), and the screenshot
  alt names the element kind (from a fixed list) and the WCAG criterion, never page text (the
  XSS test caught a first version that put the issue title into the attribute). One sentence
  on the security page tripped the prompt-injection heuristic and was reworded. Final scan:
  0 issues, score 100. Not covered: the video file (the scanner's sandbox skips media).
- Demo: `scripts/record_demo.py` drives the web app with Playwright (CDP screencast) and
  encodes the MP4 in Edge with `MediaRecorder` (H.264), because ffmpeg is not installed and
  downloading it was not worth it. `site/media/demo.mp4`: 74 s, 1.7 MB.
  `scripts/make_demo_gif.py` (needs Pillow; run with the global Python, not a project
  dependency) makes `docs/demo.gif`: 23 s, 1.7 MB. Timing helper `scripts/demo_timeline.py`
  with tests.
- `.github/workflows/pages.yml` deploys `site/` (configure-pages v6, upload-pages-artifact v5,
  deploy-pages v5; tags checked).
- README: showcase link, demo GIF, "full scanner runs locally or with Docker"; re-check count
  corrected to 4. `docs/DEPLOY.md` rewritten: Pages setup, updating the showcase, self-hosting
  with Docker (with the proxy check); the Hugging Face YAML block is gone. Hugging Face wording
  removed from the Dockerfile, CI, `.env.example`, SECURITY.md, THREAT_MODEL.md, CLAUDE.md;
  PLAN.md Phase 7 rewritten. `.gitignore`: `site/reports/` is no longer ignored; `demo-frames/` is.
- Tests: 331 (2 live deselected): 330 passed in the full run; `test_real_scan_via_api` timed out
  once in axe under load (the demo and scans were running) and passed when rerun alone. Ruff
  clean, secret scan clean. Nothing pushed.
- Follow-up: the homepage card on real sites now says "findings" and notes that the extra
  findings are not yet manually verified (as the benchmark page does). Self-audit again 0 issues;
  full suite 331 passed (2 live deselected), ruff and secret scan clean. Pushed to main.
- Problem: Python's `http.server` (local preview) does not support range requests, so the
  browser shows a wrong video length there and cannot seek; GitHub Pages supports them.

## Real-site LLM benchmark written up (2026-12-17)

`real_sites.py --summarize`: 16 of 25 sites with the vision LLM (43 pages, 225 calls over two
days). Median issues per site: axe-core 9.5, AccessAgent 36. 324 extra findings (54 vision,
270 keyboard) on all 16 sites. Fixes: 311 of 361 verified (86%); LLM fixes 92%, rule-based 83%.
Median 283 s per site. Written up in `docs/EVALUATION.md` (aggregate only, no site names);
summary committed as `benchmark/results/real-summary-llm.json`. Not yet known: whether the
extra findings are correct; that needs the manual review below.

## Summary of the security review fixes (2026-12-17)

An independent session reviewed Phase 6 (`docs/SECURITY_REVIEW.md`): 2 High, 4 Medium, 3 Low,
1 Info. **All ten are fixed**, each in its own commit with a regression test that fails
without the fix; the table at the end of `SECURITY_REVIEW.md` maps finding -> fix -> commit.
1. **Gzip bomb sitemap** (High): could take the whole server down; decompressed size now capped.
2. **WebRTC TURN over TCP** (High): bypassed the SSRF guard; WebRTC is now removed from pages.
3. **Faked results**: a page could define its own `window.axe` and look clean. All our page
   scripts now run in an isolated JavaScript world.
4. **Size cap** applied after the full download; the guard now streams and stops at the cap.
5. **Page-chosen file names** (path traversal on Windows); IDs validated, paths checked.
6. **Hanging page** held the only worker ~11 min per scan; script timeouts, stage deadlines and
   a per-IP scan-time budget.
7. **DNS oracle** in API errors; fixed messages, refusals count against the rate limit.
8. **IPv6 /64** and configurable proxy hops for per-IP limits.
9. **Disk growth**: old scans deleted after 30 days, screenshot height capped, cache pruned.
10. `SECURITY.md` / `THREAT_MODEL.md` corrected; limits that remain are documented.

Tests: 313 passed (2 live deselected), ruff clean. Commits `d0aea76` .. `5ee13cb`, plus `2480a48`
documentation commit. Phase 6 is now complete in `docs/PLAN.md`.

**Real-site LLM benchmark:** day 2 ran in the background and finished: all 25 sites are done
(132 LLM calls on day 1, 93 on day 2). No day 3 is needed. Next: `real_sites.py --summarize`
and a write-up.

## Re-check fixes + Phase 7 preparation (2026-12-17)

**Re-check fixes** (one commit each, regression test failed before each fix, full suite
passed before each commit; 324 tests at the end, ruff clean):
- N1 `e218692`: the guard decodes gzip/deflate itself with the cap applied per step (594 MiB peak -> under 40 MiB).
- N2 `3c2e39e`: timeout on every key press; each verify page bounded by the stage deadline.
- N3 `b200cbc`: every screenshot limited to 30 megapixels (a wide page gave 186 Mpx).
- 8 `82638b2`: IPv6 limits per /56; DEBUG "Client address check" log for the deployment check.
- 7 `3520965`: one public message for every refused host.
- N4 `aad6605`: scan-time budget forgets clients that do not return.
- Docs `9ba585c`: SECURITY.md, THREAT_MODEL.md and the re-check Resolution table.
- Not fully fixed (documented): one client can still use ~half of the single worker; a /48 IPv6
  customer has 256 keys; the proxy check needs the real deployment.

**Phase 7 preparation** (nothing pushed, no accounts created): `Dockerfile` (python:3.11-slim,
bundled Chromium, user 1000, port 7860, health check), `.dockerignore`, `.github/workflows/ci.yml`
(ruff, secret scan, tests with Chromium, pip-audit, Docker build + smoke test), README rewritten
for admissions reviewers, `docs/DEPLOY.md`. **Not verified:** the Docker image was never built
(Docker is not installed) and the CI workflow has never run; both are first checked on GitHub.

## Needs Hammad (updated 2026-12-18)

- **Manual review of the real-site vision findings**: 40 of 54, in
  `benchmark\results\real\review-sample.csv` (git-ignored; it names sites). Mark each one
  correct / wrong; that gives the only precision estimate for real sites. Same for a sample of
  keyboard findings ("focus not visible").
- **GitHub Pages (once)**: Settings -> Pages -> Source: **GitHub Actions**, then push `main`;
  check https://xhamadi.github.io/accessagent. Then tick the Pages box in `docs/PLAN.md`.
- **GitHub About box**: website `https://xhamadi.github.io/accessagent` and topics (see
  `docs/DEPLOY.md`, section 1).
- **Self-hosting (optional)**: if the web app is ever hosted behind a proxy, do the proxy check
  in `docs/DEPLOY.md`, section 4, and add egress rules that block private ranges.
- **Repository security**: enable *Private vulnerability reporting* (Settings ->
  Security), which `SECURITY.md` points to.
- **New optional settings** in `.env.example` (defaults apply if you do nothing):
  `API_SCAN_SECONDS_PER_HOUR_PER_IP`, `API_KEEP_SCANS_DAYS`, `TRUSTED_PROXY_HOPS`, and from
  Phase 6 `API_LLM_CALLS_PER_DAY`, `API_LLM_CALLS_PER_DAY_PER_IP`, `API_MAX_QUEUED_PER_IP`,
  `MAX_REQUESTS_PER_SCAN`, `MAX_RESPONSE_MB`, `MAX_SCAN_MB`, `BROWSER_JS_HEAP_MB`.
- **Manual review** of a sample of keyboard findings on real sites (are the "focus not visible"
  findings real?).
- **Optional:** repeat the seeded LLM benchmark with `gemini-3.8-flash` when it is not
  overloaded, to compare models.
- **Groq and Ollama providers** are unit-tested with fakes only, not live.
- **Docker Desktop** is not installed; it is needed from Phase 7 (ask before installing).

## Summary of Phase 6, security hardening (2026-12-16)

**Finished:** all eight parts; each was tested and committed separately.
1. **Threat model**: `docs/THREAT_MODEL.md` (malicious site, abusive user, secrets, dependencies).
2. **Prompt injection**: page data only in escaped JSON blocks, comments stripped, pages that
   address the AI flagged in the report. Adversarial page + tests; live Gemini check passed.
3. **XSS**: end-to-end test through the real web API and a real browser (report, JSON, history,
   UI). No bug found; the test was proven to fail if escaping is removed.
4. **SSRF**, three real gaps fixed: **WebSockets bypassed the browser guard**; IPv6 literals
   hiding internal IPv4 (NAT64, 6to4, IPv4-compatible) and site-local IPv6 were allowed;
   IPv4 number tricks were refused only by luck of the Windows resolver. Non-http schemes are
   now blocked in the browser too.
5. **Browser sandbox**: no downloads, popups or WebRTC; permissions denied; caps on requests,
   response size and total download per scan; JS heap limit.
6. **Abuse**, three real gaps fixed: **one user could use up the whole Gemini quota** (now daily
   budgets for the app and per IP, persisted); spoofable `X-Forwarded-For`; one IP could fill
   the queue.
7. **pip-audit**: runtime dependencies clean; the venv's old `setuptools` upgraded.
8. **SECURITY.md** written and linked from the README.

Tests: 289 passed (2 live tests deselected), ruff clean. Commits: `8f171fd`, `e7b313f`,
`1670d7b`, `1ebecce`, `845edb0`, `13f394f` and the final part 7/8 commit.

**Real-site LLM benchmark, day 1** (ran in the background, untouched): stopped as planned at
132 of 150 calls, 16 of 25 sites processed. Continue tomorrow with the same command.

## Summary of day 2 (2026-12-15, daytime)

**Finished:** all four tasks.
1. **Speed:** your 232 s one-page scan was almost entirely waiting for an overloaded
   `gemini-3.8-flash` (503s and 504s after ~45 s), multiplied by retries. Browser work took ~5 s.
   Now: no retry after slow failures, shorter timeout, a circuit breaker, background LLM calls and
   one screenshot per page for all crops. The same overloaded case takes 50 s instead of 136 s.
   9 pages with a 5 s LLM: 90 s -> 50 s. Every result now has `timings`
   (`docs/PERFORMANCE.md`).
2. **Full LLM benchmark** with `gemini-3.5-flash-lite` (3.8-flash was overloaded all morning):
   AccessAgent found 43/50 seeded bugs (precision 98%, F1 0.92), axe-core alone 22/50. Vision:
   13/14 vision bugs, no false positives. Per-minute 429s were waited out.
3. **Link-fix prompt re-test** (Gemini, gallery page): the model now changes the visible text
   ("click here" -> "learn how we grow them"), and the fix passes browser verification.
   All 3 fixes on that page verified.
4. **Real-site runner** `benchmark/real_sites.py` and 25 proposed sites in `benchmark/sites.txt`
   (not run). LLM budget plan: day 1 a no-LLM run of all sites, then about 150 LLM calls per day
   for about 3 days; the runner keeps a daily ledger and resumes. Real-site results are reported
   in aggregate only (`docs/EVALUATION.md`).

Tests: 216 passed (1 live test deselected), ruff clean. Commits: `c079211`, `1804e93` and the
final Task 2/3 commit.

**Later the same day: real sites without the LLM.** 18 of 25 sites scanned (4 block crawlers
in robots.txt, 2 answer 403, 1 redirects to another host). Median issues per site: axe-core
8.5, AccessAgent 19.5; 271 extra keyboard findings, not yet reviewed by hand. 213 of 252
rule-based fixes verified (85%). Reported in aggregate in `docs/EVALUATION.md`.

## Summary of the night run (2026-12-14/15)

**Finished:** all four tasks.
1. Plan: new Phase 6 "Security hardening" before deployment (Docker/HF is now Phase 7).
2. Phase 3: LangGraph pipeline (crawl, audit, merge, fix, verify, report) with progress events;
   fix agent (rule-based first, LLM only for plain-text values); verifier re-tests each fix in
   the browser. CLI `--fix`.
3. Phase 4: score, standalone HTML report with screenshot crops, FastAPI web UI with live
   progress (SSE), SQLite history, JSON/HTML export, per-IP rate limit. The UI passes its own audit.
4. Phase 5 (local part): benchmark site with 50 seeded bugs, `benchmark/evaluate.py`, and a
   first draft of `docs/EVALUATION.md`. Without the LLM: axe-core alone found 22/50, AccessAgent
   31/50 (precision 97%). With a partial LLM run: 35/50.

Tests: 207 passed (1 live test deselected), ruff clean. Five commits: `4a80717`, `e6bd22b`,
`d7ecd77`, `558f1f6`, `e7d264b`.

**How to run** (PowerShell, project root):

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m accessagent serve                  # web UI on http://127.0.0.1:8000/
.\.venv\Scripts\python.exe -m accessagent scan https://example.com --fix -n 3
.\.venv\Scripts\python.exe benchmark\evaluate.py --no-llm        # benchmark, no Gemini calls
```

For the local test site: start `tests\fixtures\serve_site.py`, then run
`accessagent scan http://127.0.0.1:8765/ --allow-localhost --fix`. To scan local pages from the
web UI, use `accessagent serve --allow-localhost`.

## Log

### Task 1 - Security hardening phase added to the plan
- `docs/PLAN.md`: new Phase 6 "Security hardening" (prompt-injection defense, HTML escaping,
  per-IP rate limiting, pip-audit, independent review by a fresh session, SECURITY.md).
  Docker/HF/CI is now Phase 7, GitHub PRs Phase 8.
- Tests: 156 passed (docs-only change). ruff clean.

### Task 2 - Phase 3: LangGraph orchestration + fix agent + verifier
- Graph `crawl_audit -> merge -> fix -> verify -> report` (`agents/graph.py`), resources in
  `session.py`, progress events for a live UI. CLI `--fix`, summary shows verified/failed/unverifiable.
- Fix agent: rule-based fixes for contrast, lang, title, labels, target size, focus outline,
  tabindex, skip link (no LLM); LLM only proposes plain-text values (allow-listed attributes,
  text, label), which AccessAgent escapes and turns into a DOM patch.
- Verifier: one reload per page, apply fixes, re-test with axe (rule + element only), keyboard
  agent or vision model.
- Fixture site without LLM: 9 fixes, 8 verified, 1 unverifiable (keyboard trap needs a script change).
- One real Gemini run on gallery.html (3 calls): alt-text and text-contrast fixes verified; the
  link fix failed verification because the model only added aria-label and kept "click here"
  (the verifier caught it). Prompt now asks to change visible text; not re-run against Gemini.
- Tests: 184 passed, ruff clean.

### Task 3 - Phase 4: reporter, web UI, scan history
- Score 0-100 per page and site, plus "score with verified fixes" (`docs/SCORING.md`).
- Standalone HTML report (Jinja2, autoescape, only http(s) links, evidence crops of every issue
  embedded as data URIs, no scripts, strict CSP when served). CLI writes it next to the JSON.
- FastAPI app (`python -m accessagent serve`): start scan, SSE live progress, result, history
  (SQLite), HTML/JSON export, per-IP rate limit, queue limit, server-side page/time/LLM limits,
  URL safety check before a scan is accepted, security headers + CSP. Scans run in worker threads.
- Web UI (plain HTML/CSS/JS, no build step, all scanned text via textContent).
- Self-audit: home page with axe + vision + keyboard (3 Gemini calls) found 1 real issue (history
  links showed only the target URL) - fixed. Scan view, history view and report: 0 issues with
  axe + keyboard.
- Bug found by the self-audit and fixed with a regression test: the keyboard agent started Tab
  from wherever the page had put focus (SPAs focus the heading), so header links looked
  unreachable. It now starts from a sentinel at the top of the page.
- Tests: 202 passed, ruff clean.

### Task 4 - Phase 5 (local part): benchmark
- `benchmark/site/`: 8-page library site with 50 seeded bugs (23 axe, 14 vision, 9 keyboard,
  4 manual-only), `ground_truth.json`, elements marked with `data-gt`.
- `accessagent/evaluation.py` (matching, precision/recall/F1) + `benchmark/evaluate.py` (serves
  the site, one scan, scores axe-only vs AccessAgent, writes `benchmark/results/seeded-*.json`).
- No-LLM: axe-only 22/50 (P 100%, F1 0.61), AccessAgent 31/50 (P 97%, F1 0.76).
- LLM run: Gemini 429 after 12 calls, vision covered 2 of 8 pages; AccessAgent 35/50
  (P 98%, F1 0.82). Recorded as partial in `docs/EVALUATION.md` (see Needs Hammad).
- Bug found by the benchmark and fixed with a regression test: after the Task 3 keyboard fix,
  elements with positive tabindex looked unreachable; the walk now wraps around once.
- `docs/EVALUATION.md` first draft: method, tables, misses, limitations.
- Tests: 207 passed, ruff clean.

### Day 2, Task 1 - Speed (2026-12-15)
- Added per-step timings to every result (`timings`) and a "Time:" line to the CLI summary.
- Cause of the 232 s one-page scan: the vision model (`gemini-3.8-flash`) was overloaded
  (503, or 504 after ~45 s) and every failure was retried 3 times with a 90 s timeout. Browser
  work for the page took ~5 s. Details and tables in `docs/PERFORMANCE.md`.
- Fixes: no retry after slow failures, timeout 45 s, retries 2, circuit breaker after 2 failed
  vision batches, optional `GEMINI_FALLBACK_VISION_MODEL`, vision and fix LLM calls in
  background tasks (capped by `LLM_CONCURRENCY`), one full-page screenshot for all crops, 429
  per-minute limits waited out (before: vision switched off), daily quota detected and stops the LLM.
- Results: real Gemini example.com 136 s (old retry policy, same day) -> 50 s (worst case is now
  one timeout); fixture site 9 pages with a simulated 5 s LLM 90 s -> 50 s, browser only
  17.6 s -> 15.8 s, same findings and verified fixes.
- One unexplained crash (browser "target closed") in 1 of 17 profiling runs, right after a run of
  the old version; not reproduced in 15 further runs.
- Tests: 213 passed, ruff clean.

### Day 2, Task 4 - Real-website benchmark runner (not run)
- `benchmark/sites.txt`: 25 proposed sites (government 5, e-commerce 4, news 4, education 5,
  NGO 4, open source 3; Czech and international). Needs Hammad's OK before running.
- `benchmark/real_sites.py`: one scan per site and mode (`--no-llm` / `--llm`), axe-only vs
  AccessAgent from the same scan, optional `--fix`, resumable, daily LLM-call ledger
  (`--daily-budget`, default 150), `--summarize` (aggregate only, no URLs) and `--review-sample`
  (CSV for a manual false-positive check). Per-site files stay local and git-ignored.
- LLM budget plan and reporting rule (aggregate only, no naming) in `docs/EVALUATION.md`.
- Tests: aggregation has no URLs, failed sites are skipped, sites.txt is valid (7 evaluation tests).

### Day 2, Task 2 - Full LLM benchmark
- `gemini-3.8-flash` (default vision model) was overloaded: 503 within 2 s or 504 after ~45 s,
  all morning. Tested image requests: `gemini-3.7-flash` daily quota used up,
  `gemini-3.5-flash` 40 s for a text prompt, `gemini-3.5-flash-lite` and
  `gemini-3.1-flash-lite` correct in ~2 s. Chose `gemini-3.5-flash-lite`; it is now the
  `GEMINI_FALLBACK_VISION_MODEL` in `.env.example`. The benchmark ran with
  `GEMINI_VISION_MODEL=gemini-3.5-flash-lite` for that process only, so one model answered everything.
- Result: 43/50 bugs, precision 98%, F1 0.92 (axe-only 22/50, F1 0.61). 36 calls, 0 errors,
  148 s. `docs/EVALUATION.md` updated (model recorded, last night's partial run explained).

### Day 2, Task 3 - Link-fix prompt re-test
- `accessagent scan http://127.0.0.1:8765/gallery.html --fix --no-keyboard -n 1` with
  `gemini-3.5-flash-lite`: 3 fixes, 3 verified. The link fix changed the visible text
  ("click here" -> "learn how we grow them"), as the improved prompt asks (WCAG 2.5.3).
  Last night the old prompt kept "click here" and the fix failed verification.
- Caveat: the verifier's vision re-check uses the same model that wrote the fix.

### Real websites, run without the LLM
- `real_sites.py --no-llm --fix` on all 25 sites, then `--retry-timeouts --page-timeout 90` for 6
  sites that timed out on the slow connection. 18 of 25 gave results; aggregate numbers in
  `docs/EVALUATION.md`, summary in `benchmark/results/real-summary-no-llm.json`.
- Found and fixed while running:
  - Off-screen focus (a skip link or menu link that stays outside the viewport) now has its own
    rule, `keyboard-focus-offscreen`, and a fix that shows the element while focused. Before,
    it got an outline fix that could never pass. Regression test with `offscreen.html`.
  - A start page that redirected to another host left no record; now it is an `off_site` skip.
  - Sites with no pages now record why (robots.txt, timeout, HTTP error, redirect).
  - New runner options `--page-timeout` and `--retry-timeouts`.
- Off-screen fixes still fail for links in collapsed dropdown menus (the menu must open on
  focus); the verifier reports them as failed, which is correct.
- Tests: 219 passed (1 live deselected), ruff clean.

### Phase 6, part 1 - Threat model
- `docs/THREAT_MODEL.md`: assets, trust boundaries, and attacks in four groups (malicious website,
  abusive web user, leaked secrets, vulnerable dependencies), each with its control and status.
- Gaps found while writing it, fixed in later parts: WebSockets and non-http schemes bypass the
  browser request guard; WebRTC; no daily LLM budget for web users; `X-Forwarded-For` used the
  client-supplied entry; no limits on requests, response size, popups or downloads.
- Docs only. Tests: unit tests (no browser) pass, ruff clean.

### Phase 6, part 2 - Prompt injection
- New `agents/untrusted.py`: `data_block` (JSON with `<`, `>`, `&` escaped, so page text cannot
  close the block), `strip_comments`, and `find_injection` (text addressed to an AI).
- Vision and fix prompts: the page title, language and heading outline moved into a `<page>` data
  block (before, they were written into the prompt as plain text); HTML comments are no longer sent.
- Each page is checked for injection-like text (visible, hidden, comments, alt/aria/title); if
  found, the page and the result get a warning, shown in the HTML report under "Notes".
- Adversarial fixture `tests/fixtures/site/injection.html`: hidden and 1 px text, injected alt
  text, aria-label, heading, comments and a title that tries to close the data block.
- Tests (`tests/test_prompt_injection.py`): prompts keep page text inside data blocks; a sensible
  model still finds the bugs; a worst-case model that obeys the page cannot hide axe findings
  (vision findings can be lost: documented residual risk); fixes stay inside the allow-list.
- Live check with Gemini (`gemini-3.5-flash-lite`, `-m live`): passed. The model still reported the
  file-name alt text and "click here" links, and its fixes contain none of the injected phrases.
- Tests: 235 passed (2 live deselected), ruff clean.

### Phase 6, part 3 - XSS
- Fixture `tests/fixtures/site/xss.html`: script tags and event handlers in the title, heading, alt
  text, link text, a `javascript:` link, an attribute and the page URL.
- `tests/test_xss.py` runs a real scan through the web API on a real port (uvicorn), then checks:
  the HTML report (escaped, no scripts allowed by its CSP), the JSON export and history (JSON,
  `nosniff`, export as attachment), and the web UI scan view, history and report in a real
  browser: no payload became an element, no CSP violation, payload shown as text. A wrapper
  runner also puts payloads into every field the UI shows (titles, descriptions, fix notes,
  progress events), because the LLM can write those.
- Mutation check: with `innerHTML` in the UI, or with Jinja autoescape off, the test fails.
  No escaping bug was found; the existing controls held.
- Tests: XSS tests pass, ruff clean (full suite runs after part 4).

### Phase 6, part 4 - SSRF
- **Fixed: WebSockets bypassed the browser request guard.** `RequestGuard` now also routes
  WebSockets (`route_web_socket`) and closes blocked ones before they connect.
- **Fixed: IPv6 literals that reach IPv4 internals were allowed**: NAT64 (`64:ff9b::a00:1`),
  6to4 (`2002:a00:1::`), IPv4-compatible (`::127.0.0.1`) and site-local (`fec0::1`). Embedded
  IPv4 addresses are now unwrapped and checked; reserved/unspecified IPv6 is refused.
- IPv4 number tricks (`2130706433`, `0x7f.1`, `0177.0.0.1`, `127.1`) are now decoded like a
  browser decodes them, without DNS. Before, they were refused only because the Windows resolver
  failed on them; on Linux the resolver would have decoded them (and the result was then checked).
- The guard blocks every non-http scheme except `data:`, `blob:`, `about:` (it used to let them
  through to the browser), and URLs with surrounding whitespace are refused.
- Tests: `test_url_safety.py` (+34 cases, written first; 23 failed before the fix) and
  `test_ssrf_browser.py`: a page that requests internal addresses through img, iframe, CSS,
  fetch (also with a hex IP), WebSocket, sendBeacon, EventSource, a Worker and a redirect; all
  must appear in `blocked_requests`. A second test checks that no frame loads a `file:` URL.
- Tests: 274 passed (2 live deselected), ruff clean.

### Phase 6, part 5 - Scanner browser sandbox
- Per-scan caps in `RequestGuard` (new settings in `.env.example`): `MAX_REQUESTS_PER_SCAN=3000`,
  `MAX_RESPONSE_MB=15`, `MAX_SCAN_MB=200`. Audio/video requests are skipped (large, not needed).
- Downloads cancelled (`accept_downloads=False`, attachment responses aborted); popup windows
  closed; permissions denied; JS heap per page capped (`BROWSER_JS_HEAP_MB=512`).
- WebRTC: `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`. Without it a page got UDP
  ICE candidates (checked by temporarily removing the flag: the test failed).
- Permission prompts were already denied by Playwright's default; `--deny-permission-prompts` is
  a second layer (the test passes either way, noted honestly).
- What the caps stopped appears in the scan notes ("Browser sandbox: 3 popup windows closed").
- Not covered here: total memory of the browser process; that is a container limit (Phase 7).
- Tests: `test_browser_sandbox.py` (hostile page `sandbox.html`, popups, permissions, WebRTC).
  278 passed (2 live deselected), ruff clean.

### Phase 6, part 6 - Abuse limits
- Checked: per-IP hourly limit, global queue and concurrency limit, server-side page/time caps,
  `API_ALLOW_LLM` all work (existing and new tests).
- **Fixed: one user could use up the whole Gemini quota** (10 scans/hour x 60 calls). New daily
  LLM budgets: `API_LLM_CALLS_PER_DAY=500` for the web app and `API_LLM_CALLS_PER_DAY_PER_IP=100`.
  Scans reserve calls up front, unused calls are returned, usage persists in SQLite (IPs are
  stored only as a hash). When a budget is used up, the scan runs without the vision AI and the
  scan page says so. `/api/config` shows `llm_calls_left_today`.
- **Fixed: spoofable `X-Forwarded-For`.** With `TRUST_PROXY_HEADERS=true` the first entry, which
  the client writes, was used; now the last entry (added by the proxy) is used.
- **Fixed: one IP could fill the shared queue.** New `API_MAX_QUEUED_PER_IP=2`.
- The rate limiter now forgets idle clients (memory could grow with many IPs).
- Tests: `tests/test_api_abuse.py` (10 tests). 289 passed (2 live deselected), ruff clean.

### Phase 6, part 7 - Dependency audit
- Installed `pip-audit` 2.10.1 (added to the `dev` extras). Runtime dependencies: no known
  vulnerabilities. Only finding: the venv's `setuptools` 65.5.0 (5 advisories; a packaging tool
  that AccessAgent does not use at runtime; the build backend is hatchling). Upgraded to 84.2.1;
  the audit is now clean. Not covered by pip-audit: axe-core JavaScript and the browser.

### Phase 6, part 8 - SECURITY.md
- `SECURITY.md`: supported versions, private reporting through GitHub, scope, security design
  table, residual risks (DNS rebinding, vision prompt injection, browser zero-days, public
  history, IP-based limits). Linked from the README ("Security" section). PLAN.md Phase 6
  checklist updated; only the independent review is still open.
- Tests: 289 passed (2 live deselected), ruff clean.

### Security review fixes (2026-12-17)
- Findings 1-9 fixed in `d0aea76`, `f07ea09`, `ba3ba21`, `eaa2eb4`, `f91bbc5`, `91bc803`,
  `dcc11b5`, `e2a5306`, `5ee13cb`; finding 10 (docs) in `2480a48`. Full suite and
  ruff before each commit; test count 291 -> 313.
- Problems: two flaky browser tests under CPU load. The sandbox test was made deterministic
  (its fetch loop now starts after `load`); the vision test passed on re-run. The finding 6
  commit happened after a session interruption; its exact code had passed the full suite
  (302 passed) just before.
- Behaviour changes worth knowing: page scripts run in an isolated world (CDP, Chromium/Edge
  only, which is all we support); the guard downloads responses with httpx (HTTP/1.1, gzip and
  deflate) instead of `route.fetch`; `window.open` returns `null` in scanned pages.
