"""
Named rectangles on the instrument panel, used to reclassify a raw
"Instruments" gaze sample into a specific dial (see gaze_point_x/y in
eye_tracking_data).

Zones belong to a LAYOUT: one per simulator + aircraft (app/aoi_layouts.py,
db/schema_aoi_layouts.sql). A layout is drawn once, on any flight in that
plane, and every flight in the same sim + plane uses it. Flights whose
plane has no layout yet use the default layout (sim and aircraft empty).

  GET    /aoi-zones?session_id=...           the zones that flight uses
  GET    /aoi-zones?sim=P3D&aircraft=...      one layout's zones (neither: the default layout)
  GET    /aoi-zones/session/{id}              that flight's layout key + whether it falls back to the default
  GET    /aoi-zones/layouts                   every layout, and every plane flown that has none yet
  POST   /aoi-zones                           add a zone ({name, x1..y2, sim, aircraft})
  PATCH  /aoi-zones/{id}                      rename a zone
  DELETE /aoi-zones/{id}                      delete a zone
  POST   /aoi-zones/layouts/copy              copy one layout's zones into another (e.g. a new livery)
  DELETE /aoi-zones/layouts?sim=&aircraft=    delete a whole layout
"""
from uuid import UUID

from fastapi import APIRouter, HTTPException

from .. import db
from ..aoi_layouts import KEY_SQL, clean, forget_cached, label, same_key, session_key, sessions_using, zones_for_session
from ..aoi_roles import role_of
from ..schemas import AoiLayoutCopy, AoiZone, AoiZoneCreate, AoiZoneRename

router = APIRouter(prefix="/aoi-zones", tags=["aoi-zones"])

_COLS = "id, name, x1, y1, x2, y2, sim, aircraft"
_IN_LAYOUT = "sim is not distinct from $1::text and lower(aircraft) is not distinct from lower($2::text)"


def _out(r) -> dict:
    return {**dict(r), "role": role_of(r["name"])}


async def _layout_zones(conn, sim: str | None, aircraft: str | None) -> list[dict]:
    rows = await conn.fetch(f"select {_COLS} from aoi_zones where {_IN_LAYOUT} order by id", sim, aircraft)
    return [_out(r) for r in rows]


async def _changed(conn, sim: str | None, aircraft: str | None) -> None:
    """A layout's zones changed: drop what was worked out from the old ones."""
    await forget_cached(conn, await sessions_using(conn, sim, aircraft))


@router.get("", response_model=list[AoiZone])
async def list_zones(session_id: UUID | None = None, sim: str | None = None, aircraft: str | None = None):
    async with db.acquire() as conn:
        if session_id:
            return [_out(z) for z in await zones_for_session(conn, session_id, with_layout=True)]
        return await _layout_zones(conn, clean(sim), clean(aircraft))


@router.get("/session/{session_id}")
async def session_layout(session_id: UUID):
    """Which layout a flight belongs to, and which zones it uses right now."""
    async with db.acquire() as conn:
        key = await session_key(conn, session_id)
        if key is None:
            raise HTTPException(404, "Session not found")
        zones = [_out(z) for z in await zones_for_session(conn, session_id, with_layout=True)]
    sim, aircraft = key
    own = [z for z in zones if same_key(z.get("sim"), z.get("aircraft"), sim, aircraft)]
    return {"sim": sim, "aircraft": aircraft, "label": label(sim, aircraft),
            "is_default": not sim and not aircraft,
            # no layout for this plane yet: the zones shown are the default layout's
            "fallback": bool(zones) and not own,
            "zones": zones}


