"""Trained early-warning models (docs/ML_DATA_FORMAT.md §14). numpy + scikit-learn.

The rows are dataset A (ml/flightfeatures: one row per second per band / limit
rule); the question is the same as the silent test's: will this rule break
within 10 s? A trained model is judged exactly like the trend baseline -- the
same would-be warning rule (flightfeatures.WarningTracker) and track record --
so the two can be compared on the same flights.

  columns.py   which row columns a model uses (flight state; + gaze and workload)
  data.py      Dataset: rows -> compact numpy arrays (training, testing)
  train.py     TrainedModel (fit, predict, save / load), cross-validation by trainee
  events.py    would-be warnings and their track record for any score

Used by IRIS (backend/app/ml_lab.py: the ML test page, and the model running
silently on real flights) and by ml/synthetic/ml_test.py.
"""
from .columns import CAT, FULL, GAZE, TARGET, TREND  # noqa: F401
from .data import Dataset  # noqa: F401
from .events import event_score, match_threshold, warnable  # noqa: F401
from .train import TrainedModel, oof_scores  # noqa: F401
