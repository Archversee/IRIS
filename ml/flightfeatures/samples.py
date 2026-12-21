"""One sample format for both sides: MAVIS telemetry names and units (sop/schema.py
METRICS), plus the controls.

    {"t": 1712345678.2, "phase": "DOWNWIND", "ias": 78.0, "alt_msl": 1104.0, "alt_agl": 1039.0,
     "vs": -40.0, "hdg": 203.0, "bank": -2.0, "pitch": 1.5, "flaps_deg": 0.0, "rpm": 2350.0,
     "throttle": 0.62, "on_ground": False, "elev": 0.05, "ail": -0.02, "rud": 0.0,
     "paused": False, "demo": False}

sample_from_flight_row is MAVIS sop/evaluate.py's (the self-test checks they
agree), with the controls added. A value that wasn't recorded is None.
"""
from __future__ import annotations

from .rules import num

GROUND_AGL_FT = 12.0          # same as MAVIS adapters/sim_replay.py / sop/evaluate.py


def sample_from_flight_row(row: dict, elevation_ft: float | None = None, flaps_full_deg: float = 30.0) -> dict:
    """One IRIS flight_data row -> sample. alt_agl needs the field elevation;
    flaps fall back to handle % when the angle wasn't recorded; throttle % -> 0..1."""
    f = lambda k: num(row.get(k))     # noqa: E731
    alt = f("altitude_ft")
    agl = alt - elevation_ft if (alt is not None and elevation_ft is not None) else None
    flaps = f("flaps_deg")
    if flaps is None and f("flaps_handle_pct") is not None:
        flaps = f("flaps_handle_pct") / 100.0 * flaps_full_deg
    thr = f("throttle_pct")
    on_ground = row.get("on_ground")
    if on_ground is None and agl is not None:
        on_ground = agl < GROUND_AGL_FT
    ts = row.get("ts")
    t = ts.timestamp() if hasattr(ts, "timestamp") else float(ts or 0.0)
    return {
        "t": t, "phase": row.get("phase"),
        "ias": f("airspeed_kt"), "alt_msl": alt, "alt_agl": agl,
        "vs": f("vertical_speed_fpm"), "hdg": f("heading_true_deg"),
        "bank": f("bank_deg"), "pitch": f("pitch_deg"), "flaps_deg": flaps,
        "rpm": f("rpm"), "throttle": thr / 100.0 if thr is not None else None,
        "on_ground": None if on_ground is None else bool(on_ground),
        "elev": f("elevator_position"), "ail": f("aileron_position"), "rud": f("rudder_position"),
        "paused": bool(row.get("sim_paused")) if row.get("sim_paused") is not None else None,
        "demo": bool(row.get("demo")),
    }


def sample_from_telemetry(tel: dict, phase: str | None, *, demo: bool = False) -> dict:
    """MAVIS Telemetry.as_dict() -> sample (live)."""
    s = {k: tel.get(k) for k in ("ias", "alt_msl", "alt_agl", "vs", "hdg", "bank", "pitch", "flaps_deg",
                                 "rpm", "throttle", "on_ground")}
    s.update(t=float(tel.get("t") or 0.0), phase=phase, elev=tel.get("elevator"), ail=tel.get("aileron"),
             rud=tel.get("rudder"), paused=None, demo=demo)
    return s
