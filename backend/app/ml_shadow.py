"""The silent early-warning test, and training rows, for recorded flights
(docs/ML_DATA_FORMAT.md §4, §11 step 4).

A recorded flight is replayed through the shared feature code
(ml/flightfeatures -- the same code MAVIS runs live) and the baseline
predictor (TimeToLimit: "at this rate, the limit is N s away"). Nothing is
said to anyone: this only records what it WOULD have said and checks that
against the breaches MAVIS's rule check found.

  run(session_id)        compute (or reuse) the flight's shadow run: stores
                         shadow_runs + shadow_predictions, updates the
                         trainee's baseline (trainee_baselines)
  build(conn, sid, ...)  the flight's dataset-A rows with labels and context
                         (for the export)

A run is redone when the flight's data, its rule check (a re-check, the
instructor's verdicts) or the predictor change (the fingerprint).

Labels come from the flight's latest rule check: no check -> no run (the
flight is reported as "not checked yet"). MAVIS's own demonstration flying
(flight event kind 'demo') is never counted: no warnings, no breaches.
"""
from __future__ import annotations

import hashlib
import json
import logging
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import yaml

from . import aoi_layouts, db, ml_models, skills
from .aoi_roles import role_of
from .config import settings
from .incidents import _t, gaze_target
from .workload import _usable as eye_usable, blinks, fixations

_ML = Path(__file__).resolve().parents[2] / "ml"
if str(_ML) not in sys.path:
    sys.path.insert(0, str(_ML))
import flightfeatures as ff  # noqa: E402

log = logging.getLogger(__name__)

MODEL = ff.TimeToLimit()
STORE_P20 = 0.05            # seconds with less risk than this aren't stored (they'd be most of the flight)
BASELINE_FLIGHTS = 10
SCHEMA_FILE = Path(__file__).resolve().parents[2] / "db" / "schema_ml.sql"

_FLIGHT_COLS = ("ts, altitude_ft, airspeed_kt, vertical_speed_fpm, heading_true_deg, pitch_deg, bank_deg, "
                "throttle_pct, flaps_handle_pct, elevator_position, rudder_position, sim_paused")
_MAVIS_COLS = ", phase, rpm, flaps_deg, on_ground, aileron_position"
_EYE_COLS = "ts, blink, gaze_quality, fixation_id, gaze_dir_x, gaze_dir_y, gaze_dir_z, aoi, gaze_point_x, gaze_point_y"


async def ensure_schema() -> None:
    try:
        async with db.acquire() as conn:
            await conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
    except Exception as e:      # flight_events / coaching_events not created yet: never block startup
        log.warning("ML schema (db/schema_ml.sql) not applied: %s", e)


# ------------------------------------------------------------------ aircraft profile
def _profile(profile_id: str | None) -> dict:
    if not profile_id:
        return {}
    p = Path(settings.mavis_lessons_dir).parent / "profiles" / "aircraft" / f"{profile_id}.yaml"
    try:
        return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _flaps_full(prof: dict) -> float:
    det = (prof.get("flaps") or {}).get("detents_deg") or [30]
    try:
        return float(max(det))
    except (TypeError, ValueError):
        return 30.0


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


def _key(x: dict):
    return x.get("rule_id") if x.get("rule_id") is not None else x.get("rule_title")


