# Progress data for machine learning: the common format

**Status:** design note. Built so far: the database changes in §9, the sign-off queue (labels), and dataset A with the silent baseline predictor (§13). Datasets B and C and any trained model are not built yet.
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
| `skill_codes text[]` on `flight_events` (from the lesson YAML) | Common skill list | **Done** (`db/schema_ml.sql`, `backend/app/skills.py`; lessons tagged with ACS 6C tasks) |
| `trainee_baselines (user_id, signal, median, spread, n_flights, sessions, updated_at)` | Person-relative workload | **Done** |
| `callout_ratings (coaching_event_id, rating, note, rated_by, rated_at)` | Coaching labels | **Done** (`db/schema_signoff.sql`, sign-off checklist) |
| `coaching_events`: `variant`, `predictive`, `predicted_risk`, `arm` | Fair comparisons between callout options | **Done** (columns; nothing writes them until MAVIS has options to choose from) |
| `shadow_predictions (session_id, model_version, t, rule_id, rule_title, metric, p5, p10, p20, time_to_limit_s, warned)` + `shadow_runs` (one row per flight and predictor: track record, eye-signal medians) | The predictor running silently before it speaks; the Progress tab shows how well it did | **Done** (only seconds with some risk are stored) |
| `ml_exports (id, dataset, format_version, filters, row_counts, sessions, created_by_id, created_at)` | Which data trained which model | **Done** |

## 10. How the Progress tab fits in

