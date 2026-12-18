"""The ML test page's job: made-up flights -> the ML test -> a trained model in use
(docs/ML_DATA_FORMAT.md §14).

One button (admins) runs, in the background (a few minutes):

  1. generate   N made-up flights IN MEMORY (ml/synthetic/synth_flights.py),
                each checked by MAVIS's own rule engine. They are never written to
                sessions / flight_data / eye_tracking_data / rule_results or any other
                flight table: nothing made up can reach Sessions, Review, Progress,
                Sign-off, the silent test of real flights, or an export.
  2. replay     each through the same feature code as real flights
                (ml/flightfeatures via app/ml_shadow.replay): dataset A, with labels
  3. test       trend baseline against trained models (ml/flightmodel), split by
                trainee; the same would-be warning rule as the silent test
  4. leak check the same flights in a "null world" where gaze means nothing: the
                full model must not beat the trend-only one there
  5. train      the better model on all of them -> ml_models, made active: from then
                on it runs silently on every real flight next to the trend check
  6. real check that model and the baseline scored on your real checked flights

Kept (only what the page shows): ml_lab_runs.summary, the latest run's flights in
ml_lab_flights (1 s series, breaches, would-be warnings), the model in ml_models.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from . import db, ml_models, ml_shadow
from .ml_shadow import ff

log = logging.getLogger(__name__)
SYN = Path(__file__).resolve().parents[2] / "ml" / "synthetic"
MIN_FLIGHTS, MAX_FLIGHTS = 30, 1000
JOB: dict = {"run_id": None}                      # the run in progress (one at a time)


def _synth():
    if str(SYN) not in sys.path:
        sys.path.insert(0, str(SYN))
    import synth_flights
    return synth_flights


async def ensure_schema() -> None:
    """A run still marked running from before a restart didn't finish."""
    try:
        async with db.acquire() as conn:
            await conn.execute("update ml_lab_runs set status = 'failed', error = 'IRIS was restarted during the run', "
                               "finished_at = now() where status = 'running'")
    except Exception as e:
        log.debug("ml_lab_runs not ready: %s", e)


# ------------------------------------------------------------------ one made-up flight -> what replay() takes
def _flight_dict(f: dict, zones: list[dict]) -> dict:
    sim, L, T0 = f["sim"], f["rules"], f["when"].timestamp()
    ts = lambda t: datetime.fromtimestamp(t, tz=timezone.utc)   # noqa: E731
    return {
        "session": {"aircraft_profile": L["aircraft_profile"]},
        "ev": {"id": None, "rules": L["rules"], "strictness": "standard", "elevation_ft": L["elevation_ft"],
               "aircraft_profile": L["aircraft_profile"], "lesson_id": f["lesson"]},
        "results": f["results"],
        "flight": [{"ts": ts(x["t"]), "altitude_ft": x["alt_msl"], "airspeed_kt": x["ias"],
                    "vertical_speed_fpm": x["vs"], "heading_true_deg": x["hdg"], "pitch_deg": x["pitch"],
                    "bank_deg": x["bank"], "throttle_pct": x["throttle"] * 100,
                    "flaps_handle_pct": x["flaps_deg"] / 30 * 100, "elevator_position": x["elev"],
                    "rudder_position": x["rud"], "aileron_position": x["ail"], "sim_paused": False,
                    "phase": x["phase"], "rpm": x["rpm"], "flaps_deg": x["flaps_deg"], "on_ground": x["on_ground"]}
                   for x in sim.rows],
        "events": [{"event_id": e["event_id"], "kind": e["kind"], "start_ts": ts(T0 + e["t0"]),
                    "end_ts": ts(T0 + e["t1"]), "skill_codes": None} for e in sim.events],
        "eye": [{"ts": ts(T0 + e["t"]), "blink": e["blink"], "gaze_quality": e["q"], "fixation_id": e["fix"],
                 "gaze_dir_x": 0.02, "gaze_dir_y": -0.03, "gaze_dir_z": -0.999, "aoi": e["aoi"] or None,
                 "gaze_point_x": e["x"], "gaze_point_y": e["y"]} for e in sim.eye],
        "zones": zones,
        "callouts": [{"ts": ts(T0 + c["t"]), "code": c["code"], "data": c["details"]} for c in sim.calls],
    }


