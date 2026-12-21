"""FeatureStream: a flight in, one row per second per band / limit rule that
applies out (dataset A, docs/ML_DATA_FORMAT.md §4).

Feed it in time order -- the same calls live (MAVIS, every tick) and after the
flight (IRIS, replaying the recording):

    fs = FeatureStream(rules, strictness="standard", scales=None, baselines={...})
    fs.add_eye(t, role, usable)        # each gaze sample: instrument role or None
    fs.add_fixation(t)                 # a fixation ended at t
    fs.add_blink(t)                    # a blink started at t
    fs.add_callout(t, code, metric)    # MAVIS said something (metric it was about, if any)
    rows = fs.step(sample)             # flight sample (samples.py); rows at most once a second

Everything in a row comes from data up to the row's time: never the future.

A row (None = couldn't be worked out, e.g. no eye tracker):
  rule        rule_id, rule_title, rule_kind, metric, severity, phase, phase_s,
              rule_active_s (since it last started applying), settling (a band
              rule in its grace time after a phase change: MAVIS doesn't judge it)
  where       value, lo, hi, band_pos (band: -1..1 inside), margin (to the nearest
              edge, in s_m; < 0 = outside), in_breach (outside now),
              rate_toward (s_m per second toward the edge it's heading for;
              < 0 = moving away from the only edge), time_to_limit_s (30 = not
              getting there), edge_s (time spent near the edge: outer 25 % of a
              band, or within 1 s_m of a limit), breaches_before (this rule's
              breaches earlier in the flight, judged with MAVIS's debounce)
  flight      ias/vs/bank/alt trend_5s and sd_10s (in s_m), throttle, elev, ail,
              rud, control_activity_10s, reversals_30s
  gaze        gaze_valid_10s, share_<role>_10s, since_look_<role>_s (cap 60),
              since_look_rule_s (the instrument that shows this rule's value),
              gaze_spread_10s (0 = one thing, 1 = evenly spread), longest_dwell_10s
  workload    fix_rate_20s, blink_rate_20s, wl_z_trainee (against the trainee's own
              baseline from earlier flights; None without one), wl_trend_10s
  coaching    since_callout_s, callouts_60s, since_callout_metric_s (cap 120)
  quality     paused, demo (MAVIS flying: never trained on as the trainee)
"""
from __future__ import annotations

import math
from collections import deque

from .rules import RuleGeometry, num

GAZE_ROLES = ("airspeed", "altimeter", "attitude", "vsi", "outside")
# which instruments show each value (backend/app/aoi_roles.py METRIC_ROLES, the main ones)
METRIC_ROLES = {"ias": ("airspeed",), "alt_msl": ("altimeter",), "alt_agl": ("altimeter", "outside"),
                "vs": ("vsi", "altimeter"), "bank": ("attitude", "turn", "outside"),
                "pitch": ("attitude", "outside"), "hdg": ("heading",), "rpm": ("engine",),
                "throttle": ("engine",), "flaps_deg": ("outside",)}
TTL_CAP_S = 30.0
LOOK_CAP_S = 60.0
CALLOUT_CAP_S = 120.0
RATE_S = 2.0                 # the rate toward the limit: slope over this long
TREND_S = 5.0
SD_S = 10.0
EYE_MAX_DT = 0.2             # one eye sample stands for at most this long (dropouts don't count)
DWELL_GAP_S = 0.3            # a look continues across a dropout this short
REVERSAL_STEP = 0.04         # control travel (-1..1) that counts as a change of direction (progress.py)
EDGE_FRAC = 0.75             # band: |band_pos| beyond this = near the edge
# workload (backend/app/workload.py): direction and weight of each signal in the index
WL_WEIGHTS = {"fix_rate": (+1, 1.0), "blink_rate": (-1, 0.5)}
WL_FLOOR = {"fix_rate": 0.2, "blink_rate": 3.0}
WL_WINDOW_S = 20.0
WL_MIN_USABLE_S = 12.0       # 60 % of the window


