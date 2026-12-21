"""The silent early-warning test and training-data export (app/ml_shadow.py,
ml/flightfeatures; docs/ML_DATA_FORMAT.md).

  GET /ml/early-warning?days=30          instructor, admin: how the silent predictor
                                          did on the flights they can see (Progress)
  GET /sessions/{id}/early-warning       instructor, admin: one flight's run
                                          (would-be warnings, breaches, how early)
  GET /ml/export?days=0                  admin: dataset A (one row per second per
                                          rule, with labels) as a zip: CSV + data card
  GET /ml/raw-export?days=0&eye=true     admin: EVERYTHING recorded about the flights,
                                          anonymised (app/ml_raw_export.py): raw flight + eye
                                          data, rule checks, sign-off answers, the silent test

Runs are made on demand: a flight with no run yet, or whose rule check changed
since, is run when the card asks (oldest first, at most RUN_PER_CALL at a time;
the rest are counted as pending and done on the next visit).
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import os
import statistics
import zipfile
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import access, db, mavis_bridge, ml_lab, ml_models, ml_raw_export, ml_shadow
from ..auth import require_admin
from .rule_results import require_instructor

log = logging.getLogger(__name__)
router = APIRouter(tags=["ml"])

PERIODS = (7, 30, 90, 0)
RUN_PER_CALL = 25
METRIC_LABEL = {"ias": "Airspeed", "alt_msl": "Altitude", "alt_agl": "Height", "vs": "Vertical speed",
                "bank": "Bank", "pitch": "Pitch", "hdg": "Heading", "rpm": "RPM", "throttle": "Throttle",
                "flaps_deg": "Flaps"}


def _since(days: int) -> datetime:
    if days not in PERIODS:
        raise HTTPException(400, f"days must be one of {', '.join(map(str, PERIODS))}")
    return datetime.now(timezone.utc) - timedelta(days=days) if days else datetime(1970, 1, 1, tzinfo=timezone.utc)


async def _flights(conn, user: dict, since: datetime, version: str | None = None) -> list[dict]:
    """Flights the user may see, in the period, oldest first, with whether their runs are up to date
    (cheap check; the run itself compares a full fingerprint): the trend check's and, if a trained
    model is in use, its too. record / n_rows / error are those of `version` (default: the trend check)."""
    active = await conn.fetchval("select version from ml_models where active") \
        if await conn.fetchval("select to_regclass('ml_models') is not null") else None
    trained = active if ml_models.available() is None else None
    rows = await conn.fetch(f"""
        with ev as (select distinct on (session_id) id, session_id, created_at
                      from flight_evaluations order by session_id, created_at desc)
        select s.id, coalesce(s.started_at, s.created_at) as at, ev.id as evaluation_id,
               v.error, v.record, v.n_rows, v.session_id is not null as has_view,
               greatest(ev.created_at, (select max(x.reviewed_at) from rule_results x where x.evaluation_id = ev.id))
                   as checked_at,
               r.created_at as run_at, r.evaluation_id as run_eval, r.format_version,
               m.created_at as m_at, m.evaluation_id as m_eval, m.format_version as m_format
          from sessions s
          left join ev on ev.session_id = s.id
          left join shadow_runs r on r.session_id = s.id and r.model_version = $3
          left join shadow_runs m on m.session_id = s.id and m.model_version = $5
          left join shadow_runs v on v.session_id = s.id and v.model_version = $6
         where {access.visible_sql(user, '$1')} and coalesce(s.started_at, s.created_at) >= $2
           and s.id::text <> $4
         order by coalesce(s.started_at, s.created_at)""",
        user["id"], since, ml_shadow.MODEL.version, mavis_bridge.current_session_id() or "", trained or "",
        version or ml_shadow.MODEL.version)
    out = []
    fmt = ml_shadow.ff.FORMAT_VERSION
    for r in rows:
        f = dict(r)
        ok = lambda at, ev, fv: (at is not None and fv == fmt and ev == f["evaluation_id"]   # noqa: E731
                                 and (f["checked_at"] is None or at >= f["checked_at"]))
        f["fresh"] = ok(f["run_at"], f["run_eval"], f["format_version"]) and \
            (trained is None or ok(f["m_at"], f["m_eval"], f["m_format"]))
        out.append(f)
    return out


@router.get("/ml/early-warning")
async def early_warning(days: int = 30, model: str | None = None, user: dict = Depends(require_instructor)):
    """model: a trained model's version (the ML test page) -- default the trend check."""
    since = _since(days)
    async with db.acquire() as conn:
        flights = await _flights(conn, user, since, model)
    stale = [f for f in flights if not f["fresh"]]
    for f in stale[:RUN_PER_CALL]:
        try:
            await ml_shadow.run(f["id"])
        except Exception:
            log.exception("shadow run of %s failed", f["id"])
    if stale:
        async with db.acquire() as conn:
            flights = await _flights(conn, user, since, model)
    pending = sum(1 for f in flights if not f["fresh"])
    runs = [f for f in flights if f["fresh"] and f["has_view"] and not f["error"]]
    tot = {"breaches": 0, "caught": 0, "warnings": 0, "right": 0, "rule_hours": 0.0, "rows": 0}
    leads, by_metric, by_rule, sources = [], {}, {}, {}
    for f in runs:
        rec = ml_shadow._j(f["record"]) or {}
        for k in ("breaches", "caught", "warnings", "right"):
            tot[k] += rec.get(k) or 0
        tot["rule_hours"] += rec.get("rule_hours") or 0.0
        tot["rows"] += f["n_rows"] or 0
        for b in rec.get("breach_list") or []:
            if b.get("lead_s") is not None:
                leads.append(b["lead_s"])
            sources[b.get("label_source") or "auto"] = sources.get(b.get("label_source") or "auto", 0) + 1
        for x in rec.get("by_rule") or []:
            m = x.get("metric") or "other"
            for group, key, label in ((by_metric, m, METRIC_LABEL.get(m, m)), (by_rule, x.get("title"), x.get("title"))):
                g = group.setdefault(key, {"key": key, "label": label, "metric": m, "breaches": 0, "caught": 0,
                                           "warnings": 0, "right": 0, "flights": 0})
                for k in ("breaches", "caught", "warnings", "right"):
                    g[k] += x.get(k) or 0
                g["flights"] += 1
    fa = tot["warnings"] - tot["right"]
    order = lambda g: (-g["breaches"], -g["warnings"], str(g["label"]))   # noqa: E731
    return {
        "days": days, "model": {"version": model or ml_shadow.MODEL.version,
                                "name": ml_shadow.MODEL.name if not model else "Test model (made-up flights)"},
        "scope": "everyone" if user["role"] == "admin" else "yours",
        "flights": {"total": len(flights), "run": len(runs), "pending": pending,
                    "not_checked": sum(1 for f in flights if f["fresh"] and f["error"] == "not_checked"),
                    "no_data": sum(1 for f in flights if f["fresh"] and f["error"] == "no_flight_data")},
        "summary": {**{k: v for k, v in tot.items() if k != "rule_hours"},
                    "rule_hours": round(tot["rule_hours"], 2),
                    "recall": round(tot["caught"] / tot["breaches"], 3) if tot["breaches"] else None,
                    "precision": round(tot["right"] / tot["warnings"], 3) if tot["warnings"] else None,
                    "false_alarms": fa,
                    "false_alarms_per_hour": round(fa / tot["rule_hours"], 2) if tot["rule_hours"] else None,
                    "median_lead_s": round(statistics.median(leads), 1) if leads else None},
        "labels": sources,
        "by_metric": sorted(by_metric.values(), key=order),
        "by_rule": sorted(by_rule.values(), key=order)[:8],
    }


