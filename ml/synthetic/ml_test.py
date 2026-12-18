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
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold

csv.field_size_limit(10 ** 9)
TARGET = "breach_in_10s"
CAT = ["metric", "rule_kind", "severity", "phase", "lesson_id"]
TREND = ["margin", "rate_toward", "time_to_limit_s", "band_pos", "edge_s", "rule_active_s", "phase_s",
         "breaches_before", "settling", "ias_trend_5s", "ias_sd_10s", "vs_trend_5s", "vs_sd_10s", "bank_trend_5s",
         "bank_sd_10s", "alt_trend_5s", "alt_sd_10s", "throttle", "elev", "ail", "rud", "control_activity_10s",
         "reversals_30s", "since_callout_s", "callouts_60s", "since_callout_metric_s", "days_since_last_flight"]
GAZE = ["gaze_valid_10s", "share_airspeed_10s", "share_altimeter_10s", "share_attitude_10s", "share_vsi_10s",
        "share_outside_10s", "since_look_airspeed_s", "since_look_altimeter_s", "since_look_attitude_s",
        "since_look_vsi_s", "since_look_outside_s", "since_look_rule_s", "gaze_spread_10s", "longest_dwell_10s",
        "fix_rate_20s", "blink_rate_20s", "wl_z_trainee", "wl_trend_10s", "has_eye"]


def load(path: str) -> list[dict]:
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def num(v):
    if v in ("", None):
        return np.nan
    if v in ("True", "False"):
        return 1.0 if v == "True" else 0.0
    try:
        return float(v)
    except ValueError:
        return np.nan


class Encoder:
    def __init__(self):
        self.maps = {c: {} for c in CAT}

    def matrix(self, rows, cols, fit=True):
        X = np.empty((len(rows), len(CAT) + len(cols)), dtype=float)
        for i, r in enumerate(rows):
            for j, c in enumerate(CAT):
                m = self.maps[c]
                v = r.get(c) or ""
                if v not in m:
                    m[v] = len(m) if fit else -1
                X[i, j] = m[v] if m.get(v, -1) >= 0 else np.nan
            for j, c in enumerate(cols):
                X[i, len(CAT) + j] = num(r.get(c))
        return X


def model():
    return HistGradientBoostingClassifier(max_iter=300, learning_rate=0.06, max_leaf_nodes=31, l2_regularization=1.0,
                                          categorical_features=list(range(len(CAT))), random_state=0)


def oof(rows, y, groups, cols, folds=5):
    """Out-of-fold probabilities: each row predicted by a model that never saw its trainee."""
    enc = Encoder()
    X = enc.matrix(rows, cols)
    p = np.zeros(len(rows))
    for tr, te in GroupKFold(n_splits=folds).split(X, y, groups):
        m = model().fit(X[tr], y[tr])
        p[te] = m.predict_proba(X[te])[:, 1]
    return p


def warnings_for(flight_rows, scores, thr, ff):
    """WarningTracker over one flight with a score: score == thr maps to the tracker's 0.5."""
    wt = ff.WarningTracker()
    watched = defaultdict(int)
    for r, s in zip(flight_rows, scores):
        row = {"t": float(r["t"]), "rule_id": int(float(r["rule_id"])) if r["rule_id"] else None,
               "rule_title": r["rule_title"], "metric": r["metric"], "severity": r["severity"], "phase": r["phase"],
               "value": r["value"], "time_to_limit_s": r["time_to_limit_s"],
               "in_breach": r["in_breach"] == "True", "settling": r["settling"] == "True", "demo": r["demo"] == "True"}
        if not row["in_breach"]:
            watched[row["rule_id"] if row["rule_id"] is not None else row["rule_title"]] += 1
        pred = None if (row["in_breach"] or s is None or math.isnan(s)) else {"p10": min(1.0, 0.5 * s / thr)}
        wt.feed(row, pred)
    return wt.warnings, watched


