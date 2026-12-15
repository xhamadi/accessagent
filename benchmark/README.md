# Benchmark

- `site/` - a local test website (8 pages) with 50 deliberately seeded accessibility bugs.
  Every bug is listed in `site/ground_truth.json` (page, WCAG criteria, designed detector) and
  its element is marked with `data-gt="<bug id>"`.
- `evaluate.py` - serves the site on 127.0.0.1, scans it once and scores "axe-core only" vs
  "AccessAgent" (precision, recall, F1). Writes `results/seeded-<mode>.json`.
- `results/` - raw results; the seeded-site results are committed.
- `sites.txt` - 25 public websites in six categories (proposed; not scanned yet).
- `real_sites.py` - scans each site in `sites.txt` (axe-only vs AccessAgent on the same scan),
  resumable, with a daily LLM-call ledger. Per-site files stay local in `results/real/`;
  only aggregate summaries (`results/real-summary-*.json`, no URLs) are committed.
  Results from real sites are reported in aggregate only.

```powershell
.\.venv\Scripts\python.exe benchmark\evaluate.py --no-llm   # axe + keyboard
.\.venv\Scripts\python.exe benchmark\evaluate.py            # + vision LLM (uses Gemini quota)
```

Method and results: [`docs/EVALUATION.md`](../docs/EVALUATION.md).
