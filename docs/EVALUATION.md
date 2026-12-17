# Evaluation (first draft)

Status: the seeded-site part is done; on real websites the run without the LLM is done, the LLM run is still to do (Phase 5, with Hammad).
Raw results: `benchmark/results/seeded-no-llm.json`, `benchmark/results/seeded-llm.json`.

## Question

Does AccessAgent find accessibility problems that a rule-based tool (axe-core) alone misses, and
does it do so without adding many false alarms?

## Method

### Seeded test site

`benchmark/site/` is a small static website ("Riverside Public Library", 8 linked pages) with
**50 deliberately seeded WCAG 2.2 A/AA bugs**, listed in `benchmark/site/ground_truth.json`.
Each bug records its page, WCAG criteria, and the detector we designed it for:

| Designed for | Bugs | Examples |
|--------------|-----:|----------|
| axe-core rules | 23 | missing alt, missing labels, low contrast, iframe without title, `user-scalable=no` |
| vision LLM | 14 | alt text "IMG_2041.jpg" or "image", "click here" links, placeholder-only label, text over an image, non-descriptive heading |
| keyboard agent | 9 | removed focus outline, keyboard trap, `tabindex=-1` button, custom `role=button` span, no skip link |
| manual only | 4 | colour-only information, auto-moving carousel, inconsistent navigation order |

The "manual only" bugs are included on purpose: no agent of AccessAgent is designed to find them,
so they show what automated testing still misses.

Every element with a seeded bug carries `data-gt="<bug id>"`. These attributes are not used by
any agent.

### Matching

A reported issue counts as a true positive for a bug when all three hold:

1. it is on the bug's page;
2. its CSS selector points at the marked element or an element inside it (page-level bugs such as
   a missing `lang` or `<title>` match on the page);
3. it has one of the bug's WCAG criteria, or a rule id listed for the bug.

Each issue can match one bug. Issues that match no bug count as false positives, even when they
are real problems that were not seeded.

- **Precision** = matched issues / reported issues
- **Recall** = seeded bugs found / 50
- **F1** = harmonic mean of the two

### Configurations

- **axe-core only**: the axe-core findings of the same run. This includes axe findings that
  deduplication merged into another agent's finding (`also_found_by`).
- **AccessAgent**: all agents together, after deduplication.

Both configurations come from one scan, so they see exactly the same pages.

Setup: axe-core 4.14.1 with WCAG 2.0/2.1/2.2 A+AA tags and Microsoft Edge (Playwright). The scan
covers 9 pages: the 8 linked pages plus the map page embedded in an iframe.

**Vision model:** the LLM results below come from **`gemini-3.5-flash-lite`** (Gemini API free
tier). The default vision model, `gemini-3.8-flash`, was overloaded all morning on 2026-12-15
(HTTP 503, or 504 after about 45 s), even for a 32 px test image. `gemini-3.7-flash` had no free
daily quota left, and `gemini-3.5-flash` took 40 s for a short text prompt. `gemini-3.5-flash-lite`
read a test image correctly in about 2 s. The run set `GEMINI_VISION_MODEL=gemini-3.5-flash-lite`
for that process only, so every vision answer comes from one model. `gemini-3.5-flash-lite` is
now the suggested `GEMINI_FALLBACK_VISION_MODEL` in `.env.example`. Results with
`gemini-3.8-flash` may differ.

Run it with one command:

```powershell
.\.venv\Scripts\python.exe benchmark\evaluate.py --no-llm   # axe + keyboard
.\.venv\Scripts\python.exe benchmark\evaluate.py            # + vision LLM (uses Gemini quota)
```

## Results (seeded site, 8 pages)

### Without the LLM (axe + keyboard agent), run 2026-12-15

| Tool | Issues reported | Matched a seeded bug | Precision | Bugs found | Recall | F1 |
|------|----------------:|---------------------:|----------:|-----------:|-------:|---:|
| axe-core only | 26 | 26 | 100% | 22/50 | 44% | 0.61 |
| AccessAgent (axe + keyboard) | 38 | 37 | 97% | 31/50 | 62% | 0.76 |

| Tool | axe bugs | vision bugs | keyboard bugs | manual bugs |
|------|---:|---:|---:|---:|
| axe-core only | 21/23 | 1/14 | 0/9 | 0/4 |
| AccessAgent (axe + keyboard) | 21/23 | 1/14 | 9/9 | 0/4 |

### With the vision LLM (`gemini-3.5-flash-lite`), run 2026-12-15

All 9 pages were checked by the vision auditor: 36 LLM calls, 1 answer from the cache, no failed
calls. Gemini's per-minute rate limit (HTTP 429) was hit several times; AccessAgent waited and
retried as advised by the API. The scan took 148 s.