# ------------------------------------------------------------------ load one flight
async def _load(conn, sid: UUID) -> dict | None:
    sess = await conn.fetchrow("select * from sessions where id = $1", sid)
    if not sess:
        return None
    try:                        # flights saved before skill codes existed get theirs now
        await skills.fill(conn, sid)
    except Exception as e:
        log.debug("skill codes not filled for %s: %s", sid, e)
    ev = await conn.fetchrow("select id, strictness, rules, elevation_ft, aircraft_profile, lesson_id, rule_set_ids "
                             "from flight_evaluations where session_id = $1 order by created_at desc limit 1", sid)
    res = []
    if ev:
        res = [dict(r) for r in await conn.fetch(
            "select rule_id, title, kind, metric, severity, verdict, violations, instructor_verdict "
            "from rule_results where evaluation_id = $1 order by sort_order, id", ev["id"])]
        for r in res:
            r["violations"] = _j(r["violations"]) or []
    try:
        fl = await conn.fetch(f"select {_FLIGHT_COLS}{_MAVIS_COLS} from flight_data where session_id = $1 order by ts",
                              sid)
    except Exception:            # an IRIS-only database without MAVIS's columns
        fl = await conn.fetch(f"select {_FLIGHT_COLS} from flight_data where session_id = $1 order by ts", sid)
    events = [dict(r) for r in await conn.fetch(
        "select seq, event_id, label, kind, phase, start_ts, end_ts, skill_codes from flight_events "
        "where session_id = $1 order by seq", sid)]
    eye = [dict(r) for r in await conn.fetch(
        f"select {_EYE_COLS} from eye_tracking_data where session_id = $1 order by ts", sid)]
    zones = await aoi_layouts.zones_for_session(conn, sid) if eye else []     # the plane's AOI layout
    calls = [dict(r) for r in await conn.fetch(
        "select ts, code, data from coaching_events where session_id = $1 and who is distinct from 'trainee' "
        "order by ts", sid)]
    return {"session": dict(sess), "ev": dict(ev) if ev else None, "results": res, "flight": [dict(r) for r in fl],
            "events": events, "eye": eye, "zones": zones, "callouts": calls}


def _fingerprint(d: dict, version: str = MODEL.version) -> str:
    ev, fl = d["ev"], d["flight"]
    verdicts = [(r["rule_id"], r["title"], r["instructor_verdict"]) for r in d["results"]]
    raw = json.dumps([version, ff.FORMAT_VERSION, str(ev["id"]) if ev else None, len(fl),
                      fl[-1]["ts"].isoformat() if fl else None, len(d["eye"]), len(d["callouts"]), verdicts,
                      d.get("baseline_from")], default=str)
    return hashlib.sha1(raw.encode()).hexdigest()


async def _baseline_before(conn, sess: dict) -> tuple[dict, list]:
    """The trainee's own eye-signal baseline from their flights BEFORE this one: {signal: (median, spread)}."""
    uid = sess.get("pilot_user_id")
    if not uid:
        return {}, []
    started = sess.get("started_at") or sess.get("created_at")
    rows = await conn.fetch(
        "select r.session_id, r.signals from shadow_runs r join sessions s on s.id = r.session_id "
        "where s.pilot_user_id = $1 and r.model_version = $2 and r.format_version = $3 and s.id <> $4 "
        "and coalesce(s.started_at, s.created_at) < $5 and r.signals <> '{}'::jsonb "
        "order by coalesce(s.started_at, s.created_at) desc limit $6",
        uid, MODEL.version, ff.FORMAT_VERSION, sess["id"], started, BASELINE_FLIGHTS)
    return _combine([(r["session_id"], _j(r["signals"])) for r in rows])


def _combine(flights: list[tuple]) -> tuple[dict, list]:
    out, used = {}, set()
    for sig in ("fix_rate", "blink_rate"):
        meds = [(sid, s[sig]) for sid, s in flights if s and s.get(sig)]
        if meds:
            out[sig] = (statistics.median(m["median"] for _, m in meds),
                        statistics.median(m["spread"] for _, m in meds), len(meds))
            used.update(sid for sid, _ in meds)
    return out, sorted(used, key=str)


# ------------------------------------------------------------------ replay one flight
def _demo_spans(events: list[dict]) -> list[tuple[float, float]]:
    return [(e["start_ts"].timestamp(), e["end_ts"].timestamp() if e["end_ts"] else float("inf"))
            for e in events if e.get("kind") == "demo"]


def _in(spans, t) -> bool:
    return any(a <= t < b for a, b in spans)


