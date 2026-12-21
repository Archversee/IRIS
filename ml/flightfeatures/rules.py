"""Where a value stands against a rule: the same geometry as MAVIS
sop/evaluate.py (RuleEvaluator._applies / _bounds / _past and the strictness
presets), so "about to break the rule" here means the rule MAVIS checks.
selftest.py runs both on the same flight and checks they agree.

Only band and limit rules are predicted: they're a value that drifts toward
an edge. Event, capture, gaze and unobservable rules give no rows.
"""
from __future__ import annotations

import math
import operator

# MAVIS sop/evaluate.py STRICTNESS: only what the geometry needs
STRICTNESS = {
    "lenient":  {"tol_mult": 1.5, "settle_s": 10.0, "debounce_s": 3.0},
    "standard": {"tol_mult": 1.0, "settle_s": 6.0, "debounce_s": 2.0},
    "strict":   {"tol_mult": 1.0, "settle_s": 3.0, "debounce_s": 1.0},
}
DEFAULT_STRICTNESS = "standard"
NOT_FLYING_PHASES = {"BRIEFING", "DEBRIEF"}
PREDICTED_KINDS = ("band", "limit")

# Reference scale s_m per metric (docs/ML_DATA_FORMAT.md §4.1): "how much is a
# lot" for a light trainer. Margins and rates are divided by it, so 1.0 means
# the same in every rule and handbook. An aircraft profile can override them
# (ml_scales: {ias: 8} in profiles/aircraft/<id>.yaml) for a faster aircraft.
DEFAULT_SCALES = {"ias": 5.0, "alt_msl": 50.0, "alt_agl": 50.0, "vs": 200.0, "bank": 5.0, "pitch": 3.0,
                  "hdg": 5.0, "rpm": 100.0, "flaps_deg": 5.0, "throttle": 0.1}

_OPS = {">=": operator.ge, "<=": operator.le, "==": lambda a, b: abs(a - b) < 1e-6,
        ">": operator.gt, "<": operator.lt}


def scale_for(metric: str | None, overrides: dict | None = None) -> float:
    v = (overrides or {}).get(metric) if metric else None
    try:
        v = float(v) if v is not None else None
    except (TypeError, ValueError):
        v = None
    return v if v and v > 0 else DEFAULT_SCALES.get(metric or "", 1.0)


def num(v) -> float | None:
    """A sample value as a float; True/False -> 1/0; missing, NaN or text -> None."""
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def diff(metric: str | None, v: float, ref: float) -> float:
    """v - ref; headings wrap (359 vs 1 is 2 degrees apart)."""
    if metric == "hdg":
        return (v - ref + 180.0) % 360.0 - 180.0
    return v - ref


class RuleGeometry:
    """One band / limit rule: does it apply to this sample, and where is the
    value against its edges."""

    def __init__(self, rule: dict, strictness: str | None = None, scales: dict | None = None):
        self.rule = rule
        self.kind = rule.get("kind")
        self.metric = rule.get("metric")
        self.p = STRICTNESS.get(strictness or "", STRICTNESS[DEFAULT_STRICTNESS])
        self.scale = scale_for(self.metric, scales)
        m = self.p["tol_mult"]
        if self.kind == "band":
            self.target = num(rule.get("target"))
            tl, th = num(rule.get("tol_lo")), num(rule.get("tol_hi"))
            # edges relative to the target (headings wrap around it)
            self.lo = -tl * m if tl is not None else -math.inf
            self.hi = th * m if th is not None else math.inf
            self.tol_lo, self.tol_hi = (tl * m if tl is not None else None), (th * m if th is not None else None)
        else:
            self.target = None
            lo, hi = num(rule.get("min_value")), num(rule.get("max_value"))
            self.lo = lo if lo is not None else -math.inf
            self.hi = hi if hi is not None else math.inf
            self.tol_lo = self.tol_hi = None

    @property
    def predicted(self) -> bool:
        return self.kind in PREDICTED_KINDS and bool(self.metric) and \
            (self.kind != "band" or self.target is not None)

    # ------------------------------------------------------------- applies
    def applies(self, s: dict) -> bool:
        """MAVIS RuleEvaluator._applies: in one of the rule's phases (none =
        any flying phase) and every condition holds."""
        ph = s.get("phase")
        phases = self.rule.get("phases") or []
        if phases:
            if ph not in phases:
                return False
        elif ph in NOT_FLYING_PHASES:
            return False
        for c in self.rule.get("conditions") or []:
            v = num(s.get(c.get("metric")))
            fn = _OPS.get(c.get("op"))
            if v is None or fn is None or c.get("value") is None or not fn(v, float(c["value"])):
                return False
        return True

    # ------------------------------------------------------------- geometry
    def rel(self, v: float) -> float:
        """The value in the edges' frame: v itself for a limit, v - target for a band."""
        return diff(self.metric, v, self.target) if self.kind == "band" else v

    def past(self, v: float) -> float:
        """How far outside (0 = inside), as MAVIS RuleEvaluator._past."""
        r = self.rel(v)
        return max(self.lo - r, r - self.hi, 0.0)

    def margin(self, v: float) -> float:
        """Distance to the nearest edge in metric units: > 0 inside, < 0 outside."""
        r = self.rel(v)
        p = self.past(v)
        if p > 0:
            return -p
        return min(r - self.lo, self.hi - r)

    def distance_ahead(self, v: float, rate: float) -> float:
        """Distance to the edge the value is moving toward (inf if none that way)."""
        r = self.rel(v)
        if rate > 0:
            return self.hi - r
        if rate < 0:
            return r - self.lo
        return math.inf

    def band_pos(self, v: float) -> float | None:
        """Band only: (v - target) / tolerance on that side; -1..1 = inside."""
        if self.kind != "band":
            return None
        r = self.rel(v)
        tol = self.tol_hi if r >= 0 else self.tol_lo
        if not tol:
            return None
        return r / tol if r >= 0 else r / tol

    def half_width(self) -> float | None:
        """Half the allowed range (a one-sided limit: None)."""
        if math.isinf(self.lo) or math.isinf(self.hi):
            return None
        return (self.hi - self.lo) / 2

    def bounds(self) -> tuple[float | None, float | None]:
        """Absolute (lo, hi) for display; None = open. Headings: relative to the target."""
        if self.kind == "band" and self.metric != "hdg":
            lo = self.target + self.lo if not math.isinf(self.lo) else None
            hi = self.target + self.hi if not math.isinf(self.hi) else None
            return lo, hi
        return (None if math.isinf(self.lo) else self.lo), (None if math.isinf(self.hi) else self.hi)
