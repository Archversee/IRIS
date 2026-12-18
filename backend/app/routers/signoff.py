"""The sign-off queue, step 1 (docs/SIGNOFF_QUEUE.md): the flights waiting for
an instructor's sign-off, in the order they're reviewed, one after another.

  GET /signoff/queue?status=waiting|signed_today&days=30&trainee=&instructor=
        flights grouped by trainee (admins: by instructor, then trainee)
  GET /signoff/next?after={session_id}&days=30
        the flight to open after this one (the same trainee's next flight, then the next trainee)
  GET /signoff/count?days=30
        how many are waiting (the sidebar badge)
  GET /signoff/sessions/{id}/items
        the flight's checklist (made the first time; app/signoff.py), with the answers so far
  GET  /signoff/sessions/{id}/views    the parts of the flight this instructor has been shown, and the share seen
  POST /signoff/sessions/{id}/views    {views: [{t0, t1, speed}]}: stretches shown while playing (epoch s), in batches
  GET  /signoff/stats?days=30         how the sign-offs are going (Progress): waiting, signed off, minutes and
                                       share seen per flight, checklist answers, focus goals. An instructor's own;
                                       an admin's for everyone, with a row per instructor
  POST /signoff/items/{id}/answer
        {value, reason?, note?, seconds_open?}: answer one item. A rule to assess also sets the
        rule's verdict (as the SOP panel's Met / Not met does); a breach marked "not a breach"
        on every one of its moments makes the rule met; a callout rating is kept in
        callout_ratings; a debrief rating is the debrief's own rating.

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

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import access, db, mavis_bridge
from .. import focus as focus_lib
from .. import signoff as checklist
from ..catalog import lesson_title
from .rule_results import _record_account, _who, require_instructor

log = logging.getLogger(__name__)
router = APIRouter(prefix="/signoff", tags=["signoff"])

_SCHEMA_SQL = Path(__file__).resolve().parents[3] / "db" / "schema_signoff.sql"
DEFAULT_DAYS = 30             # the queue shows flights from the last 30 days; older ones are counted
REPLAY_SPEED = 4.0            # the estimate assumes the flight is watched at 4x (§5.1)
SECONDS_PER_ITEM = 15.0       # ... plus this per checklist item (before it's made: per rule broken / to assess)


async def ensure_schema() -> None:
    if not _SCHEMA_SQL.is_file():
        log.warning("signoff: %s not found -- sign-off columns not added", _SCHEMA_SQL)
        return
    try:
        async with db.acquire() as conn:
            await conn.execute(_SCHEMA_SQL.read_text(encoding="utf-8"))
    except Exception:   # never block startup
        log.exception("signoff: schema not applied -- sign-off still works, without via / review_seconds")


def _flights_sql(user: dict, checklist_tables: bool) -> str:
    name = access.ACCOUNT_NAME
    # the checklist's size and what's left of it, once it's been made (step 2; app/signoff.py)
    items = ("""(select count(*) from review_items i where i.evaluation_id = ev.id) as items,
       (select count(*) from review_items i where i.evaluation_id = ev.id and i.required
           and not exists (select 1 from review_actions a where a.item_id = i.id)) as to_answer"""
             if checklist_tables else "null::bigint as items, null::bigint as to_answer")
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
       t.broken, t.met, t.to_assess, t.times_broken, t.warnings,
       {items}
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
    # the checklist's real size once it's made; before that, a guess from the rule tally
    n_items = r["items"] if r["items"] else (r["broken"] or 0) + (r["to_assess"] or 0)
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
        "checklist": {"items": r["items"], "to_answer": r["to_answer"]} if r["items"] else None,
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
            tables = bool(await conn.fetchval("select to_regclass('review_items') is not null "
                                              "and to_regclass('review_actions') is not null"))
            rows = await conn.fetch(_flights_sql(user, tables), user["id"], mavis_bridge.current_session_id() or "")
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


# ---------------------------------------------------------------- the checklist (step 2)
def _missing_tables(e: Exception) -> HTTPException:
    log.warning("signoff: checklist unavailable: %s", e)
    return HTTPException(503, "The sign-off checklist tables aren't there yet: restart IRIS (db/schema_signoff.sql)")


@router.get("/sessions/{session_id}/items")
async def items(session_id: UUID, user: dict = Depends(require_instructor)):
    await access.check(session_id, user)
    try:
        async with db.acquire() as conn:
            ev = await checklist.ensure_items(conn, session_id)
            rows = await checklist.list_items(conn, ev["id"]) if ev else []
    except asyncpg.UndefinedTableError as e:
        raise _missing_tables(e)
    req = [r for r in rows if r["required"]]          # a rule-linked focus goal is shown, not asked
    return {"evaluation_id": str(ev["id"]) if ev else None, "items": rows, "total": len(req),
            "answered": sum(1 for r in req if r["answer"] is not None),
            "left": sum(1 for r in req if r["answer"] is None)}


class AnswerIn(BaseModel):
    value: str
    reason: str | None = None
    note: str | None = Field(default=None, max_length=1000)
    seconds_open: float | None = Field(default=None, ge=0, le=86400)


@router.post("/items/{item_id}/answer")
async def answer(item_id: int, body: AnswerIn, user: dict = Depends(require_instructor)):
    try:
        async with db.acquire() as conn:
            it = await conn.fetchrow("select * from review_items where id=$1", item_id)
    except asyncpg.UndefinedTableError as e:
        raise _missing_tables(e)
    if it is None:
        raise HTTPException(404, "No such checklist item")
    await access.check(it["session_id"], user)
    kind = it["kind"]
    allowed = checklist.answers_for(kind, it["reason"])
    if body.value not in allowed:
        raise HTTPException(400, f"This {kind} item takes one of: {', '.join(allowed)}" if allowed
                            else "This item needs no answer")
    reason = body.reason if kind == "breach" and body.value == "not_breach" else None
    if reason is not None and reason not in checklist.BREACH_REASONS:
        raise HTTPException(400, f"reason must be one of {', '.join(checklist.BREACH_REASONS)}")
    note = (body.note or "").strip() or None
    rules_changed = False
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "insert into review_actions (item_id, user_id, action, value, reason, note, seconds_open) "
                "values ($1,$2,$3,$4,$5,$6,$7)", item_id, user.get("id"), checklist.action_of(kind, body.value),
                body.value, reason, note, body.seconds_open)
            if kind == "rule_assess" and it["rule_result_id"] is not None:
                await conn.execute("update rule_results set instructor_verdict=$2, reviewed_by=$3, reviewed_at=now() "
                                   "where id=$1", it["rule_result_id"], body.value, _who(user))
                rules_changed = True
            elif kind == "breach" and it["rule_result_id"] is not None:
                rules_changed = await _sync_breach_verdict(conn, it["rule_result_id"], it["evaluation_id"], user)
            elif kind == "callout" and it["coaching_event_id"] is not None:
                await conn.execute(
                    "insert into callout_ratings (coaching_event_id, rating, note, rated_by_id, rated_at, item_id) "
                    "values ($1,$2,$3,$4,now(),$5) on conflict (coaching_event_id) do update set rating=excluded.rating, "
                    "note=excluded.note, rated_by_id=excluded.rated_by_id, rated_at=now(), item_id=excluded.item_id",
                    it["coaching_event_id"], body.value, note, user.get("id"), item_id)
            elif kind == "debrief" and it["summary_id"] is not None:
                await conn.execute("update flight_summaries set rating=$2, rated_by=$3, rated_at=now() where id=$1",
                                   it["summary_id"], body.value, _who(user))
            elif kind == "focus":
                await _answer_focus(conn, it, body.value, user)
        if rules_changed and it["rule_result_id"] is not None:
            await _record_account(conn, "rule_results", "reviewed_by_id", it["rule_result_id"], user.get("id"))
        rows = await checklist.list_items(conn, it["evaluation_id"])
    item = next((r for r in rows if r["id"] == item_id), None)
    req = [r for r in rows if r["required"]]
    return {"item": item, "rules_changed": rules_changed, "total": len(req),
            "answered": sum(1 for r in req if r["answer"] is not None),
            "left": sum(1 for r in req if r["answer"] is None)}


async def _answer_focus(conn, it, value: str, user: dict) -> None:
    """A focus goal's answer (app/focus.py): achieved / still working on a typed goal; reopen /
    leave closed on one whose mistake came back. Recorded as this flight's check of the goal."""
    ctx = checklist._j(it["context"]) or {}
    gid = ctx.get("goal_id")
    if gid is None:
        return
    outcome = {"still_working": "still_working", "achieved": "achieved", "reopen": "came_back_reopened",
               "leave_closed": "came_back_left_closed"}[value]
    # applied, and undone again by a different answer on this flight or by deleting it (app/focus.py)
    await focus_lib.decide_on_flight(conn, gid, it["session_id"], outcome, user.get("id"))


