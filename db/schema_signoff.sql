-- =====================================================================
--  Sign-off queue (docs/SIGNOFF_QUEUE.md §7)
--  How each flight was signed off. Additive and idempotent -- safe to
--  re-run. IRIS applies it at every startup (backend/app/routers/signoff.py);
--  it does nothing until the rule-check tables exist.
-- =====================================================================
do $$
begin
    if to_regclass('flight_evaluations') is not null then
        -- where the sign-off was made: 'queue' (Sign-off page, one flight after another)
        -- or 'review' (the Sign off button on a flight opened from Sessions).
        -- null = signed off before this column existed
        alter table flight_evaluations add column if not exists signed_off_via text;
        if not exists (select 1 from pg_constraint where conname = 'flight_evaluations_signed_off_via_check') then
            alter table flight_evaluations add constraint flight_evaluations_signed_off_via_check
                check (signed_off_via is null or signed_off_via in ('review', 'queue'));
        end if;
        -- queue: seconds from opening the flight to signing it off
        alter table flight_evaluations add column if not exists review_seconds real;
        create index if not exists flight_evaluations_signed_off on flight_evaluations (signed_off_at);
    end if;
end
$$;

-- =====================================================================
--  Sign-off queue, step 2: the checklist (docs/SIGNOFF_QUEUE.md §5.2, §7)
--  The moments put in front of the instructor (review_items), what they
--  answered (review_actions, every answer kept), and the callout ratings
--  on their own (callout_ratings). Made by backend/app/signoff.py.
-- =====================================================================
do $$
begin
    if to_regclass('flight_evaluations') is null or to_regclass('rule_results') is null
       or to_regclass('coaching_events') is null or to_regclass('flight_summaries') is null then
        raise notice 'sign-off checklist tables not created yet: rule-check / coaching / debrief tables missing';
        return;
    end if;

    -- the moments put in front of the instructor, and why (kept, so we know what was shown)
    create table if not exists review_items (
        id                bigint generated always as identity primary key,
        session_id        uuid not null references sessions(id) on delete cascade,
        evaluation_id     uuid not null references flight_evaluations(id) on delete cascade,
        item_key          text not null,           -- e.g. 'breach:<rule_result id>:<n>', 'callout:<id>'
        kind              text not null check (kind in ('focus', 'rule_assess', 'breach', 'callout', 'debrief', 'data')),
        rule_result_id    bigint references rule_results(id) on delete cascade,
        violation_idx     int,                     -- which breach of that rule
        coaching_event_id bigint references coaching_events(id) on delete cascade,
        summary_id        bigint references flight_summaries(id) on delete cascade,
        t                 double precision,        -- epoch s: where the video goes
        reason            text not null,           -- 'warning' | 'near_miss' | 'ignored,late' | 'random' | ...
        required          boolean not null default true,
        priority          int not null default 0,
        picked_by         text not null default 'rule' check (picked_by in ('rule', 'random', 'model')),
        model_version     text,                    -- when picked_by = 'model' (later)
        context           jsonb not null default '{}',   -- what the checklist showed (title, message, peak, ...)
        created_at        timestamptz not null default now(),
        unique (evaluation_id, item_key)
    );
    create index if not exists review_items_session on review_items (session_id);

    -- what the instructor did with each one; every answer is kept (the latest counts)
    create table if not exists review_actions (
        id            bigint generated always as identity primary key,
        item_id       bigint not null references review_items(id) on delete cascade,
        user_id       uuid references users(id) on delete set null,
        action        text not null,           -- 'verdict' | 'agree' | 'override' | 'rate' | 'unsure' | 'noted'
        value         text not null,           -- 'pass' | 'not_breach' | 'useful' | 'too_late' | ...
        reason        text,                    -- breach: 'sim_glitch' | 'asked_for_it' | 'limit_too_tight' | 'other'
        note          text,
        seconds_open  real,                    -- from the item coming up to the answer
        at            timestamptz not null default now()
    );
    create index if not exists review_actions_item on review_actions (item_id, at desc);

    -- callout ratings, readable on their own (docs/ML_DATA_FORMAT.md §6); the latest rating wins
    create table if not exists callout_ratings (
        coaching_event_id bigint primary key references coaching_events(id) on delete cascade,
        rating        text not null check (rating in ('useful', 'too_late', 'too_early', 'wrong', 'too_much', 'unsure')),
        note          text,
        rated_by_id   uuid references users(id) on delete set null,
        rated_at      timestamptz not null default now(),
        item_id       bigint references review_items(id) on delete set null
    );
