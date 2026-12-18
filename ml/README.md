# ml/: shared machine-learning code

`flightfeatures/` turns a flight (MAVIS's samples, the eye tracker's gaze, MAVIS's callouts) into
training rows, one per second per rule, and runs the baseline early-warning predictor. The same
package is imported by:

- **IRIS** (`backend/app/ml_shadow.py`) after a flight: training rows, and the silent
  early-warning test on the Progress page
- **MAVIS** (`MAVIS/ai-instructor/runtime/sop_live.py`) during a flight: the same predictor, running
  silently

Standard library only. Self-test, from this folder:

    python -m flightfeatures.selftest

Design and what each column means: `docs/ML_DATA_FORMAT.md` (§4, §13).