def _flights_to_dataset(n, seed, null, progress, p0, p1, keep_views):
    """Generate, replay and label. -> (Dataset, onsets per flight index, flight meta, trainee labels)."""
    from flightmodel import Dataset
    synth = _synth()
    (school, instr, trainees), it = synth.generate(n, seed, null)
    zones = [{"name": z[0], "x1": z[1], "y1": z[2], "x2": z[3], "y2": z[4]} for z in synth.ZONES.values()]
    label = {t["key"]: f"Trainee {t['n']:02d}" for t in trainees}
    ds = Dataset()
    onsets, meta = {}, []
    signals: dict = defaultdict(list)
    last: dict = {}
    for i, f in enumerate(it):
        tk, sid = f["trainee"]["key"], f["session_id"]
        d = _flight_dict(f, zones)
        base, _used = ml_shadow._combine(list(reversed(signals[tk][-ml_shadow.BASELINE_FLIGHTS:])))
        rows, fs = ml_shadow.replay(d, base)
        signals[tk].append((sid, fs.signal_summary()))
        on = ml_shadow._onsets(d)
        ff.attach_labels(rows, on)
        prev = last.get(tk)
        ctx = {"lesson_id": f["lesson"], "strictness": "standard", "has_eye": bool(d["eye"]),
               "days_since_last_flight": round((f["when"] - prev).total_seconds() / 86400, 2) if prev else None}
        last[tk] = f["when"]
        for r in rows:
            r.update(ctx)
            p = ml_shadow.MODEL.predict(r)
            r["ttl_p10"] = p["p10"] if p else None
        fi = len(ds.flights)
        ds.add_flight(sid, rows, group=tk)
        if len(ds.flights) > fi:
            onsets[fi] = on
        if keep_views:
            meta.append(_meta(f, label[tk], fi if len(ds.flights) > fi else None))
        progress(p0 + (p1 - p0) * (i + 1) / n)
    return ds.finalize(), onsets, meta, label


def _meta(f, trainee_label, fi) -> dict:
    """What the page needs of one flight, before the models' warnings are added."""
    sim, T0 = f["sim"], f["when"].timestamp()
    pts = sim.rows[::5]                                          # 5 Hz -> 1 s
    rules = [r for r in f["rules"]["rules"] if r.get("kind") in ("band", "limit")]
    cause = {(c["rule"], round(c["t"])): c["cause"] for c in f["causes"]}
    breaches = []
    for x in f["results"]:
        for v in x["violations"]:
            t0 = v["t0"] - T0
            breaches.append({"rule": x["title"], "rule_id": x["rule_id"], "metric": x["metric"], "t0": round(t0, 1),
                             "t1": round(v["t1"] - T0, 1), "peak": v.get("peak_text"),
                             "cause": cause.get((x["title"], round(t0)), "drift"),
                             "overridden": x.get("instructor_verdict") == "pass"})
    return {
        "fi": fi, "session_id": f["session_id"], "T0": T0,
        "summary": {"trainee": trainee_label, "lesson": f["lesson"], "when": f["when"].isoformat(),
                    "flight_no": f["flight_no"], "skill": round(f["skill"], 2), "duration_s": round(sim.t),
                    "eye": sim.eye_ok, "lapses": len(sim.lapses), "gusts": len(sim.gusts), "breaches": len(breaches)},
        "view": {"series": {"t": [round(x["t"] - T0) for x in pts], "phase": [x["phase"] for x in pts],
                            "ias": [round(x["ias"], 1) for x in pts], "alt": [round(x["alt_msl"]) for x in pts],
                            "bank": [round(x["bank"], 1) for x in pts], "rpm": [round(x["rpm"]) for x in pts],
                            "flaps": [x["flaps_deg"] for x in pts]},
                 "rules": [{"id": r.get("id"), "title": r["title"], "metric": r["metric"], "min": r.get("min_value"),
                            "max": r.get("max_value"), "conditions": r.get("conditions") or [],
                            "phases": r.get("phases") or []} for r in rules],
                 "breaches": breaches,
                 "lapses": [[round(a, 1), round(b, 1)] for a, b in sim.lapses],
                 "gusts": [round(g, 1) for g in sim.gusts]},
    }


