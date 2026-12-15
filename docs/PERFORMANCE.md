# Performance

Every scan result has `timings`: the seconds spent in each step, summed over all pages. The CLI
prints the main steps in its summary ("Time:"). LLM steps overlap browser work, so their seconds
can add up to more than the wall-clock time.

| Key | Meaning |
|-----|---------|
| `browser_start` | launch the browser, create the context, install the URL guard |
| `page_load` | page loads by the crawler (sum of `load_time_ms`) |
| `axe`, `screenshot`, `keyboard`, `evidence` | browser steps per page |
| `vision_prepare` | find vision candidates and crop them (browser) |
| `vision_llm` | vision LLM calls (background, overlaps the steps above) |
| `vision_wait_after_crawl` | waiting for the last vision answers after the crawl |
| `stage.crawl_audit`, `stage.fix`, `stage.verify` | wall-clock time of each graph stage |
| `llm_wait`, `llm_backoff` | time waiting for LLM answers / sleeping before retries |

## Why a one-page scan took 232 seconds (2026-12-15)

Hammad's scan of example.com from the web UI used all three agents and took 232 s. Its result
showed 4 Gemini calls and one failed vision batch. Profiling the same scan:

| Step | Seconds |
|------|--------:|
| browser start | 1.3 |
| page load | 3.2 |
| axe + screenshot + keyboard | 0.4 |
| vision: waiting for Gemini | 20.0 |
| vision: sleeping between retries | 15.8 |
| **total** | **43** |

Almost all of the time was spent waiting for the vision model (`gemini-3.8-flash`). The model was
overloaded: it answered with HTTP 503 or, worse, with 504 after about 45 s. AccessAgent retried
every failure 3 times with a 90 s timeout per attempt, so one element could cost up to
4 × 90 s plus backoff. On the same day a repeat of the scan took 136 s (three 504s of about
43 s each). The browser work for the page took about 5 s.

## Changes

1. **No retry after slow failures.** A retry only starts if the failed attempts so far took less
   than 75 % of the timeout. Quick 503s are still retried (up to 2 times); a 504 after 43 s is not.
2. **Shorter timeout:** `LLM_TIMEOUT_SECONDS` 90 → 45, `LLM_MAX_RETRIES` 3 → 2.
3. **Circuit breaker:** after `VISION_MAX_FAILED_BATCHES` (2) failed batches in a row, the vision
   auditor stops for the rest of the scan instead of making every page wait.
4. **Optional fallback model:** `GEMINI_FALLBACK_VISION_MODEL` is asked once when the vision model
   fails quickly with 503/504.
5. **LLM calls in the background.** The vision auditor crops its elements while the page is
   open, then asks the LLM in a background task. The keyboard agent and the next pages run
   meanwhile. The fix agent does the same per page. Template duplicates wait for the first fix,
   so this does not cost extra calls. `LLM_CONCURRENCY` (2) caps calls running at the same time.
6. **One screenshot per page for crops.** Vision, fix and evidence crops are cut from one
   full-page screenshot in a single canvas call, instead of one screenshot per element.
7. **Rate limits are waited out.** A 429 per-minute rate limit is retried after the advised delay
   (`LLM_RATE_LIMIT_RETRIES`, 6). Before, any 429 switched the vision auditor off. A used-up daily
   quota (`...PerDay...` quota id) stops the LLM immediately, because waiting minutes does not help.

## Results

Real Gemini, example.com, `--fix`, cache off, vision model overloaded at the time:

| Version | Wall time | What happened |
|---------|----------:|---------------|
| web UI scan before the changes | 232 s | Hammad's run |
| CLI before the changes | 43 s | four quick 503s plus retries |
| same day, old retry policy | 136 s | three 504s after ~43 s each |
| after the changes | **50 s** | one 504 after 44 s, no retry; worst case is about one timeout |

When the model answers normally, a one-page scan takes a few seconds plus the LLM answer time.

Fixture site, 9 pages, `--fix`, fake LLM with a fixed delay (same findings and fixes in every
run: 14 issues, 13 fixes verified):

| LLM delay per call | Before | After |
|-------------------:|-------:|------:|
| 0 s (browser work only) | 17.6 s | 15.8 s |
| 5 s (a typical vision call) | 90.3 s | 50.4 s |

The old version records no per-step timings. Within the new version, making the fix agent's LLM
calls background tasks took its stage from 16 s to 10 s (5 s delay).

## Not changed

- Pages are still crawled one after another. Parallel pages would be faster but put more load on
  the scanned site; the crawl delay is there on purpose.
- The browser steps of one page stay sequential: the keyboard agent moves focus, and screenshots
  need a stable page.
