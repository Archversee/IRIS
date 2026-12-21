"""FastAPI entrypoint."""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import (access, aoi_layouts, auth, db, deleted_sessions, eye_clock, incident_explain, mavis_bridge, ml_lab, ml_shadow, recordings,
               schools, videos, voice)
from .config import settings
from .routers import (accounts, adapter, aoi_zones, analytics, capture, data, debrief, incidents, ingest, leaderboard, progress,
                      routes, rule_results, sessions, signoff, focus as focus_routes, ml as ml_routes, stream, workload)

os.makedirs(settings.video_dir, exist_ok=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    await auth.ensure_schema()  # users/auth_tokens tables + first admin account
    await access.ensure_schema()  # sessions.pilot_user_id: whose flight it is
    await videos.ensure_schema()  # the session's OBS recordings (its Review videos)
    await eye_clock.ensure_schema()  # sessions.eye_clock_* (Smart Eye clock offset, from LiveAdapter.py)
    try:
        await db.ensure_eye_extra()  # eye_tracking_data.extra (the other Smart Eye fields)
    except Exception as e:  # eye_tracking_data not created yet
        logging.getLogger(__name__).warning("eye_tracking_data.extra not added: %s", e)
    try:
        await rule_results.ensure_schema()  # SOP rule checks of flights (db/schema_rule_results.sql)
        await incident_explain.ensure_schema()  # explanations of broken-rule moments (+ instructor ratings)
        await incidents.ensure_schema()  # cached findings of each broken-rule moment
        await progress.ensure_schema()  # Progress page: cached per-flight statistics, expert reference flights
        await debrief.ensure_schema()  # whole-flight AI summaries (Review → Debrief)
        await workload.ensure_schema()  # cached eye-based workload index per session (Review timeline)
    except Exception as e:  # e.g. sessions table not created yet -- never block startup
        logging.getLogger(__name__).warning("rule results schema not applied: %s", e)
    await deleted_sessions.ensure_schema()  # so the bridge never brings a discarded session back
    await mavis_bridge.ensure_schema()  # flight_events (MAVIS event start/end times)
    await voice.ensure_schema()  # voice_clips: MAVIS's voice kept with the flight (Review plays it back)
    try:
        await leaderboard.ensure_schema()  # leaderboard_entries + its circuit/aircraft/expert columns
    except Exception as e:  # e.g. sessions table not created yet -- never block startup
        logging.getLogger(__name__).warning("leaderboard schema not applied: %s", e)
    # last: needs users, sessions.pilot_user_id and the rule-check tables to exist
    await schools.ensure_schema()  # schools; school / aircraft profile / sim adapter on flights; who signed off (id)
    await aoi_layouts.ensure_schema()  # AOI zones per sim + aircraft (needs schools' aircraft profile / sim adapter)
    await signoff.ensure_schema()  # how each flight was signed off (Sign-off queue: via, review_seconds)
    await ml_shadow.ensure_schema()  # ML groundwork: skill codes, trainee baselines, silent early-warning runs
    await ml_lab.ensure_schema()  # the ML test page: a run cut short by a restart is marked failed
    # Background WS client into MAVIS -- reconnects on its own if MAVIS
    # isn't up yet/goes away, so this never blocks IRIS's own startup or
    # crashes the app when MAVIS is offline. See docs/INTEGRATION_PLAN.md §1b.
    mavis_bridge.start()
    yield
    await mavis_bridge.stop()
    await db.disconnect()


app = FastAPI(title="Flight Review System API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, settings.proxy_origin],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(accounts.router)
app.include_router(routes.router)
app.include_router(sessions.router)
app.include_router(adapter.router)
app.include_router(aoi_zones.router)
app.include_router(ingest.router, dependencies=[Depends(access.uploader)])
# only whoever may see the flight (app/access.py); the other routers check it per route
app.include_router(data.router, dependencies=[Depends(access.viewer)])
app.include_router(analytics.router, dependencies=[Depends(access.viewer)])
app.include_router(rule_results.router)
app.include_router(stream.router)
app.include_router(capture.router)
app.include_router(leaderboard.router)
app.include_router(videos.router)
app.include_router(recordings.router)
app.include_router(eye_clock.router)
app.include_router(incidents.router)
app.include_router(progress.router)
app.include_router(signoff.router)
app.include_router(focus_routes.router)
app.include_router(ml_routes.router)
app.include_router(voice.router, dependencies=[Depends(access.viewer)])
app.include_router(debrief.router)
app.include_router(workload.router, dependencies=[Depends(access.viewer)])

app.mount("/videos", StaticFiles(directory=settings.video_dir), name="videos")

@app.get("/health")
async def health():
    return {"status": "ok"}