@router.get("/layouts")
async def list_layouts():
    """Every layout that has zones, and every sim + plane flown, with how many
    flights use each -- planes with flights but no layout are listed with zones=0."""
    async with db.acquire() as conn:
        drawn = await conn.fetch(
            "select sim, min(aircraft) as aircraft, count(*) as zones, max(created_at) as updated_at "
            "from aoi_zones group by sim, lower(aircraft)")
        flown = await conn.fetch(
            f"""
            select sim, min(aircraft) as aircraft, count(*) as flights,
                   max(coalesce(started_at, created_at)) as last_flight_at,
                   (array_agg(id order by coalesce(started_at, created_at) desc)
                        filter (where instrument_video_filename is not null))[1] as video_session_id
              from (select s.id, s.started_at, s.created_at, s.instrument_video_filename, {KEY_SQL}
                      from sessions s) k
             group by sim, lower(aircraft)
            """)
    out: dict[tuple, dict] = {}
    for r in drawn:
        k = (r["sim"], (r["aircraft"] or "").lower())
        out[k] = {"sim": r["sim"], "aircraft": r["aircraft"], "zones": r["zones"], "updated_at": r["updated_at"],
                  "flights": 0, "last_flight_at": None, "video_session_id": None}
    for r in flown:
        k = (r["sim"], (r["aircraft"] or "").lower())
        o = out.setdefault(k, {"sim": r["sim"], "aircraft": r["aircraft"], "zones": 0, "updated_at": None})
        o.update(flights=r["flights"], last_flight_at=r["last_flight_at"], video_session_id=r["video_session_id"])
    has_default = (None, "") in out and out[(None, "")]["zones"] > 0
    for o in out.values():
        o["is_default"] = not o["sim"] and not o["aircraft"]
        o["label"] = label(o["sim"], o["aircraft"])
        # flights in a plane with no layout of its own use the default layout (if there is one)
        o["uses_default"] = not o["is_default"] and o["zones"] == 0 and has_default
    if (None, "") in out:           # the default layout's flights: its own + every plane falling back to it
        out[(None, "")]["flights"] += sum(o["flights"] for o in out.values() if o["uses_default"])
    if (None, "") not in out:       # always offer the default layout
        out[(None, "")] = {"sim": None, "aircraft": None, "zones": 0, "updated_at": None, "flights": 0,
                           "last_flight_at": None, "video_session_id": None, "is_default": True,
                           "label": label(None, None), "uses_default": False}
    return sorted(out.values(), key=lambda o: (not o["is_default"], o["label"].lower()))


@router.post("", response_model=AoiZone)
async def create_zone(body: AoiZoneCreate):
    sim, aircraft = clean(body.sim), clean(body.aircraft)
    if not body.name.strip():
        raise HTTPException(422, "A zone needs a name")
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                f"insert into aoi_zones (name, x1, y1, x2, y2, sim, aircraft) values ($1,$2,$3,$4,$5,$6,$7) "
                f"returning {_COLS}",
                body.name.strip(), body.x1, body.y1, body.x2, body.y2, sim, aircraft,
            )
            await _changed(conn, sim, aircraft)
    return _out(row)


# ---- whole layouts (declared before /{zone_id} so "layouts" is never read as an id)
@router.post("/layouts/copy", response_model=list[AoiZone])
async def copy_layout(body: AoiLayoutCopy):
    """Copy one layout's zones into another -- e.g. the same cockpit under another
    livery's title, or the old default layout into the plane it was drawn for."""
    src = (clean(body.source.sim), clean(body.source.aircraft))
    dst = (clean(body.target.sim), clean(body.target.aircraft))
    if same_key(*src, *dst):
        raise HTTPException(422, "Source and target are the same layout")
    async with db.acquire() as conn:
        async with conn.transaction():
            n = await conn.fetchval(f"select count(*) from aoi_zones where {_IN_LAYOUT}", *src)
            if not n:
                raise HTTPException(404, f"{label(*src)} has no zones to copy")
            if body.replace:
                await conn.execute(f"delete from aoi_zones where {_IN_LAYOUT}", *dst)
            await conn.execute(
                f"insert into aoi_zones (name, x1, y1, x2, y2, sim, aircraft) "
                f"select name, x1, y1, x2, y2, $3::text, $4::text from aoi_zones where {_IN_LAYOUT} order by id",
                *src, *dst)
            await _changed(conn, *dst)
            return await _layout_zones(conn, *dst)


@router.delete("/layouts")
async def delete_layout(sim: str | None = None, aircraft: str | None = None):
    """Delete every zone of one layout; its flights fall back to the default layout."""
    sim, aircraft = clean(sim), clean(aircraft)
    async with db.acquire() as conn:
        async with conn.transaction():
            await _changed(conn, sim, aircraft)       # before: afterwards they no longer match
            r = await conn.execute(f"delete from aoi_zones where {_IN_LAYOUT}", sim, aircraft)
    return {"ok": True, "deleted": int(r.split()[-1])}


@router.patch("/{zone_id}", response_model=AoiZone)
async def rename_zone(zone_id: int, body: AoiZoneRename):
    if not body.name.strip():
        raise HTTPException(422, "A zone needs a name")
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(f"update aoi_zones set name=$2 where id=$1 returning {_COLS}",
                                      zone_id, body.name.strip())
            if row is None:
                raise HTTPException(404, "Zone not found")
            await _changed(conn, row["sim"], row["aircraft"])
    return _out(row)


@router.delete("/{zone_id}")
async def delete_zone(zone_id: int):
    async with db.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("delete from aoi_zones where id=$1 returning sim, aircraft", zone_id)
            if row is None:
                raise HTTPException(404, "Zone not found")
            await _changed(conn, row["sim"], row["aircraft"])
    return {"ok": True}
