# Benchmark

Built in Phase 5. Planned layout:

- `site/` - a local test website with deliberately seeded accessibility bugs.
  Every seeded bug is listed in `site/ground_truth.json` (page, selector, WCAG criterion, which detector should find it).
- `sites.txt` - 20-30 real public websites used for the comparison run.
- `results/` - raw JSON output of each run (AccessAgent vs. axe-core alone).

The evaluation method and results are written up in [`docs/EVALUATION.md`](../docs/EVALUATION.md).
