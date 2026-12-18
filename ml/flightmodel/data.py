"""Dataset: dataset-A rows -> compact numpy arrays.

Rows can come straight from FeatureStream (Python values) or from an exported
CSV (strings); both are read the same way. Only what training and judging need
is kept (a few floats per column), so 150 000 rows take ~40 MB, not gigabytes
of dicts.
"""
from __future__ import annotations

import math

import numpy as np

from .columns import CAT, FULL, TARGET


def num(v) -> float:
    if v is None or v == "":
        return math.nan
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if v in ("True", "False"):
        return 1.0 if v == "True" else 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def truth(v) -> bool:
    return v is True or v == "True"


def rule_key(r: dict):
    rid = r.get("rule_id")
    if rid not in (None, ""):
        return int(float(rid))
    return r.get("rule_title")


class Encoder:
    """Category -> code, per categorical column. Frozen once a model is trained (unknown -> NaN)."""

    def __init__(self, maps: dict | None = None):
        self.maps = maps or {c: {} for c in CAT}

    def code(self, col: str, v, fit: bool) -> float:
        m = self.maps[col]
        v = "" if v is None else str(v)
        if v not in m:
            if not fit:
                return math.nan
            m[v] = len(m)
        return float(m[v])

    def row(self, r: dict, fit: bool) -> list[float]:
        return [self.code(c, r.get(c), fit) for c in CAT] + [num(r.get(c)) for c in FULL]


class Dataset:
    """Add flights with add_flight(), then finalize(). Arrays (one entry per row):
    X (CAT codes + FULL columns), y (1 / 0 / -1 = no label), use (train / judge on it), group (trainee),
    flight, t, key (rule), in_breach, settling, demo, ttl (the baseline's own 10 s risk)."""

    def __init__(self, encoder: Encoder | None = None, fit: bool = True):
        self.enc = encoder or Encoder()
        self.fit = fit
        self._parts: list[dict] = []
        self.flights: list = []            # flight ids, in order
        self.keys: list = []               # rule keys (index -> key)
        self._key_idx: dict = {}
        self._groups: dict = {}

    def add_flight(self, flight_id, rows: list[dict], group=None):
        rows = sorted(rows, key=lambda r: num(r.get("t")))
        if not rows:
            return
        fi = len(self.flights)
        self.flights.append(flight_id)
        g = self._groups.setdefault(group if group is not None else flight_id, len(self._groups))
        n = len(rows)
        X = np.empty((n, len(CAT) + len(FULL)), dtype=np.float32)
        y = np.empty(n, dtype=np.int8)
        meta = np.empty((n, 2), dtype=np.float64)
        flags = np.zeros((n, 3), dtype=bool)
        key = np.empty(n, dtype=np.int32)
        for i, r in enumerate(rows):
            X[i] = self.enc.row(r, self.fit)
            lab = r.get(TARGET)
            y[i] = -1 if lab in (None, "") else (1 if truth(lab) else 0)
            meta[i] = (num(r.get("t")), num(r.get("ttl_p10")))
            flags[i] = (truth(r.get("in_breach")) or truth(r.get("in_breach_label")), truth(r.get("settling")),
                        truth(r.get("demo")))
            k = rule_key(r)
            if k not in self._key_idx:
                self._key_idx[k] = len(self.keys)
                self.keys.append(k)
            key[i] = self._key_idx[k]
        self._parts.append({"X": X, "y": y, "meta": meta, "flags": flags, "key": key,
                            "flight": np.full(n, fi, dtype=np.int32), "group": np.full(n, g, dtype=np.int32)})

    def finalize(self) -> "Dataset":
        P = self._parts
        cat = lambda k: np.concatenate([p[k] for p in P]) if P else np.empty(0)   # noqa: E731
        self.X = cat("X") if P else np.empty((0, len(CAT) + len(FULL)), dtype=np.float32)
        self.y, self.key, self.flight, self.group = cat("y"), cat("key"), cat("flight"), cat("group")
        meta, flags = (cat("meta"), cat("flags")) if P else (np.empty((0, 2)), np.empty((0, 3), dtype=bool))
        self.t, self.ttl = meta[:, 0], meta[:, 1]
        self.in_breach, self.settling, self.demo = flags[:, 0], flags[:, 1], flags[:, 2]
        self.use = (~self.in_breach) & (~self.demo) & (self.y >= 0)
        self._parts = []
        return self

    def __len__(self):
        return len(self.y)

    def cols(self, names: list[str]) -> np.ndarray:
        """Column indices in X for CAT + these feature names."""
        idx = list(range(len(CAT)))
        return np.array(idx + [len(CAT) + FULL.index(c) for c in names])

    def by_flight(self):
        """(flight index, row indices) per flight, rows in time order."""
        order = np.argsort(self.flight, kind="stable")
        bounds = np.flatnonzero(np.diff(self.flight[order])) + 1
        for chunk in np.split(order, bounds):
            if len(chunk):
                yield int(self.flight[chunk[0]]), chunk