def replay(d: dict, baselines: dict) -> tuple[list[dict], ff.FeatureStream]:
    """The flight through FeatureStream, everything in time order. -> (rows, stream)."""
    ev, sess = d["ev"], d["session"]
    prof = _profile(ev.get("aircraft_profile") or sess.get("aircraft_profile"))
    rules = _j(ev["rules"]) or []
    fs = ff.FeatureStream(rules, strictness=ev.get("strictness"), scales=prof.get("ml_scales"),
                          baselines={k: v[:2] for k, v in baselines.items()})
    demo = _demo_spans(d["events"])
    items: list[tuple] = []         # (t, order, kind, payload); the flight sample comes last at the same t
    for r in d["flight"]:
        s = ff.sample_from_flight_row(r, ev.get("elevation_ft"), _flaps_full(prof))
        s["demo"] = _in(demo, s["t"])
        items.append((s["t"], 2, "s", s))
    eye = d["eye"]
    if eye:
        for e in eye:
            t = _t(e["ts"])
            ok = eye_usable(e)
            role = role_of(gaze_target(e, d["zones"])) if ok else None
            items.append((t, 0, "e", (role, ok)))
        fx, _src = fixations(eye)
        for f in fx:
            items.append((f["t1"], 1, "f", None))
        for b in blinks(eye):
            items.append((b, 1, "b", None))
    for c in d["callouts"]:
        data = _j(c.get("data")) or {}
        items.append((_t(c["ts"]), 1, "c", (c.get("code"), data.get("metric") if isinstance(data, dict) else None)))
    items.sort(key=lambda x: (x[0], x[1]))
    rows = []
    for t, _o, kind, p in items:
        if kind == "s":
            rows += fs.step(p)
        elif kind == "e":
            fs.add_eye(t, p[0], p[1])
        elif kind == "f":
            fs.add_fixation(t)
        elif kind == "b":
            fs.add_blink(t)
        else:
            fs.add_callout(t, p[0], p[1])
    return rows, fs


def _onsets(d: dict) -> dict:
    """Breach starts from the flight's rule check, without MAVIS's demonstration flying."""
    on = ff.breach_onsets(d["results"])
    demo = _demo_spans(d["events"])
    for o in on.values():
        keep = [(a, b) for a, b in o["spans"] if not _in(demo, a)]
        o["spans"], o["onsets"] = keep, [a for a, _ in keep]
    return on


# ------------------------------------------------------------------ the shadow run
async def run(session_id: UUID, *, force: bool = False) -> dict:
    """The flight's shadow runs -- the trend check and, if there is one, the trained model in use
    (app/ml_models.py) -- computed if missing or out of date. -> the trend check's shadow_runs row."""
    trained = await ml_models.active()
    async with db.acquire() as conn:
        d = await _load(conn, session_id)
        if d is None:
            raise LookupError("No such flight")
        base, used = await _baseline_before(conn, d["session"])
        d["baseline_from"] = used
        fps = {MODEL.version: _fingerprint(d)}
        if trained is not None:
            fps[trained.version] = _fingerprint(d, trained.version)
        old = {r["model_version"]: r for r in await conn.fetch(
            "select * from shadow_runs where session_id = $1 and model_version = any($2)", session_id, list(fps))}
        stale = [v for v, fp in fps.items() if force or v not in old or old[v]["fingerprint"] != fp]
        if not stale:
            return _out(old[MODEL.version])
        ctx = await _context(conn, d, used) if d["ev"] is not None else {}
    err = None
    if d["ev"] is None:
        err = "not_checked"
    elif not d["flight"]:
        err = "no_flight_data"
    rows, signals, out = [], {}, {}
    if err is None:
        rows, fs = replay(d, base)
        signals = fs.signal_summary()
        onsets = _onsets(d)
        if MODEL.version in stale:
            out[MODEL.version] = _score(session_id, rows, MODEL.version, MODEL.name, MODEL.predict, onsets)
        if trained is not None and trained.version in stale:
            for r in rows:
                r.update(ctx)
            from flightmodel.events import p10
            probs = trained.predict_rows(rows)
            prob = {id(r): float(x) for r, x in zip(rows, probs)}

            def pred(r, _thr=trained.threshold):
                if r.get("in_breach"):
                    return None
                return {"p5": None, "p10": p10(prob[id(r)], _thr), "p20": None}
            out[trained.version] = _score(session_id, rows, trained.version, trained.info.get("name") or "Test model",
                                          pred, onsets, store=lambda p: p["p10"] is not None and p["p10"] >= 0.1)
    else:
        out = {v: ([], {}, None) for v in stale}
    result = None
    async with db.acquire() as conn:
        async with conn.transaction():
            for version, (preds, watched, record) in out.items():
                await conn.execute("delete from shadow_predictions where session_id = $1 and model_version = $2",
                                   session_id, version)
                if preds:
                    await conn.copy_records_to_table(
                        "shadow_predictions", records=preds,
                        columns=["session_id", "model_version", "t", "rule_id", "rule_title", "metric", "p5", "p10",
                                 "p20", "time_to_limit_s", "warned"])
                row = await conn.fetchrow(
                    "insert into shadow_runs (session_id, model_version, format_version, evaluation_id, fingerprint, "
                    "n_rows, rule_seconds, signals, record, error, created_at) "
                    "values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, now()) "
                    "on conflict (session_id, model_version) do update set format_version = excluded.format_version, "
                    "evaluation_id = excluded.evaluation_id, fingerprint = excluded.fingerprint, n_rows = excluded.n_rows, "
                    "rule_seconds = excluded.rule_seconds, signals = excluded.signals, record = excluded.record, "
                    "error = excluded.error, created_at = now() returning *",
                    session_id, version, ff.FORMAT_VERSION, d["ev"]["id"] if d["ev"] else None, fps[version],
                    len(rows), json.dumps({str(k): v for k, v in watched.items()}), json.dumps(signals),
                    json.dumps(record, default=str) if record is not None else None, err)
                if version == MODEL.version:
                    result = row
            if signals and d["session"].get("pilot_user_id") and MODEL.version in out:
                await _update_baseline(conn, d["session"]["pilot_user_id"])
        if result is None:
            result = await conn.fetchrow("select * from shadow_runs where session_id = $1 and model_version = $2",
                                         session_id, MODEL.version)
    for version, (_p, _w, record) in out.items():
        log.info("shadow run %s (%s): %s", session_id, version,
                 err or f"{len(rows)} rows, {record['breaches']} breaches, {record['caught']} warned of, "
                         f"{record['warnings']} warnings")
    return _out(result)


