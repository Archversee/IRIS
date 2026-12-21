"""Self-test: python -m flightfeatures.selftest (from the repo's ml/ folder).

A made-up flight with breaches put in on purpose, then:
  1. the rule geometry agrees with MAVIS sop/evaluate.py, sample by sample
     (skipped, with a note, if MAVIS's code isn't in the repo next to it)
  2. rows never use the future: a flight cut short gives the same rows up to the cut
  3. time to limit, heading wrap-around, gaze and workload features come out right
  4. labels and the track record: the predictor warns before the breaches it can see coming
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from . import FeatureStream, TimeToLimit, WarningTracker, attach_labels, breach_onsets, track_record
from .rules import RuleGeometry
from .samples import sample_from_flight_row

T0 = 1_700_000_000.0
RULES = [
    {"id": 1, "kind": "band", "title": "Downwind speed", "metric": "ias", "target": 80, "tol_hi": 10, "tol_lo": 10,
     "phases": ["DOWNWIND"], "severity": "caution"},
    {"id": 2, "kind": "limit", "title": "Bank at most 30", "metric": "bank", "max_value": 30, "min_value": -30,
     "severity": "warning"},
    {"id": 3, "kind": "band", "title": "Downwind height", "metric": "alt_msl", "target": 1100, "tol_hi": 100,
     "tol_lo": 100, "phases": ["DOWNWIND"]},
    {"id": 4, "kind": "limit", "title": "Flap speed", "metric": "ias", "max_value": 85,
     "conditions": [{"metric": "flaps_deg", "op": ">=", "value": 10}]},
    {"id": 5, "kind": "band", "title": "Heading north", "metric": "hdg", "target": 0, "tol_hi": 10, "tol_lo": 10,
     "phases": ["BASE"]},
    {"id": 6, "kind": "event", "title": "Flaps by base", "metric": "flaps_deg", "op": ">=", "value": 10,
     "gate_phase": "BASE"},
]


def _ramp(t, a, b, v0, v1):
    if t <= a:
        return v0
    if t >= b:
        return v1
    return v0 + (v1 - v0) * (t - a) / (b - a)


def flight(dur=600.0, hz=2.0):
    """Samples (MAVIS format). Speed drifts up and breaks the band at ~160 s; bank
    goes past 30 at ~305 s; height drifts out at ~232 s; heading crosses north."""
    out = []
    n = int(dur * hz)
    for i in range(n):
        t = i / hz
        ph = "CLIMB_OUT" if t < 60 else ("DOWNWIND" if t < 400 else "BASE")
        ias = 80 + _ramp(t, 140, 160, 0, 15) - _ramp(t, 175, 195, 0, 15) + 0.3 * math.sin(t)
        bank = _ramp(t, 285, 305, 0, 35) - _ramp(t, 315, 330, 0, 35)
        alt = 1100 + _ramp(t, 200, 240, 0, 140) - _ramp(t, 250, 270, 0, 140)
        hdg = (355 + (t - 400) * 0.1) % 360 if ph == "BASE" else 200.0     # crosses north, out at 10 deg (550 s)
        flaps = 20.0 if t >= 420 else 0.0
        ias += _ramp(t, 450, 470, 0, 10) if t >= 420 else 0.0       # flap speed broken at ~ 457 s
        out.append({"t": T0 + t, "phase": ph, "ias": ias, "alt_msl": alt, "alt_agl": alt - 65, "vs": 0.0,
                    "hdg": hdg, "bank": bank, "pitch": 2.0, "flaps_deg": flaps, "rpm": 2300.0, "throttle": 0.6,
                    "on_ground": False, "elev": 0.05 * math.sin(t / 3), "ail": 0.0, "rud": 0.0,
                    "paused": False, "demo": False})
    return out


def feed(stream: FeatureStream, samples, eye=True, until=None):
    """Interleave flight samples with a 30 Hz eye feed and a callout, like IRIS does."""
    rows = []
    roles = ["airspeed", "attitude", "outside", "altimeter", "outside", "outside"]
    i = 0                                                      # eye sample number, 30 Hz
    for s in samples:
        if until is not None and s["t"] > until:
            break
        while eye and T0 + i / 30 <= s["t"]:
            et = T0 + i / 30
            stream.add_eye(et, roles[(i // 15) % len(roles)], True)
            if i % 9 == 8:                                     # a fixation ends every 0.3 s
                stream.add_fixation(et)
            if i % 120 == 0:                                   # a blink every 4 s
                stream.add_blink(et)
            i += 1
        if abs(s["t"] - (T0 + 170)) < 1e-6:
            stream.add_callout(s["t"], "SPEED_HIGH", "ias")
        rows += stream.step(s)
    return rows


def check(cond, what, fails):
    print(("  ok    " if cond else "  FAIL  ") + what)
    if not cond:
        fails.append(what)


def parity_with_mavis(samples, fails):
    root = Path(__file__).resolve().parents[2] / "MAVIS" / "ai-instructor"
    if not (root / "sop" / "evaluate.py").is_file():
        print("  skip  MAVIS sop/evaluate.py not found next to ml/: geometry parity not checked")
        return None
    sys.path.insert(0, str(root))
    try:
        from sop.evaluate import RuleEvaluator, sample_from_flight_row as mavis_row
    finally:
        sys.path.remove(str(root))
    for strict in ("lenient", "standard", "strict"):
        ev = RuleEvaluator(RULES, strict)
        geos = [RuleGeometry(r, strict) for r in RULES]
        bad = 0
        for s in samples:
            for st, g in zip(ev.states, geos):
                if not g.predicted:
                    continue
                if ev._applies(st.rule, s) != g.applies(s):
                    bad += 1
                v = s.get(g.metric)
                if v is not None and abs(ev._past(st.rule, float(v)) - g.past(float(v))) > 1e-9:
                    bad += 1
            ev.step(s)
        check(bad == 0, f"applies / how far outside agree with MAVIS on every sample ({strict})", fails)
        fs = FeatureStream(RULES, strictness=strict)
        for s in samples:
            fs.step(s)
        mv = {r["rule_id"]: len(r["violations"]) for r in ev.results()}
        mine = {tr.g.rule["id"]: tr.breaches for tr in fs.tracks}
        check(all(mv[k] == v for k, v in mine.items()),
              f"breaches counted (debounce, settling) agree with MAVIS ({strict}): {mine}", fails)
    row = {"ts": T0, "altitude_ft": 1100.0, "airspeed_kt": 80.0, "vertical_speed_fpm": -50.0,
           "heading_true_deg": 10.0, "bank_deg": 3.0, "pitch_deg": 1.0, "flaps_handle_pct": 50.0,
           "throttle_pct": 60.0, "rpm": 2300.0, "phase": "DOWNWIND", "on_ground": None}
    a, b = mavis_row(row, 65.0), sample_from_flight_row(row, 65.0)
    check(all(a[k] == b[k] for k in a), "flight_data row -> sample agrees with MAVIS", fails)
    ev = RuleEvaluator(RULES, "standard")
    for s in samples:
        ev.step(s)
    return ev.results()


def main() -> int:
    fails: list[str] = []
    samples = flight()
    print("geometry vs MAVIS")
    results = parity_with_mavis(samples, fails)

    print("rows")
    rows = feed(FeatureStream(RULES), samples)
    check(len(rows) > 0 and all(r["rule_kind"] in ("band", "limit") for r in rows), "only band / limit rows", fails)
    check(not any(r["rule_id"] == 1 and r["phase"] != "DOWNWIND" for r in rows), "a phase rule only in its phase", fails)
    check(not any(r["rule_id"] == 4 for r in rows if r["t"] < T0 + 420), "a conditional rule only while it holds", fails)
    secs = [r["t"] for r in rows if r["rule_id"] == 2]
    check(all(b - a <= 1.01 for a, b in zip(secs, secs[1:])) and len(secs) >= 590, "one row a second per rule", fails)

    cut = T0 + 300.0
    part = feed(FeatureStream(RULES), samples, until=cut)
    full = [r for r in rows if r["t"] <= cut]
    check(part == full, f"no peeking ahead: {len(part)} rows up to the cut are identical", fails)

    r147 = next(r for r in rows if r["rule_id"] == 1 and abs(r["t"] - (T0 + 147)) < 0.6)
    check(r147["time_to_limit_s"] is not None and 4.0 <= r147["time_to_limit_s"] <= 9.0,
          f"time to limit on the speed ramp ({r147['time_to_limit_s']} s, about 6.3 expected)", fails)
    check(r147["rate_toward"] is not None and 0.08 < r147["rate_toward"] < 0.22,
          f"rate toward the edge in s_m/s ({r147['rate_toward']}, 0.15 +- noise expected)", fails)
    r100 = next(r for r in rows if r["rule_id"] == 1 and abs(r["t"] - (T0 + 100)) < 0.6)
    check(r100["time_to_limit_s"] == 30.0 and abs(r100["band_pos"] or 0) < 0.1, "steady: 30 s and centred", fails)
    g = RuleGeometry(RULES[4])
    check(abs(g.margin(355.0) - 5.0) < 1e-9 and g.past(345.0) == 5.0, "heading wraps around north", fails)
    rb = [r for r in rows if r["rule_id"] == 2 and r["in_breach"]]
    check(rb and all(r["time_to_limit_s"] == 0.0 for r in rb), "in breach: time to limit 0", fails)

    r180 = next(r for r in rows if r["rule_id"] == 2 and abs(r["t"] - (T0 + 180)) < 0.6)
    check(r180["since_callout_s"] is not None and 9.0 <= r180["since_callout_s"] <= 11.0
          and r180["callouts_60s"] == 1, "callouts: since / how many", fails)
    rs = next(r for r in rows if r["rule_id"] == 1 and abs(r["t"] - (T0 + 180)) < 0.6)
    check(rs["since_callout_metric_s"] is not None and rs["since_callout_metric_s"] < 11, "callout about this value", fails)
    check(r180["gaze_valid_10s"] and r180["gaze_valid_10s"] > 0.95, f"gaze valid ({r180['gaze_valid_10s']})", fails)
    check(abs((r180["share_outside_10s"] or 0) - 0.5) < 0.06, f"share outside ({r180['share_outside_10s']}, 0.5)", fails)
    check(r180["since_look_airspeed_s"] is not None and r180["since_look_airspeed_s"] <= 3.0, "since a look at the ASI", fails)
    check(r180["gaze_spread_10s"] is not None and 0.5 < r180["gaze_spread_10s"] <= 1.0, "gaze spread", fails)
    check(r180["fix_rate_20s"] is not None and abs(r180["fix_rate_20s"] - 3.33) < 0.2,
          f"fixations / s ({r180['fix_rate_20s']}, 3.33)", fails)
    check(r180["wl_z_trainee"] is None, "no trainee baseline -> no workload z", fails)
    based = feed(FeatureStream(RULES, baselines={"fix_rate": (3.0, 0.5), "blink_rate": (20.0, 5.0)}), samples,
                 until=T0 + 181)
    rz = next(r for r in based if r["rule_id"] == 2 and abs(r["t"] - (T0 + 180)) < 0.6)
    check(rz["wl_z_trainee"] is not None and rz["wl_z_trainee"] > 0, f"workload vs own baseline ({rz['wl_z_trainee']})",
          fails)
    noeye = feed(FeatureStream(RULES), samples, eye=False, until=T0 + 200)
    check(all(r["gaze_valid_10s"] is None and r["since_look_rule_s"] is None for r in noeye),
          "no eye tracker: gaze features are empty, not zero", fails)

    print("labels and track record")
    if results is None:       # labels come from MAVIS's checks of the flight
        print("  skip  needs MAVIS sop/evaluate.py for the flight's breaches")
        print("\n" + ("all passed (some skipped)" if not fails else f"{len(fails)} FAILED"))
        return 1 if fails else 0
    on = breach_onsets(results)
    attach_labels(rows, on)
    first = on[1]["onsets"][0]
    rl = next(r for r in rows if r["rule_id"] == 1 and 3 <= first - r["t"] <= 4.5)
    check(rl["breach_in_5s"] and rl["breach_in_10s"] and rl["breach_in_20s"], "breach coming: labels true", fails)
    rl = next(r for r in rows if r["rule_id"] == 1 and 12 <= first - r["t"] <= 13.5)
    check(not rl["breach_in_5s"] and not rl["breach_in_10s"] and rl["breach_in_20s"], "12 s out: only the 20 s label", fails)
    check(all(r["breach_in_20s"] is None for r in rows if r["rule_id"] == 6), "rules not predicted: no labels", fails)
    model, wt = TimeToLimit(), WarningTracker()
    watched: dict = {}
    for r in rows:
        p = model.predict(r)
        wt.feed(r, p)
        k = r["rule_id"]
        watched[k] = watched.get(k, 0) + 1
    tr = track_record(wt.warnings, on, watched=watched)
    print(f"        breaches {tr['breaches']}, caught {tr['caught']}, median lead {tr['median_lead_s']} s, "
          f"warnings {tr['warnings']} ({tr['right']} right)")
    check(tr["breaches"] >= 4, "every planted breach found", fails)
    check(tr["caught"] == tr["breaches"], "warned before each ramp-up breach", fails)
    check(tr["median_lead_s"] is not None and tr["median_lead_s"] >= 2.0, "warnings come at least 2 s early", fails)
    check(tr["false_alarms"] == 0, "no false alarms on a steady flight", fails)
    check(model.predict({"in_breach": True}) is None, "nothing predicted while already broken", fails)

    print("\n" + ("all passed" if not fails else f"{len(fails)} FAILED"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
