# Progress data for machine learning: the common format

**Status:** design note, brainstorm stage. Nothing here is built yet.
**Goal:** record every flight so that it can train models for MAVIS later, across trainees, aircraft, simulators and schools, without losing what makes each one different.

## 1. What the data is for

| Use | Question the model answers | Grain |
|---|---|---|
| **Breach predictor** (MAVIS warns before the mistake) | Will this rule be broken in the next 5 / 10 / 20 s? | One row per second of flight |
| **Better coaching** | Did this callout help this trainee, at this moment? Which wording or timing works for them? | One row per callout |
| **Progress tab / mastery** | How solid is each skill? Is the trainee ready for the next lesson? | One row per lesson step attempt |
| **Sign-off queue** | Which flights and moments need the instructor's eyes? | Built from the three above |

The amount of data decides the model, not the other way round. With fewer than 20 trainees a year, we start with simple baselines and gradient-boosted trees on the features below. Sequence models and pretrained "flight + gaze" models become worth it once data from several schools is combined (see §8). Qwen stays the voice: it decides *what to say*, while the small model decides *when*.

## 2. Principles

1. **Store values relative to the rule, the aircraft and the person, not only raw numbers.** "80 % of the way to the speed limit" means the same in a C172 and a PA-28, and in any school's handbook. Raw values are still kept alongside.
2. **The same code makes the features live and after the flight.** If MAVIS computes "seconds since last look at the airspeed" one way live and IRIS computes it another way offline, a model trained on IRIS data fails live. One shared Python package (`features/`) is used by both.
3. **Every row knows where it came from:** school, aircraft profile, simulator, rule-set version, strictness, mode, data-format version.
4. **Every label knows who made it:** automatic check, confirmed by an instructor, or overridden by one, and which instructor.
5. **Bad data is flagged, not dropped.** Eye-tracker dropouts, clock not synced, sim paused, MAVIS flying the demo: each becomes a flag column, and the training script decides what to leave out.
6. **Trainees are pseudonymous outside their school.** A combined dataset carries a stable random ID, never a name.

## 3. Context fields (on every row)

| Field | From | Notes |
|---|---|---|
| `school_id` | `sessions.school_id` (`schools` table, `db/schema_schools.sql`) | Added; one "Default school" for now |
| `anon_id` | `users.anon_id` (random UUID per account) | Pseudonymous; the name stays inside the school. Instructors have one too |
| `instructor_id`, `signed_off_by_id`, `reviewed_by_id` | `users.instructor_id`, `flight_evaluations.signed_off_by_id`, `rule_results.reviewed_by_id` | Who assigned / signed off / overrode; used to adjust for strictness |
| `session_id`, `flight`, `attempt` | `sessions`, `session_flights`, `flight_events` | |
| `aircraft_profile` | `sessions.aircraft_profile` (else `flight_evaluations.aircraft_profile`) | e.g. `c172sp_g1000` |
| `sim_source`, `sim_adapter`, `mavis_version` | `sessions` | MSFS, X-Plane, …; MAVIS's adapter (`msfs` / `replay` / `mock`: replayed and mock flights aren't real trainee flying); the MAVIS build that recorded it |
| `lesson_id`, `step_id`, `step_kind` | `flight_events.event_id`, `kind` | `kind = 'demo'` rows are MAVIS flying: flagged, never trained on as the trainee |
| `skill_codes` | **new**: tags on each lesson step in the YAML | ACS element codes (e.g. `PA.V.A.S2`, already used in `acs-guided-instruction.md`), the common skill list across schools |
| `mode`, `strictness` | `sessions.mode`, `flight_evaluations.strictness` | Labels depend on these (§6) |
| `rule_set_ids`, `rules_hash` | `flight_evaluations.rule_set_ids`, hash of `flight_evaluations.rules` | The exact rules the labels were judged against |
| `days_since_last_flight`, `prior_attempts_of_skill` | derived | Forgetting and practice effects |
| `format_version` | constant in `features/` | Bumped whenever a feature's definition changes |

