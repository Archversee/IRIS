"""Schools, and where each flight and label came from (db/schema_schools.sql).

There is one school for now (the "Default school"); every account, flight,
rule set and SOP document belongs to it. The columns are here so that data
from different schools, aircraft and simulators can be told apart later
without re-labelling old flights (docs/ML_DATA_FORMAT.md §9).

Applied at every startup, after the auth tables and sessions.pilot_user_id
exist. The file is run whole (it has plpgsql functions, so it can't be
split on ';' like the other schema files).
"""
from __future__ import annotations

import logging
from pathlib import Path

from . import db

log = logging.getLogger(__name__)

_SCHEMA_SQL = Path(__file__).resolve().parents[2] / "db" / "schema_schools.sql"


async def ensure_schema() -> None:
    if not _SCHEMA_SQL.is_file():
        log.warning("schools: %s not found -- school columns not added", _SCHEMA_SQL)
        return
    try:
        async with db.acquire() as conn:
            async with conn.transaction():
                # no arguments: asyncpg sends it as one simple query, so several
                # statements and $$-quoted function bodies are fine
                await conn.execute(_SCHEMA_SQL.read_text(encoding="utf-8"))
    except Exception:   # e.g. sessions not created yet -- never block startup
        log.exception("schools: schema not applied -- flights keep working, but without a school")
