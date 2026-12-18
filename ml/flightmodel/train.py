"""Gradient-boosted trees on dataset A, cross-validated by trainee, and the trained
model as it is saved, loaded and used on new flights."""
from __future__ import annotations

import io
import pickle

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold

from .columns import CAT, FULL, TREND
from .data import Encoder

FEATURE_SETS = {"trend": TREND, "full": FULL}


def estimator():
    return HistGradientBoostingClassifier(max_iter=300, learning_rate=0.06, max_leaf_nodes=31, l2_regularization=1.0,
                                          categorical_features=list(range(len(CAT))), random_state=0)


def oof_scores(ds, features: str = "full", folds: int = 5) -> np.ndarray:
    """Out-of-fold probabilities for the usable rows (NaN elsewhere): each row scored by a model
    that never saw its trainee."""
    cols = ds.cols(FEATURE_SETS[features])
    idx = np.flatnonzero(ds.use)
    X, y, g = ds.X[np.ix_(idx, cols)], ds.y[idx].astype(int), ds.group[idx]
    p = np.full(len(ds), np.nan)
    k = min(folds, len(set(g)))
    if k < 2:
        return p
    for tr, te in GroupKFold(n_splits=k).split(X, y, g):
        m = estimator().fit(X[tr], y[tr])
        p[idx[te]] = m.predict_proba(X[te])[:, 1]
    return p


def row_scores(y: np.ndarray, p: np.ndarray) -> dict:
    ok = ~np.isnan(p)
    y, p = y[ok], p[ok]
    if len(set(y.tolist())) < 2:
        return {"roc_auc": None, "pr_auc": None, "rows": int(len(y)), "positive": float(y.mean()) if len(y) else None}
    return {"roc_auc": round(float(roc_auc_score(y, p)), 4), "pr_auc": round(float(average_precision_score(y, p)), 4),
            "rows": int(len(y)), "positive": round(float(y.mean()), 5)}


class TrainedModel:
    """What gets saved: the trees, the category codes, which features, the warning threshold."""

    def __init__(self, version: str, features: str = "full", threshold: float = 0.05, info: dict | None = None):
        self.version, self.features, self.threshold = version, features, threshold
        self.info = info or {}
        self.encoder_maps: dict = {}
        self.sk = None

    @property
    def names(self):
        return FEATURE_SETS[self.features]

    def fit(self, ds) -> "TrainedModel":
        cols = ds.cols(self.names)
        idx = np.flatnonzero(ds.use)
        self.sk = estimator().fit(ds.X[np.ix_(idx, cols)], ds.y[idx].astype(int))
        self.encoder_maps = {c: dict(m) for c, m in ds.enc.maps.items()}
        return self

    def encoder(self) -> Encoder:
        return Encoder({c: dict(m) for c, m in self.encoder_maps.items()})

    def predict_ds(self, ds) -> np.ndarray:
        """Probabilities for every row of a Dataset made with this model's encoder (fit=False)."""
        if not len(ds):
            return np.empty(0)
        return self.sk.predict_proba(ds.X[:, ds.cols(self.names)])[:, 1]

    def predict_rows(self, rows: list[dict]) -> np.ndarray:
        """Probabilities for FeatureStream rows (with the context columns IRIS adds)."""
        if not rows:
            return np.empty(0)
        enc = self.encoder()
        X = np.array([enc.row(r, fit=False) for r in rows], dtype=np.float32)
        from .data import Dataset
        cols = Dataset().cols(self.names)
        return self.sk.predict_proba(X[:, cols])[:, 1]

    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        pickle.dump({"version": self.version, "features": self.features, "threshold": self.threshold,
                     "info": self.info, "encoder_maps": self.encoder_maps, "sk": self.sk}, buf)
        return buf.getvalue()

    @classmethod
    def from_bytes(cls, b: bytes) -> "TrainedModel":
        d = pickle.loads(b)       # only models this server trained itself (ml_models)
        m = cls(d["version"], d["features"], d["threshold"], d["info"])
        m.encoder_maps, m.sk = d["encoder_maps"], d["sk"]
        return m