NOT_BREACH_NOTE = "Checklist: not a breach"


async def _sync_breach_verdict(conn, result_id: int, evaluation_id, user: dict) -> bool:
    """A rule is met once the instructor has marked EVERY one of its breaches "not a breach"
    in the checklist (it was a sim glitch, they asked for it...). Marking one back as a real
    breach undoes that -- only if the checklist set it, never an override made in the SOP panel.
    -> whether the rule's verdict changed."""
    r = await conn.fetchrow("select violations, instructor_verdict, instructor_note from rule_results where id=$1",
                            result_id)
    n = len(checklist._j(r["violations"]) or [])
    answers = await conn.fetch(
        "select i.violation_idx, a.value from review_items i join lateral (select value from review_actions "
        "where item_id=i.id order by at desc, id desc limit 1) a on true "
        "where i.evaluation_id=$1 and i.rule_result_id=$2 and i.kind='breach'", evaluation_id, result_id)
    cleared = {a["violation_idx"] for a in answers if a["value"] == "not_breach"}
    if n and len(cleared) == n and r["instructor_verdict"] is None:
        await conn.execute("update rule_results set instructor_verdict='pass', instructor_note=$2, reviewed_by=$3, "
                           "reviewed_at=now() where id=$1", result_id, NOT_BREACH_NOTE, _who(user))
        return True
    if len(cleared) < n and r["instructor_verdict"] == "pass" and (r["instructor_note"] or "") == NOT_BREACH_NOTE:
        await conn.execute("update rule_results set instructor_verdict=null, instructor_note=null, reviewed_by=$2, "
                           "reviewed_at=now() where id=$1", result_id, _who(user))
        return True
    return False


