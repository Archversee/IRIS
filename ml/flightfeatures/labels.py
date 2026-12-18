"""The answers, and how well a predictor did.

Labels come from the rule checks MAVIS saved for the flight
(rule_results.violations: [{t0, t1, ...}], t = epoch seconds), so they are
exactly the breaches the instructor sees in Review. A rule the instructor
overrode ("not broken") keeps its breaches with label_source
'instructor_overridden': the training script decides what to do with them.

  breach_in_<h>s   a breach of this rule STARTS within the next h seconds
  in_breach_label  the row is inside a breach (training leaves these out:
                   the question is predicting the start)
"""
from __future__ import annotations

import bisect
import statistics

from . import HORIZONS

MATCH_S = 20.0        # a warning counts for a breach that starts within this long after it


def breach_onsets(results: list[dict]) -> dict:
    """rule_results rows -> {rule key: {"onsets": [t0...], "spans": [(t0, t1)], "label_source": ...}}.
    Rule key = rule_id, else the title (rules typed into a session's snapshot may have no id)."""
    out = {}
    for r in results:
        if r.get("kind") not in ("band", "limit"):
            continue
        key = r.get("rule_id") if r.get("rule_id") is not None else r.get("title")
        spans = sorted((float(v["t0"]), float(v.get("t1") or v["t0"])) for v in (r.get("violations") or [])
                       if v.get("t0") is not None)
        iv = r.get("instructor_verdict")
        src = "auto" if not iv else ("instructor_confirmed" if iv == r.get("verdict") else "instructor_overridden")
        out[key] = {"onsets": [a for a, _ in spans], "spans": spans, "label_source": src,
                    "title": r.get("title"), "metric": r.get("metric"), "severity": r.get("severity")}
    return out


def _key(row: dict):
    return row.get("rule_id") if row.get("rule_id") is not None else row.get("rule_title")


def attach_labels(rows: list[dict], onsets: dict, horizons=HORIZONS) -> list[dict]:
    """Adds breach_in_<h>s, in_breach_label, label_source to each row (in place)."""
    for row in rows:
        o = onsets.get(_key(row))
        t = row["t"]
        if o is None:
            for h in horizons:
                row[f"breach_in_{h}s"] = None
            row["in_breach_label"] = None
            row["label_source"] = None
            continue
        ts = o["onsets"]
        i = bisect.bisect_right(ts, t)           # first onset after t
        nxt = ts[i] if i < len(ts) else None
        for h in horizons:
            row[f"breach_in_{h}s"] = nxt is not None and nxt - t <= h
        row["in_breach_label"] = any(a <= t <= b for a, b in o["spans"])
        row["label_source"] = o["label_source"]
    return rows


def track_record(warnings: list[dict], onsets: dict, *, watched: dict | None = None,
                 match_s: float = MATCH_S) -> dict:
    """How the silent predictor did on one flight.

    watched: {rule key: seconds the rule applied} -- breaches of rules it never
    saw (no data) aren't counted against it.
      breaches  every breach start of a band / limit rule
      caught    breaches with a warning in the match_s before they started;
                lead_s = how early the first of those came
      warnings  each would-be warning; right = a breach of that rule started
                within match_s after it, else a false alarm"""
    by_rule: dict = {}
    breaches = []
    for key, o in onsets.items():
        if watched is not None and key not in watched:
            continue
        ws = sorted(w["t"] for w in warnings if _key(w) == key)
        for t0 in o["onsets"]:
            before = [w for w in ws if t0 - match_s <= w < t0]
            b = {"rule": key, "title": o["title"], "metric": o["metric"], "t0": t0,
                 "caught": bool(before), "lead_s": round(t0 - before[0], 1) if before else None,
                 "label_source": o["label_source"]}
            breaches.append(b)
            by = by_rule.setdefault(key, {"title": o["title"], "metric": o["metric"], "breaches": 0, "caught": 0,
                                          "warnings": 0, "right": 0})
            by["breaches"] += 1
            by["caught"] += b["caught"]
    ws_out = []
    for w in warnings:
        key = _key(w)
        o = onsets.get(key)
        right = bool(o) and any(w["t"] < t0 <= w["t"] + match_s for t0 in o["onsets"])
        ws_out.append({**w, "right": right})
        by = by_rule.setdefault(key, {"title": w.get("rule_title"), "metric": w.get("metric"), "breaches": 0,
                                      "caught": 0, "warnings": 0, "right": 0})
        by["warnings"] += 1
        by["right"] += right
    leads = [b["lead_s"] for b in breaches if b["lead_s"] is not None]
    n_w, n_right = len(ws_out), sum(w["right"] for w in ws_out)
    hours = (sum((watched or {}).values()) / 3600.0) if watched else None
    return {
        "breaches": len(breaches), "caught": sum(b["caught"] for b in breaches),
        "median_lead_s": round(statistics.median(leads), 1) if leads else None,
        "warnings": n_w, "right": n_right, "false_alarms": n_w - n_right,
        "rule_hours": round(hours, 3) if hours is not None else None,
        "by_rule": [{"rule": k, **v} for k, v in by_rule.items()],
        "breach_list": breaches, "warning_list": ws_out,
    }