def _build(params: dict) -> dict:
    """The CPU-heavy part, in a worker thread."""
    import numpy as np
    from flightmodel import TrainedModel, event_score, match_threshold, oof_scores, warnable
    from flightmodel.events import flight_record, p10
    from flightmodel.train import row_scores
    t_start = time.time()
    n, seed, null_check = params["flights"], params["seed"], params["null_check"]
    split = 0.35 if null_check else 0.5

    def step(name, p):
        JOB.update(step=name, progress=round(p, 3))

    step("Flying the made-up flights", 0.0)
    ds, onsets, meta, labels = _flights_to_dataset(n, seed, False, lambda p: step("Flying the made-up flights", p),
                                                   0.0, split, True)
    step("Testing the models by trainee", split)
    u = ds.use
    scores = {"base": np.nan_to_num(ds.ttl), "trend": oof_scores(ds, "trend"), "full": oof_scores(ds, "full")}
    rows = {k: row_scores(ds.y[u], v[u]) for k, v in scores.items()}
    n_warnable = warnable(ds, onsets)
    events = {"base": event_score(ds, scores["base"], 0.5, onsets)}
    for k in ("trend", "full"):
        step(f"Judging the {k} model like the silent test", split + 0.1 if k == "trend" else split + 0.15)
        thr, ev = match_threshold(ds, scores[k], events["base"]["warnings"], onsets)
        events[k] = {**ev, "threshold": thr}
    chosen = "full" if (rows["full"]["pr_auc"] or 0) >= (rows["trend"]["pr_auc"] or 0) else "trend"
    null = None
    if null_check:
        nds, _o, _m, _l = _flights_to_dataset(n, seed, True, lambda p: step("Leak check: flying the null world", p),
                                              split + 0.2, 0.85, False)
        step("Leak check: testing", 0.86)
        nu = nds.use
        null = {"trend": row_scores(nds.y[nu], oof_scores(nds, "trend")[nu]),
                "full": row_scores(nds.y[nu], oof_scores(nds, "full")[nu])}
        gain = (null["full"]["pr_auc"] or 0) - (null["trend"]["pr_auc"] or 0)
        null["gain"] = round(gain, 4)
        null["verdict"] = "clean" if gain <= 0.01 else "check"
    step("Training the model on all the flights", 0.9)
    thr = events[chosen]["threshold"]
    model = TrainedModel("", chosen, thr, {"name": "Test model (made-up flights)"}).fit(ds)
    step("Drawing the flights", 0.95)
    # each flight's would-be warnings: the baseline, and the model as scored for UNSEEN trainees (cross-validated)
    rows_of = dict(ds.by_flight())
    views = []
    for m in meta:
        fi, view, summ = m["fi"], m["view"], dict(m["summary"])
        warns, risk = [], {"base": {}, "model": {}}
        caught = {"base": set(), "model": set()}
        if fi is not None:
            idx = rows_of.get(fi, [])
            for who, sc, th in (("base", scores["base"], 0.5), ("model", scores[chosen], thr)):
                rec = flight_record(ds, idx, sc, th, onsets.get(fi))
                summ[f"warnings_{who}"] = rec["warnings"]
                summ[f"right_{who}"] = rec["right"]
                summ[f"caught_{who}"] = rec["caught"]
                for w in rec["warning_list"]:
                    warns.append({"t": round(w["t"] - m["T0"], 1), "rule": w["rule_title"], "by": who,
                                  "right": w["right"]})
                for b in rec["breach_list"]:
                    if b["caught"]:
                        caught[who].add(round(b["t0"] - m["T0"], 1))
                for i in idx:
                    if ds.in_breach[i]:
                        continue
                    p = p10(float(sc[i]), th)
                    if p is not None:
                        sec = int(round(ds.t[i] - m["T0"]))
                        risk[who][sec] = max(risk[who].get(sec, 0.0), p)
        for b in view["breaches"]:
            b["caught_base"] = b["t0"] in caught["base"]
            b["caught_model"] = b["t0"] in caught["model"]
        t = view["series"]["t"]
        view["series"]["risk_base"] = [round(risk["base"].get(s, 0.0), 3) for s in t]
        view["series"]["risk_model"] = [round(risk["model"].get(s, 0.0), 3) for s in t]
        view["warnings"] = sorted(warns, key=lambda w: w["t"])
        views.append((summ, view))
    by_rule = Counter()
    for o in onsets.values():
        for k, x in o.items():
            by_rule[x["title"]] += len(x["onsets"])
    causes = Counter(b["cause"] for _s, v in views for b in v["breaches"])
    summary = {
        "params": params,
        "data": {"flights": n, "trainees": len(labels), "rows": int(u.sum()), "positive": rows["base"]["positive"],
                 "lessons": dict(Counter(s["lesson"] for s, _v in views)),
                 "breaches": events["base"]["breaches"], "warnable": n_warnable,
                 "by_rule": [{"title": k, "breaches": v} for k, v in by_rule.most_common()],
                 "causes": dict(causes)},
        "rows": rows, "events": events, "chosen": chosen, "null": null,
        "seconds": round(time.time() - t_start),
    }
    return {"summary": summary, "model": model, "views": views}


