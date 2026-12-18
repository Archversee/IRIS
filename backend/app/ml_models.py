"""The trained early-warning model in use (ml_models.active), loaded once and kept
until another is made active. Trained by the ML test page (app/ml_lab.py) --
for now on made-up flights, later on real ones -- and run silently on every real
flight next to the trend check (app/ml_shadow.py). It never speaks.

Needs numpy and scikit-learn (backend/requirements.txt); without them there is
simply no trained model, and the trend check carries on alone.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from . import db

log = logging.getLogger(__name__)
ML = Path(__file__).resolve().parents[2] / "ml"
_cache: dict = {"version": None, "model": None}


def available() -> str | None:
    """None if models can be trained and used here, else why not."""
    try:
        import numpy  # noqa: F401
        import sklearn  # noqa: F401
    except ImportError:
        return "scikit-learn isn't installed in the IRIS backend's Python (pip install -r backend/requirements.txt)."
    if not (ML / "flightmodel").is_dir():
        return "The repo's ml/flightmodel folder is missing."
    if str(ML) not in sys.path:
        sys.path.insert(0, str(ML))
    return None


async def active():
    """The active TrainedModel, or None (no model, switched off, or scikit-learn missing)."""
    if available() is not None:
        return None
    try:
        async with db.acquire() as conn:
            v = await conn.fetchval("select version from ml_models where active")
            if v is None:
                return None
            if _cache["version"] != v:
                blob = await conn.fetchval("select model from ml_models where version = $1", v)
                from flightmodel import TrainedModel
                _cache.update(version=v, model=TrainedModel.from_bytes(blob))
                log.info("trained early-warning model %s loaded", v)
        return _cache["model"]
    except Exception as e:          # table not there yet, a model that won't load: the trend check carries on
        log.warning("trained model not available: %s", e)
        return None