## 4. Dataset A: one row per second (breach predictor)

**Key:** `session_id, t` (1 Hz, aligned to `flight_data.ts`). One row per second per *active rule*, so a second where 6 rules apply gives 6 rows sharing the same flight and gaze features.

### 4.1 Rule-relative features (handbook-independent)

Computed from the rule definition in `flight_rules` (`kind`, `metric`, `target`, `tol_hi/lo`, `min/max_value`) and the current value.

| Feature | Definition |
|---|---|
| `band_pos` | For a `band` rule: `(v − target) / tol`, using `tol_hi` above the target and `tol_lo` below. −1…+1 = inside; beyond ±1 = broken |
| `limit_margin` | For a `limit` rule: distance to the limit divided by the metric's reference scale `s_m` (below). 0 = at the limit, negative = past it |
| `rate_toward_limit` | How fast the value is moving toward the nearest edge, in `s_m` per second (smoothed over 2 s) |
| `time_to_limit_s` | `margin / rate`, capped at 30 s; 30 when moving away |
| `seconds_in_band_edge` | How long the value has sat in the outer 25 % of the band |
| `rule_kind`, `metric`, `severity` | Categorical |
| `rule_active_s` | Seconds since this rule started applying (phase entry or condition met) |

**Reference scale `s_m`** per metric, kept in the aircraft profile so that a faster aircraft gets a bigger scale: speed 5 kt (C172), altitude 50 ft, vertical speed 200 fpm, bank 5°, pitch 3°, rpm 100. Default values live in `features/`; the profile can override them.

### 4.2 Aircraft-relative flight features

| Feature | Definition |
|---|---|
| `ias_over_vref` | IAS ÷ the profile's reference speed for the phase (`vy` in the climb, the approach speed on final, …) from `v_speeds` |
| `ias_trend`, `vs_trend`, `bank_trend`, `alt_trend` | Slope over the last 5 s, divided by `s_m` |
| `ias_sd_10s`, `alt_sd_10s`, … | Steadiness over the last 10 s, divided by `s_m` |
| `elev_pos`, `ail_pos`, `rud_pos`, `throttle` | Controls on a −1…1 (or 0…1) scale, whatever the sim reports |
| `reversals_30s` | Stick and pedal direction changes in the last 30 s (same rule as `progress.py`) |
| `control_activity_10s` | Mean absolute control movement over 10 s |
| `phase`, `step_elapsed_s`, `step_progress` | Where in the lesson, and how far through the step (0…1) |

### 4.3 Gaze features (cockpit-independent)

All gaze is reduced to **instrument roles** (`aoi_roles.role_of`), never screen coordinates, so a different cockpit or eye tracker gives the same features.

| Feature | Definition |
|---|---|
| `since_look_rule_instr_s` | Seconds since the pilot last looked at an instrument that shows this rule's metric (`aoi_roles.METRIC_ROLES`), capped at 60 |
| `since_look_<role>_s` | Same, for airspeed, altimeter, attitude, VSI, outside |
| `share_<role>_10s` | Share of the last 10 s on each role |
| `gaze_spread_10s` | Normalised entropy (as `progress._entropy`) |
| `longest_dwell_10s` | Longest single look, outside excluded |
| `gaze_valid_10s` | Share of the last 10 s with a usable gaze sample (quality flag) |

### 4.4 Workload features (person-relative)

Workload has a different baseline for every pilot, so the raw number never goes in.

| Feature | Definition |
|---|---|
| `wl_z_flight` | Workload against this flight's calm stretch (what `workload.analyse` does now) |
| `wl_z_trainee` | **New:** against the trainee's own long-run baseline: median and MAD of their calm stretches over their last 10 flights, kept in a new `trainee_baselines` table |
| `wl_trend_10s` | Slope of `wl_z_trainee` |
| `blink_rate_30s`, `pupil_z_trainee` | Same idea for the raw signals |

### 4.5 Coaching and history features