async def _real_check(model) -> dict | None:
    """The trained model and the trend baseline on the real checked flights (dataset A rows, as exported)."""
    import numpy as np
    from flightmodel import Dataset
    from flightmodel.train import row_scores
    async with db.acquire() as conn:
        ids = [r["id"] for r in await conn.fetch(
            "select s.id from sessions s where exists (select 1 from flight_evaluations e where e.session_id = s.id) "
            "order by coalesce(s.started_at, s.created_at)")]
        rds = Dataset(encoder=model.encoder(), fit=False)
        for sid in ids:
            rows, _info = await ml_shadow.build(conn, sid)
            if rows:
                rds.add_flight(str(sid), rows, group=rows[0].get("trainee_key") or str(sid))
    rds.finalize()
    if not len(rds):
        return None
    u = rds.use
    out = {"flights": len(rds.flights), "trainees": len(set(rds.group.tolist())),
           "base": row_scores(rds.y[u], np.nan_to_num(rds.ttl)[u]),
           "model": row_scores(rds.y[u], model.predict_ds(rds)[u])}
    out["rows"], out["positive"] = out["base"]["rows"], out["base"]["positive"]
    return out


async def _job(run_id: UUID, params: dict) -> None:
    try:
        res = await asyncio.to_thread(_build, params)
        model, summary = res["model"], res["summary"]
        model.version = f"gbt-synth-{datetime.now():%Y%m%d-%H%M}"
        model.info.update(trained_on="synthetic", flights=params["flights"], seed=params["seed"],
                          lab_run_id=str(run_id), rows=summary["data"]["rows"])
        JOB.update(step="Checking it on your real flights", progress=0.97)
        try:
            summary["real"] = await _real_check(model)
        except Exception as e:
            log.exception("ML test: real-flight check failed")
            summary["real"] = {"error": str(e)}
        summary["model_version"] = model.version
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.execute("update ml_models set active = false where active")
                await conn.execute(
                    "insert into ml_models (version, trained_on, lab_run_id, features, threshold, info, model, active) "
                    "values ($1, 'synthetic', $2, $3, $4, $5, $6, true)", model.version, run_id, model.features,
                    model.threshold, json.dumps(model.info), model.to_bytes())
                await conn.execute("delete from ml_lab_flights where run_id <> $1", run_id)
                await conn.executemany("insert into ml_lab_flights (run_id, idx, summary, view) values ($1, $2, $3, $4)",
                                       [(run_id, i, json.dumps(s), json.dumps(v)) for i, (s, v) in
                                        enumerate(res["views"])])
                await conn.execute("update ml_lab_runs set status = 'done', summary = $2, finished_at = now() "
                                   "where id = $1", run_id, json.dumps(summary, default=float))
        log.info("ML test %s done: model %s (%s), %s s", run_id, model.version, summary["chosen"], summary["seconds"])
    except Exception as e:
        log.exception("ML test %s failed", run_id)
        async with db.acquire() as conn:
            await conn.execute("update ml_lab_runs set status = 'failed', error = $2, finished_at = now() where id = $1",
                               run_id, f"{type(e).__name__}: {e}")
    finally:
        JOB.clear()
        JOB["run_id"] = None