- **Sign-off queue (instructors):** the day's flights, each with suggested rule verdicts, flagged moments and flagged callouts. Confirm or override with one click; rate callouts. This is where most labels come from.
- **Prediction track record (instructors):** **built** as the "Early warning: silent test" card (§13): how many breaches it would have warned of, how early, share of warnings that were right, false alarms per hour, by value and by rule. Not yet: the predicted risk on each flight's Review timeline.
- **Skill map (trainees and instructors):** from dataset B, mastery per ACS skill, with the evidence behind it.
- **Export (admins):** **built** as "Download training data" on that card: dataset A as gzipped CSV with a data card (JSON) listing the filters, versions, columns and row counts (Parquet needs a library IRIS doesn't have yet; the columns are the same).

## 11. Order of work

1. Shared feature package: **done for dataset A** (`ml/flightfeatures`, §13), used by IRIS after the flight and by MAVIS live. Datasets B and C: to do.
2. Schema changes in §9: **done**, except keeping schools apart (needs a second school).
3. Sign-off queue (starts collecting labels): **done** (`docs/SIGNOFF_QUEUE.md`).
4. Baseline predictor ("time to limit") in shadow mode with its track record on the Progress tab: **done** (§13). Next: a trained model (gradient-boosted trees) in shadow mode beside it, once there are a couple of months of flights, kept only if it beats the baseline on trainees it never saw.
5. Run the same code inside MAVIS's live loop: **running silently** (§13). Next: early warnings switched on per trainee level, with randomised arms to measure the effect.

## 12. Open questions

- Which reference scales `s_m` per metric, and do instructors agree with them?
- Prediction horizons: are 5 / 10 / 20 s the right ones for a C172 lesson?
- How to treat breaches MAVIS prevented: soft positive, separate label, or left out?
- ~~Where `features/` lives~~: settled, `ml/flightfeatures` at the repo root, imported by both (§13).
- Retention: how long raw eye and flight data are kept, and what's deleted when a trainee leaves.

## 13. As built: dataset A and the silent early-warning test

**The shared code** is `ml/flightfeatures` at the repo root (pure Python, standard library only). IRIS (`backend/app/ml_shadow.py`) and MAVIS (`runtime/sop_live.py`) both import it, so a row means the same thing after the flight and live. Every feature at time t uses data up to t only. `FORMAT_VERSION = "1"`; bump it whenever a feature's definition changes. Self-test, from `ml/`: `python -m flightfeatures.selftest`. It checks that the rule geometry matches MAVIS's `sop/evaluate.py` sample by sample at all three strictness levels, that cutting a flight short gives the same rows up to the cut, and that the planted breaches are warned of with no false alarms.

**Dataset A, version 1.** One row per second per band / limit rule that applies, with:
- rule-relative columns (§4.1)
- flight columns: trends and steadiness in reference scales, controls, control activity, reversals
- gaze columns by instrument role (§4.3)
- workload: fixation and blink rate over the last 20 s, plus `wl_z_trainee` against the trainee's own baseline from earlier flights
- coaching columns (§4.5)
- the labels (§4.6)
- the context fields (§3)

Not in version 1:
- `ias_over_vref`
- `wl_z_flight`: workload.py's windows look ahead, so it isn't causal
- `pupil_z_trainee`
- `skill_mastery`: needs dataset B
- `step_progress`
- `prevented_by_callout`: `since_callout_metric_s` is there to study it
- `breach_in_10s_standard`: the row carries `strictness` instead

Rows during MAVIS's demo flying are kept, with `demo = true`.

**The baseline predictor** (`TimeToLimit`, `ttl-1`) isn't machine learning. It takes the value's rate over the last 2 s and works out the time until it reaches the edge it's heading for. That becomes a risk for 5 / 10 / 20 s. A would-be warning is the 10 s risk at 0.5 or more for 2 s in a row (the edge 10 s away or closer):
- not while the rule is already broken
- not while a band rule is settling after a phase change
- not during MAVIS's demo flying
- then quiet for that rule until it has been clear for 10 s

**After each flight (IRIS).** The Progress card runs any flight that has no run yet, or whose rule check, instructor verdicts or data changed since. It goes oldest first, up to 25 per visit. A run:
- replays the flight
- stores the seconds with some risk (`shadow_predictions`)
- stores the track record (`shadow_runs.record`), counted against the breaches in the flight's latest rule check:
  - a breach counts as **warned of** if a warning came in the 20 s before it started
  - a warning is **right** if a breach of that rule started within 20 s after it
- updates the trainee's eye-signal baseline (`trainee_baselines`) from their last 10 flights with eye data

A flight without a rule check isn't run; the card says how many.

**During the flight (MAVIS).** The same `FeatureStream` and predictor run on every tick next to the live rule checks. They say nothing, show nothing and store nothing: MAVIS only logs how many times it would have warned. Any error switches it off for the rest of the flight without touching the rule checks or the callouts. Gaze isn't fed to it live yet: MAVIS doesn't receive the eye samples, IRIS does.

**On the Progress page** (Instructor dashboard, under Sign-off), the "Early warning: silent test" card shows:
- tiles: breaches seen coming, how early (median), warnings that were right, false alarms per hour a rule applied, training rows
- a bar list by value (airspeed, bank, …)
- a table by rule

Instructors see their trainees' flights; admins see everyone's. Admins also get **Download training data**: dataset A for the period as gzipped CSV, with a data card. It is recorded in `ml_exports`. Each flight's workload baseline uses only earlier flights, and trainees appear only as `anon_id`. When training, leave out `in_breach_label` and `demo` rows, and split train and test by trainee.

**Skill codes.** Each lesson YAML has `skill_codes: {step or phase: [ACS task]}` (FAA-S-ACS-6C, e.g. `PA.V.A` steep turns, `PA.III.B` pattern legs). IRIS copies them onto `flight_events.skill_codes` when MAVIS's events are saved, and for older flights when they're replayed. These lessons have no ACS task, so their steps get an empty list:
- Straight & Level
- Effects of Controls
- Flight Familiarization
- Steep Turns' medium (30°) turns

**Full flight-data export** (admins, **Download all flight data** on the same card; `GET /ml/raw-export?days=0&eye=true`, `backend/app/ml_raw_export.py`). Everything recorded about the period's flights, in one zip with a README and `manifest.json`:
- sessions, flight data, eye data (optional: it's most of the size), events
- callouts and MAVIS's voice lines
- rule checks and their violations
- sign-off checklist answers and callout ratings, Review viewing, focus goals
- workload, the silent test's runs and predictions, the trainees' baselines
- AOI zones, and dataset A

For studying the real data's shape and generating realistic made-up flights to test models on. Before export, the silent test is brought up to date. It's anonymised so the file can be shared:
- accounts appear only as their `anon_id`
- names in free text become `[name]`
- what the trainee said to MAVIS is left out (the row and its time stay)
- session names, notes, file names and paths, and the AI texts are left out

Every export is recorded in `ml_exports` (dataset `raw`).

## 14. The ML test page and the test model (trained on made-up flights)

**Review → ML test** (instructors view it; admins run it): `frontend/src/pages/MlTest.jsx`, `backend/app/ml_lab.py`.

**Kept apart from real data, in the same database.** One button (admins), **Make test flights and train**, runs
in the background, about 3–4 minutes for 300 flights:
1. **Generate.** It makes N flights in memory (`ml/synthetic/synth_flights.py`, same seed → same flights), each
   checked by MAVIS's rule engine.
2. **Replay.** It runs them through the real feature code (`ml_shadow.replay`).
3. **Test.** It tests the trend baseline against two trained models, split by trainee: flight state only, and with
   gaze and workload.
4. **Leak check.** The same flights in a null world where gaze means nothing. "Clean" when gaze adds ≤ 0.01 PR-AUC
   there.
5. **Train.** The better model is trained on all the flights.
6. **Real check.** The model and the baseline are scored on the real checked flights.

The made-up flights are **never written** to `sessions`, `flight_data`, `eye_tracking_data`, `rule_results` or any
other flight table, so they can't appear in Sessions, Review, Progress, Sign-off, the silent test or an export.
Only what the page shows is kept:
- `ml_lab_runs.summary`
- the latest run's flights in `ml_lab_flights`: a 1 s series, breaches with their cause, both predictors' would-be
  warnings and risk
- the model in `ml_models` (pickled; `trained_on = 'synthetic'`)

**The test model in use.** The new model is made active (`ml_models.active`, at most one). From then on
`ml_shadow.run` runs it on every real flight **next to the trend check**, from the same replay:
- `shadow_runs` / `shadow_predictions` rows with `model_version` = its version
- its p10 = min(1, 0.5 × probability / threshold), with the threshold chosen on the made-up flights so it makes no
  more warnings than the trend check
- the same `WarningTracker` decides its would-be warnings

It never speaks: MAVIS's live loop still runs only the silent trend check (§13). Admins can switch it off ("Use it
on real flights"), and only the trend check runs then.

**On the page:**
- the model in use
- results on the test flights: ROC-AUC, PR-AUC, warned of (of the warnable), median lead, warnings, right, false
  alarms per hour; breaches by rule and by cause
- the leak check
- **On your real flights:** the trend check against the model in use, from their shadow runs; and per second, PR-AUC
  on the real checked flights
- **Test flights:** a list filtered by trainee and lesson. Opening one shows the value with the broken rules'
  limits, breaches in red, attention lapses in grey, and each predictor's risk and would-be warnings.

**Shared model code:** `ml/flightmodel` (numpy + scikit-learn; `scikit-learn` is now in
`backend/requirements.txt`).
- `columns`: TREND / GAZE features, rule- and person-relative
- `data.Dataset`: rows → compact arrays
- `train.TrainedModel`: fit, predict, save
- `oof_scores`: cross-validation by trainee
- `events`: the silent test's warning rule for any score

`ml/synthetic/ml_test.py` uses the same code, so the page and the command line give the same numbers.

**Next, with real data:** once real flights are numerous enough (and the "On your real flights" numbers are
steady), train on them instead. `trained_on = 'real'` is already allowed. Keep the made-up flights for the leak
check and as a fixed benchmark.