def _slope(pts: list[tuple[float, float]]) -> float | None:
    """Least-squares slope (per second) of [(t, v)]; None with too little."""
    if len(pts) < 2 or pts[-1][0] - pts[0][0] < 0.5:
        return None
    n = len(pts)
    mt = sum(p[0] for p in pts) / n
    mv = sum(p[1] for p in pts) / n
    den = sum((p[0] - mt) ** 2 for p in pts)
    return sum((p[0] - mt) * (p[1] - mv) for p in pts) / den if den > 0 else None


def _sd(xs: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def _reversals(vals: list[float], step: float) -> int:
    """Changes of direction by more than `step` (hysteresis) -- backend/app/progress.py."""
    if not vals:
        return 0
    n, d, ext = 0, 0, vals[0]
    for v in vals[1:]:
        if d == 0:
            if abs(v - ext) > step:
                d, ext = (1 if v > ext else -1), v
        elif d * (v - ext) > 0:
            ext = v
        elif abs(v - ext) > step:
            n, d, ext = n + 1, -d, v
    return n


def _entropy(share: dict[str, float]) -> float | None:
    """0 = all on one thing, 1 = evenly over everything looked at (progress.py)."""
    ps = [p for p in share.values() if p > 0]
    if len(ps) < 2:
        return 0.0 if ps else None
    tot = sum(ps)
    h = -sum(p / tot * math.log(p / tot) for p in ps)
    return h / math.log(len(ps))


def _r(v, nd=3):
    return None if v is None else round(v, nd)


class _RuleTrack:
    __slots__ = ("g", "active_since", "exc_t0", "exc_confirmed", "breaches", "edge_since")

    def __init__(self, g: RuleGeometry):
        self.g = g
        self.active_since = None      # t it last started applying (None = not applying)
        self.exc_t0 = None            # current excursion start
        self.exc_confirmed = False
        self.breaches = 0             # confirmed excursions so far (incl. the current one)
        self.edge_since = None


class FeatureStream:
    def __init__(self, rules: list[dict], *, strictness: str | None = None, scales: dict | None = None,
                 baselines: dict | None = None, every_s: float = 1.0):
        """rules: as checked (flight_evaluations.rules / MAVIS's live rules); only band / limit are
        tracked. baselines: the trainee's own {signal: (median, spread)} for fix_rate / blink_rate
        from EARLIER flights (none -> wl_z_trainee is None)."""
        self.tracks = [_RuleTrack(g) for g in (RuleGeometry(r, strictness, scales) for r in rules) if g.predicted]
        self.scales = {m: RuleGeometry({"metric": m}, strictness, scales).scale
                       for m in ("ias", "alt_msl", "vs", "bank")}
        self.debounce_s = self.tracks[0].g.p["debounce_s"] if self.tracks else 2.0
        self.settle_s = self.tracks[0].g.p["settle_s"] if self.tracks else 6.0
        self.baselines = {k: v for k, v in (baselines or {}).items() if v and v[0] is not None}
        self.every_s = every_s
        self.hist: deque = deque()            # flight samples, last 30 s
        self.eye: deque = deque()             # (t, role, usable, dt) last 60 s
        self.last_look: dict[str, float] = {}
        self.fix_ends: deque = deque()
        self.blink_ts: deque = deque()
        self.callouts: deque = deque()        # (t, code, metric)
        self.last_callout: float | None = None
        self.last_callout_metric: dict[str, float] = {}
        self.wl_hist: deque = deque()         # (t, wl_z) for the trend
        self.had_eye = False
        self.phase = None
        self.phase_t = None
        self.next_emit = None
        self.n_rows = 0
        self.signals: dict[str, list[float]] = {"fix_rate": [], "blink_rate": []}   # per-flight summary

    # ------------------------------------------------------------- inputs
    def add_eye(self, t: float, role: str | None, usable: bool = True) -> None:
        dt = min(t - self.eye[-1][0], EYE_MAX_DT) if self.eye else 0.0
        self.eye.append((t, role, bool(usable), max(dt, 0.0)))
        self.had_eye = True
        if usable and role:
            self.last_look[role] = t
        while self.eye and t - self.eye[0][0] > LOOK_CAP_S:
            self.eye.popleft()

    def add_fixation(self, t_end: float) -> None:
        self.fix_ends.append(t_end)

    def add_blink(self, t: float) -> None:
        self.blink_ts.append(t)

    def add_callout(self, t: float, code: str | None = None, metric: str | None = None) -> None:
        self.callouts.append((t, code, metric))
        self.last_callout = t
        if metric:
            self.last_callout_metric[metric] = t

    # ------------------------------------------------------------- main step
    def step(self, s: dict) -> list[dict]:
        t = float(s["t"])
        if s.get("phase") != self.phase or self.phase_t is None:
            self.phase, self.phase_t = s.get("phase"), t
        self.hist.append(s)
        while self.hist and t - self.hist[0]["t"] > 30.0:
            self.hist.popleft()
        for tr in self.tracks:
            self._update(tr, s, t)
        if self.next_emit is not None and t < self.next_emit:
            return []
        self.next_emit = math.floor(t / self.every_s) * self.every_s + self.every_s
        active = [tr for tr in self.tracks if tr.active_since is not None and num(s.get(tr.g.metric)) is not None]
        shared = self._shared(s, t)        # once a second, even with no rule applying (workload summary)
        rows = []
        for tr in active:
            rows.append({**self._rule_row(tr, s, t), **shared})
        self.n_rows += len(rows)
        return rows

    def _update(self, tr: _RuleTrack, s: dict, t: float) -> None:
        """Every sample: applying since when, MAVIS-style excursions (debounce), time near the edge."""
        g = tr.g
        v = num(s.get(g.metric))
        if not g.applies(s) or v is None:
            tr.active_since = tr.exc_t0 = tr.edge_since = None
            tr.exc_confirmed = False
            return
        if tr.active_since is None:
            tr.active_since = t
        settling = g.kind == "band" and self.phase_t is not None and t - self.phase_t < g.p["settle_s"]
        if g.past(v) > 0 and not settling:
            if tr.exc_t0 is None:
                tr.exc_t0, tr.exc_confirmed = t, False
            if not tr.exc_confirmed and t - tr.exc_t0 >= g.p["debounce_s"]:
                tr.exc_confirmed = True
                tr.breaches += 1
        else:
            tr.exc_t0, tr.exc_confirmed = None, False
        near = (abs(g.band_pos(v) or 0) >= EDGE_FRAC) if g.kind == "band" else (g.margin(v) / g.scale < 1.0)
        tr.edge_since = (tr.edge_since if tr.edge_since is not None else t) if near else None

    # ------------------------------------------------------------- per rule
    def _series(self, key: str, since_s: float, t: float, metric: str | None = None) -> list[tuple[float, float]]:
        out, ref = [], None
        for x in self.hist:
            if t - x["t"] > since_s:
                continue
            v = num(x.get(key))
            if v is None:
                continue
            if metric == "hdg":          # unwrap around the latest heading
                ref = num(self.hist[-1].get(key)) if ref is None else ref
                if ref is not None:
                    v = ref + ((v - ref + 180.0) % 360.0 - 180.0)
            out.append((x["t"], v))
        return out

    def _rule_row(self, tr: _RuleTrack, s: dict, t: float) -> dict:
        g = tr.g
        v = num(s.get(g.metric))
        rate = _slope(self._series(g.metric, RATE_S, t, g.metric))
        past = g.past(v)
        if past > 0:
            ttl = 0.0
        elif rate is None or rate == 0:
            ttl = TTL_CAP_S
        else:
            d = g.distance_ahead(v, rate)
            ttl = min(d / abs(rate), TTL_CAP_S) if math.isfinite(d) else TTL_CAP_S
        if rate is None:
            toward = None
        else:
            toward = abs(rate) / g.scale * (1 if math.isfinite(g.distance_ahead(v, rate)) else -1)
        lo, hi = g.bounds()
        last_m = self.last_callout_metric.get(g.metric)
        return {
            "t": round(t, 3), "rule_id": g.rule.get("id"), "rule_title": g.rule.get("title"),
            "rule_kind": g.kind, "metric": g.metric, "severity": g.rule.get("severity") or "caution",
            "phase": s.get("phase"), "phase_s": _r(t - self.phase_t, 1),
            "rule_active_s": _r(t - tr.active_since, 1),
            "settling": g.kind == "band" and t - self.phase_t < g.p["settle_s"],
            "value": _r(v, 2), "lo": _r(lo, 2), "hi": _r(hi, 2),
            "band_pos": _r(g.band_pos(v)), "margin": _r(g.margin(v) / g.scale),
            "in_breach": past > 0, "rate_toward": _r(toward), "time_to_limit_s": _r(ttl, 1),
            "edge_s": _r(t - tr.edge_since if tr.edge_since is not None else 0.0, 1),
            "breaches_before": tr.breaches - (1 if tr.exc_confirmed else 0),
            "since_look_rule_s": self._since_look(METRIC_ROLES.get(g.metric, ()), t),
            "since_callout_metric_s": _r(min(t - last_m, CALLOUT_CAP_S) if last_m is not None else CALLOUT_CAP_S, 1),
        }

    # ------------------------------------------------------------- shared by every rule this second
    def _since_look(self, roles, t: float):
        if not self.had_eye:
            return None
        ts = [self.last_look[r] for r in roles if r in self.last_look]
        return _r(min(t - max(ts), LOOK_CAP_S) if ts else LOOK_CAP_S, 1)

    def _shared(self, s: dict, t: float) -> dict:
        out: dict = {}
        for key, m in (("ias", "ias"), ("vs", "vs"), ("bank", "bank"), ("alt", "alt_msl")):
            sc = self.scales[m]
            tr = _slope(self._series(m, TREND_S, t))
            out[f"{key}_trend_5s"] = _r(tr / sc if tr is not None else None)
            sd = _sd([v for _, v in self._series(m, SD_S, t)])
            out[f"{key}_sd_10s"] = _r(sd / sc if sd is not None else None)
        for k in ("throttle", "elev", "ail", "rud"):
            out[k] = _r(num(s.get(k)))
        act, n_rev, seen = 0.0, 0, False
        for k in ("elev", "ail", "rud"):
            pts = self._series(k, SD_S, t)
            if len(pts) >= 2:
                seen = True
                act += sum(abs(b[1] - a[1]) for a, b in zip(pts, pts[1:])) / max(pts[-1][0] - pts[0][0], 1.0)
            vals = [v for _, v in self._series(k, 30.0, t)]
            if len(vals) >= 2:
                n_rev += _reversals(vals, REVERSAL_STEP)
        out["control_activity_10s"] = _r(act) if seen else None
        out["reversals_30s"] = n_rev if seen else None
        out.update(self._gaze(t))
        out.update(self._workload(t))
        while self.callouts and t - self.callouts[0][0] > 60.0:
            self.callouts.popleft()
        out["since_callout_s"] = _r(min(t - self.last_callout, CALLOUT_CAP_S) if self.last_callout is not None
                                    else CALLOUT_CAP_S, 1)
        out["callouts_60s"] = len(self.callouts)
        out["paused"] = s.get("paused")
        out["demo"] = bool(s.get("demo"))
        return out

    def _gaze(self, t: float) -> dict:
        keys = (["gaze_valid_10s", "gaze_spread_10s", "longest_dwell_10s"] +
                [f"share_{r}_10s" for r in GAZE_ROLES] + [f"since_look_{r}_s" for r in GAZE_ROLES])
        if not self.had_eye:
            return dict.fromkeys(keys)
        tot = valid = 0.0
        by_role: dict[str, float] = {}
        longest, run_role, run_t0, prev_t = 0.0, None, None, None
        for (te, role, usable, dt) in self.eye:
            if t - te > 10.0 or te > t:
                prev_t = te
                continue
            tot += dt
            if usable:
                valid += dt
                if role:
                    by_role[role] = by_role.get(role, 0.0) + dt
            r = role if usable else None
            if r != run_role or (prev_t is not None and te - prev_t > DWELL_GAP_S):
                run_role, run_t0 = r, te
            if r and r != "outside" and run_t0 is not None:
                longest = max(longest, te - run_t0)
            prev_t = te
        out = {"gaze_valid_10s": _r(valid / 10.0), "longest_dwell_10s": _r(longest, 1)}
        out["gaze_spread_10s"] = _r(_entropy({k: v / valid for k, v in by_role.items()})) if valid > 0 else None
        for r in GAZE_ROLES:
            out[f"share_{r}_10s"] = _r(by_role.get(r, 0.0) / valid) if valid > 0 else None
            out[f"since_look_{r}_s"] = self._since_look((r,), t)
        return out

    def _workload(self, t: float) -> dict:
        out = {"fix_rate_20s": None, "blink_rate_20s": None, "wl_z_trainee": None, "wl_trend_10s": None}
        if not self.had_eye:
            return out
        while self.fix_ends and t - self.fix_ends[0] > WL_WINDOW_S:
            self.fix_ends.popleft()
        while self.blink_ts and t - self.blink_ts[0] > WL_WINDOW_S:
            self.blink_ts.popleft()
        usable = sum(dt for (te, _r_, u, dt) in self.eye if u and 0 <= t - te <= WL_WINDOW_S)
        if usable < WL_MIN_USABLE_S:
            return out
        sig = {"fix_rate": sum(1 for x in self.fix_ends if x <= t) / usable,
               "blink_rate": sum(1 for x in self.blink_ts if x <= t) / usable * 60.0}
        out["fix_rate_20s"], out["blink_rate_20s"] = _r(sig["fix_rate"]), _r(sig["blink_rate"], 2)
        for k, v in sig.items():
            self.signals[k].append(v)
        num_ = den = 0.0
        for k, (sign, w) in WL_WEIGHTS.items():
            b = self.baselines.get(k)
            if b:
                med, spread = b[0], max(b[1] or 0.0, WL_FLOOR[k])
                num_ += w * sign * (sig[k] - med) / spread
                den += w
        if den:
            wl = num_ / den
            out["wl_z_trainee"] = _r(wl)
            self.wl_hist.append((t, wl))
            while self.wl_hist and t - self.wl_hist[0][0] > 10.0:
                self.wl_hist.popleft()
            out["wl_trend_10s"] = _r(_slope(list(self.wl_hist)))
        return out

    # ------------------------------------------------------------- after the flight
    def signal_summary(self) -> dict:
        """This flight's median of each workload signal (for the trainee's baseline)."""
        out = {}
        for k, xs in self.signals.items():
            if len(xs) >= 30:
                ys = sorted(xs)
                med = ys[len(ys) // 2] if len(ys) % 2 else (ys[len(ys) // 2 - 1] + ys[len(ys) // 2]) / 2
                mad = sorted(abs(x - med) for x in xs)
                m2 = mad[len(mad) // 2] if len(mad) % 2 else (mad[len(mad) // 2 - 1] + mad[len(mad) // 2]) / 2
                out[k] = {"median": round(med, 4), "spread": round(m2 * 1.4826, 4), "n": len(xs)}
        return out
