"""Would-be warnings and their track record for any score, with the silent test's
own rule (flightfeatures.WarningTracker / track_record), so a trained model and
the trend baseline are judged the same way.

A score is turned into the tracker's 10 s risk by p10 = min(1, 0.5 * score / thr):
at the threshold the tracker sees 0.5 (its warning level). The baseline's own
risk with thr = 0.5 is itself.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict

import numpy as np

import flightfeatures as ff

MATCH_S = 20.0


def p10(score: float, thr: float):
    if score is None or math.isnan(score):
        return None
    return min(1.0, 0.5 * score / thr)


def warnable(ds, onsets: dict) -> int:
    """Breaches a predictor could warn of at all: the rule applied, not yet broken, at some
    second in the 20 s before the breach started. onsets: {flight index: breach_onsets()}."""
    n = 0
    for fi, rows in ds.by_flight():
        ok = defaultdict(list)
        for i in rows:
            if not ds.in_breach[i]:
                ok[ds.keys[ds.key[i]]].append(ds.t[i])
        for key, o in (onsets.get(fi) or {}).items():
            ts = ok.get(key, [])
            n += sum(1 for t0 in o["onsets"] if any(t0 - MATCH_S <= t <= t0 - 1 for t in ts))
    return n


def flight_record(ds, rows, scores, thr, onsets_f) -> dict:
    wt = ff.WarningTracker()
    watched = defaultdict(int)
    for i in rows:
        key = ds.keys[ds.key[i]]
        row = {"t": float(ds.t[i]), "rule_id": key if isinstance(key, int) else None, "rule_title": key,
               "in_breach": bool(ds.in_breach[i]), "settling": bool(ds.settling[i]), "demo": bool(ds.demo[i])}
        if not row["in_breach"]:
            watched[key] += 1
        p = None if row["in_breach"] else p10(float(scores[i]), thr)
        wt.feed(row, None if p is None else {"p10": p})
    return ff.track_record(wt.warnings, onsets_f or {}, watched=watched)


def event_score(ds, scores: np.ndarray, thr: float, onsets: dict) -> dict:
    """Totals over every flight: breaches, caught, warnings, right, hours (rule-hours), median_lead_s."""
    tot = defaultdict(float)
    leads = []
    for fi, rows in ds.by_flight():
        rec = flight_record(ds, rows, scores, thr, onsets.get(fi))
        for k in ("breaches", "caught", "warnings", "right"):
            tot[k] += rec[k]
        tot["hours"] += rec["rule_hours"] or 0
        leads += [b["lead_s"] for b in rec["breach_list"] if b["lead_s"] is not None]
    out = {k: int(v) if k != "hours" else round(v, 3) for k, v in tot.items()}
    for k in ("breaches", "caught", "warnings", "right"):
        out.setdefault(k, 0)
    out.setdefault("hours", 0.0)
    out["median_lead_s"] = round(statistics.median(leads), 1) if leads else None
    out["false_alarms_per_hour"] = round((out["warnings"] - out["right"]) / out["hours"], 2) if out["hours"] else None
    out["precision"] = round(out["right"] / out["warnings"], 3) if out["warnings"] else None
    return out


def match_threshold(ds, scores: np.ndarray, max_warnings: int, onsets: dict):
    """Of a grid of thresholds, the one warning of the most breaches with no more than max_warnings
    warnings (the baseline's: the same false-alarm budget). -> (threshold, event_score)."""
    best = None
    for thr in np.geomspace(0.01, 0.9, 28):
        ev = event_score(ds, scores, float(thr), onsets)
        if ev["warnings"] <= max_warnings and (best is None or ev["caught"] > best[1]["caught"]):
            best = (float(thr), ev)
    return best
