# Status log

Short log of unattended work sessions. Newest entries at the bottom.

## Needs Hammad

(nothing yet)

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
