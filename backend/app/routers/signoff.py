"""The sign-off queue, step 1 (docs/SIGNOFF_QUEUE.md): the flights waiting for
an instructor's sign-off, in the order they're reviewed, one after another.

  GET /signoff/queue?status=waiting|signed_today&days=30&trainee=&instructor=
        flights grouped by trainee (admins: by instructor, then trainee)
  GET /signoff/next?after={session_id}&days=30
        the flight to open after this one (the same trainee's next flight, then the next trainee)
  GET /signoff/count?days=30
        how many are waiting (the sidebar badge)

Instructors see the flights app/access.py lets them see (their trainees', their
own and flights with no account); admins see every flight. Signing off itself
stays POST /sessions/{id}/rule-results/sign-off (routers/rule_results.py), which
now also records `via` and `review_seconds`.

Order: (admins: instructor) → trainee (alphabetical; flights with no account
last) → oldest flight first. /next and the page both use it, so "Sign off &
next" walks the same list the instructor sees.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from .. import access, db, mavis_bridge
from ..catalog import lesson_title
from .rule_results import require_instructor

log = logging.getLogger(__name__)
router = APIRouter(prefix="/signoff", tags=["signoff"])

_SCHEMA_SQL = Path(__file__).resolve().parents[3] / "db" / "schema_signoff.sql"
DEFAULT_DAYS = 30             # the queue shows flights from the last 30 days; older ones are counted
REPLAY_SPEED = 4.0            # the estimate assumes the flight is watched at 4x (§5.1)
SECONDS_PER_ITEM = 15.0       # ... plus this per rule to look at


async def ensure_schema() -> None:
    if not _SCHEMA_SQL.is_file():
        log.warning("signoff: %s not found -- sign-off columns not added", _SCHEMA_SQL)
        return
    try:
        async with db.acquire() as conn:
            await conn.execute(_SCHEMA_SQL.read_text(encoding="utf-8"))
    except Exception:   # never block startup
        log.exception("signoff: schema not applied -- sign-off still works, without via / review_seconds")


def _flights_sql(user: dict) -> str:
    name = access.ACCOUNT_NAME
    # "to assess" = what Review's SOP panel lists under To assess (RuleChecksPanel.jsx groupOf):
    # rules only the instructor can judge, no data, or a conditional rule whose condition never held
    return f"""
with ev as (
    select distinct on (session_id) id, session_id, signed_off_at, signed_off_by, t_first, t_last
      from flight_evaluations order by session_id, created_at desc)
select s.id, s.name, s.lesson_id, s.pilot_name, s.pilot_user_id,
       coalesce(s.started_at, s.created_at) as at,
       {name.format(u='u')} as account_name, u.role as pilot_role,
       case when u.role in ('instructor', 'admin') then u.id else i.id end as instructor_id,
       case when u.role in ('instructor', 'admin') then {name.format(u='u')} else {name.format(u='i')} end
            as instructor_name,
       ev.id as evaluation_id, ev.signed_off_at, ev.signed_off_by,
       extract(epoch from coalesce(ev.t_last - ev.t_first, s.ended_at - s.started_at)) as seconds,
       (select array_agg(t.title order by t.first_flight)
          from (select title, min(flight) as first_flight from session_flights f
                 where f.session_id = s.id group by title) t) as curricula,
       (select grade from scorecards c where c.session_id = s.id
         order by c.created_at desc, c.id desc limit 1) as grade,
       t.broken, t.met, t.to_assess, t.times_broken, t.warnings
  from sessions s
  left join users u on u.id = s.pilot_user_id
  left join users i on i.id = u.instructor_id
  left join ev on ev.session_id = s.id
  left join lateral (
        select count(*) filter (where f = 'fail') as broken,
               count(*) filter (where f = 'pass') as met,
               count(*) filter (where f in ('instructor', 'insufficient_data')
                                   or (f = 'not_applicable' and r.instructor_verdict is null
                                       and (r.metrics->>'not_tested' is not null
                                            or coalesce(r.summary, '') ~ 'condition \\(.*\\) never held'))) as to_assess,
               coalesce(sum(jsonb_array_length(r.violations)) filter (where f = 'fail'), 0) as times_broken,
               count(*) filter (where f = 'fail' and r.severity = 'warning') as warnings
          from (select r.*, coalesce(r.instructor_verdict, r.verdict) as f
                  from rule_results r where r.evaluation_id = ev.id) r) t on true
 where {access.visible_sql(user, '$1')}
   -- the flight MAVIS is flying right now belongs to Live Monitor
   and not (s.source = 'mavis' and s.ended_at is null and s.id::text = $2)
   -- nothing to review without flight data
   and exists (select 1 from flight_data fd where fd.session_id = s.id)