| Tool | Issues reported | Matched a seeded bug | Precision | Bugs found | Recall | F1 |
|------|----------------:|---------------------:|----------:|-----------:|-------:|---:|
| axe-core only | 26 | 26 | 100% | 22/50 | 44% | 0.61 |
| AccessAgent (axe + keyboard + vision LLM) | 52 | 51 | 98% | 43/50 | 86% | 0.92 |

| Tool | axe bugs | vision bugs | keyboard bugs | manual bugs |
|------|---:|---:|---:|---:|
| axe-core only | 21/23 | 1/14 | 0/9 | 0/4 |
| AccessAgent (axe + keyboard + vision LLM) | 21/23 | 13/14 | 9/9 | 0/4 |

The vision auditor found 13 of the 14 vision bugs and reported nothing that did not match a seeded
bug. It missed b15 (the heading "Section" that does not describe its content).

An earlier LLM run on 2026-12-15 (night, `gemini-3.8-flash`) stopped after 12 calls and reached
only 2 pages: AccessAgent then switched the vision auditor off at the first HTTP 429. In
hindsight, that 429 was most likely the per-minute limit, not the daily quota. AccessAgent now
waits out per-minute limits and stops only for a used-up daily quota (see `docs/PERFORMANCE.md`).
That partial run found 35/50 (precision 98%, F1 0.82).

### What was missed

- **axe-designed bugs that axe did not flag (2):**
  - A `<button>` nested inside a link (b45): axe's `nested-interactive` rule only covers parents
    whose children are presentational, and links are not among them.
  - A `<video>` without captions (b50): axe needs a reachable media file to decide, and returns
    "needs review" instead of a violation.
- **Manual-only bugs (4):** none found, as expected.
- **Vision bugs (1 of 14):** b15, a heading "Section" whose text does not describe its content.

### The one false positive

The keyboard agent reported "focus not visible" on the map `<iframe>` (events page). That page has
no seeded bug there. Chromium draws no focus ring around a focused iframe, so this is arguably a
real but unseeded issue. It is counted as a false positive anyway.

## Fix agent spot check (LLM fixes)

On 2026-12-15 the fixture page `tests/fixtures/site/gallery.html` was scanned with `--fix` and
`gemini-3.5-flash-lite`: 3 fixes, all verified in the browser.
- text over an image: rule-based backdrop CSS
- alt text "image123.jpg" -> "An apple tree in an orchard"
- link "click here" -> "learn how we grow them"

With the earlier prompt, the model only added an `aria-label` and kept the visible text "click
here", and the verifier marked that fix failed. The prompt now asks for a change of the visible
text (WCAG 2.5.3, label in name). This is one page, and the vision re-check uses the same model
that wrote the fix, so it is a spot check, not an evaluation of fix quality.

## Bugs in AccessAgent found by the benchmark

The benchmark found a real bug in the keyboard agent. After an earlier fix (start Tab from the top
of the page, because single-page apps move focus to a heading on load), elements with a positive
`tabindex` were reported as unreachable. They come first in the Tab order, before the starting
point. The walk now wraps around once. Regression test: `tests/fixtures/site/tabindex.html`.

## Real websites

### Sites

`benchmark/sites.txt` lists 25 public websites in six categories: government (5),
e-commerce (4), news (4), education (5), NGOs (4) and open-source projects (3). Czech and
international sites are mixed.

**Reporting rule: results from real sites are reported only in aggregate**, overall and per
category. No site is named in tables or text. Per-site raw files stay local
(`benchmark/results/real/`, git-ignored). Only the aggregate summaries
(`benchmark/results/real-summary-*.json`, no URLs) are committed.

### Procedure

`benchmark/real_sites.py` scans every site once per mode, with at most 3 pages per site. It
respects robots.txt and the crawl delay, and has a 600 s time limit per site. "axe-core only" and
"AccessAgent" are compared on the same scan, as on the seeded site.

| Measure | How |
|---------|-----|
| issues per site | median and total, axe-core only vs AccessAgent |
| extra findings | issues found only by the vision or keyboard agent; sites with at least one |
| fix verification rate | verified / (verified + failed), with `--fix` |
| cost | median seconds per site, LLM calls |
| false positives | manual review of a random sample of vision findings (`--review-sample 40`) |

On real sites there is no ground truth, so recall cannot be measured. Precision is estimated only
from the manual review sample.

### Results without the LLM (axe + keyboard), run 2026-12-15

