# Synthetic flights for testing the ML: MADE-UP DATA, NOT REAL FLIGHTS

Makes realistic made-up flights, shaped on a real IRIS export, so the ML pipeline can be tested before there
are enough real flights. **What a model learns from them is only as true as the generator's assumptions:** use them
to test the pipeline and to compare models fairly, not to conclude what will work on real trainees.

**In IRIS:** you don't need any of the commands below. **Review → ML test → Make test flights and train** (admins)
does it all inside IRIS: it makes the flights in memory (kept apart from real ones: they're never written to the
flight tables), runs the ML test, and puts the trained model to work silently on your real flights.
The commands below are for working outside IRIS.

| File | What it does |
|---|---|
| `synth_flights.py` | Makes N flights (default 300) in the format of IRIS's "Download all flight data". The same `--seed` gives exactly the same flights. |
| `real_rules.json` | The two lessons' rule sets (Steep Turns, Take-off), taken from a real export: the flights are checked against these. |
| `import_flights.py` | Loads a flight folder (made-up, OR a real "Download all flight data" export, unzipped) into a **test** IRIS database. |
| `ml_test.py` | The ML test: the silent trend baseline against trained models, split by trainee. |
| `out/` | Where the made-up flights go. Ignored by git: they're big, and the seed remakes them. |

All commands run **from the repo's root folder**, with Python 3.11+:

    pip install -r ml/synthetic/requirements.txt

## 1. Make the flights (about 30 s)

    python ml/synthetic/synth_flights.py --out ml/synthetic/out/synth300 --flights 300 --seed 7

The "null world" for the leak check (gaze carries no signal):

    python ml/synthetic/synth_flights.py --out ml/synthetic/out/null300 --flights 300 --seed 7 --null

Each folder holds the export's CSVs plus `truth.csv`: the hidden answers (trainee skill, attention lapses, gusts,
and per breach whether it started in a lapse, after a gust, or from drift).

## 2. Turn them into training rows (through IRIS, in a TEST database)

The training rows (dataset A) are made by IRIS itself, so they're exactly what the real pipeline makes.
**Use a separate test database, never the school's real one.**

1. Create the database and its first tables:

       createdb -U postgres iris_test
       psql -U postgres -d iris_test -f db/schema.sql -f db/schema_auth.sql -f db/schema_mavis_integration.sql -f db/schema_rule_results.sql -f db/schema_sop_rules.sql

2. Start the IRIS backend on it once (it creates the rest), with its `DATABASE_URL` set to
   `postgresql://postgres@localhost/iris_test`. Stop it again.
3. Load the flights and run the silent test on all of them. Use the backend's Python, since this step uses the
   backend's own code:

       python ml/synthetic/import_flights.py ml/synthetic/out/synth300 --db "postgresql://postgres@localhost/iris_test" --run-silent-test

4. Start the backend on `iris_test` again and sign in as `admin`. Then go to Progress → Instructor dashboard →
   Early warning: silent test → All time → **Download training data**. The zip holds `dataset_a.csv.gz`.

Each made-up account can sign in as `<role>_<first 8 characters of its key>` with the password `password1`.

## 3. Run the ML test

    python ml/synthetic/ml_test.py <dataset_a.csv.gz> --rules ml/synthetic/out/synth300/rule_results.csv --out report.md

Add `--real <a real dataset_a.csv>` to also test the models trained on the made-up flights on real ones.

## Results with seed 7 (300 flights, 18 trainees)

| | ROC-AUC | PR-AUC | Warnable breaches warned of | Warnings right | False alarms / rule-hour |
|---|---|---|---|---|---|
| Baseline: time to limit (the silent test) | 0.900 | 0.246 | 27% | 14% | 12.9 |
| Trained, flight-state features | 0.982 | 0.562 | 20% | 40% | 2.2 |
| Trained, + gaze and workload | 0.982 | 0.580 | 21% | 41% | 2.3 |

- **The trained model's gain is fewer false alarms**, about a sixth of the baseline's, and far more of its
  warnings are right. It warns of slightly fewer breaches.
- **Only 299 of the 445 breaches can be warned of at all:** the rest start the moment their rule applies (above all,
  climb speed already under 70 kt as climb-out begins).
- **Leak check (null world):** with gaze 0.752, without 0.762. Gaze adds nothing there, as it should.
- **Trained on these flights, tested on 19 real ones:** ROC-AUC 0.87 against the baseline's 0.77. Encouraging, but
  only 2 trainees.

**Differences from the real export it was shaped on:**
- Steep turns are much gentler: 0.6 breaches per flight against 3.0. The real ones were mostly visitor demos.
- The eye tracker runs at 30 Hz, not about 60 Hz.

## How the flights are made

- **People:** 18 trainees and 3 instructors. Each trainee has a starting skill, a learning rate, a scan discipline,
  their own blink rate and pupil size, and habits (full power, flaps 10 in the turns). Skill grows with each flight
  and slips after a 2-week break.
- **Aircraft:** a simple model, calibrated to the real data's ranges.
- **Pilot:** corrects only what they last looked at. A correction fades a few seconds after the last look.
- **Attention lapses:** 6–20 s without checking the instruments, more often for weak trainees and under workload.
- **Gusts:** breaches no trend can see coming.
- **MAVIS:** its own rule engine checks every flight, live (it speaks WARNING rules, and the pilot looks and
  corrects) and again after the flight.
- **Instructors:** override some failed rules, near misses more often.

Knobs worth trying in `synth_flights.py`:
- the lapse hazard in `maybe_lapse`
- `turb` (gusts)
- the spreads in `make_people`