def _score(session_id, rows, version, name, predict, onsets, store=None):
    """One predictor over the flight's rows: (predictions to store, rule seconds watched, track record)."""
    wt = ff.WarningTracker()
    preds, watched = [], {}
    store = store or (lambda p: p["p20"] >= STORE_P20)
    for r in rows:
        p = predict(r)
        w = wt.feed(r, p)
        if not r["demo"] and not r["paused"]:
            k = _key(r)
            watched[k] = watched.get(k, 0) + 1          # rows are a second apart
        if (p and store(p)) or w:
            preds.append((session_id, version, datetime.fromtimestamp(r["t"], tz=timezone.utc),
                          r["rule_id"], r["rule_title"] or "(untitled rule)", r["metric"],
                          p["p5"] if p else None, p["p10"] if p else None, p["p20"] if p else None,
                          r["time_to_limit_s"], w is not None))
    record = ff.track_record(wt.warnings, onsets, watched=watched)
    record["model"] = {"version": version, "name": name}
    return preds, watched, record


async def _context(conn, d: dict, used: list) -> dict:
    """The flight-level columns of its rows (the ones a trained model also uses)."""
    sess, ev = d["session"], d["ev"]
    started = sess.get("started_at") or sess.get("created_at")
    prev = await conn.fetchval(
        "select max(coalesce(started_at, created_at)) from sessions where pilot_user_id = $1 and "
        "coalesce(started_at, created_at) < $2", sess.get("pilot_user_id"), started) if sess.get("pilot_user_id") else None
    return {"lesson_id": ev.get("lesson_id") or sess.get("lesson_id"), "strictness": ev.get("strictness"),
            "days_since_last_flight": round((started - prev).total_seconds() / 86400, 2) if prev and started else None,
            "has_eye": bool(d["eye"]), "baseline_flights": len(used)}