Command: `real_sites.py --no-llm --fix`, then `--retry-timeouts --page-timeout 90` for the six
sites whose start page did not load within 30 s on a slow home connection (about 17 KB/s).
Summary: `benchmark/results/real-summary-no-llm.json`.

**Coverage.** 18 of 25 sites gave results (45 pages). 7 were excluded:
- robots.txt disallows crawling: 4. AccessAgent respects robots.txt, so these are not scanned.
- start page answered HTTP 403 (bot protection): 2.
- start page redirected to another host: 1. AccessAgent stays on the start site. The crawler did
  not record this reason at the time; it does now (`off_site` skip).

| | axe-core only | AccessAgent (axe + keyboard) |
|---|---:|---:|
| issues, median per site | 8.5 | 19.5 |
| issues, total | 566 | 837 |

- **Extra findings:** 271 issues came only from the keyboard agent, on 16 of 18 sites. By type:
  focus not visible 208, focused element off screen 17, unreachable control 23, missing or broken
  skip link 16, positive tabindex 6, focus trap 1. **These are not confirmed.** There is no ground
  truth on real sites and no manual review of the keyboard findings yet. "Focus not visible" means
  the agent saw no change in outline, border, shadow or colour on the focused element or its
  parent; some sites may show focus in a way the agent does not detect.
- **Fixes:** 252 rule-based fixes, 213 verified, 38 failed, 1 could not be checked (verification
  rate 85%). All failures were focus fixes: an added outline does not help an element that is off
  screen when focused. Most of these off-screen elements were links inside collapsed dropdown
  menus. The real fix is to open the menu when focus enters it, which a per-element CSS patch
  cannot do, so the verifier correctly marks these fixes failed.
- **Time:** median 138 s per site for up to 3 pages, on a slow connection. No LLM calls.

By category (only categories with at least 3 scanned sites; e-commerce had 1 of 4):

| Category | Sites scanned | Median issues, axe only | Median issues, AccessAgent | Sites with keyboard-only findings |
|---|---:|---:|---:|---:|
| government | 3 of 5 | 0 | 5 | 3 |
| news | 3 of 4 | 8 | 20 | 2 |
| education | 4 of 5 | 25 | 46.5 | 4 |
| NGO | 4 of 4 | 5 | 28.5 | 3 |
| open source | 3 of 3 | 34 | 82 | 3 |

**Caveat on code versions.** 13 of the 18 sites were scanned before the keyboard agent reported "off
screen" as its own rule (`keyboard-focus-offscreen`); there these cases count under "focus not
visible" and got an outline fix. Issue totals are the same either way. The LLM run will rescan all
sites with one version.

### Results with the vision LLM (`gemini-3.5-flash-lite`), run 2026-12-16/17

Command: `real_sites.py --llm --fix --daily-budget 150 --page-timeout 90`, with
`GEMINI_VISION_MODEL=gemini-3.5-flash-lite` (the model of the seeded benchmark), spread over two
days by the budget ledger: 132 calls on day 1, 93 on day 2, **225 in total** (3 cache hits).
Summary: `benchmark/results/real-summary-llm.json`. All sites were scanned again; nothing was
reused from the no-LLM run.

**Coverage.** 16 of 25 sites gave results (43 pages). Excluded: robots.txt 4, HTTP 403 (bot
protection) 2, start page did not load within 90 s 3. Two more sites than in the no-LLM run
timed out; that run had an extra `--retry-timeouts` pass, this one did not (it would cost LLM
calls). So the two runs cover overlapping but not identical sets of sites, and their totals
should not be compared directly.

| | axe-core only | AccessAgent (axe + keyboard + vision) |
|---|---:|---:|
| issues, median per site | 9.5 | 36 |
| issues, total | 782 | 1106 |

- **Extra findings:** 324 issues came only from the vision or keyboard agent, on all 16 sites.
  - **Vision: 54** (about 1 per page): unhelpful alt text 31 (1.1.1), unclear button labels
    10 (2.4.6), unclear link purpose 8 (2.4.4), unclear form labels 3 (3.3.2), low contrast of
    text over images 2 (1.4.3). The filter in front of the LLM is strict on purpose: elements
    axe-core already reports are not sent, and only suspicious candidates are.
  - **Keyboard: 270**: focus not visible 181, unreachable control 37, focus off screen 30, skip
    link 16, positive tabindex 6. Same caveat as above: not yet manually confirmed.
- **Fixes:** 364 fixes, **311 verified, 50 failed, 3 not checkable (verification rate 86%)**.
  By method: LLM-written fixes 110 of 119 verified (92%); rule-based fixes 201 of 242 (83%).
  As in the no-LLM run, most rule-based failures are focus fixes for links in collapsed menus.
  On one site the per-scan cap of 30 LLM calls was reached, and the remaining issues got no fix.