@router.get("/sessions/{session_id}/early-warning")
async def session_early_warning(session_id: UUID, user: dict = Depends(require_instructor)):
    await access.check(session_id, user)
    try:
        r = await ml_shadow.run(session_id)
    except LookupError:
        raise HTTPException(404, "Flight not found")
    return r


# ------------------------------------------------------------------ export (admins)
COLUMN_NOTES = {
    "t": "epoch seconds", "time_to_limit_s": "seconds to the edge at the current rate (30 = not getting there)",
    "margin": "distance to the nearest edge in reference scales (s_m); < 0 = outside",
    "breach_in_5s": "label: a breach of this rule starts within 5 s", "in_breach_label": "inside a breach: leave out",
    "label_source": "auto | instructor_confirmed | instructor_overridden",
    "trainee_key": "users.anon_id -- pseudonymous, never a name", "demo": "MAVIS flying: not the trainee",
    "ttl_p10": "the time-to-limit baseline's 10 s risk, to compare a model with",
}


@router.get("/ml/export")
async def export(days: int = 0, user: dict = Depends(require_admin)):
    since = _since(days)
    async with db.acquire() as conn:
        flights = await _flights(conn, user, since)
    for f in flights:                       # oldest first: each flight's baseline needs the ones before it
        if not f["fresh"]:
            await ml_shadow.run(f["id"])
    rows, used, skipped = [], [], {}
    async with db.acquire() as conn:
        for f in flights:
            r, info = await ml_shadow.build(conn, f["id"])
            if not r:
                skipped[info.get("skipped", "empty")] = skipped.get(info.get("skipped", "empty"), 0) + 1
                continue
            rows += r
            used.append(f["id"])
    if not rows:
        raise HTTPException(404, "No checked flights with flight data in this period")
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)
    counts = {"rows": len(rows), "flights": len(used), "skipped": skipped,
              "in_breach_rows": sum(1 for r in rows if r.get("in_breach_label")),
              **{f"positive_{h}s": sum(1 for r in rows if r.get(f"breach_in_{h}s")) for h in ml_shadow.ff.HORIZONS}}
    filters = {"days": days}
    async with db.acquire() as conn:
        exp = await conn.fetchrow(
            "insert into ml_exports (dataset, format_version, filters, row_counts, sessions, created_by_id, created_by) "
            "values ('A', $1, $2, $3, $4, $5, $6) returning id, created_at",
            ml_shadow.ff.FORMAT_VERSION, json.dumps(filters), json.dumps(counts), used, user["id"],
            user.get("full_name") or user.get("username"))
    card = {"export_id": str(exp["id"]), "dataset": "A: one row per second per band / limit rule that applies",
            "format_version": ml_shadow.ff.FORMAT_VERSION, "created_at": exp["created_at"].isoformat(),
            "filters": filters, "counts": counts, "columns": cols, "notes": COLUMN_NOTES,
            "how": "Features use only data up to each row's time (ml/flightfeatures, the code MAVIS runs live). "
                   "Labels are the breaches in the flight's latest rule check. Leave out in_breach_label rows "
                   "and demo rows when training; split train / test by trainee_key, not by row.",
            "docs": "docs/ML_DATA_FORMAT.md"}
    out = io.BytesIO()
    stamp = exp["created_at"].strftime("%Y-%m-%d_%H%M")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("dataset_a.csv.gz", gzip.compress(buf.getvalue().encode("utf-8")))
        z.writestr("data_card.json", json.dumps(card, indent=2))
    return Response(out.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="iris_dataset_a_{stamp}.zip"'})


@router.get("/ml/raw-export")
async def raw_export(days: int = 0, eye: bool = True, training_rows: bool = True,
                     user: dict = Depends(require_admin)):
    """All flights in the period (the one MAVIS is flying now left out), anonymised, as one zip.
    The silent early-warning test is brought up to date first, so its results are in it."""
    since = _since(days)
    async with db.acquire() as conn:
        flights = await _flights(conn, user, since)
    if not flights:
        raise HTTPException(404, "No flights in this period")
    for f in flights:                       # oldest first: each flight's baseline needs the ones before it
        if not f["fresh"]:
            try:
                await ml_shadow.run(f["id"])
            except Exception:
                log.exception("shadow run of %s failed (exported without it)", f["id"])
    path = ml_raw_export.temp_path()
    filters = {"days": days, "eye": eye, "training_rows": training_rows}
    try:
        manifest = await ml_raw_export.write(path, [f["id"] for f in flights], eye=eye, training_rows=training_rows,
                                             filters=filters)
    except BaseException:
        os.remove(path)
        raise
    async with db.acquire() as conn:
        await conn.execute(
            "insert into ml_exports (dataset, format_version, filters, row_counts, sessions, created_by_id, created_by) "
            "values ('raw', $1, $2, $3, $4, $5, $6)", ml_raw_export.FORMAT, json.dumps(filters),
            json.dumps(manifest["counts"]), [f["id"] for f in flights], user["id"],
            user.get("full_name") or user.get("username"))
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    return FileResponse(path, media_type="application/zip", filename=f"iris_flights_{stamp}.zip",
                        background=BackgroundTask(os.remove, path))


# ------------------------------------------------------------------ the ML test page (app/ml_lab.py)
class LabRun(BaseModel):
    flights: int = 300
    seed: int = 7
    null_check: bool = True


class LabModel(BaseModel):
    version: str | None = None       # None: no trained model in use (the trend check alone)


@router.get("/ml/lab")
async def lab_state(user: dict = Depends(require_instructor)):
    return await ml_lab.state()


@router.post("/ml/lab/run", status_code=202)
async def lab_run(body: LabRun, user: dict = Depends(require_admin)):
    try:
        run_id = await ml_lab.start(body.flights, body.seed, body.null_check, user)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"id": str(run_id)}


@router.get("/ml/lab/runs/{run_id}/flights")
async def lab_flights(run_id: UUID, user: dict = Depends(require_instructor)):
    return await ml_lab.flights(run_id)


@router.get("/ml/lab/runs/{run_id}/flights/{idx}")
async def lab_flight(run_id: UUID, idx: int, user: dict = Depends(require_instructor)):
    f = await ml_lab.flight(run_id, idx)
    if f is None:
        raise HTTPException(404, "No such test flight (only the latest test's flights are kept)")
    return f


@router.put("/ml/lab/model")
async def lab_model(body: LabModel, user: dict = Depends(require_admin)):
    try:
        await ml_lab.set_active(body.version)
    except LookupError:
        raise HTTPException(404, "No such model")
    return await ml_lab.state()