# ------------------------------------------------------------------ what the router calls
async def start(flights: int, seed: int, null_check: bool, user: dict) -> UUID:
    why = ml_models.available()
    if why:
        raise RuntimeError(why)
    if JOB.get("run_id"):
        raise RuntimeError("A test is already running")
    params = {"flights": max(MIN_FLIGHTS, min(MAX_FLIGHTS, int(flights))), "seed": int(seed),
              "null_check": bool(null_check)}
    async with db.acquire() as conn:
        run_id = await conn.fetchval(
            "insert into ml_lab_runs (params, created_by_id, created_by) values ($1, $2, $3) returning id",
            json.dumps(params), user["id"], user.get("full_name") or user.get("username"))
    JOB.update(run_id=run_id, step="Starting", progress=0.0, started=time.time(), params=params)
    asyncio.get_running_loop().create_task(_job(run_id, params))
    return run_id


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


async def state() -> dict:
    async with db.acquire() as conn:
        last = await conn.fetchrow("select * from ml_lab_runs where status = 'done' order by created_at desc limit 1")
        failed = await conn.fetchrow("select * from ml_lab_runs where status = 'failed' order by created_at desc limit 1")
        models = await conn.fetch("select version, trained_on, features, threshold, info, active, created_at "
                                  "from ml_models order by created_at desc limit 5")
    running = None
    if JOB.get("run_id"):
        running = {"id": str(JOB["run_id"]), "step": JOB.get("step"), "progress": JOB.get("progress"),
                   "seconds": round(time.time() - JOB.get("started", time.time())), "params": JOB.get("params")}
    run = lambda r: None if r is None else {   # noqa: E731
        "id": str(r["id"]), "params": _j(r["params"]), "summary": _j(r["summary"]), "error": r["error"],
        "created_by": r["created_by"], "created_at": r["created_at"].isoformat(),
        "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None}
    return {"available": ml_models.available() is None, "why": ml_models.available(), "running": running,
            "latest": run(last),
            "last_failed": run(failed) if failed and (not last or failed["created_at"] > last["created_at"]) else None,
            "models": [{"version": m["version"], "trained_on": m["trained_on"], "features": m["features"],
                        "threshold": m["threshold"], "info": _j(m["info"]), "active": m["active"],
                        "created_at": m["created_at"].isoformat()} for m in models]}


async def flights(run_id: UUID) -> list[dict]:
    async with db.acquire() as conn:
        rows = await conn.fetch("select idx, summary from ml_lab_flights where run_id = $1 order by idx", run_id)
    return [{"idx": r["idx"], **_j(r["summary"])} for r in rows]


async def flight(run_id: UUID, idx: int) -> dict | None:
    async with db.acquire() as conn:
        r = await conn.fetchrow("select summary, view from ml_lab_flights where run_id = $1 and idx = $2", run_id, idx)
    return None if r is None else {"idx": idx, **_j(r["summary"]), **_j(r["view"])}


async def set_active(version: str | None) -> None:
    """Use this model on real flights (None: use none, the trend check carries on alone)."""
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute("update ml_models set active = false where active")
            if version:
                r = await conn.execute("update ml_models set active = true where version = $1", version)
                if r.endswith(" 0"):
                    raise LookupError(version)
