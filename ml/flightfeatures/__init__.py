"""Shared flight features for machine learning (docs/ML_DATA_FORMAT.md).

ONE package, used by both sides, so a model trained on IRIS's recorded
flights sees exactly the numbers MAVIS would compute live:

  IRIS   backend/app/ml_shadow.py replays a recorded flight through it after
         the flight (training rows, the silent early-warning test)
  MAVIS  runtime/sop_live.py feeds it every tick during the flight (silent:
         nothing is said or shown)

Pure Python, standard library only, no database, no sim: samples in, rows out.
Every feature at time t is worked out from data up to t only (never the
future), so "after the flight" and "live" give the same rows.

  rules.py     where a value is relative to a rule (same geometry as MAVIS
               sop/evaluate.py -- the self-test checks they agree)
  samples.py   IRIS flight_data rows / MAVIS telemetry -> one sample format
  stream.py    FeatureStream: samples, gaze, callouts in -> one row per second
               per band / limit rule that applies (dataset A)
  predict.py   TimeToLimit: the baseline predictor ("at this rate, the limit is
               N s away"), WarningTracker: when it would have spoken
  labels.py    the answers (did the rule break within 5 / 10 / 20 s?) and the
               track record (how many breaches it would have warned of, how early)

Bump FORMAT_VERSION whenever a feature's definition changes: exported data
and trained models carry it, so old and new rows are never mixed by mistake.
"""
FORMAT_VERSION = "1"
HORIZONS = (5, 10, 20)        # seconds ahead the labels and predictions look

from .rules import DEFAULT_SCALES, RuleGeometry, scale_for  # noqa: E402
from .samples import sample_from_flight_row, sample_from_telemetry  # noqa: E402
from .stream import FeatureStream  # noqa: E402
from .predict import TimeToLimit, WarningTracker  # noqa: E402
from .labels import attach_labels, breach_onsets, track_record  # noqa: E402

__all__ = ["FORMAT_VERSION", "HORIZONS", "DEFAULT_SCALES", "RuleGeometry", "scale_for",
           "sample_from_flight_row", "sample_from_telemetry", "FeatureStream", "TimeToLimit",
           "WarningTracker", "attach_labels", "breach_onsets", "track_record"]
