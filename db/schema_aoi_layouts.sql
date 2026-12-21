-- =====================================================================
--  AOI layouts: one set of AOI zones per (simulator, aircraft)
--  Applies ON TOP of schema.sql + schema_schools.sql. Additive and
--  idempotent -- IRIS applies it at every startup (backend/app/aoi_layouts.py),
--  after schema_schools.sql (it reads sessions.aircraft_profile / sim_adapter).
--
--  Why: the instrument panel looks different in every aircraft (and every
--  sim draws it differently), so the zones drawn over it belong to the
--  aircraft, not to one global layout. A layout is drawn once per plane in
--  the AOI editor, from any flight in that plane, and every flight in the
--  same sim + plane -- past and future -- uses it automatically.
--
--  The key of a flight's layout (iris_aoi_layout_of):
--    sim       'P3D' / 'MSFS' from MAVIS's sim adapter; otherwise the
--              session's sim_source, tidied ('Prepar3D v6' -> 'P3D')
--    aircraft  the MAVIS aircraft profile it matched (commander114_p3d),
--              which covers every livery of that type; otherwise the
--              aircraft title the sim reported / was typed in
--  Zones with sim AND aircraft null are the DEFAULT layout: every zone that
--  existed before this file, and what a flight uses when its plane has no
--  layout of its own yet (so nothing changes until a plane gets one).
-- =====================================================================

alter table aoi_zones add column if not exists sim      text;
alter table aoi_zones add column if not exists aircraft text;
create index if not exists aoi_zones_layout on aoi_zones (sim, lower(aircraft));

-- MAVIS wrote 'MSFS' into sim_source for every flight, P3D ones included
-- (mavis_bridge.py, fixed alongside this file). The adapter knows better.
update sessions set sim_source = 'P3D'
 where sim_adapter = 'p3d' and sim_source = 'MSFS';

-- the simulator part of a layout key
create or replace function iris_aoi_sim(adapter text, source text) returns text
    language sql immutable as
$$
    select case
        when lower(coalesce(adapter, '')) = 'p3d'  then 'P3D'
        when lower(coalesce(adapter, '')) = 'msfs' then 'MSFS'
        when source ~* 'prepar\s*3d|\mp3d\M'           then 'P3D'
        when source ~* 'msfs|microsoft\s*flight\s*sim' then 'MSFS'
        when source ~* 'x-?plane|\mxp\d*\M'            then 'X-PLANE'
        else nullif(upper(trim(coalesce(source, ''))), '')
    end
$$;

-- the aircraft part of a layout key
create or replace function iris_aoi_aircraft(profile text, title text) returns text
    language sql immutable as
$$
    select coalesce(nullif(trim(profile), ''), nullif(trim(title), ''))
$$;

-- a session's layout key (both null: a flight with no sim / aircraft recorded)
create or replace function iris_aoi_layout_of(sid uuid, out sim text, out aircraft text)
    language plpgsql stable as
$$
begin
    select iris_aoi_sim(s.sim_adapter, s.sim_source), iris_aoi_aircraft(s.aircraft_profile, s.aircraft)
      into sim, aircraft
      from sessions s where s.id = sid;
end
$$;

-- The zones a session uses: its plane's layout, or the default layout when
-- that plane has none yet. sim / aircraft say which layout they came from.
-- MAVIS (sop/gaze.py) calls this too, so both apps always agree.
create or replace function iris_aoi_zones_for(sid uuid)
    returns table (id bigint, name text, x1 double precision, y1 double precision,
                   x2 double precision, y2 double precision, sim text, aircraft text)
    language plpgsql stable as
$$
#variable_conflict use_column
declare
    k record;
begin
    select * into k from iris_aoi_layout_of(sid);
    return query
        select z.id, z.name, z.x1, z.y1, z.x2, z.y2, z.sim, z.aircraft from aoi_zones z
         where z.sim is not distinct from k.sim and lower(z.aircraft) is not distinct from lower(k.aircraft)
         order by z.id;
    if found then
        return;
    end if;
    return query
        select z.id, z.name, z.x1, z.y1, z.x2, z.y2, z.sim, z.aircraft from aoi_zones z
         where z.sim is null and z.aircraft is null
         order by z.id;
end
$$;
