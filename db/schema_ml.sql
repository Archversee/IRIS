-- =====================================================================
--  Machine-learning groundwork (docs/ML_DATA_FORMAT.md §9). Additive and
--  idempotent: safe to re-run. IRIS applies it at every startup
--  (backend/app/ml_shadow.py ensure_schema), after the other schema files.
--
--  Nothing here changes what anyone sees in a lesson. It keeps:
--    * which ACS skill each lesson step trains (flight_events.skill_codes)
--    * each trainee's usual eye-tracker signals, so workload is judged
--      against the person (trainee_baselines)
--    * room to compare callout wordings fairly later (coaching_events.*)
--    * the silent early-warning test: what the predictor would have said
--      on every flight, and how that went (shadow_runs, shadow_predictions)
--    * which data went into which training set (ml_exports)
-- =====================================================================

-- ---------------------------------------------------------------------
-- flight_events: the ACS tasks a step / phase trains (FAA-S-ACS-6C codes such
-- as PA.V.A, from the lesson YAML's skill_codes). Filled by IRIS
-- (app/skills.py) when MAVIS's events are saved; null = no ACS task.
-- ---------------------------------------------------------------------
alter table flight_events add column if not exists skill_codes text[];

-- ---------------------------------------------------------------------
-- trainee_baselines: a trainee's usual value of each eye-tracker signal,
-- over their last 10 flights with enough eye data (median of the flights'
-- medians; spread = their typical within-flight spread). Workload features
-- are measured against this, never as raw numbers: every pilot's normal is
-- different. The training rows of a flight use only the flights BEFORE it.
-- ---------------------------------------------------------------------
create table if not exists trainee_baselines (
    user_id         uuid not null references users(id) on delete cascade,
    signal          text not null,          -- fix_rate (fixations / s) | blink_rate (blinks / min)
    median          double precision not null,
    spread          double precision not null,
    n_flights       integer not null,
    sessions        uuid[] not null default '{}',   -- the flights it was taken from
    format_version  text not null,
    updated_at      timestamptz not null default now(),
    primary key (user_id, signal)
);

-- ---------------------------------------------------------------------
-- coaching_events: for comparing callouts fairly once MAVIS has options to
-- choose from (nothing writes these yet):
--   variant         which wording / timing was used
--   predictive      said BEFORE the mistake, from a prediction (not after it)
--   predicted_risk  the predictor's risk at the time
--   arm             the randomised group this flight was in ('control' = no early warnings)
-- ---------------------------------------------------------------------
alter table coaching_events add column if not exists variant text;
alter table coaching_events add column if not exists predictive boolean not null default false;
alter table coaching_events add column if not exists predicted_risk real;
alter table coaching_events add column if not exists arm text;

-- ---------------------------------------------------------------------
-- shadow_runs: one silent predictor run over one flight. Redone when the
-- flight's data, its rule check or the predictor changes (fingerprint).
--   rule_seconds  {rule key: seconds the rule applied} -- what it watched
--   signals       this flight's eye-tracker signal medians (for the baseline)
--   record        the track record (ml/flightfeatures/labels.py track_record)
-- ---------------------------------------------------------------------
create table if not exists shadow_runs (
    session_id      uuid not null references sessions(id) on delete cascade,
    model_version   text not null,           -- e.g. ttl-1
    format_version  text not null,           -- ml/flightfeatures FORMAT_VERSION
    evaluation_id   uuid,                    -- flight_evaluations.id the labels came from (no FK: re-checks add new ones)
    fingerprint     text not null,
    n_rows          integer not null default 0,
    rule_seconds    jsonb not null default '{}',
    signals         jsonb not null default '{}',
    record          jsonb,
    error           text,                    -- why it couldn't run (no rule check yet, no flight data)
    created_at      timestamptz not null default now(),
    primary key (session_id, model_version)
);

-- ---------------------------------------------------------------------
-- shadow_predictions: the predictor's risk second by second -- only the
-- seconds where it saw some risk (p20 >= 0.05), to keep the table small;
-- every other second it said "nothing coming".
-- ---------------------------------------------------------------------
create table if not exists shadow_predictions (
    id              bigint generated always as identity primary key,
    session_id      uuid not null references sessions(id) on delete cascade,
    model_version   text not null,
    t               timestamptz not null,
    rule_id         bigint,                  -- flight_rules.id (null for a rule with no id)
    rule_title      text not null,
    metric          text,
    p5              real,
    p10             real,
    p20             real,
    time_to_limit_s real,
    warned          boolean not null default false   -- the moment it would have spoken
);
create index if not exists shadow_predictions_session on shadow_predictions (session_id, model_version, t);

-- ---------------------------------------------------------------------
-- ml_exports: every training-data export, so a model can say exactly what
-- it learned from. Files carry users.anon_id, never names.
-- ---------------------------------------------------------------------
create table if not exists ml_exports (
    id              uuid primary key default gen_random_uuid(),
    dataset         text not null,           -- 'A' (one row per second per rule)
    format_version  text not null,
    filters         jsonb not null default '{}',
    row_counts      jsonb not null default '{}',
    sessions        uuid[] not null default '{}',
    created_by_id   uuid references users(id) on delete set null,
    created_by      text,
    created_at      timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- The ML test page (backend/app/ml_lab.py): made-up flights, kept APART
-- from real ones. They're generated in memory and never written to
-- sessions / flight_data / eye_tracking_data / rule_results or any other
-- flight table, so they can't show up in Sessions, Review, Progress,
-- Sign-off or an export. Only what the page shows is kept here.
-- ---------------------------------------------------------------------
create table if not exists ml_lab_runs (
    id              uuid primary key default gen_random_uuid(),
    params          jsonb not null default '{}',     -- {flights, seed, null_check}
    status          text not null default 'running' check (status in ('running', 'done', 'failed')),
    summary         jsonb,                           -- the test data, the ML test, the leak check, real flights
    error           text,
    created_by_id   uuid references users(id) on delete set null,
    created_by      text,
    created_at      timestamptz not null default now(),
    finished_at     timestamptz
);

-- one row per made-up flight of a run (only the latest run's are kept): what the page lists and draws
create table if not exists ml_lab_flights (
    run_id          uuid not null references ml_lab_runs(id) on delete cascade,
    idx             integer not null,
    summary         jsonb not null,
    view            jsonb not null,                  -- 1 s series, breaches, would-be warnings, lapses, gusts
    primary key (run_id, idx)
);

-- trained early-warning models. The active one runs silently on every real flight next to the
-- trend check (app/ml_shadow.py). trained_on 'synthetic' until there are enough real flights.
create table if not exists ml_models (
    id              uuid primary key default gen_random_uuid(),
    version         text not null unique,            -- e.g. gbt-synth-20261218-1
    trained_on      text not null check (trained_on in ('synthetic', 'real')),
    lab_run_id      uuid references ml_lab_runs(id) on delete set null,
    features        text not null,                   -- trend | full (flightmodel/columns.py)
    threshold       real not null,
    info            jsonb not null default '{}',
    model           bytea not null,
    active          boolean not null default false,
    created_at      timestamptz not null default now()
);
create unique index if not exists ml_models_one_active on ml_models (active) where active;