- **Reliability:** 6 failed LLM calls in total; on one site vision stopped after two failures
  in a row (the circuit breaker), and the scan continued without it. No daily quota was hit.
- **Time:** median 283 s per site for up to 3 pages (no-LLM: 138 s), mostly waiting for the
  model under the free tier's per-minute limit, on a slow connection.

By category (only categories with at least 3 scanned sites):

| Category | Sites scanned | Median issues, axe only | Median issues, AccessAgent | LLM calls |
|---|---:|---:|---:|---:|
| government | 3 of 5 | 0 | 4 | 27 |
| education | 4 of 5 | 37.5 | 85.5 | 55 |
| NGO | 3 of 4 | 1 | 48 | 38 |
| open source | 3 of 3 | 23 | 61 | 40 |

News (2 of 4 sites) and e-commerce (1 of 4) are left out of the table: too few sites. Their
calls (44 and 21) make up the rest of the 225.

**What this does and does not show.** AccessAgent reports clearly more than axe-core on every
scanned site, and most of its fixes survive a re-test in the browser. It does **not** yet show
that the extra findings are correct: on real sites there is no ground truth. The precision of
the vision findings will come from the manual review of 40 of the 54 (a random sample, seed 7,
in the git-ignored `benchmark/results/real/review-sample.csv`); the keyboard findings need a
review sample too. Until then, the seeded-site precision (98%) is the only measured precision,
and it is optimistic (same author for site and tool).

**Code version.** The LLM run used the code from before the independent security review's
fixes (scans started before those commits). Those fixes change how scripts are run and
limited, not the audit rules.

### LLM budget plan (Gemini free tier)

Free-tier limits are per model and change over time. The plan therefore does not depend on exact
numbers: the runner counts calls per day in a ledger and stops before `--daily-budget`.
AccessAgent waits out 429 per-minute limits and stops cleanly when the daily quota is used up.
Sites already scanned are skipped, so every run continues where the last one stopped.

Cost per site with 3 pages: about 3 vision calls per page plus 1-3 fix calls per page plus
re-checks, capped at 30 calls per site. That is at most about 750 calls for 25 sites (expected
300-450, because many elements are filtered out before the LLM).

| Day | Run | LLM calls |
|-----|-----|----------:|
| 1 | `--no-llm --fix` on all 25 sites (axe + keyboard, rule-based fixes) | 0 |
| 1 | `--llm --daily-budget 150` (about 5-8 sites) | up to 150 |
| 2 | `--llm --daily-budget 150` (continues) | up to 150 |
| 3 | `--llm --daily-budget 150` (continues, usually finishes) | up to 150 |
| 3-4 | `--summarize`, `--review-sample 40`, manual review | 0 |

A budget of 150 per day leaves room for development and the web demo on the same key. If the
model's free daily limit turns out to be higher, raise `--daily-budget` and finish in fewer days.
To reduce cost further, use `--max-pages 2`, or `--fix` only in the no-LLM run.

## Limitations and threats to validity

- **The same author wrote the site, the ground truth and the tool.** The seeded bugs are the kinds
  of problems the agents were designed for, so recall on this site overstates recall on real
  websites. That is why the real-site comparison below is needed.
- **Small sample:** 50 bugs on 8 pages. One bug changes recall by 2 percentage points.
- **One model, one run.** The LLM results come from `gemini-3.5-flash-lite`, because the default
  vision model was overloaded. Results vary between models and runs; the response cache makes
  re-runs repeatable but does not remove that variance.
- **Matching is strict on criteria.** An issue on the right element with a different but
  defensible WCAG criterion counts as a false positive. Page-level matching is loose: any issue
  with the right criterion on that page counts.
- **Precision counts unseeded real issues as false positives.** This is pessimistic for AccessAgent.
- **Deduplication** merges findings for the same element and criterion. "axe-core only" is
  reconstructed from the merged result (`also_found_by`), not from a separate axe run.

## Still to do (with Hammad)

- [x] Full LLM run over all pages (done 2026-12-15 with `gemini-3.5-flash-lite`).
- [ ] Optional: repeat the LLM run with `gemini-3.8-flash` when it is not overloaded, to compare models.
- [x] Real-site run without the LLM (2026-12-15, 18 of 25 sites).
- [x] Real-site LLM run (2026-12-16/17, 16 of 25 sites, 225 LLM calls). Reported in aggregate only.
- [ ] Manual review of a sample of keyboard findings on real sites (focus not visible).
- [ ] Manual review of a sample of LLM-reported issues on real sites to estimate false positives.