| Feature | Definition |
|---|---|
| `since_callout_s`, `last_callout_code` | Time since MAVIS last spoke, and about what |
| `callouts_60s` | How busy MAVIS has been |
| `rule_breaches_this_flight` | Times this rule has already been broken this flight |
| `skill_mastery` | The trainee's current mastery estimate for the rule's skill (from dataset B), so the model knows who's flying |

### 4.6 Labels (dataset A)

| Label | Definition |
|---|---|
| `breach_in_5s`, `breach_in_10s`, `breach_in_20s` | A violation of this rule starts (`rule_results.violations[].t0`) within the horizon |
| `breach_in_10s_standard` | The same, re-judged at **standard** strictness, so labels from lenient and strict sessions can be combined (as every scorecard is already also worked out at the check-ride standard) |
| `in_breach` | Currently broken. These rows are **excluded** from training: the question is predicting the start |
| `prevented_by_callout` | A callout about this metric came, then the value turned back before the limit. Treated as a soft positive or kept out (decided per experiment); without it, MAVIS's own coaching hides the breaches it prevented |
| `label_source` | `auto` / `instructor_confirmed` / `instructor_overridden` (from `rule_results.instructor_verdict`, `reviewed_by`) |

## 5. Dataset B: one row per step attempt (progress and mastery)

**Key:** `session_id, seq` (one `flight_events` row).

| Group | Fields |
|---|---|
| Context | §3, plus `outcome` (completed / skipped / retried / abandoned) and `duration_s` |
| Scores | Scorecard sub-scores where the step has them; the step's `score` and `grade` |
| Rules | Per rule that applied: pass / fail, breach count, worst `band_pos` / `limit_margin` |
| Handling | `ias_sd`, `alt_sd`, `vs_sd` ÷ `s_m`; reversals per minute |
| Scan | Share per role, seconds between looks per instrument, spread, longest gap |
| Workload | Mean and peak `wl_z_trainee` |
| Coaching | Callouts given, responded to, fixed it, ignored |
| Causes | Counts per cause code from `incident_findings` |
| Labels | `step_passed` (instructor's verdict if given), `skill_codes` for mastery models |

The Progress tab is built from this dataset, so the page and the models read the same numbers.

## 6. Dataset C: one row per callout (coaching)

**Key:** `coaching_events.id`.

| Group | Fields |
|---|---|
| The callout | `code`, `severity`, wording variant ID (**new**: which phrasing MAVIS chose), `was_predictive` (**new**: warned *before* a breach vs reacted *after*), predicted risk at that moment |
| Situation | The dataset A features at that second |
| Response | `reaction_s`, which control moved, `helped` (the value moved the right way within 15 s), `breach_followed` |
| Instructor rating (**new**) | `useful` / `too_late` / `too_early` / `wrong` / `too_much`, plus an optional note, rater, time |
| Experiment | `arm` when MAVIS was randomly choosing between options (warn early vs late, wording A vs B), so the effect can be measured fairly |

**About ratings:** callout ratings carry over between schools better than rule verdicts, because they're about timing and tone, not the handbook. They're collected in the sign-off queue (§10), one click per flagged callout.

## 7. Quality flags (every dataset)

`eye_valid_share`, `clock_synced` (from `eye_clock`), `sim_paused`, `is_demo`, `after_restart`, `sample_rate_hz`, `replay` (data from the replay adapter, not a live flight). Training scripts filter on these; nothing is dropped at write time.

## 8. Combining schools, aircraft and simulators

| What differs | How the format absorbs it |
|---|---|
| School handbooks | Rule-relative features (§4.1) and the `_standard` labels. `school_id` and `rules_hash` stay on every row, so a per-school adjustment can be learned |
| Aircraft | Aircraft-relative features (§4.2) and per-profile `s_m`. Models: one shared model plus a small per-aircraft add-on (or the aircraft as an input) |
| Simulators | The adapter converts units, rates and control ranges to MAVIS telemetry units before anything is stored. `sim_source` is kept to check for drift |
| Cockpits and eye trackers | Instrument roles only (§4.3) |
| Lessons | `skill_codes` (ACS) as the common skill list |
| Instructors | `instructor_id` on labels; each instructor's strictness can be measured and corrected for |
| Trainees | Person-relative workload; evaluation always on **trainees the model hasn't seen** (and, once there are several schools, **schools it hasn't seen**) |

