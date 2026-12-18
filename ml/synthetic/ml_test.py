#!/usr/bin/env python3
"""ML test on IRIS dataset A: does a trained model beat the silent trend baseline?

    python ml/synthetic/ml_test.py <dataset_a.csv.gz> --rules <rule_results.csv> [--real <real dataset_a.csv>] --out report.md

Needs numpy and scikit-learn (pip install -r ml/synthetic/requirements.txt). Uses the
repo's ml/flightfeatures for the would-be warnings (found next to this folder).

Question asked of every row (a second of one rule): will the rule break within
10 s? Rows already in breach and MAVIS's demo flying are left out, as the data
card says.

  baseline     TimeToLimit's own risk (ttl_p10): "at this rate the limit is N s away"
  trend model  gradient-boosted trees on the flight-state features only
               (margin, rate, time to limit, trends, controls, phase, callouts)
  full model   the same plus gaze and workload features

Train / test split by TRAINEE (5 folds, GroupKFold): every prediction is for a
trainee the model never saw, as it would be for a new student.

Two scores:
  per row      ROC-AUC and PR-AUC (average precision; the share of rows that are
               positive is the "no skill" level)
  per breach   the way MAVIS would use it: would-be warnings (WarningTracker,
               the same rule as the silent test), with each model's threshold set
               so it makes the SAME number of warnings as the baseline -- then
               how many breaches it warned of, how early, how many warnings right.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

csv.field_size_limit(10 ** 9)
NAMES = {"base": "Baseline: time to limit", "trend": "Trend model", "full": "Full model (+ gaze, workload)"}


def load(path: str) -> list[dict]:
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def dataset(rows, enc=None):
    from flightmodel import Dataset
    by = defaultdict(list)
    for r in rows:
        by[r["session_id"]].append(r)
    ds = Dataset(encoder=enc, fit=enc is None)
    for sid, rs in by.items():
        ds.add_flight(sid, rs, group=rs[0].get("trainee_key") or sid)
    return ds.finalize()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dataset")
    ap.add_argument("--rules", required=True, help="rule_results.csv of the same flights (breach starts)")
    ap.add_argument("--real", help="a real dataset_a.csv: also test the models trained here on it")
    ap.add_argument("--ml", default=str(Path(__file__).resolve().parents[1]), help="the repo's ml/ folder")
    ap.add_argument("--title", default="ML test")
    ap.add_argument("--out", default="report.md")
    a = ap.parse_args()
    sys.path.insert(0, a.ml)
    import flightfeatures as ff
    from flightmodel import TrainedModel, event_score, match_threshold, oof_scores, warnable
    from flightmodel.train import row_scores

    ds = dataset(load(a.dataset))
    u = ds.use
    print(f"{int(u.sum())} rows ({ds.y[u].mean():.3%} positive), {len(set(ds.group[u]))} trainees, "
          f"{len(ds.flights)} flights", flush=True)
    scores = {"base": np.nan_to_num(ds.ttl), "trend": oof_scores(ds, "trend"), "full": oof_scores(ds, "full")}
    res = {k: row_scores(ds.y[u], v[u]) for k, v in scores.items()}
    for k, v in res.items():
        print(NAMES[k], v, flush=True)

    fid = {sid: i for i, sid in enumerate(ds.flights)}
    onsets = defaultdict(dict)
    for r in load(a.rules):
        if r["session_id"] not in fid:
            continue
        r["violations"] = json.loads(r["violations"] or "[]")
        r["rule_id"] = int(float(r["rule_id"])) if r.get("rule_id") else None
        onsets[fid[r["session_id"]]].update(ff.breach_onsets([r]))
    n_warnable = warnable(ds, onsets)
    events = {"base": event_score(ds, np.nan_to_num(ds.ttl), 0.5, onsets)}
    for k in ("trend", "full"):
        thr, ev = match_threshold(ds, scores[k], events["base"]["warnings"], onsets)
        events[k] = {**ev, "threshold": thr}
        print(NAMES[k], events[k], flush=True)

    real = None
    if a.real:                          # trained on all of this data, tested on the real flights
        real = {}
        for k in ("trend", "full"):
            m = TrainedModel(f"test-{k}", k).fit(ds)
            rds = dataset(load(a.real), m.encoder())
            ru = rds.use
            real[k] = row_scores(rds.y[ru], m.predict_ds(rds)[ru])
            real["base"] = row_scores(rds.y[ru], np.nan_to_num(rds.ttl)[ru])
            real["flights"] = len(rds.flights)
        print("real:", real, flush=True)

    pos = float(ds.y[u].mean())
    L = [f"# {a.title}", "", f"Dataset: `{Path(a.dataset).name}`: {int(u.sum()):,} rows (seconds of one rule, not in "
         f"breach), {len(ds.flights)} flights, {len(set(ds.group[u]))} trainees. Positive (breach starts within 10 s): "
         f"{pos:.2%}. Split by trainee (5 folds): every score is on trainees the model never saw.", "",
         "## Per row", "", "| | ROC-AUC | PR-AUC |", "|---|---|---|"]
    L += [f"| {NAMES[k]} | {v['roc_auc']:.3f} | {v['pr_auc']:.3f} |" for k, v in res.items()]
    L += ["", f"PR-AUC with no skill = {pos:.3f} (the share of positive rows).", "",
          "## Per breach (how MAVIS would use it)", "",
          "Would-be warnings with the silent test's rule (WarningTracker). Each model's threshold is the one that "
          "warns of the most breaches without making more warnings than the baseline: the same false-alarm budget.", "",
          f"Of {events['base']['breaches']} breaches, **{n_warnable} could be warned of at all**: the others started "
          "the moment their rule began to apply (e.g. climb speed already under 70 kt as climb-out begins), so no "
          "predictor gets a second to see them coming.", "",
          "| | Breaches | Warned of | Of the warnable | Median lead | Warnings | Right | False alarms / rule-hour |",
          "|---|---|---|---|---|---|---|---|"]
    for k, e in events.items():
        L.append(f"| {NAMES[k]} | {e['breaches']} | {e['caught']} | {e['caught'] / max(n_warnable, 1):.0%} | "
                 f"{e['median_lead_s'] if e['median_lead_s'] is not None else '–'} s | {e['warnings']} | "
                 f"{e['right'] / max(e['warnings'], 1):.0%} | {e['false_alarms_per_hour']} |")
    if real:
        L += ["", "## Trained here, tested on the real flights", "",
              f"{real['base']['rows']:,} rows from {real['flights']} real flights "
              f"({real['base']['positive']:.2%} positive).", "", "| | ROC-AUC | PR-AUC |", "|---|---|---|"]
        L += [f"| {NAMES[k]} | {real[k]['roc_auc']} | {real[k]['pr_auc']} |" for k in ("base", "trend", "full")]
    Path(a.out).write_text("\n".join(L) + "\n")
    json.dump({"rows": res, "events": events, "warnable": n_warnable, "real": real},
              open(Path(a.out).with_suffix(".json"), "w"), indent=1, default=float)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