async def _update_baseline(conn, user_id: UUID) -> None:
    """trainee_baselines = the trainee's last BASELINE_FLIGHTS flights with eye data (for live use)."""
    rows = await conn.fetch(
        "select r.session_id, r.signals from shadow_runs r join sessions s on s.id = r.session_id "
        "where s.pilot_user_id = $1 and r.model_version = $2 and r.format_version = $3 and r.signals <> '{}'::jsonb "
        "order by coalesce(s.started_at, s.created_at) desc limit $4",
        user_id, MODEL.version, ff.FORMAT_VERSION, BASELINE_FLIGHTS)
    base, used = _combine([(r["session_id"], _j(r["signals"])) for r in rows])
    for sig, (med, spread, n) in base.items():
        await conn.execute(
            "insert into trainee_baselines (user_id, signal, median, spread, n_flights, sessions, format_version, "
            "updated_at) values ($1, $2, $3, $4, $5, $6, $7, now()) on conflict (user_id, signal) do update set "
            "median = excluded.median, spread = excluded.spread, n_flights = excluded.n_flights, "
            "sessions = excluded.sessions, format_version = excluded.format_version, updated_at = now()",
            user_id, sig, med, spread, n, used, ff.FORMAT_VERSION)


async def refresh_baseline(user_id: UUID) -> None:
    """After a flight is deleted: the trainee's baseline without it (a trainee with no eye data left keeps none)."""
    try:
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.execute("delete from trainee_baselines where user_id = $1", user_id)
                await _update_baseline(conn, user_id)
    except Exception as e:      # schema_ml.sql not applied: nothing to refresh
        log.debug("trainee baseline not refreshed: %s", e)


def _out(r) -> dict:
    o = dict(r)
    for k in ("rule_seconds", "signals", "record"):
        o[k] = _j(o.get(k))
    o["session_id"] = str(o["session_id"])
    o["evaluation_id"] = str(o["evaluation_id"]) if o.get("evaluation_id") else None
    o["created_at"] = o["created_at"].isoformat() if o.get("created_at") else None
    return o


# ------------------------------------------------------------------ dataset A for export
async def build(conn, session_id: UUID) -> tuple[list[dict], dict]:
    """The flight's training rows: features + labels + context. -> (rows, info).
    Run run() for the flight's earlier flights first, so its workload baseline exists."""
    d = await _load(conn, session_id)
    if d is None or d["ev"] is None or not d["flight"]:
        return [], {"skipped": "not_checked" if d and d["ev"] is None else "no_flight_data"}
    base, used = await _baseline_before(conn, d["session"])
    rows, _fs = replay(d, base)
    if not rows:
        return [], {"skipped": "no_rule_with_data"}       # no band / limit rule applied with its value recorded
    ff.attach_labels(rows, _onsets(d))
    sess, ev = d["session"], d["ev"]
    anon = await conn.fetchval("select anon_id from users where id = $1", sess.get("pilot_user_id")) \
        if sess.get("pilot_user_id") else None
    instructor = await conn.fetchval("select i.anon_id from users u join users i on i.id = u.instructor_id "
                                     "where u.id = $1", sess.get("pilot_user_id")) if sess.get("pilot_user_id") else None
    rules_hash = hashlib.sha1(json.dumps(_j(ev["rules"]), sort_keys=True, default=str).encode()).hexdigest()[:12]
    steps = [(e["start_ts"].timestamp(), e["end_ts"].timestamp() if e["end_ts"] else float("inf"), e)
             for e in d["events"]]
    ctx = {**await _context(conn, d, used),
        "format_version": ff.FORMAT_VERSION, "session_id": str(session_id),
        "trainee_key": str(anon) if anon else None, "instructor_key": str(instructor) if instructor else None,
        "school_id": str(sess["school_id"]) if sess.get("school_id") else None,
        "aircraft_profile": ev.get("aircraft_profile") or sess.get("aircraft_profile"),
        "sim_source": sess.get("sim_source"), "sim_adapter": sess.get("sim_adapter"),
        "mavis_version": sess.get("mavis_version"), "mode": sess.get("mode"), "rules_hash": rules_hash,
        "clock_synced": bool(sess.get("eye_clock_corrected")) if sess.get("eye_clock_corrected") is not None else None,
    }
    for r in rows:
        st = next((e for a, b, e in steps if a <= r["t"] < b), None)
        r.update(ctx)
        r["step_id"] = st["event_id"] if st else None
        r["step_kind"] = st["kind"] if st else None
        r["skill_codes"] = "|".join(st["skill_codes"] or []) if st and st.get("skill_codes") else None
        p = MODEL.predict(r)
        r["ttl_p10"] = p["p10"] if p else None              # the baseline's own guess, to compare a model with
    return rows, {"rows": len(rows), "baseline_flights": len(used)}
