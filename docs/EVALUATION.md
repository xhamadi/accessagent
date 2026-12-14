# Evaluation (first draft)

Status: the seeded-site part is done; the real-website part is still to do (Phase 5, with Hammad).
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

Setup: axe-core 4.14.1 with WCAG 2.0/2.1/2.2 A+AA tags, Microsoft Edge (Playwright), and the vision
model `gemini-3.8-flash` (free tier).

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

### With the vision LLM, run 2026-12-15 (partial: free-tier quota ran out)

The Gemini free-tier quota ran out after 12 calls (HTTP 429), so the vision auditor checked only
the first 2 of 8 pages (`index.html`, `catalog.html`). The other pages got axe + keyboard only.

| Tool | Issues reported | Matched a seeded bug | Precision | Bugs found | Recall | F1 |
|------|----------------:|---------------------:|----------:|-----------:|-------:|---:|
| axe-core only | 26 | 26 | 100% | 22/50 | 44% | 0.61 |
| AccessAgent (axe + keyboard + vision LLM) | 44 | 43 | 98% | 35/50 | 70% | 0.82 |

On the 2 pages the vision auditor did check, it found all 4 vision-only bugs there: a file-name alt
text, "click here", "read more", and a placeholder-only label. It reported nothing that did not
match a seeded bug. A complete LLM run over all 8 pages is still to do.

### What was missed

- **axe-designed bugs that axe did not flag (2):**
  - A `<button>` nested inside a link (b45): axe's `nested-interactive` rule only covers parents
    whose children are presentational, and links are not among them.
  - A `<video>` without captions (b50): axe needs a reachable media file to decide, and returns
    "needs review" instead of a violation.
- **Manual-only bugs (4):** none found, as expected.
- **Vision bugs on pages the LLM did not reach:** not tested in this run.

### The one false positive

The keyboard agent reported "focus not visible" on the map `<iframe>` (events page). That page has
no seeded bug there. Chromium draws no focus ring around a focused iframe, so this is arguably a
real but unseeded issue. It is counted as a false positive anyway.

## Bugs in AccessAgent found by the benchmark

The benchmark found a real bug in the keyboard agent. After an earlier fix (start Tab from the top
of the page, because single-page apps move focus to a heading on load), elements with a positive
`tabindex` were reported as unreachable. They come first in the Tab order, before the starting
point. The walk now wraps around once. Regression test: `tests/fixtures/site/tabindex.html`.

## Limitations and threats to validity

- **The same author wrote the site, the ground truth and the tool.** The seeded bugs are the kinds
  of problems the agents were designed for, so recall on this site overstates recall on real
  websites. That is why the real-site comparison below is needed.
- **Small sample:** 50 bugs on 8 pages. One bug changes recall by 2 percentage points.
- **The LLM run is partial** (2 of 8 pages, free-tier quota). LLM results also vary between
  models and runs; the response cache makes re-runs repeatable but does not remove that variance.
- **Matching is strict on criteria.** An issue on the right element with a different but
  defensible WCAG criterion counts as a false positive. Page-level matching is loose: any issue
  with the right criterion on that page counts.
- **Precision counts unseeded real issues as false positives.** This is pessimistic for AccessAgent.
- **Deduplication** merges findings for the same element and criterion. "axe-core only" is
  reconstructed from the merged result (`also_found_by`), not from a separate axe run.

## Still to do (with Hammad)

- [ ] Full LLM run over all 8 pages once the daily Gemini quota has reset.
- [ ] Real-site comparison over 20-30 public websites (`benchmark/sites.txt`): issues found per
      tool, unique issues, fix verification rate, runtime and LLM calls.
- [ ] Manual review of a sample of LLM-reported issues on real sites to estimate false positives.
