"""Add, edit and remove aircraft profiles (profiles/aircraft/<id>.yaml) from the
SOP Rules page, instead of writing the YAML by hand.

A profile is what the rest of MAVIS knows about a plane: the names the sim
gives it (sim_match: how the SOP for the plane being flown is picked at every
lesson start, sop/runtime.py), its speeds (coaching, scoring, and SOP rules
measured from an aircraft speed like "1.3 VSO") and its flap settings.
Everything reads the folder afresh (schema.aircraft_profiles()), so a plane
added here can be given rules straight away and is recognised at the next
lesson start -- no restart.

Nothing is ever lost: removing a plane moves its file to
profiles/aircraft/archive/ (move it back to restore it), and editing one
keeps the previous version there too. Its rule sets stay in the database and
come back with it. The plane config.yaml starts MAVIS with (aircraft_profile)
and sop.aircraft_override can't be removed: MAVIS would not start without it.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import yaml

from .schema import APP_ROOT, aircraft_profiles

AIRCRAFT_DIR = APP_ROOT / "profiles" / "aircraft"
ARCHIVE_DIR = AIRCRAFT_DIR / "archive"

# (key, label, required). Required: MAVIS's coaching and scoring use them in every circuit
# lesson (core/monitors.py, scoring.py, familiarization.py, variations.py).
SPEEDS: list[tuple[str, str, bool]] = [
    ("vr", "Vr - rotate", True),
    ("vx", "Vx - best angle of climb", True),
    ("vy", "Vy - best rate of climb", True),
    ("pattern_downwind", "Downwind (circuit)", True),
    ("base", "Base leg", True),
    ("final", "Final approach", True),
    ("vs0", "Vs0 - stall, landing configuration", True),
    ("vs1", "Vs1 - stall, clean", True),
    ("vne", "Vne - never exceed", True),
    ("vfe", "Vfe - max with flaps extended", False),
    ("va", "Va - manoeuvring", False),
    ("vno", "Vno - max structural cruising", False),
]
FLAP_LEGS = ("downwind", "base", "final")
CONTROL_STYLES = ("switch", "notches")
_ID_RX = re.compile(r"^[a-z0-9][a-z0-9_]{0,59}$")


class ProfileError(ValueError):
    """Bad input: the message says what to fix (shown on the page)."""


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return s[:60].strip("_")


def path_of(pid: str) -> Path:
    if not _ID_RX.match(pid or ""):
        raise ProfileError("An aircraft id may only use lower-case letters, digits and _ (e.g. pa28_warrior)")
    return AIRCRAFT_DIR / f"{pid}.yaml"


def load(pid: str) -> dict:
    p = path_of(pid)
    if not p.is_file():
        raise FileNotFoundError(pid)
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def protected(cfg: dict) -> dict[str, str]:
    """id -> why it can't be removed."""
    out = {}
    if cfg.get("aircraft_profile"):
        out[Path(str(cfg["aircraft_profile"])).stem] = ("MAVIS starts with this aircraft (aircraft_profile in "
                                                        "config.yaml): point that at another aircraft first")
    ov = ((cfg.get("sop") or {}).get("aircraft_override") or "").strip()
    if ov:
        out[ov] = "config.yaml forces this aircraft's rules (sop.aircraft_override): change that first"
    return out


# ---------------------------------------------------------------- validation
def _num(v, what: str, required: bool) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise ProfileError(f"{what} is needed")
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ProfileError(f"{what}: '{v}' is not a number")
    if f < 0 or f > 2000:
        raise ProfileError(f"{what}: {f:g} is out of range")
    return int(f) if f == int(f) else f