"""


def _flight(r: dict, admin: bool) -> dict:
    trainee = r["account_name"] if r["pilot_user_id"] else None
    lesson = ", ".join(r["curricula"] or []) or lesson_title(r["lesson_id"]) or r["name"]
    n_items = (r["broken"] or 0) + (r["to_assess"] or 0)
    secs = float(r["seconds"]) if r["seconds"] is not None else None
    est = ((secs or 0) / REPLAY_SPEED + SECONDS_PER_ITEM * n_items + 30) / 60
    return {
        "id": str(r["id"]), "name": r["name"], "lesson": lesson, "at": r["at"].isoformat() if r["at"] else None,
        "trainee_id": str(r["pilot_user_id"]) if r["pilot_user_id"] else None,
        "trainee": trainee, "pilot_name": trainee or r["pilot_name"],
        "instructor_id": str(r["instructor_id"]) if r["instructor_id"] else None,
        "instructor": r["instructor_name"] if admin else None,
        "checked": r["evaluation_id"] is not None,
        "signed_off_at": r["signed_off_at"].isoformat() if r["signed_off_at"] else None,
        "signed_off_by": r["signed_off_by"],
        "grade": r["grade"],
        "minutes": round(secs / 60, 1) if secs is not None else None,
        "tally": {"broken": r["broken"] or 0, "met": r["met"] or 0, "to_assess": r["to_assess"] or 0,
                  "times_broken": r["times_broken"] or 0, "warnings": r["warnings"] or 0},
        "est_minutes": round(est, 1),
    }


def _sort_key(f: dict, admin: bool) -> tuple:
    """(admins: instructor) → trainee (no account last) → oldest first."""
    inst = (1, "") if not f["instructor"] else (0, f["instructor"].lower())
    trainee = (0, f["trainee"].lower(), f["trainee_id"]) if f["trainee_id"] else (1, "", "")
    return ((inst if admin else (0, "")), trainee, f["at"] or "", f["id"])


def _waiting(f: dict) -> bool:
    return f["signed_off_at"] is None


async def _all_flights(user: dict) -> list[dict]:
    admin = user["role"] == "admin"
    try:
        async with db.acquire() as conn:
            rows = await conn.fetch(_flights_sql(user), user["id"], mavis_bridge.current_session_id() or "")
    except Exception as e:      # rule-check tables not created yet
        log.warning("signoff: queue unavailable: %s", e)
        raise HTTPException(503, "The sign-off queue needs the rule-check tables (db/schema_rule_results.sql)")
    flights = [_flight(dict(r), admin) for r in rows]
    flights.sort(key=lambda f: _sort_key(f, admin))
    return flights


def _recent(f: dict, days: int) -> bool:
    if days <= 0 or not f["at"]:
        return True
    return datetime.fromisoformat(f["at"]) >= datetime.now(timezone.utc) - timedelta(days=days)


def _signed_today(f: dict) -> bool:
    if not f["signed_off_at"]:
        return False
    at = datetime.fromisoformat(f["signed_off_at"]).astimezone()
    return at.date() == datetime.now().astimezone().date()


@router.get("/queue")
async def queue(status: str = "waiting", days: int = DEFAULT_DAYS, trainee: str | None = None,
                instructor: str | None = None, user: dict = Depends(require_instructor)):
    if status not in ("waiting", "signed_today"):
        raise HTTPException(400, "status must be waiting or signed_today")
    admin = user["role"] == "admin"
    flights = await _all_flights(user)
    # the filter menus list everyone with a waiting flight, whatever is picked
    waiting_all = [f for f in flights if _waiting(f)]
    trainees = {}
    instructors = {}
    for f in waiting_all:
        trainees.setdefault(f["trainee_id"] or "none", f["trainee"] or "No account")
        if admin:
            instructors.setdefault(f["instructor_id"] or "none", f["instructor"] or "No instructor")
    if trainee:
        flights = [f for f in flights if (f["trainee_id"] or "none") == trainee]
    if instructor and admin:
        flights = [f for f in flights if (f["instructor_id"] or "none") == instructor]
    if status == "waiting":
        shown = [f for f in flights if _waiting(f) and _recent(f, days)]
        older = sum(1 for f in flights if _waiting(f) and not _recent(f, days))
    else:
        shown = sorted((f for f in flights if _signed_today(f)), key=lambda f: f["signed_off_at"], reverse=True)
        older = 0
    # groups in queue order: (admins: instructor →) trainee → flights
    groups: list[dict] = []
    for f in shown:
        key = ((f["instructor_id"] or "none") if admin else "", f["trainee_id"] or "none")
        if not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "instructor": (f["instructor"] or "No instructor") if admin else None,
                           "instructor_id": f["instructor_id"] if admin else None,
                           "trainee": f["trainee"] or "No account", "trainee_id": f["trainee_id"], "flights": []})
        groups[-1]["flights"].append(f)
    for g in groups:
        g["est_minutes"] = round(sum(f["est_minutes"] for f in g["flights"]), 1)
        del g["key"]
    return {"status": status, "days": days, "count": len(shown), "older": older,
            "est_minutes": round(sum(f["est_minutes"] for f in shown), 1),
            "order": [f["id"] for f in shown], "groups": groups,
            "trainees": [{"id": k, "name": v} for k, v in sorted(trainees.items(), key=lambda x: (x[0] == "none", x[1].lower()))],
            "instructors": [{"id": k, "name": v} for k, v in sorted(instructors.items(), key=lambda x: (x[0] == "none", x[1].lower()))]
                           if admin else None,
            "viewer_role": user["role"]}


@router.get("/next")
async def next_flight(after: UUID, days: int = DEFAULT_DAYS, user: dict = Depends(require_instructor)):
    """The waiting flight that comes after `after` in queue order; once past the end, back to
    the first one still waiting (flights skipped earlier). None when nothing is left."""
    admin = user["role"] == "admin"
    flights = await _all_flights(user)
    me = next((f for f in flights if f["id"] == str(after)), None)
    waiting = [f for f in flights if _waiting(f) and _recent(f, days) and f["id"] != str(after)]
    nxt = None
    if me is not None:
        k = _sort_key(me, admin)
        nxt = next((f for f in waiting if _sort_key(f, admin) > k), None)
    if nxt is None and waiting:
        nxt = waiting[0]
    return {"next": nxt, "remaining": len(waiting)}


@router.get("/count")
async def count(days: int = DEFAULT_DAYS, user: dict = Depends(require_instructor)):
    flights = await _all_flights(user)
    return {"waiting": sum(1 for f in flights if _waiting(f) and _recent(f, days))}
