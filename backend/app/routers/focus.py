"""Focus goals (app/focus.py): read them, and close / reopen one by hand.

  GET   /focus-goals?trainee_id=&name=   the trainee's goals: open (with progress), achieved, closed.
                                         A trainee gets their own; an instructor their trainees';
                                         an admin anyone's. `name` (Progress picks trainees by name)
                                         is matched against the accounts this user may see.
  PATCH /focus-goals/{id}                instructor / admin: {status: open | achieved | closed}
  GET   /focus-goals/suggest?session_id=   instructor: this flight's broken rules to suggest as goals, ranked
  GET   /sessions/{id}/focus             the goals that applied to this flight and how it went for each
                                         (whoever may see the flight: access.viewer)

Goals are set and checked at sign-off (routers/rule_results.py) and on the sign-off checklist
(routers/signoff.py).
"""
from __future__ import annotations

import asyncpg
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import access, db, focus
from ..auth import current_user
from .rule_results import require_instructor

router = APIRouter(tags=["focus"])


async def _trainee_for(conn, user: dict, trainee_id: UUID | None, name: str | None) -> dict:
    if user["role"] == "trainee":
        return {"id": user["id"], "name": user.get("full_name") or user.get("username")}
    rows = await access.pilots_for(conn, user)       # instructor: their trainees; admin: all
    if user["role"] == "admin":
        rows += [dict(r) for r in await conn.fetch("select id, username, full_name from users where role <> 'trainee'")]
    for r in rows:
        shown = (r.get("full_name") or "").strip() or r["username"]
        if (trainee_id and r["id"] == trainee_id) or (name and name.strip().lower() in
                                                      {shown.lower(), r["username"].lower()}):
            return {"id": r["id"], "name": shown}
    raise HTTPException(404, "No such trainee among yours")


@router.get("/focus-goals")
async def goals(trainee_id: UUID | None = None, name: str | None = None, user: dict = Depends(current_user)):
    try:
        async with db.acquire() as conn:
            t = await _trainee_for(conn, user, trainee_id, name)
            # counts worked out afresh (a flight deleted or a sign-off changed since stays right)
            for gid in await conn.fetch("select id from focus_goals where trainee_id=$1 and rule_title is not null", t["id"]):
                await focus.recompute(conn, gid["id"])
            rows = await conn.fetch(
                f"select g.*, {access.ACCOUNT_NAME.format(u='u')} as set_by from focus_goals g "
                "left join users u on u.id = g.set_by_id where g.trainee_id=$1 order by g.created_at desc", t["id"])
            checks = await conn.fetch(
                "select c.goal_id, c.outcome, c.breaches, coalesce(s.started_at, s.created_at) as at, s.name "
                "from focus_goal_checks c join focus_goals g on g.id = c.goal_id join sessions s on s.id = c.session_id "
                "where g.trainee_id=$1 order by at", t["id"])
    except asyncpg.UndefinedTableError:
        return {"trainee": None, "open": [], "achieved": [], "closed": []}
    by: dict[int, list] = {}
    for c in checks:
        by.setdefault(c["goal_id"], []).append({"outcome": c["outcome"], "breaches": c["breaches"],
                                                "at": c["at"].isoformat(), "flight": c["name"]})
    out = {"trainee": {"id": str(t["id"]), "name": t["name"]}, "open": [], "achieved": [], "closed": []}
    for g in rows:
        out[g["status"]].append(focus.view(g) | {"checks": by.get(g["id"], [])[-6:]})
    return out


class StatusIn(BaseModel):
    status: Literal["open", "achieved", "closed"]


@router.patch("/focus-goals/{goal_id}")
async def set_status(goal_id: int, body: StatusIn, user: dict = Depends(require_instructor)):
    async with db.acquire() as conn:
        g = await conn.fetchrow("select g.trainee_id, u.instructor_id from focus_goals g join users u on u.id = g.trainee_id "
                                "where g.id=$1", goal_id)
        if g is None:
            raise HTTPException(404, "No such goal")
        if user["role"] != "admin" and g["instructor_id"] != user["id"]:
            raise HTTPException(403, "Only this trainee's instructor (or an admin) can change it")
        if body.status == "open":
            # reopened by hand: counts afresh from now
            await conn.execute("update focus_goals set status='open', streak=0, done_at=null, done_by_id=null, "
                               "reopened=reopened+1, count_from_at=now() where id=$1", goal_id)
        else:
            await conn.execute("update focus_goals set status=$2, done_at=now(), done_by_id=$3 where id=$1",
                               goal_id, body.status, user["id"])
        row = await conn.fetchrow("select * from focus_goals where id=$1", goal_id)
    return focus.view(row)


@router.get("/focus-goals/suggest")
async def suggest(session_id: UUID, user: dict = Depends(require_instructor)):
    """The broken rules of this flight to suggest as goals at sign-off, best first (app/focus.py
    rank_suggestions): came back, keeps happening, most broken. The first ones are pre-filled."""
    await access.check(session_id, user)
    try:
        async with db.acquire() as conn:
            return {"suggestions": await focus.suggest(conn, session_id)}
    except asyncpg.UndefinedTableError:
        return {"suggestions": []}


@router.get("/sessions/{session_id}/focus")
async def session_focus(session_id: UUID, user: dict = Depends(access.viewer)):
    try:
        async with db.acquire() as conn:
            return {"goals": await focus.for_flight(conn, session_id)}
    except asyncpg.UndefinedTableError:
        return {"goals": []}
