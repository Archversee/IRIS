# Leak check: 300 null-world flights (gaze carries no signal)

Dataset: `dataset_a.csv.gz`: 141,277 rows (seconds of one rule, not in breach), 300 flights, 18 trainees. Positive (breach starts within 10 s): 1.45%. Split by trainee (5 folds): every score is on trainees the model never saw.

## Per row

| | ROC-AUC | PR-AUC |
|---|---|---|
| Baseline: time to limit | 0.938 | 0.328 |
| Trend model | 0.988 | 0.762 |
| Full model (+ gaze, workload) | 0.985 | 0.752 |

PR-AUC with no skill = 0.014 (the share of positive rows).

## Per breach (how MAVIS would use it)

Would-be warnings with the silent test's rule (WarningTracker). The models' thresholds are set so they make about as many warnings as the baseline: same false-alarm budget, so the comparison is fair.

Of 515 breaches, **363 could be warned of at all**: the others started the moment their rule began to apply (e.g. climb speed already under 70 kt as climb-out begins), so no predictor gets a second to see them coming.

| | Breaches | Warned of | Of the warnable | Median lead | Warnings | Right | False alarms / rule-hour |
|---|---|---|---|---|---|---|---|
| Baseline: time to limit | 515 | 13 | 4% | 8.6 s | 458 | 3% | 11.3 |
| Trend model | 515 | 10 | 3% | 7.0 s | 88 | 11% | 2.0 |
| Full model (+ gaze, workload) | 515 | 3 | 1% | 0.2 s | 72 | 4% | 1.8 |
