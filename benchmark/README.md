# Benchmark

- `site/` - a local test website (8 pages) with 50 deliberately seeded accessibility bugs.
  Every bug is listed in `site/ground_truth.json` (page, WCAG criteria, designed detector) and
  its element is marked with `data-gt="<bug id>"`.
- `evaluate.py` - serves the site on 127.0.0.1, scans it once and scores "axe-core only" vs
  "AccessAgent" (precision, recall, F1). Writes `results/seeded-<mode>.json`.
- `results/` - raw results; the seeded-site results are committed.
- Real-site comparison (`sites.txt`): still to do.

```powershell
.\.venv\Scripts\python.exe benchmark\evaluate.py --no-llm   # axe + keyboard
.\.venv\Scripts\python.exe benchmark\evaluate.py            # + vision LLM (uses Gemini quota)
```

Method and results: [`docs/EVALUATION.md`](../docs/EVALUATION.md).