# ---------------------------------------------------------------- what was seen (step 3)
MAX_VIEW_S = 4 * 3600          # one stretch can't be longer than this
MAX_VIEWS = 500                # per request


class ViewIn(BaseModel):
    t0: float
    t1: float
    speed: float = Field(default=1.0, gt=0, le=64)


class ViewsIn(BaseModel):
    views: list[ViewIn] = Field(default_factory=list, max_length=MAX_VIEWS)


@router.get("/sessions/{session_id}/views")
async def views(session_id: UUID, user: dict = Depends(require_instructor)):
    await access.check(session_id, user)
    try:
        async with db.acquire() as conn:
            iv, share = await checklist.seen_by(conn, session_id, user["id"])
    except asyncpg.UndefinedTableError as e:
        raise _missing_tables(e)
    return {"intervals": [[a, b] for a, b in iv], "seen_share": share}


@router.post("/sessions/{session_id}/views")
async def add_views(session_id: UUID, body: ViewsIn, user: dict = Depends(require_instructor)):
    await access.check(session_id, user)
    rows = [(session_id, user["id"], v.t0, v.t1, v.speed) for v in body.views if 0 < v.t1 - v.t0 <= MAX_VIEW_S]
    try:
        async with db.acquire() as conn:
            if rows:
                await conn.executemany("insert into review_views (session_id, user_id, t0, t1, speed) "
                                       "values ($1,$2,$3,$4,$5)", rows)
            _, share = await checklist.seen_by(conn, session_id, user["id"])
    except asyncpg.UndefinedTableError as e:
        raise _missing_tables(e)
    return {"saved": len(rows), "seen_share": share}


# ---------------------------------------------------------------- stats (step 5)
STATS_DAYS = (7, 30, 90, 0)        # 0 = all time
CALLOUT_RATINGS = ("useful", "too_late", "too_early", "wrong", "too_much", "unsure")


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


