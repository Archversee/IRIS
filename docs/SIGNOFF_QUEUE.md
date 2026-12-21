# Sign-off queue: design

**Status:** all 5 steps built (§10, §12–§15). Follows `docs/ML_DATA_FORMAT.md` (§10) and the school / provenance columns in `db/schema_schools.sql`.

**Decisions so far** (from the instructor's side):

| Question | Decision |
|---|---|
| Can clean flights be signed off in a batch? | **No.** Every flight is opened and seen as a whole before it's signed off. After a sign-off, the next flight opens by itself |
| What counts as a near miss? | The worst point was past the limit by **10 % of the tolerance or less** |
| Rate callouts on every flight? | **Yes.** Callout ratings are needed to build a reliable coaching model, so they're part of every sign-off |
| Where does the focus for the next flight show? | **On Progress and Review only.** MAVIS's lessons stay as they are (nothing added to the briefing or the to-do card) |
| How long does a focus goal stay? | **Until the trainee hasn't made that mistake on 3 flights in a row**, counting every lesson where the rule applies |
| What if the mistake comes back after a goal is achieved? | **The instructor is prompted to reopen it** |
| Replay | **4×** through the unimportant parts; back to normal speed **10 s before** each item |
| Limit on checklist items? | **None for now**, to collect as much as possible |
| What do admins see? | **Every waiting flight**, grouped by instructor |

## 1. Why

Today an instructor signs off a flight like this: **Sessions** → find an unsigned flight in the list (10 per page, all flights mixed together) → **Review** → open the SOP panel → read every rule → **Sign off results** → back to Sessions → find the next one. They do it at the end of the day or the next morning, for every flight.

That has three problems:

1. **It's slow.** Nothing says which moments in a flight need the instructor, and moving between flights goes through the Sessions list every time.
2. **It's hard to keep track of.** Unsigned flights are mixed in with signed ones. There's no count of what's left.
3. **It throws away labels.** Signing off says "I agree with the whole flight", but nothing records *what the instructor actually looked at*. A rule with no override might be confirmed, or might never have been looked at. MAVIS's callouts are never rated at all.

The queue fixes all three, **without taking away the whole-flight view**: the instructor still sees every flight from start to end, and the queue makes that quick and makes every answer count as a label.

## 2. Goals

| Goal | Measure |
|---|---|
| Every flight seen as a whole, in minutes | Median time per flight; share of the flight shown (§5.1) |
| Nothing is missed | Unsigned flights older than 2 days → 0 |
| Every look becomes a label | Callout ratings per flight; answered items per flight |
| Labels are honest | Each label records whether it was answered, only seen, or never shown (§6) |

**Not in scope:** the breach predictor itself, and any change to how MAVIS checks rules. The queue only uses what exists today; §9 shows where ML plugs in later.

## 3. Where it lives

A new **Sign-off** item in the sidebar's **Review** group, next to Sessions and Progress, for instructors and admins. It shows a badge with the number of flights waiting.

It's its own page, not a Progress tab, because it's a daily to-do list, not analysis. Progress gets a small summary card ("6 flights waiting · oldest 2 days") that links to it, and later the sign-off stats (§8).

Trainees never see the queue. They see what they see today ("Provisional" until signed off, then the instructor's comment), plus the **focus for the next flight** (§5.4).

## 4. The queue page

```
Sign-off                                              8 flights · about 25 min
[ Waiting (8) ]  [ Signed today (5) ]                     Trainee: [ All ▾ ]

                                                        [ Start reviewing › ]

Alex Tan · 3 flights                                              ~11 min
  ▸ Steep Turns      16 Dec 14:05   B   ✗2  ✓14  ?1   1 warning · 4 callouts to rate
  ▸ Steep Turns      16 Dec 15:10   C   ✗4  ✓12       2 warnings · 3 callouts to rate
  ▸ Effects of Ctrl  15 Dec 10:20   A   ✗0  ✓9        2 callouts to rate

Neo Sun Wei · 2 flights                                           ~6 min
  ▸ Take-off         16 Dec 09:40   —   not checked yet                         [Run check]
  ▸ Take-off         16 Dec 11:00   B   ✗1  ✓11       1 near miss · 3 callouts to rate

No account (guest / typed-in name) · 1 flight
  ...
```

- **Which flights:** every ended flight the user may see (`access.visible_sql`) with no sign-off yet. Flights still being flown stay on Live Monitor, as on Sessions today.
- **Grouped by trainee, oldest first within a trainee.** Reviewing one trainee's flights together gives context ("same mistake as this morning").
- **Admins** see every waiting flight, grouped by **instructor, then trainee**, with an instructor filter. They can sign off any flight; the sign-off records that it was an admin.
- **Each row:** lesson, time, scorecard grade, the rule tally (broken / met / to assess, as on Review's SOP chip), and what needs an answer. The estimate is the flight's length at the replay speed (§5.1) plus 15 s per item. Later it's the instructor's own average.
- **Start reviewing** opens the first waiting flight in queue mode. From then on, each sign-off opens the next flight by itself (§5.4): the same trainee's next flight, then the next trainee. Clicking a row opens that flight in queue mode instead.
- **Not checked yet:** a flight with no rule check can't be signed off (the sign-off endpoint needs one). The row offers **Run check**, which is the same MAVIS call Review already uses. In queue mode, a flight that isn't checked yet is checked automatically when it opens.
- **Signed today:** flights already done, to reopen one or change a sign-off.
- **No batch sign-off.** Every flight goes through Review.

## 5. Reviewing a flight in the queue

**Review** is the existing page (video, timeline, SOP panel, debrief), so nothing is rebuilt. Opened from the queue, it adds a queue bar, a guided replay of the whole flight, a checklist, and a sign-off box that leads to the next flight.

```
← Queue   Alex Tan · flight 2 of 3 · Steep Turns 16 Dec 15:10    ‹ Prev   Next ›    (8 left today)
┌──────────────────────────────── video + timeline ────────────────────────────────┐
│ whole-flight strip:  ▮▯▯▯▯▮▯▯▯▯▯▮▮▯▯▯▯▯▮▯▯   ▮ = checklist item   ▓ = already shown │
│ ▶ Replay whole flight  [4× ▾]  · pauses at each item                             │
└──────────────────────────────────────────────────────────────────────────────────┘
Checklist (3 of 7 answered)              SOP panel / Debrief (as today)
```

### 5.1 Seeing the whole flight: guided replay

Instead of watching a 20-minute flight at normal speed, or jumping between moments without context, the instructor gets a **guided replay**:

- **Replay whole flight** plays the video and timeline from start to end at a chosen speed (2×, 4× or 8×; 4× by default). **10 s before each checklist item it drops to normal speed**, so the instructor sees the build-up, plays through the moment, and **pauses for the answer**. Then it carries on at the chosen speed.
- **The whole-flight strip** above the timeline shows every checklist item and every broken rule, and shades the parts already shown. The instructor can click anywhere to jump.
- **Seen share:** how much of the flight has been shown (at any speed) is tracked and saved with the sign-off. It's a fact about the review, not a gate. The instructor can sign off without watching every second, but it's recorded (§6).

This keeps the context the instructor wants (how the trainee got into the mistake, and what came before and after) at a fraction of the time.

### 5.2 The checklist

The moments that need an answer, in flight order. Clicking an item moves the video and timeline there (Review's existing `seekTo` / `playFrom`). Breaches open the ±30 s incident view, as the **Analyse** button does today.

| Item | Picked when | Answers |
|---|---|---|
| **Rule to assess** | The rule is "to assess" (can't be measured, no data, or not tested) | Met · Not met · Didn't apply |
| **Breach** | Every broken rule with severity `warning`, and every **near miss**: the worst point was past the limit by 10 % of the tolerance or less, where the automatic verdict is most likely to be wrong | Agree · Not a breach, with an optional reason: *sim glitch* · *I asked for it* · *limit too tight* · *other* |
| **Callout** | Every callout MAVIS made that was **ignored** (no response), **late** (the breach came anyway), or part of a **burst** (≥3 in 30 s), **plus 2 picked at random** from the rest (all of them if the flight had 3 or fewer) | Useful · Too late · Too early · Wrong · Too much · Couldn't tell |
| **Debrief note** | The AI debrief has numbers it couldn't back up (`flight_summaries.unsupported_numbers`), or nobody has rated it yet | Helpful · Not helpful · Edit (the existing rating and edit) |
| **Data warning** | Eye tracker coverage under 70 %, or the eye clock wasn't synced | Noted (information only; it tells the instructor the scan figures may be off) |

**Every item needs an answer before sign-off.** The sign-off button shows how many are left ("3 to answer"). *Couldn't tell* is an answer: it's recorded, and it's a useful label too (the moment is ambiguous). Breaches that are cautions or advisories, and aren't near misses, aren't in the checklist; they're in the SOP panel as today, and can still be overridden there.

**How many:** flights in this curriculum typically give 4–10 items, sometimes more. **There's no limit for now**: every item that matches is in the checklist, to collect as many labels as possible. Most are callouts, by design: callout ratings are the labels nothing else can provide. The queue's time estimate warns about flights with many items ("24 items, ~9 min"). If sign-off gets too slow, a cap can be added later, and `review_items` will show which kinds of item are worth the time.

**Keyboard:** `Space` play / pause, `J` / `K` next / previous item, `1`–`6` answer the current item, `Enter` sign off.

### 5.3 How a callout is shown for rating

For a callout item, the checklist shows:

- What MAVIS said (`coaching_events.message`) and the time.
- What happened next: reaction time, whether the value moved the right way within 15 s (both from `progress.callout_responses`), and whether the rule broke anyway (from the rule check). Which control moved is a small addition to `callout_responses`.
- The video jumps to 5 s before it, with buttons to play from 5 s or 10 s before, so the instructor hears it in context.

### 5.4 Signing off, then the next flight

```
Comment for the trainee (optional)        [ Good bank control; watch the height in the left turn. ]
Focus for the next flight (optional)      [ Height in steep turns ✕ ]  [ + add ]
Seen: 92 % of the flight · 7 of 7 answered
[ Sign off › ]         next: Alex Tan · Effects of Controls 15 Dec 10:20
```

- **Sign off** saves, then **opens the next waiting flight straight away** (the same trainee's next flight, then the next trainee). After the last one, a short summary: flights signed off, time taken, items answered.
- **Focus for the next flight:** 1–2 short goals, picked from the rules broken in this flight or typed in. Picking a rule links the goal to it, so it's checked automatically on the next flights (below). Goals still open from earlier flights are listed here too.
- The existing **Sign off results** button on Review (outside the queue) stays, for a quick sign-off of a single flight. It's recorded as `via = 'review'`.

### 5.5 Focus goals: on Progress and Review, until the mistake stops

Focus goals are **not shown in MAVIS's lessons**: the briefing and the to-do card stay as they are, so the lesson isn't cluttered. They're shown in IRIS:

- **Progress (trainee view):** a "Your focus" card at the top: each open goal, who set it and when, and its progress ("met on 2 of the last 3 flights it came up in · 1 more to go").
- **Review of the trainee's flights:** a "Focus" line above the SOP panel with each goal that was open when the flight was flown, and how this flight went for it: **met** / **broken 2×** / **didn't come up**.
- **The queue checklist:** the first item is each open goal's result on this flight, so the instructor sees whether it's working. For a goal linked to a rule this needs no answer (it's read from the rule's final verdict). For a typed-in goal with no linked rule, the instructor answers **Still working on it / Achieved**.

**When a goal is done:** a goal linked to a rule closes by itself once the trainee **hasn't broken that rule on 3 flights in a row**:
- A flight counts if the rule applied and was met, **in any lesson** where that rule applies (not only the lesson the goal was set in). The instructor's verdict wins, so an override in the checklist counts.
- A flight where the rule didn't come up (didn't apply, or couldn't be judged) is skipped: it neither counts nor breaks the run.
- A flight where it's broken starts the count again from 0.
- The check happens at each sign-off, so it uses the instructor's final verdicts.

**If the mistake comes back:** when a rule linked to an achieved goal is broken again on a later flight, that flight's checklist starts with *"Achieved on 12 Dec: height in steep turns. Broken again on this flight (2×)."* with **Reopen** / **Leave closed**. This item must be answered like any other. Reopening sets the goal back to open with the count at 0, and the trainee sees it back in "Your focus". Leaving it closed is recorded, and the prompt comes back only if the rule is broken on a later flight again.

A typed-in goal closes when the instructor marks it **Achieved**. The instructor can also close any goal by hand ("no longer needed"). When a goal closes, the trainee's Progress page shows it under "Achieved" with the date: a small win worth showing.

A flight with no pilot account gets no focus goals.

## 6. Labels: what each answer means for ML

The key rule: **record what the instructor did, including looking and agreeing, separately from what they didn't look at.**

| What happened | Recorded as | Label strength |
|---|---|---|
| Checklist item answered (agree, override, rating, couldn't tell) | `review_actions` row | **Strong** |
| Rule overridden in the SOP panel | `rule_results.instructor_verdict`, plus an action row | **Strong** |
| Broken rule not in the checklist, but its moment was shown in the replay, and the flight was signed off | `seen_no_action` | Medium: probably agrees |
| Rule never shown (not flagged, moment not replayed), flight signed off | `unseen` | Weak |
| Flight signed off with the old button outside the queue | `via = 'review'` | Weak, unless items were answered |

**Why 2 random callouts per flight:** the other callouts are picked *because something looked wrong*. A model trained only on those would think most callouts are bad. Two random picks per flight give an unbiased sample to compare against, and over 600 flights a year that's 1,200 unbiased ratings. They're recorded with `picked_by = 'random'`.

**Instructor strictness:** every answer carries the instructor's account ID, so later we can see, for example, that one instructor overrides near misses far more often than another, and correct for it.

**Seen share:** each label can be weighted by whether its moment was actually shown, from the replay log (§7).

## 7. Data model

Additive, in a new `db/schema_signoff.sql`, applied at startup like `schema_schools.sql`.

```sql
-- the moments put in front of the instructor, and why (kept, so we know what was shown)
create table review_items (
    id            bigint generated always as identity primary key,
    session_id    uuid not null references sessions(id) on delete cascade,
    evaluation_id uuid references flight_evaluations(id) on delete cascade,
    kind          text not null check (kind in ('focus', 'rule_assess', 'breach', 'callout', 'debrief', 'data')),
    rule_result_id    bigint references rule_results(id) on delete cascade,
    violation_idx     int,                 -- which breach of that rule
    coaching_event_id bigint references coaching_events(id) on delete cascade,
    summary_id        bigint references flight_summaries(id) on delete cascade,
    t             double precision,        -- epoch s: where the video jumps
    reason        text not null,           -- 'warning' | 'near_miss' | 'ignored' | 'late' | 'burst' | 'random' | ...
    required      boolean not null default true,
    priority      int not null,
    picked_by     text not null default 'rule' check (picked_by in ('rule', 'random', 'model')),
    model_version text,                    -- when picked_by = 'model' (later)
    created_at    timestamptz not null default now()
);

-- what the instructor did with each one
create table review_actions (
    id            bigint generated always as identity primary key,
    item_id       bigint not null references review_items(id) on delete cascade,
    user_id       uuid references users(id) on delete set null,
    action        text not null,           -- 'agree' | 'override' | 'rate' | 'unsure' | 'noted'
    value         text,                    -- 'pass' | 'fail' | 'useful' | 'too_late' | ...
    reason        text,                    -- 'sim_glitch' | 'asked_for_it' | 'limit_too_tight' | 'other'
    note          text,
    seconds_open  real,                    -- time between the item coming up and the answer
    at            timestamptz not null default now()
);

-- callout ratings, also readable on their own (docs/ML_DATA_FORMAT.md §6)
create table callout_ratings (
    coaching_event_id bigint primary key references coaching_events(id) on delete cascade,
    rating        text not null check (rating in ('useful', 'too_late', 'too_early', 'wrong', 'too_much', 'unsure')),
    note          text,
    rated_by_id   uuid references users(id) on delete set null,
    rated_at      timestamptz not null default now(),
    item_id       bigint references review_items(id) on delete set null
);

-- which parts of the flight were shown during the review, and at what speed
create table review_views (
    session_id    uuid not null references sessions(id) on delete cascade,
    user_id       uuid references users(id) on delete set null,
    t0            double precision not null,   -- epoch s
    t1            double precision not null,
    speed         real not null,                -- 1, 2, 4, 8
    at            timestamptz not null default now()
);

-- how the sign-off happened, and the goals for next time
alter table flight_evaluations add column if not exists signed_off_via text
    check (signed_off_via in ('review', 'queue'));                 -- null = before this existed
alter table flight_evaluations add column if not exists review_seconds real;  -- queue: opened → signed off
alter table flight_evaluations add column if not exists seen_share real;      -- 0..1 of the flight shown

create table focus_goals (
    id            bigint generated always as identity primary key,
    trainee_id    uuid not null references users(id) on delete cascade,
    set_on_session uuid not null references sessions(id) on delete cascade,
    set_by_id     uuid references users(id) on delete set null,
    text          text not null,
    rule_title    text,                    -- linked rule (by title: rule ids change when a rule set is edited)
    status        text not null default 'open'
                  check (status in ('open', 'achieved', 'closed')),   -- achieved: 3 in a row (or marked); closed: by hand
    streak        int not null default 0,  -- flights in a row the linked rule was met (skips where it didn't apply)
    done_at       timestamptz,
    done_by_id    uuid references users(id) on delete set null,      -- null = closed automatically by the streak
    reopened      int not null default 0,  -- times reopened after the mistake came back
    created_at    timestamptz not null default now()
);

-- how each later flight went for each open goal (written at that flight's sign-off)
create table focus_goal_checks (
    goal_id       bigint not null references focus_goals(id) on delete cascade,
    session_id    uuid not null references sessions(id) on delete cascade,
    outcome       text not null check (outcome in ('met', 'broken', 'not_applicable', 'still_working', 'achieved',
                                                   'came_back_reopened', 'came_back_left_closed')),
    breaches      int,                     -- times broken on that flight
    streak_after  int not null,
    primary key (goal_id, session_id)
);
```

**When items are made:** the first time the flight is opened from the queue (or listed in it) after its rule check exists. They're stored, not recomputed, so what the instructor saw stays on record. A re-run of the rule check makes a new set for the new evaluation, and carries over answers to the same rule and moment.

**Focus goals are a label too:** what the instructor thinks matters most, and (from `outcome`) whether setting a goal helped.

## 8. API

New router `backend/app/routers/signoff.py`. Item picking goes in `backend/app/signoff.py` as pure functions (data in, items out), like `progress.py`, with a self-test.

| Endpoint | Who | What |
|---|---|---|
| `GET /signoff/queue?status=waiting\|signed_today&trainee=&instructor=` | instructor, admin | Flights grouped by trainee (admins: by instructor, then trainee), with tally, grade, item counts and estimated minutes; `count` for the sidebar badge |
| `GET /signoff/next?after={session_id}` | instructor, admin | The flight to open after this one (same trainee first, then the next trainee) |
| `GET /signoff/sessions/{id}/items` | instructor, admin | The checklist (made on first call), with answers so far |
| `POST /signoff/items/{id}/answer` | instructor, admin | `{action, value, reason, note, seconds_open}`. A rule answer also sets `rule_results.instructor_verdict` (the same as the SOP panel); a callout answer also writes `callout_ratings`; a debrief answer uses the existing rating |
| `POST /signoff/sessions/{id}/views` | instructor, admin | Batched `[{t0, t1, speed}]` from the replay, every few seconds |
| `POST /sessions/{id}/rule-results/sign-off` | instructor, admin | Existing; adds `via`, `review_seconds`, `focus: [{text, rule_title?}]`. With `via = 'queue'`, refused (409) while required items are unanswered. Also checks every open focus goal against this flight and updates its streak (any lesson where the rule applies) |
| `GET /signoff/stats?days=30` | instructor, admin | `days` 7 / 30 / 90 / 0 (all time). Waiting now, flights signed off, median minutes per flight, median seen, answers by kind, breach override rate (near miss vs warning, with reasons), callout ratings, focus goals; admins also get a row per instructor (§15) |
| `GET /focus-goals?trainee=` | the trainee, their instructor, admin | Open and achieved goals with their checks (Progress and Review) |
| `PATCH /focus-goals/{id}` | instructor, admin | `{status: 'achieved' \| 'closed' \| 'open'}`: close a goal by hand, or reopen it (also what the "came back" item's Reopen does) |

**Access:** each endpoint uses `access.check` / `visible_sql`, as today; admins see all. Before a second school joins, the queue must also filter on `school_id` (see `schema_schools.sql`'s "not done yet").

## 9. Where ML plugs in later

The queue is built so that models can replace its rules one at a time, without changing the page:

| Today (rules) | Later (model) |
|---|---|
| Flag breaches that are warnings or near misses | Flag breaches the model thinks the instructor would **override**: the answers the model is least sure about are the most useful to ask for |
| Flag callouts that were ignored, late or in bursts | Flag callouts the coaching model is least sure about |
| Replay pauses at checklist items | Also pauses where the shadow breach predictor and what happened disagree (a missed warning, or a false alarm) |
| Estimated minutes from flight length and item counts | Learned from `review_seconds` per instructor |

Every model-picked item keeps `picked_by = 'model'` and `model_version`, and the random callouts stay, so the model's choices can always be checked against an unbiased sample.

## 10. Build order

| Step | What | Size |
|---|---|---|
| 1 | Queue page (list, grouping, admin view, badge, Run check), queue bar on Review, **sign off opens the next flight**, `signed_off_via` / `review_seconds` | M · **Done**: `db/schema_signoff.sql`, `backend/app/routers/signoff.py`, `frontend/src/pages/SignOff.jsx`, queue mode in `Review.jsx` / `RuleChecksPanel.jsx` |
| 2 | Checklist: items, answers, required before sign-off, `review_items` / `review_actions` / `callout_ratings`, keyboard | L · **Done**: `backend/app/signoff.py` (+ `signoff_selftest.py`), checklist endpoints in `routers/signoff.py`, `frontend/src/components/session/Checklist.jsx` (§12) |
| 3 | Guided replay: whole-flight strip, speed, pause at items, `review_views` / `seen_share` | M · **Done**: `useGuidedReplay.js`, `ReplayStrip.jsx`, `useSeenTracker.js`, view endpoints in `routers/signoff.py` (§13) |
| 4 | Focus goals: set at sign-off; streak checked at each sign-off; "Your focus" card on Progress, focus line on Review, result in the checklist | M (IRIS only; MAVIS unchanged) · **Done**: `backend/app/focus.py` (+ `focus_selftest.py`), `routers/focus.py`, `components/session/Focus.jsx` (§14) |
| 5 | Sign-off stats card on Progress | S · **Done**: `GET /signoff/stats` in `routers/signoff.py`, `frontend/src/components/SignoffStats.jsx` (§15) |

Step 1 on its own makes the daily sign-off quicker to get through. Step 2 is where the labels come from. Steps 2 and 3 can be built in parallel.

## 11. Open questions

None. All settled (see the decisions table at the top).

## 12. As built: step 2 (the checklist)

What the code does, including the choices made while building it:

- **Where:** its own **Checklist** pane at the bottom of Review's docked column, under the SOP rule checks pane (side by side with them in a wide popped-out window), only when the flight is opened from the queue (`?queue=1`). A title-bar chip shows how many are left and jumps to it. Opened from Sessions, Review is unchanged.
- **When it's made:** the first time the checklist is opened (or the queue sign-off checks it), for the flight's latest rule check, and stored. Later opens only add a debrief written since (Review starts writing the debrief when a flight is opened, often after the checklist exists). A re-run rule check gets a new checklist; answers to the same moments are copied across with the note *"carried over from the earlier rule check"*. MAVIS already keeps the instructor's rule verdicts on a re-check.
- **Near miss:** for a band rule, 10 % of the tolerance on the side that was crossed (× the strictness's `tol_mult`, as MAVIS checks it). A limit rule (*at most 85 kt*) has no tolerance of its own, so `LIMIT_TOLERANCE` in `app/signoff.py` stands in for one (10 kt, 100 ft, 200 fpm, 5°, …): 10 % of that is the near-miss margin. **Instructors should check these values.**
- **Breaches are per moment:** a warning rule broken 3 times gives 3 items. The rule-level verdict follows the answers: once **every** breach of a rule is marked *not a breach*, the rule becomes met (`instructor_note` = "Checklist: not a breach"). Marking one back as a real breach undoes that, but never an override made by hand in the SOP panel.
- **MAVIS's voice** (`docs/MAVIS_VOICE.md`): callouts are timed from when the trainee heard them, and a callout that was cut off (or never said) is asked about with reason *cut*; the item shows when it was heard and how much of it.
- **Callouts:** MAVIS's spoken correction lines with a code (`who = 'instructor'`, not `info`), as the Progress page counts them. *Late* = a breach of what the callout was about started within 15 s after it (any breach when that can't be told). *Burst* = 3 or more within 30 s. The 2 random picks are seeded by the session, so they're the same every time the checklist is made.
- **Answers:** a rule to assess sets the rule's verdict (as Met / Not met / Didn't apply in the SOP panel); a callout answer is also written to `callout_ratings` (the latest wins); a debrief answer is the debrief's own rating. Every answer is kept in `review_actions` with how long the item was open.
- **Sign-off:** from the queue, refused (409) while any item is unanswered; the button says how many are left. **Enter** signs off once everything is answered.
- **Jumping to an item:** picking one moves the video and timeline to 5 s before it; its **▶ Play from 5 s / 10 s before** buttons play from either.
- **Keys:** J / K, 1–6, Space, Enter, on the Review page and in the popped-out dock window alike. Mouse clicks on checklist buttons don't take the keyboard focus, so the keys keep working after a click.
- **The queue page** shows "Checklist: 3 of 15 answered" for flights whose checklist exists, and uses its real size for the time estimate.
- **Self-test:** `python -m app.signoff_selftest` (from `backend/`).

## 13. As built: step 3 (the guided replay)

- **Where:** under Review's timeline chart, only from the queue: the whole-flight strip (lined up with the chart's time axis), **▶ Replay whole flight**, the **Stop at items** switch, what it's doing, and **Seen N %**. The speed is the timeline's own speed menu, which gained 4× and 8×; a queued flight opens at **4×**.
- **The strip:** a dot per checklist item (hollow once answered), a red bar per broken rule's stretch, and shading over what's been shown. Click anywhere to go there.
- **Stopping at items** (`useGuidedReplay.js`), on by default (remembered per browser): whenever the flight plays -- ▶, "Replay whole flight", a checklist item's Play button -- at whatever speed the menu is on, it drops to normal speed 10 s before each item still to answer, plays through "the moment" (a breach: its length, 3–20 s; a callout: what was heard of it + 3 s, up to 15 s; anything else: 3 s), then pauses with the checklist on that item. Answering (keys or click) carries on by itself at the speed it was going before; a speed picked in the menu in the meantime is kept. Pressing play without answering carries on too and leaves the item to answer. Moving away from an item by hand (±10 s, a click on the strip) drops it. It stops at the end instead of looping. Answered items go by at speed. Unticked, playback is just playback.
- **"Replay whole flight"**: from the start, at the menu's speed (4× if the menu is on 1×).
- **Picking an item in the checklist** (a click, J / K, or its Play from 5 s / 10 s buttons) plays it straight away, even when paused: at the menu's speed (4× if it's on 1×) up to the item, normal speed from the item itself through its moment, then a pause. That's for any item, answered or not: an unanswered one waits for the answer and then carries on; an answered one just pauses there ("Played (already answered)"). With Stop at items off, picking an item just plays from before it at the current speed.
- **Fast playback with the videos** (`hooks.js`, `useSessionData.js`; all of Review's playback): up to 2× the clock waits for a buffering video, and a video drifting 0.75 s is put back, as before. Faster, the videos play at the speed by themselves and are put back only if they drift 0.75 s × speed / 2 (3 s at 8×): putting them back at 0.75 s meant a seek that stalled them again, so 4× / 8× crawled below 1×. Instead, the clock waits while a video's picture is more than 1 s behind, so what the timeline says (and where the replay slows down) is what's on screen. On a PC that can't decode heavy footage at 8×, playback runs as fast as the picture can keep up (about 4.6× for a 12 Mbit/s 1080p test video in a headless browser) rather than the picture falling behind.
- **Seen** (`useSeenTracker.js`): every stretch the playhead runs through while playing, at any speed, is sent in batches (every 5 s and whenever playback stops) to `review_views`. A step counts as watched when it's about as far as the time that passed × the speed; a seek moves further, so a jump isn't counted as seen. Earlier visits to the flight count too. The share for whoever signs off is saved as `flight_evaluations.seen_share` (shown in the Sign off box as "Seen: N % of the flight while it played"). It's a fact about the review, not a gate.
- **Rating an item moves the video on with the checklist:** rated while its moment plays, while paused for it, or after looking at an answered one again, the video carries on at the speed it was going before to the next item -- the one the checklist moved to. From then on it only stops at items from there onward: an earlier one still to answer whose moment overlaps (a callout cut off by the one just rated) isn't gone back to; it stays in the checklist to click. Going back before it by hand, or "Replay whole flight", stops at earlier items again.
- **While stopping at items drives the video** (playing, or paused for an answer), moving on to the next item after an answer doesn't move the video. Clicking the replay controls doesn't take the keyboard focus, so 1–6, Space and Enter keep working.

## 14. As built: step 4 (focus goals)

- **Setting them:** in the Sign off box (queue or not, instructors, flights with a pilot account): **new goals**, up to 3 per sign-off, and the ones the trainee is already working on (each can be closed). The flight's broken rules are **suggested** in this order (`focus.suggest`, `rank_suggestions`), leaving out rules an open goal already follows, and the **first 2 come pre-filled**: (1) **came back**: the trainee had a goal for it (achieved, or closed by hand) and it's broken again -- keeping it **reopens that goal** (one goal per rule, its history kept; not offered if this flight's checklist said *Leave closed*); (2) **keeps happening**: broken on this flight and on at least 2 of the last 3 checked flights (this one and the 2 before); (3) **most broken** on this flight, then the most serious. Each shows why ("came back · achieved 12 Dec", "broken on 3 of the last 3 flights"). The instructor removes them, adds another broken rule from the list (same order), or types a goal in. Not pre-filled when a flight is signed off again. The list shows each broken rule once with how many times it was broken (rules with the same title in both rule sets, or worded with different case or spacing, count as one). They're saved with the sign-off and count from the trainee's next flight on.
- **A goal linked to a rule** (`app/focus.py`) is checked at each later flight's sign-off from the rule's final verdict (the instructor's override wins), in any lesson where the rule applies: met counts, broken starts the count again, a flight where the rule didn't come up is skipped. Met on **3 flights in a row** -> achieved. The count is always worked out again from the per-flight checks -- after a sign-off, a sign-off taken back, a flight deleted, and whenever the goals are read -- so it stays right (deleting the flight that broke a goal puts its count back); flights signed off out of order count in flight order. Rules are matched by title, ignoring case, spacing and a trailing full stop.
- **A typed goal** is asked on each later flight's checklist: *Still working on it* / *Achieved*.
- **Came back:** an achieved rule-linked goal whose rule is broken on a later flight: that flight's checklist asks *Reopen* / *Leave closed* (required, like any item). Reopened, it's open again and counts afresh from that flight; *Leave closed* is recorded and asked again only if it's broken on a later flight too.
- **Decisions made on a flight are tied to it** (`focus.decide_on_flight`): reopening a goal (its checklist's *Reopen*, or keeping a "came back" suggestion at sign-off) and marking a typed goal *Achieved* keep the goal's state from before with that flight's check. Answering differently on the same flight (*Leave closed* after *Reopen*) puts it back first, so reopening twice counts once; **deleting the flight puts the goal back as it was** (closed, achieved, or open, with its reopen count).
- **The checklist** starts with the focus goals. A rule-linked one shows this flight's result and needs no answer (it isn't counted in "N of M answered"); typed and came-back ones need an answer.
- **Review:** "Focus from earlier flights" at the top of the SOP rule checks pane, for the trainee and the instructor: each goal that applied to this flight and how it went (met ✓ / broken 2× / didn't come up / achieved earlier, broken again), with progress dots.
- **Progress:** "Your focus" (instructors: "<name>'s focus") above the trainee's charts: open goals with progress ("met on 2 flights in a row · 1 more to go"), who set them and when, how many times reopened; the achieved ones with the date. Instructors can mark a goal achieved, close it, or reopen an achieved one. Not shown in MAVIS's lessons.
- **Access:** a trainee sees only their own goals; an instructor their trainees'; an admin anyone's. Only the trainee's instructor (or an admin) changes a goal by hand.
- **Self-test:** `python -m app.focus_selftest` (from `backend/`).

## 15. As built: step 5 (sign-off stats)

- **Where:** Progress → Instructor dashboard, a "Sign-off" card at the top (`components/SignoffStats.jsx`), with a 7 days / 30 days / 90 days / All time switch (30 days to start). An instructor sees their own sign-offs and checklist answers; an admin sees everyone's ("Sign-off: everyone") plus a table with a row per instructor. Trainees don't see it (the endpoint answers 403).
- **Tiles:** *Waiting now* (flights in the queue now, whatever the period, and how old the oldest is; click to open the queue). *Signed off* (flights whose latest rule check was signed off in the period, by this instructor; how many came from the queue). *Per flight* (median `review_seconds` of queue sign-offs). *Seen* (median `seen_share`, over the sign-offs that have one, with how many). *Breaches overridden* (share of breach items answered "not a breach").
- **Breaches marked "not a breach":** the override share for **near misses** vs **warnings**, and the reasons given (sim glitch / I asked for it / limit too tight / other). If near misses get overridden much more often, the 10 % margin is too tight.
- **Callout ratings:** how many of each rating (useful, too late, too early, wrong, too much, couldn't tell). These are the labels for the coaching model (§6), so this shows whether enough are coming in and which way they lean.
- **Focus goals** (the ones this instructor set; an admin: everyone's): *set* in the period, *achieved* in the period (whenever they were set), *open now*, and how many times the goals set in the period were *reopened*. Also: rules assessed by hand, AI debrief rated helpful / not helpful.
- **Counting:** an answer counts once per checklist item (its latest), in the period its latest answer was given. A flight signed off, taken back and signed off again counts once.
- **Charts:** stat tiles for the headline numbers; bar lists in one colour with the number written beside each bar (and a hover title). No legend, since nothing is told apart by colour.
