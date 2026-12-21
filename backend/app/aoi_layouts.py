"""AOI layouts: the AOI zones of each (simulator, aircraft) -- db/schema_aoi_layouts.sql.

A layout is drawn once per plane in the AOI editor; every flight in that sim
and plane uses it. A flight whose plane has no layout yet uses the DEFAULT
layout (sim and aircraft null: every zone drawn before layouts existed).

Everything that reads AOI zones for a flight goes through zones_for_session(),
so the Review page, Progress, incidents, the ML features and MAVIS's gaze
rules (which calls the same SQL function) all agree on which zones a flight
used.

Applied at every startup, after schools.ensure_schema() (it needs
sessions.aircraft_profile / sim_adapter).
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID

from . import db

log = logging.getLogger(__name__)

_SCHEMA_SQL = Path(__file__).resolve().parents[2] / "db" / "schema_aoi_layouts.sql"

SIM_LABELS = {"P3D": "Prepar3D", "MSFS": "MSFS", "X-PLANE": "X-Plane"}

# a session's layout key, as SQL over `sessions s`
KEY_SQL = ("iris_aoi_sim(s.sim_adapter, s.sim_source) as sim, "
           "iris_aoi_aircraft(s.aircraft_profile, s.aircraft) as aircraft")


async def ensure_schema() -> None:
    if not _SCHEMA_SQL.is_file():
        log.warning("aoi_layouts: %s not found -- AOI zones stay one shared layout", _SCHEMA_SQL)
        return
    try:
        async with db.acquire() as conn:
            async with conn.transaction():
                # no arguments: one simple query, so $$-quoted function bodies are fine
                await conn.execute(_SCHEMA_SQL.read_text(encoding="utf-8"))
    except Exception:   # e.g. sessions / aoi_zones not created yet -- never block startup
        log.exception("aoi_layouts: schema not applied -- AOI zones stay one shared layout")


def clean(v: str | None) -> str | None:
    """'' / whitespace -> None (the default layout's key)."""
    v = (v or "").strip()
    return v or None


def label(sim: str | None, aircraft: str | None) -> str:
    if not sim and not aircraft:
        return "Default layout"
    return " · ".join(x for x in (SIM_LABELS.get(sim or "", sim), aircraft) if x)


def same_key(a_sim, a_aircraft, b_sim, b_aircraft) -> bool:
    return (a_sim or None) == (b_sim or None) and \
        (a_aircraft or "").lower() == (b_aircraft or "").lower()


async def session_key(conn, session_id: UUID | str) -> tuple[str | None, str | None] | None:
    """(sim, aircraft) of the layout this flight belongs to; None if there is no such session."""
    row = await conn.fetchrow(f"select {KEY_SQL} from sessions s where s.id = $1", _uuid(session_id))
    return (row["sim"], row["aircraft"]) if row else None


async def zones_for_session(conn, session_id: UUID | str, with_layout: bool = False) -> list[dict]:
    """The zones this flight uses ([{name, x1, y1, x2, y2}], plus id / sim / aircraft
    when with_layout): its plane's layout, else the default layout."""
    try:
        rows = await conn.fetch("select * from iris_aoi_zones_for($1)", _uuid(session_id))
    except Exception as e:      # schema_aoi_layouts.sql not applied: the one shared layout
        log.debug("iris_aoi_zones_for unavailable (%s): every zone", e)
        rows = await conn.fetch("select id, name, x1, y1, x2, y2 from aoi_zones order by id")
    cols = ("id", "name", "x1", "y1", "x2", "y2", "sim", "aircraft") if with_layout else ("name", "x1", "y1", "x2", "y2")
    return [{c: r[c] for c in cols if c in r.keys()} for r in rows]


def zones_hash(zones: list[dict]) -> str:
    """Short hash of a zone list (name + rectangle), for caches that depend on the zones."""
    plain = [{k: z[k] for k in ("name", "x1", "y1", "x2", "y2")} for z in zones]
    return hashlib.sha1(json.dumps(plain, sort_keys=True, default=str).encode()).hexdigest()[:10]


async def sessions_using(conn, sim: str | None, aircraft: str | None) -> list[UUID]:
    """Flights whose zones change when layout (sim, aircraft) changes: the flights in that
    plane, plus -- for the default layout -- every flight whose plane has no layout."""
    rows = await conn.fetch(
        f"""
        with k as (select s.id, {KEY_SQL} from sessions s),
             l as (select distinct sim, lower(aircraft) as aircraft from aoi_zones
                    where sim is not null or aircraft is not null)
        select k.id from k
         where (k.sim is not distinct from $1::text and lower(k.aircraft) is not distinct from lower($2::text))
            or ($1::text is null and $2::text is null and not exists (
                    select 1 from l where l.sim is not distinct from k.sim
                                      and l.aircraft is not distinct from lower(k.aircraft)))
        """, sim, aircraft)
    return [r["id"] for r in rows]


async def forget_cached(conn, session_ids: list[UUID]) -> None:
    """Drop cached results that used the old zones (Progress statistics key on a hash
    of the zones themselves, so they need nothing)."""
    if not session_ids:
        return
    try:
        async with conn.transaction():      # a savepoint: a failure here must not undo the caller's change
            await conn.execute(
                "delete from incident_findings f using rule_results r, flight_evaluations e "
                "where f.result_id = r.id and r.evaluation_id = e.id and e.session_id = any($1::uuid[])",
                session_ids)
    except Exception as e:      # rule checks not installed
        log.debug("incident findings not cleared: %s", e)


def _uuid(v: UUID | str) -> UUID:
    return v if isinstance(v, UUID) else UUID(str(v))