end
$$;

-- =====================================================================
--  Sign-off queue, step 3: the guided replay (docs/SIGNOFF_QUEUE.md §5.1)
--  Which parts of the flight were shown while reviewing it (review_views),
--  and the share of it seen by whoever signed it off (seen_share).
-- =====================================================================
do $$
begin
    if to_regclass('flight_evaluations') is null then
        return;
    end if;
    alter table flight_evaluations add column if not exists seen_share real;   -- 0..1, at sign-off

    create table if not exists review_views (
        id          bigint generated always as identity primary key,
        session_id  uuid not null references sessions(id) on delete cascade,
        user_id     uuid references users(id) on delete set null,
        t0          double precision not null,      -- epoch s: a stretch of the flight shown while playing
        t1          double precision not null,
        speed       real not null,                  -- the playback speed it was shown at
        at          timestamptz not null default now()
    );
    create index if not exists review_views_session on review_views (session_id, user_id);
end
$$;

-- =====================================================================
--  Sign-off queue, step 4: focus goals (docs/SIGNOFF_QUEUE.md §5.4-5.5; backend/app/focus.py)
--  Set at a flight's sign-off for the trainee's next flights; a goal linked to a rule is
--  achieved once the rule is met on 3 flights in a row (where it applies).
-- =====================================================================
do $$
begin
    if to_regclass('flight_evaluations') is null then
        return;
    end if;
    create table if not exists focus_goals (
        id             bigint generated always as identity primary key,
        trainee_id     uuid not null references users(id) on delete cascade,
        set_on_session uuid not null references sessions(id) on delete cascade,
        set_on_at      timestamptz not null,          -- when that flight was flown: later flights count
        count_from_at  timestamptz not null,          -- flights after this count (moves on a reopen)
        set_by_id      uuid references users(id) on delete set null,
        text           text not null,
        rule_title     text,                          -- linked rule (by title: rule ids change when a set is edited)
        status         text not null default 'open' check (status in ('open', 'achieved', 'closed')),
        streak         int not null default 0,        -- flights in a row the linked rule was met (skips where it didn't apply)
        done_at        timestamptz,
        done_by_id     uuid references users(id) on delete set null,   -- null = achieved by the streak
        reopened       int not null default 0,        -- times reopened after the mistake came back
        created_at     timestamptz not null default now()
    );
    create index if not exists focus_goals_trainee on focus_goals (trainee_id, status);

    -- how each later flight went for each goal (rule-linked: written at that flight's sign-off;
    -- typed / came back: the checklist answer)
    create table if not exists focus_goal_checks (
        goal_id      bigint not null references focus_goals(id) on delete cascade,
        session_id   uuid not null references sessions(id) on delete cascade,
        outcome      text not null check (outcome in ('met', 'broken', 'not_applicable', 'still_working', 'achieved',
                                                      'came_back_reopened', 'came_back_left_closed')),
        breaches     int,
        at           timestamptz not null default now(),
        primary key (goal_id, session_id)
    );
    -- a decision on this flight that changed the goal (reopened, marked achieved): the goal as it was
    -- before, put back if the answer changes or the flight is deleted (app/focus.py decide_on_flight)
    alter table focus_goal_checks add column if not exists undo jsonb;
end
$$;
