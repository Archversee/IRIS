-- =====================================================================
--  Schools + where every flight and label came from
--  Applies ON TOP of the other schema files. Additive and idempotent --
--  safe to re-run. IRIS applies it at every startup (backend/app/schools.py),
--  after access.py has added sessions.pilot_user_id. Run it by hand only on
--  a database the backend has started on at least once (it needs that
--  column, and adding the column here would skip access.py's one-time
--  matching of old flights to accounts).
--
--  Why (docs/ML_DATA_FORMAT.md §9): so data from different schools,
--  aircraft and simulators can be told apart, and later combined, without
--  re-labelling old flights.
--
--  Today there is ONE school. Everything that exists, and everything new,
--  belongs to the "Default school" unless said otherwise, so nothing
--  changes for anyone yet:
--    users           a trainee: their instructor's school; anyone else: the default
--    sessions        the pilot account's school; no account: the default
--    flight_rule_sets, sop_documents (written by MAVIS): the default
--  Triggers fill school_id when the writer leaves it out, so MAVIS and the
--  older insert paths need no change.
--
--  NOT done yet (needs a second school first):
--    * one active rule set per (school, aircraft) instead of per aircraft
--      (flight_rule_sets_one_active + MAVIS sop/store.py)
--    * keeping schools apart in access.visible_sql (instructors see every
--      flight that has no pilot account)
-- =====================================================================

-- ---------------------------------------------------------------------
-- Schools
-- ---------------------------------------------------------------------
create table if not exists schools (
    id                      uuid primary key default gen_random_uuid(),
    name                    text not null,
    is_default              boolean not null default false,
    -- may this school's flights leave the school for training shared models?
    --   none       no (the default)
    --   federated  only model updates leave; raw data stays
    --   pooled     pseudonymous data (anon_id, never names) may be combined
    data_sharing            text not null default 'none'
                            check (data_sharing in ('none', 'federated', 'pooled')),
    data_sharing_signed_at  timestamptz,           -- when the agreement was signed
    data_sharing_signed_by  text,                  -- who signed it for the school
    data_sharing_note       text,                  -- agreement reference, limits, ...
    created_at              timestamptz not null default now()
);
create unique index if not exists schools_one_default on schools (is_default) where is_default;

insert into schools (name, is_default)
select 'Default school', true
 where not exists (select 1 from schools where is_default);

create or replace function iris_default_school() returns uuid
    language sql stable as
$$ select id from schools where is_default limit 1 $$;

-- ---------------------------------------------------------------------
-- users: school + a pseudonymous id for data that leaves the school
-- ---------------------------------------------------------------------
alter table users add column if not exists school_id uuid references schools(id) on delete restrict;
-- stable random id per account; exported datasets carry this, never the name
alter table users add column if not exists anon_id uuid not null default gen_random_uuid();
create unique index if not exists users_anon_id on users (anon_id);
create index if not exists users_school on users (school_id);

update users u set school_id = coalesce(
        (select i.school_id from users i where i.id = u.instructor_id), iris_default_school())
 where u.school_id is null and u.instructor_id is not null;
update users set school_id = iris_default_school() where school_id is null;

create or replace function iris_users_school() returns trigger
    language plpgsql as
$$
begin
    -- a trainee belongs to their instructor's school
    if new.instructor_id is not null
       and (tg_op = 'INSERT' or new.instructor_id is distinct from old.instructor_id) then
        new.school_id := coalesce((select school_id from users where id = new.instructor_id), new.school_id);
    end if;
    if new.school_id is null then
        new.school_id := iris_default_school();
    end if;
    return new;
end
$$;
drop trigger if exists users_school on users;
create trigger users_school before insert or update of instructor_id, school_id on users
    for each row execute function iris_users_school();