def _clean(body: dict, base: dict) -> tuple[dict, list[str]]:
    """The profile to write: `base` (the existing file / the aircraft copied from, so
    power, pattern, limits, exercises... carry over) with the form's fields on top.
    -> (profile, warnings)"""
    warnings: list[str] = []
    out = dict(base)
    name = str(body.get("name") or "").strip()
    if not name:
        raise ProfileError("Give the aircraft a name")
    out["name"] = name

    sm = body.get("sim_match")
    if isinstance(sm, str):
        sm = sm.split(",")
    sm = list(dict.fromkeys(s.strip() for s in (sm or []) if str(s).strip()))
    if not sm:
        raise ProfileError("Add at least one name the simulator uses for this aircraft (e.g. its title or "
                           "ATC model), or MAVIS can't tell when it's being flown")
    out["sim_match"] = sm

    speeds = dict(base.get("v_speeds") or {})
    given = body.get("v_speeds") or {}
    for key, label, req in SPEEDS:
        if key in given:
            v = _num(given[key], label, req)
            if v is None:
                speeds.pop(key, None)
            else:
                speeds[key] = v
        elif req and key not in speeds:
            raise ProfileError(f"{label} is needed")
    out["v_speeds"] = speeds
    if speeds.get("vs0") and speeds.get("vs1") and speeds["vs0"] > speeds["vs1"]:
        warnings.append("Vs0 (landing configuration) is usually below Vs1 (clean)")
    for k in ("final", "base", "vr"):
        if speeds.get(k) and speeds.get("vs0") and speeds[k] <= speeds["vs0"]:
            warnings.append(f"{dict((a, b) for a, b, _ in SPEEDS)[k]} is at or below the stall speed Vs0")
    if speeds.get("vne") and max((v for v in speeds.values() if isinstance(v, (int, float))), default=0) > speeds["vne"]:
        warnings.append("A speed is above Vne")

    flaps = dict(base.get("flaps") or {})
    fg = body.get("flaps") or {}
    det = fg.get("detents_deg", flaps.get("detents_deg"))
    if isinstance(det, str):
        det = [d for d in re.split(r"[,\s]+", det) if d]
    det = [_num(d, "Flap setting", True) for d in (det or [])]
    if not det:
        raise ProfileError("List the flap settings in degrees (e.g. 0, 10, 20, 30; just 0 if it has none)")
    flaps["detents_deg"] = sorted(set(det))
    for leg in FLAP_LEGS:
        v = _num(fg.get(leg, flaps.get(leg)), f"Flaps on {leg}", True)
        flaps[leg] = v
        if v not in flaps["detents_deg"]:
            warnings.append(f"Flaps on {leg} ({v:g}°) is not one of the flap settings")
    style = fg.get("control_style", flaps.get("control_style")) or "switch"
    if style not in CONTROL_STYLES:
        raise ProfileError("Flap control must be 'switch' or 'notches'")
    flaps["control_style"] = style
    out["flaps"] = flaps

    if "facts" in body:
        facts = str(body.get("facts") or "").strip()
        if facts:
            out["facts"] = facts + "\n"
        else:
            out.pop("facts", None)
    return out, warnings


def _overlaps(pid: str, sim_match: list[str]) -> list[str]:
    """Sim names that also match another aircraft (the longest match wins at lesson start)."""
    out = []
    for a in aircraft_profiles():
        if a["id"] == pid:
            continue
        for p in a["profile"].get("sim_match") or []:
            for q in sim_match:
                if p.lower() in q.lower() or q.lower() in p.lower():
                    out.append(f"'{q}' and {a['name']}'s '{p}' overlap: a sim aircraft whose name contains both "
                               f"goes to the aircraft with the longer name")
    return out


# ---------------------------------------------------------------- writing
class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper, s: str):
    return dumper.represent_scalar("tag:yaml.org,2002:str", s, style="|" if "\n" in s else None)


def _list(dumper, v: list):
    return dumper.represent_sequence("tag:yaml.org,2002:seq", v, flow_style=True)   # [0, 10, 20]


_Dumper.add_representer(str, _str)
_Dumper.add_representer(list, _list)


def _write(pid: str, prof: dict, note: str) -> None:
    head = (f"# {note} on the SOP Rules page, {datetime.now():%Y-%m-%d %H:%M}.\n"
            "# sim_match: how the simulator names this aircraft (title / ATC model, case-insensitive,\n"
            "# part of the name is enough; the longest match across aircraft wins).\n"
            "# v_speeds are KIAS. Earlier versions of this file: profiles/aircraft/archive/\n")
    order = ["name", "sim_match", "v_speeds", "flaps"]
    d = {k: prof[k] for k in order if k in prof} | {k: v for k, v in prof.items() if k not in order}
    text = head + yaml.dump(d, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False)
    tmp = path_of(pid).with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path_of(pid))


def _archive(pid: str, why: str) -> Path:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    dst = ARCHIVE_DIR / f"{pid}.{datetime.now():%Y%m%d-%H%M%S}.{why}.yaml"
    if why == "removed":
        path_of(pid).replace(dst)
    else:
        dst.write_bytes(path_of(pid).read_bytes())
    return dst


def create(body: dict) -> tuple[str, list[str]]:
    """-> (new id, warnings)"""
    base: dict = {}
    if body.get("copy_from"):
        try:
            base = load(str(body["copy_from"]))
        except FileNotFoundError:
            raise ProfileError(f"No aircraft '{body['copy_from']}' to copy from")
    prof, warnings = _clean(body, base)
    pid = str(body.get("id") or "").strip() or slug(prof["name"])
    if not pid:
        raise ProfileError("Give the aircraft an id (lower-case letters, digits and _)")
    if path_of(pid).exists():
        raise FileExistsError(pid)
    if base and "facts" not in body:
        prof.pop("facts", None)         # the copied plane's description isn't this one's
    _write(pid, prof, f"Added{' (copied from ' + str(body['copy_from']) + ')' if base else ''}")
    return pid, warnings + _overlaps(pid, prof["sim_match"])


def update(pid: str, body: dict) -> list[str]:
    prof, warnings = _clean(body, load(pid))
    _archive(pid, "before-edit")
    _write(pid, prof, "Edited")
    return warnings + _overlaps(pid, prof["sim_match"])


def remove(pid: str, cfg: dict) -> Path:
    why = protected(cfg)
    if pid in why:
        raise PermissionError(why[pid])
    if not path_of(pid).is_file():
        raise FileNotFoundError(pid)
    return _archive(pid, "removed")