def warnable(by_flight, onsets) -> int:
    """Breaches a predictor could warn of at all: the rule applied, not yet broken, at some second
    in the 20 s before the breach started (many start the moment a rule starts applying)."""
    n = 0
    for sid, frs in by_flight.items():
        ok = defaultdict(list)
        for r in frs:
            if r["in_breach"] != "True":
                ok[int(float(r["rule_id"])) if r["rule_id"] else r["rule_title"]].append(float(r["t"]))
        for key, o in onsets.get(sid, {}).items():
            ts = ok.get(key, [])
            n += sum(1 for t0 in o["onsets"] if any(t0 - 20 <= t <= t0 - 1 for t in ts))
    return n


def event_score(by_flight, scores_by_flight, thr, onsets, ff):
    tot = defaultdict(float)
    leads = []
    for sid, frs in by_flight.items():
        ws, watched = warnings_for(frs, scores_by_flight[sid], thr, ff)
        rec = ff.track_record(ws, onsets.get(sid, {}), watched=watched)
        for k in ("breaches", "caught", "warnings", "right"):
            tot[k] += rec[k]
        tot["hours"] += rec["rule_hours"] or 0
        leads += [b["lead_s"] for b in rec["breach_list"] if b["lead_s"] is not None]
    tot["median_lead_s"] = statistics.median(leads) if leads else None
    return dict(tot)