**Sharing:** combining needs each school's written consent and a data agreement (e.g. Singapore's PDPA). The export carries only `anon_id`, no names or emails. Each school's decision is stored in `schools.data_sharing` (`none` / `federated` / `pooled`) with when and by whom it was signed. If a school won't share raw data, the fallback is federated training: each school trains on its own data and only shares model updates. The format is the same either way.

## 9. Changes to the database this needs

| Change | Why | Status |
|---|---|---|
| `schools` table (with data-sharing consent fields); `school_id` on `users`, `sessions`, `flight_rule_sets`, `sop_documents` | There was no school anywhere | **Done** (`db/schema_schools.sql`) |
| `users.anon_id` | Pseudonymous ID for combined data | **Done** |
| `sessions.aircraft_profile`, `sim_adapter`, `mavis_version` | Which aircraft profile, adapter and MAVIS build produced the data | **Done** |
| `flight_evaluations.signed_off_by_id`, `rule_results.reviewed_by_id` | Labels point at the instructor's account, not only a name that can change | **Done** |
| Unique active rule-set index on `(school_id, aircraft_profile)` instead of `(aircraft_profile)`, plus MAVIS `sop/store.py` | Two schools can't have different handbooks for the same aircraft | When a 2nd school joins |
| Schools kept apart in `access.visible_sql` | Instructors see every flight with no pilot account | Before a 2nd school joins |
| `skill_codes text[]` on `flight_events` (from the lesson YAML) | Common skill list | To do |
| `trainee_baselines (trainee, signal, median, mad, n_flights, updated_at)` | Person-relative workload | To do |
| `callout_ratings (coaching_event_id, rating, note, rated_by, rated_at)` | Coaching labels | To do |
| `coaching_events`: `variant`, `predictive`, `predicted_risk`, `arm` | Fair comparisons between callout options | To do |
| `shadow_predictions (session_id, t, rule_id, model_version, p5, p10, p20)` | The predictor running silently before it speaks; the Progress tab shows how well it did | To do |
| `ml_exports (id, format_version, filters, created_by, created_at, row_counts)` | Which data trained which model | To do |

## 10. How the Progress tab fits in

- **Sign-off queue (instructors):** the day's flights, each with suggested rule verdicts, flagged moments and flagged callouts. Confirm or override with one click; rate callouts. This is where most labels come from.
- **Prediction track record (instructors):** from `shadow_predictions`: on each flight's timeline, predicted risk against actual breaches; how many seconds early MAVIS would have warned; share of warnings that were right.
- **Skill map (trainees and instructors):** from dataset B, mastery per ACS skill, with the evidence behind it.
- **Export (admins):** Parquet files split by `school_id / aircraft_profile / format_version`, with a data card (JSON) listing the filters, versions and row counts.

## 11. Order of work

1. `features/` package, used by IRIS offline first. Datasets A–C built after each flight and cached like `session_progress_stats`.
2. Schema changes in §9 that are cheap now. Done: schools, `anon_id`, flight provenance, sign-off by account id. Next: `skill_codes`, `callout_ratings`.
3. Sign-off queue on the Progress tab (starts collecting labels).
4. Baseline predictor ("time to limit") and LightGBM in shadow mode; the track record on the Progress tab.
5. Run the same `features/` code inside MAVIS's live loop; early warnings switched on per trainee level, with randomised arms to measure the effect.

## 12. Open questions

- Which reference scales `s_m` per metric, and do instructors agree with them?
- Prediction horizons: are 5 / 10 / 20 s the right ones for a C172 lesson?
- How to treat breaches MAVIS prevented: soft positive, separate label, or left out?
- Where `features/` lives so both MAVIS and IRIS import it (a shared package in the repo, or a copy kept in step by a test).
- Retention: how long raw eye and flight data are kept, and what's deleted when a trainee leaves.
