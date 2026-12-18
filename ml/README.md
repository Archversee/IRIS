# ml/: shared machine-learning code

`flightfeatures/` turns a flight (MAVIS's samples, the eye tracker's gaze, MAVIS's callouts) into
training rows, one per second per rule, and runs the baseline early-warning predictor. The same
package is imported by:

- **IRIS** (`backend/app/ml_shadow.py`) after a flight: training rows, and the silent
  early-warning test on the Progress page
- **MAVIS** (`MAVIS/ai-instructor/runtime/sop_live.py`) during a flight: the same predictor, running
  silently

`flightmodel/` trains and judges early-warning models on those rows (numpy + scikit-learn): the ML test page
(`backend/app/ml_lab.py`) and the trained model running silently on real flights (`backend/app/ml_models.py`).

`synthetic/` makes realistic made-up flights to test with (see its README).

`flightfeatures` is standard library only. Self-test, from this folder:

    python -m flightfeatures.selftest

Design and what each column means: `docs/ML_DATA_FORMAT.md` (§4, §13).