@router.get("/stats")
async def stats(days: int = 30, user: dict = Depends(require_instructor)):
    """Sign-off stats for the Progress page (docs/SIGNOFF_QUEUE.md step 5). `days`: 7, 30, 90 or 0
    (all time). An instructor sees their own sign-offs and answers; an admin everyone's, plus a row
    per instructor. Signed off = the flight's latest rule check signed off in the period."""
    if days not in STATS_DAYS:
        raise HTTPException(400, f"days must be one of {', '.join(map(str, STATS_DAYS))}")
    admin = user["role"] == "admin"
    since = "$1"            # the start of the period (all time: 1970)
    mine = "" if admin else " and {col} = $2"
    since_at = (datetime.now(timezone.utc) - timedelta(days=days)) if days else datetime(1970, 1, 1, tzinfo=timezone.utc)
    args = [since_at] + ([] if admin else [user["id"]])
    flights = await _all_flights(user)
    waiting = [f for f in flights if _waiting(f)]
    oldest = min((f["at"] for f in waiting if f["at"]), default=None)
    out = {"days": days, "scope": "everyone" if admin else "you",
           "waiting": {"count": len(waiting),
                       "oldest_days": round((datetime.now(timezone.utc) - datetime.fromisoformat(oldest)).total_seconds()
                                            / 86400, 1) if oldest else None}}
    try:
        async with db.acquire() as conn:
            ev = await conn.fetch(
                "select distinct on (e.session_id) e.session_id, e.signed_off_at, e.signed_off_by_id, e.signed_off_by, "
                "e.signed_off_via, e.review_seconds, e.seen_share from flight_evaluations e "
                f"where e.signed_off_at is not null and e.signed_off_at >= {since}"
                + mine.format(col="e.signed_off_by_id") + " order by e.session_id, e.created_at desc", *args)
            acts = await conn.fetch(
                "select distinct on (a.item_id) a.item_id, a.user_id, a.value, a.reason, i.kind, i.reason as why "
                "from review_actions a join review_items i on i.id = a.item_id "
                f"where a.at >= {since}" + mine.format(col="a.user_id") + " order by a.item_id, a.at desc, a.id desc", *args)
            goals = await conn.fetch(
                "select g.set_by_id, g.status, g.created_at >= " + since + " as set_now, "
                "g.done_at is not null and g.done_at >= " + since + " and g.status = 'achieved' as achieved_now, "
                "g.reopened from focus_goals g where true" + mine.format(col="g.set_by_id"), *args)
            names = {r["id"]: (r["full_name"] or "").strip() or r["username"] for r in await conn.fetch(
                "select id, full_name, username from users where role in ('instructor', 'admin')")}
    except asyncpg.UndefinedTableError as e:
        raise _missing_tables(e)

    def summary(ev_rows, act_rows, goal_rows) -> dict:
        queue = [r for r in ev_rows if r["signed_off_via"] == "queue"]
        breach = [a for a in act_rows if a["kind"] == "breach"]
        def judged(rows):
            n = len(rows)
            o = sum(1 for a in rows if a["value"] == "not_breach")
            return {"judged": n, "overridden": o, "rate": round(o / n, 3) if n else None}
        secs = _median([r["review_seconds"] for r in queue])
        seen = [r["seen_share"] for r in ev_rows if r["seen_share"] is not None]
        return {
            "signed": {"count": len(ev_rows), "via_queue": len(queue),
                       "median_minutes": round(secs / 60, 1) if secs is not None else None,
                       "median_seen": _median(seen), "seen_n": len(seen)},
            "answers": {
                "total": len(act_rows),
                "breach": judged(breach) | {"near_miss": judged([a for a in breach if a["why"] == "near_miss"]),
                                            "warning": judged([a for a in breach if a["why"] == "warning"]),
                                            "reasons": {k: sum(1 for a in breach if a["reason"] == k)
                                                        for k in checklist.BREACH_REASONS}},
                "callouts": {k: sum(1 for a in act_rows if a["kind"] == "callout" and a["value"] == k)
                             for k in CALLOUT_RATINGS},
                "rules_assessed": sum(1 for a in act_rows if a["kind"] == "rule_assess"),
                "debrief": {k: sum(1 for a in act_rows if a["kind"] == "debrief" and a["value"] == k)
                            for k in ("helpful", "not_helpful")}},
            "focus": {"set": sum(1 for g in goal_rows if g["set_now"]),
                      "achieved": sum(1 for g in goal_rows if g["achieved_now"]),
                      "open": sum(1 for g in goal_rows if g["status"] == "open"),
                      "reopened": sum(g["reopened"] or 0 for g in goal_rows if g["set_now"])},
        }

    out |= summary(ev, acts, goals)
    if admin:
        rows = []
        for uid in {r["signed_off_by_id"] for r in ev} | {a["user_id"] for a in acts}:
            if uid is None:
                continue
            s = summary([r for r in ev if r["signed_off_by_id"] == uid], [a for a in acts if a["user_id"] == uid],
                        [g for g in goals if g["set_by_id"] == uid])
            rows.append({"id": str(uid), "name": names.get(uid, "?"), "signed": s["signed"],
                         "breach": {k: s["answers"]["breach"][k] for k in ("judged", "overridden", "rate")},
                         "callouts_rated": sum(s["answers"]["callouts"].values()), "focus_set": s["focus"]["set"]})
        out["instructors"] = sorted(rows, key=lambda r: -r["signed"]["count"])
    return out