-- ---------------------------------------------------------------------
-- sessions: school + which aircraft profile / adapter / MAVIS build made the data
-- ---------------------------------------------------------------------
alter table sessions add column if not exists school_id        uuid references schools(id) on delete restrict;
alter table sessions add column if not exists aircraft_profile text;  -- MAVIS profiles/aircraft/<id>.yaml the SOP matched
alter table sessions add column if not exists sim_adapter      text;  -- MAVIS sim adapter: msfs | replay | mock
alter table sessions add column if not exists mavis_version    text;  -- MAVIS APP_VERSION that recorded it
create index if not exists sessions_school on sessions (school_id);

update sessions s set school_id = coalesce(
        (select u.school_id from users u where u.id = s.pilot_user_id), iris_default_school())
 where s.school_id is null;

create or replace function iris_sessions_school() returns trigger
    language plpgsql as
$$
begin
    -- a flight belongs to its pilot's school
    if new.pilot_user_id is not null
       and (tg_op = 'INSERT' or new.pilot_user_id is distinct from old.pilot_user_id) then
        new.school_id := coalesce((select school_id from users where id = new.pilot_user_id), new.school_id);
    end if;
    if new.school_id is null then
        new.school_id := iris_default_school();
    end if;
    return new;
end
$$;
drop trigger if exists sessions_school on sessions;
create trigger sessions_school before insert or update of pilot_user_id, school_id on sessions
    for each row execute function iris_sessions_school();

-- ---------------------------------------------------------------------
-- Tables that may not exist yet (MAVIS's SOP tables, the rule checks).
-- Each part runs only if its table is there; IRIS re-applies this file
-- at every startup, so a table created later is picked up next time.
-- ---------------------------------------------------------------------
create or replace function iris_fill_default_school() returns trigger
    language plpgsql as
$$
begin
    if new.school_id is null then
        new.school_id := iris_default_school();
    end if;
    return new;
end
$$;

do $$
declare
    t text;
begin
    -- the school whose handbook this is
    foreach t in array array['flight_rule_sets', 'sop_documents'] loop
        if to_regclass(t) is not null then
            execute format('alter table %I add column if not exists school_id uuid '
                           'references schools(id) on delete restrict', t);
            execute format('update %I set school_id = iris_default_school() where school_id is null', t);
            execute format('drop trigger if exists %I on %I', t || '_school', t);
            execute format('create trigger %I before insert on %I for each row '
                           'execute function iris_fill_default_school()', t || '_school', t);
        end if;
    end loop;

    -- sign-off: the instructor's account, not only the name shown
    -- (signed_off_by keeps the name; the id survives a rename)
    if to_regclass('flight_evaluations') is not null then
        alter table flight_evaluations add column if not exists signed_off_by_id uuid
            references users(id) on delete set null;
        -- older sign-offs: the account whose full name or username it was, where exactly one matches
        update flight_evaluations e set signed_off_by_id = m.id
          from (select lower(trim(n)) as n, min(id::text)::uuid as id, count(distinct id) as k
                  from (select id, full_name as n from users union all select id, username from users) x
                 where coalesce(trim(n), '') <> '' group by 1) m
         where e.signed_off_by_id is null and e.signed_off_by is not null
           and lower(trim(e.signed_off_by)) = m.n and m.k = 1;
    end if;

    -- per-rule verdicts: same for the instructor who reviewed them
    if to_regclass('rule_results') is not null then
        alter table rule_results add column if not exists reviewed_by_id uuid
            references users(id) on delete set null;
        update rule_results r set reviewed_by_id = m.id
          from (select lower(trim(n)) as n, min(id::text)::uuid as id, count(distinct id) as k
                  from (select id, full_name as n from users union all select id, username from users) x
                 where coalesce(trim(n), '') <> '' group by 1) m
         where r.reviewed_by_id is null and r.reviewed_by is not null
           and lower(trim(r.reviewed_by)) = m.n and m.k = 1;
    end if;

    -- older flights: the aircraft profile their latest rule check used
    if to_regclass('flight_evaluations') is not null then
        update sessions s set aircraft_profile = e.aircraft_profile
          from (select distinct on (session_id) session_id, aircraft_profile
                  from flight_evaluations where aircraft_profile is not null
                 order by session_id, created_at desc) e
         where s.id = e.session_id and s.aircraft_profile is null;
    end if;
end
$$;
