# Score

AccessAgent reports a score from 0 to 100 (`src/accessagent/report/scoring.py`).

1. Every successfully scanned page starts at 100.
2. Each issue on the page subtracts points by severity:

   | Severity | Points |
   |----------|--------|
   | critical | 15 |
   | serious  | 8 |
   | moderate | 3 |
   | minor    | 1 |

3. A page cannot go below 0.
4. The site score is the mean of the page scores. Pages that failed to load are not counted.

**Score with verified fixes** is the same calculation after removing every issue whose fix passed
browser verification (status `verified`). It shows how much the site would improve by applying
those fixes.

Grades in the report header: 90 and above "good", 70-89 "needs work", below 70 "poor".

## Why this formula

- Simple enough to explain and to reproduce by hand from the JSON result.
- Severity matters more than count: one critical barrier (for example an unlabeled submit button)
  costs as much as five moderate ones.
- Averaging pages keeps large sites comparable with small ones.

## Limitations

- Automated tools find only part of all WCAG failures, so 100 does not mean "conforms to WCAG 2.2 AA".
- Duplicates are merged per element and criterion, but the same template problem on many pages
  counts on every page, as it affects users on every page.
- Vision AI findings depend on the model and can include false positives (see `docs/EVALUATION.md`).
