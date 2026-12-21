"""ACS skill codes of a flight's steps (docs/ML_DATA_FORMAT.md §3).

Each MAVIS lesson YAML lists the ACS task (FAA-S-ACS-6C, e.g. PA.V.A Steep
Turns) its steps and phases train, under `skill_codes:`. This copies them onto
the flight's events (flight_events.skill_codes), so progress can be compared by
skill across lessons, aircraft and schools. An event with no ACS task gets an
empty list (so it isn't looked up again); one whose lesson file can't be found
stays null.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from uuid import UUID

import yaml

from .config import settings

log = logging.getLogger(__name__)
_cache: dict[str, tuple[float, dict]] = {}


def _renamed() -> dict[str, str]:
    """old lesson id -> current id, from MAVIS's catalog (lessons renamed since a flight was saved)."""
    try:
        cat = json.loads((Path(settings.mavis_lessons_dir) / "catalog.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {old: les["id"] for mod in cat.get("modules", []) for les in mod.get("lessons", []) if "id" in les
            for old in les.get("old_ids", [])}


def lesson_skills(lesson_id: str | None) -> dict[str, list[str]] | None:
    """{step or phase id: [codes]} for a lesson; None if its file isn't there."""
    if not lesson_id:
        return None
    lesson_id = _renamed().get(lesson_id, lesson_id)
    p = Path(settings.mavis_lessons_dir) / f"{lesson_id}.yaml"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    hit = _cache.get(lesson_id)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        raw = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("skill_codes") or {}
    except Exception as e:
        log.warning("skill codes of %s unreadable: %s", lesson_id, e)
        return None
    codes = {str(k): [str(c) for c in (v if isinstance(v, list) else [v]) if c] for k, v in raw.items()}
    _cache[lesson_id] = (mtime, codes)
    return codes


def codes_for(skills: dict[str, list[str]], event_id: str | None, phase: str | None) -> list[str]:
    return list(skills.get(event_id or "") or skills.get(phase or "") or [])


async def fill(conn, session_id: UUID) -> int:
    """Set skill_codes on the session's events that have none yet. -> how many were set."""
    rows = await conn.fetch(
        "select e.seq, e.event_id, e.phase, coalesce(f.lesson_id, s.lesson_id) as lesson_id "
        "from flight_events e join sessions s on s.id = e.session_id "
        "left join session_flights f on f.session_id = e.session_id and f.flight = e.flight "
        "where e.session_id = $1 and e.skill_codes is null", session_id)
    n = 0
    for r in rows:
        sk = lesson_skills(r["lesson_id"])
        if sk is None:
            continue
        await conn.execute("update flight_events set skill_codes = $3 where session_id = $1 and seq = $2",
                           session_id, r["seq"], codes_for(sk, r["event_id"], r["phase"]))
        n += 1
    return n
