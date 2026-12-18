# ML test: 300 synthetic flights

Dataset: `dataset_a.csv.gz`: 138,594 rows (seconds of one rule, not in breach), 300 flights, 18 trainees. Positive (breach starts within 10 s): 1.58%. Split by trainee (5 folds): every score is on trainees the model never saw.

## Per row

| | ROC-AUC | PR-AUC |
|---|---|---|
| Baseline: time to limit | 0.900 | 0.246 |
| Trend model | 0.982 | 0.562 |
| Full model (+ gaze, workload) | 0.982 | 0.580 |

PR-AUC with no skill = 0.016 (the share of positive rows).

## Per breach (how MAVIS would use it)

Would-be warnings with the silent test's rule (WarningTracker). The models' thresholds are set so they make about as many warnings as the baseline: same false-alarm budget, so the comparison is fair.

Of 445 breaches, **299 could be warned of at all**: the others started the moment their rule began to apply (e.g. climb speed already under 70 kt as climb-out begins), so no predictor gets a second to see them coming.

| | Breaches | Warned of | Of the warnable | Median lead | Warnings | Right | False alarms / rule-hour |
|---|---|---|---|---|---|---|---|
| Baseline: time to limit | 445 | 82 | 27% | 7.8 s | 573 | 14% | 12.9 |
| Trend model | 445 | 61 | 20% | 4.8 s | 142 | 40% | 2.2 |
| Full model (+ gaze, workload) | 445 | 63 | 21% | 5.6 s | 150 | 41% | 2.3 |

## Trained here, tested on the real flights

10,632 rows from 19 real flights (2.82% positive).

| | ROC-AUC | PR-AUC |
|---|---|---|
| Baseline: time to limit | 0.769 | 0.226 |
| Trend model | 0.867 | 0.368 |
| Full model (+ gaze, workload) | 0.875 | 0.322 |
