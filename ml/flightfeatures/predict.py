"""The baseline predictor and when it would have spoken.

TimeToLimit is not machine learning: "at the rate the value is moving, the
edge is N seconds away". It's the score any trained model has to beat, and it
runs silently on every flight from day one (docs/ML_DATA_FORMAT.md §11 step 4).

  p_h   a risk 0..1 that the rule breaks within h seconds (h = 5, 10, 20),
        from time_to_limit_s alone: 0.5 when the edge is exactly h seconds
        away, near 1 when it's much closer, near 0 when it's much further.
        Not a calibrated probability -- a trained model's will be.

WarningTracker says when MAVIS WOULD have warned (it never does: silent):
a rule's risk over WARN_P for WARN_HOLD_S in a row, not while already broken,
not while a band rule is settling after a phase change, then quiet for that
rule until the value has been clear of trouble for REARM_S (or the breach it
warned of is over).
"""
from __future__ import annotations

import math

from . import HORIZONS

WARN_H = 10           # warn on the 10-second risk
WARN_P = 0.5          # ... once it's at least this (the edge 10 s away or closer)
WARN_HOLD_S = 2.0     # ... for this long (one noisy second isn't enough)
REARM_S = 10.0        # quiet for the rule until it's been clear this long
CLEAR_P = 0.2         # "clear" = risk below this


class TimeToLimit:
    version = "ttl-1"
    name = "Time to limit (trend)"

    def predict(self, row: dict) -> dict | None:
        """-> {p5, p10, p20}; None for a row that's already in breach (nothing to predict)."""
        if row.get("in_breach"):
            return None
        ttl = row.get("time_to_limit_s")
        if ttl is None:
            return {f"p{h}": 0.0 for h in HORIZONS}
        out = {}
        for h in HORIZONS:
            k = max(0.15 * h, 0.75)           # how soft the step is around h
            x = (h - ttl) / k
            out[f"p{h}"] = round(1.0 / (1.0 + math.exp(-x)), 3) if ttl < 29.9 else 0.0
        return out


class WarningTracker:
    """Feed every row with its prediction, in time order; read .warnings."""

    def __init__(self, warn_p: float = WARN_P, hold_s: float = WARN_HOLD_S, rearm_s: float = REARM_S):
        self.warn_p, self.hold_s, self.rearm_s = warn_p, hold_s, rearm_s
        self.state: dict = {}         # rule key -> {"high_since", "armed", "clear_since"}
        self.warnings: list[dict] = []

    def feed(self, row: dict, pred: dict | None) -> dict | None:
        key = row.get("rule_id") if row.get("rule_id") is not None else row.get("rule_title")
        st = self.state.setdefault(key, {"high_since": None, "armed": True, "clear_since": None})
        t = row["t"]
        p = (pred or {}).get(f"p{WARN_H}")
        if row.get("in_breach") or p is None:
            st["high_since"] = None
            st["clear_since"] = None
            if row.get("in_breach"):
                st["armed"] = False          # it's broken: nothing left to warn of until it's clear again
            return None
        if p < CLEAR_P:
            st["clear_since"] = st["clear_since"] if st["clear_since"] is not None else t
            if not st["armed"] and t - st["clear_since"] >= self.rearm_s:
                st["armed"] = True
        else:
            st["clear_since"] = None
        if p >= self.warn_p and not row.get("settling") and not row.get("demo"):
            st["high_since"] = st["high_since"] if st["high_since"] is not None else t
            if st["armed"] and t - st["high_since"] >= self.hold_s - 1e-6:
                st["armed"] = False
                w = {"t": t, "rule_id": row.get("rule_id"), "rule_title": row.get("rule_title"),
                     "metric": row.get("metric"), "severity": row.get("severity"), "phase": row.get("phase"),
                     "value": row.get("value"), "time_to_limit_s": row.get("time_to_limit_s"), "p": p}
                self.warnings.append(w)
                return w
        else:
            st["high_since"] = None
        return None