def match_threshold(by_flight, scores_by_flight, target_warnings, onsets, ff):
    """Of a grid of thresholds, the one that warns of the most breaches while making no more
    warnings than target_warnings (the baseline's): same false-alarm budget."""
    best = None
    for thr in np.geomspace(0.01, 0.9, 28):
        ev = event_score(by_flight, scores_by_flight, float(thr), onsets, ff)
        if ev["warnings"] <= target_warnings and (best is None or ev["caught"] > best[1]["caught"]):
            best = (float(thr), ev)
    return best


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

    allrows = load(a.dataset)
    use = [r for r in allrows if r["in_breach_label"] != "True" and r["in_breach"] != "True" and r["demo"] != "True"
           and r[TARGET] in ("True", "False")]
    y = np.array([r[TARGET] == "True" for r in use], dtype=int)
    groups = np.array([r["trainee_key"] or r["session_id"] for r in use])
    print(f"{len(use)} rows ({y.mean():.3%} positive), {len(set(groups))} trainees, "
          f"{len({r['session_id'] for r in use})} flights", flush=True)
    base = np.array([num(r["ttl_p10"]) for r in use])
    p_trend = oof(use, y, groups, TREND)
    p_full = oof(use, y, groups, TREND + GAZE)
    res = {}
    for name, p in (("Baseline: time to limit", np.nan_to_num(base)), ("Trend model", p_trend),
                    ("Full model (+ gaze, workload)", p_full)):
        res[name] = {"roc_auc": roc_auc_score(y, p), "pr_auc": average_precision_score(y, p)}
        print(name, {k: round(v, 3) for k, v in res[name].items()}, flush=True)

    # per breach: the silent-test rule, same number of warnings as the baseline
    onsets = defaultdict(dict)
    for r in load(a.rules):
        r["violations"] = json.loads(r["violations"] or "[]")
        r["rule_id"] = int(float(r["rule_id"])) if r.get("rule_id") else None
        onsets[r["session_id"]].update(ff.breach_onsets([r]))
    idx = {id(r): i for i, r in enumerate(use)}
    by_flight = defaultdict(list)
    for r in allrows:
        if r["demo"] != "True":
            by_flight[r["session_id"]].append(r)
    for frs in by_flight.values():
        frs.sort(key=lambda r: float(r["t"]))

    def per_flight(p):
        return {sid: [p[idx[id(r)]] if id(r) in idx else None for r in frs] for sid, frs in by_flight.items()}

    n_warnable = warnable(by_flight, onsets)
    ev_base = event_score(by_flight, {sid: [num(r["ttl_p10"]) for r in frs] for sid, frs in by_flight.items()}, 0.5,
                          onsets, ff)
    events = {"Baseline: time to limit": ev_base}
    for name, p in (("Trend model", p_trend), ("Full model (+ gaze, workload)", p_full)):
        thr, ev = match_threshold(by_flight, per_flight(p), ev_base["warnings"], onsets, ff)
        ev["threshold"] = thr
        events[name] = ev
        print(name, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in ev.items()}, flush=True)

    real = None
    if a.real:                          # trained on all of this data, tested on the real flights
        rr = [r for r in load(a.real) if r["in_breach_label"] != "True" and r["in_breach"] != "True"
              and r["demo"] != "True" and r[TARGET] in ("True", "False")]
        yr = np.array([r[TARGET] == "True" for r in rr], dtype=int)
        real = {"rows": len(rr), "positive": float(yr.mean()), "flights": len({r["session_id"] for r in rr})}
        real["Baseline: time to limit"] = {"roc_auc": roc_auc_score(yr, np.nan_to_num([num(r["ttl_p10"]) for r in rr])),
                                           "pr_auc": average_precision_score(yr, np.nan_to_num(
                                               [num(r["ttl_p10"]) for r in rr]))}
        for name, cols in (("Trend model", TREND), ("Full model (+ gaze, workload)", TREND + GAZE)):
            enc = Encoder()
            m = model().fit(enc.matrix(use, cols), y)
            pr = m.predict_proba(enc.matrix(rr, cols, fit=False))[:, 1]
            real[name] = {"roc_auc": roc_auc_score(yr, pr), "pr_auc": average_precision_score(yr, pr)}
        print("real:", real, flush=True)

    # report
    L = [f"# {a.title}", "", f"Dataset: `{Path(a.dataset).name}`: {len(use):,} rows (seconds of one rule, not in "
         f"breach), {len({r['session_id'] for r in use})} flights, {len(set(groups))} trainees. Positive "
         f"(breach starts within 10 s): {y.mean():.2%}. Split by trainee (5 folds): every score is on trainees the "
         "model never saw.", "", "## Per row", "", "| | ROC-AUC | PR-AUC |", "|---|---|---|"]
    L += [f"| {k} | {v['roc_auc']:.3f} | {v['pr_auc']:.3f} |" for k, v in res.items()]
    L += ["", f"PR-AUC with no skill = {y.mean():.3f} (the share of positive rows).", "",
          "## Per breach (how MAVIS would use it)", "",
          "Would-be warnings with the silent test's rule (WarningTracker). The models' thresholds are set so they "
          "make about as many warnings as the baseline: same false-alarm budget, so the comparison is fair.", "",
          f"Of {int(ev_base['breaches'])} breaches, **{n_warnable} could be warned of at all**: the others started the "
          "moment their rule began to apply (e.g. climb speed already under 70 kt as climb-out begins), so no predictor "
          "gets a second to see them coming.", "",
          "| | Breaches | Warned of | Of the warnable | Median lead | Warnings | Right | False alarms / rule-hour |",
          "|---|---|---|---|---|---|---|---|"]
    for k, e in events.items():
        L.append(f"| {k} | {int(e['breaches'])} | {int(e['caught'])} | {e['caught'] / max(n_warnable, 1):.0%} | "
                 f"{e['median_lead_s'] if e['median_lead_s'] is not None else '–'} s | {int(e['warnings'])} | "
                 f"{e['right'] / max(e['warnings'], 1):.0%} | {(e['warnings'] - e['right']) / max(e['hours'], 1e-9):.1f} |")
    if real:
        L += ["", "## Trained here, tested on the real flights", "",
              f"{real['rows']:,} rows from {real['flights']} real flights ({real['positive']:.2%} positive).", "",
              "| | ROC-AUC | PR-AUC |", "|---|---|---|"]
        L += [f"| {k} | {real[k]['roc_auc']:.3f} | {real[k]['pr_auc']:.3f} |" for k in res]
    Path(a.out).write_text("\n".join(L) + "\n")
    json.dump({"rows": res, "events": events, "warnable": n_warnable, "real": real}, open(Path(a.out).with_suffix(".json"), "w"), indent=1,
              default=float)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
