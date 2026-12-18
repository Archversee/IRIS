"""Focus goals (docs/SIGNOFF_QUEUE.md §5.4–5.5, step 4): what the instructor wants a trainee to
work on next, set when signing a flight off, and followed on the trainee's later flights.

  linked to a rule   checked by itself at each later flight's sign-off, from the rule's final
                     verdict (the instructor's override wins): met counts, broken starts the count
                     again, a flight where the rule didn't come up is skipped. Met on STREAK_TO_ACHIEVE
                     flights in a row (any lesson where the rule applies) -> achieved.
  typed in           the instructor says on each later flight's checklist: still working on it /
                     achieved.
  came back          an achieved rule-linked goal whose rule is broken again on a later flight: that
                     flight's checklist asks Reopen / Leave closed. Reopened, it counts afresh from
                     that flight.

The streak is always worked out again from the checks (one per goal per later flight), so taking
a sign-off back, or signing it off again after an override, keeps it right. A goal closed or
marked achieved by hand stays as it was set.

Shown on the trainee's Progress page ("Your focus") and on Review (how this flight went for each
goal), never in MAVIS's lessons. Pure parts first (focus_selftest.py), then the database.
"""
from __future__ import annotations

import json
from datetime import datetime

STREAK_TO_ACHIEVE = 3
MAX_NEW_PER_SIGNOFF = 3
MAX_TEXT = 200
CHECK_OUTCOMES = ("met", "broken", "not_applicable", "still_working", "achieved",
                  "came_back_reopened", "came_back_left_closed")


# ---------------------------------------------------------------- pure
def title_key(title: str | None) -> str:
    """A rule's title for matching: case, spacing and a trailing full stop don't matter (the
    aircraft SOP and the training handbook can word the same rule slightly differently)."""
    return " ".join((title or "").split()).rstrip(".").casefold()


def rule_outcome(results: list[dict], title: str | None) -> tuple[str, int]:
    """How a flight went for a rule, by its title (rule ids change when a rule set is edited):
    (met | broken | not_applicable, times broken). The instructor's verdict wins. Rules with the
    same title (both rule sets) count together: broken if any was, met if any was and none broken."""
    key = title_key(title)
    mine = [x for x in results if key and title_key(x.get("title")) == key]
    verdicts = [(x.get("instructor_verdict") or x.get("verdict"), x) for x in mine]
    broken = [x for v, x in verdicts if v == "fail"]
    if broken:
        return "broken", sum(max(1, len(x.get("violations") or [])) for x in broken)
    if any(v == "pass" for v, _ in verdicts):
        return "met", 0
    return "not_applicable", 0


def streak_of(outcomes: list[str]) -> tuple[int, int | None]:
    """outcomes: a goal's checks in flight order -> (the run of met flights at the end -- skipping
    ones where it didn't come up --, the index of the check where the run first reached
    STREAK_TO_ACHIEVE, or None)."""
    run, reached = 0, None
    for i, o in enumerate(outcomes):
        if o == "met":
            run += 1
            if run >= STREAK_TO_ACHIEVE and reached is None:
                reached = i
        elif o == "broken":
            run = 0
    return run, reached


def clean_new(focus: list[dict] | None) -> list[dict]:
    """The goals typed / picked at sign-off: trimmed, no blanks, no repeats, at most a few."""
    out, seen = [], set()
    for f in focus or []:
        text = " ".join(str(f.get("text") or "").split())[:MAX_TEXT]
        rule = (str(f.get("rule_title")).strip()[:300] or None) if f.get("rule_title") else None
        key = (text.lower(), title_key(rule))
        if text and key not in seen:
            seen.add(key)
            out.append({"text": text, "rule_title": rule})
    return out[:MAX_NEW_PER_SIGNOFF]


# ---------------------------------------------------------------- database
def _j(v):
    return json.loads(v) if isinstance(v, str) else v


async def flight_of(conn, session_id) -> tuple:
    """(pilot account id, when it was flown) of a session."""
    r = await conn.fetchrow("select pilot_user_id, coalesce(started_at, created_at) as at from sessions where id=$1",
                            session_id)
    return (r["pilot_user_id"], r["at"]) if r else (None, None)


async def results_of(conn, session_id) -> list[dict]:
    """The flight's latest rule check, with the instructor's verdicts."""
    ev = await conn.fetchval("select id from flight_evaluations where session_id=$1 order by created_at desc limit 1",
                             session_id)
    if ev is None:
        return []
    return [dict(r) | {"violations": _j(r["violations"]) or []} for r in await conn.fetch(
        "select title, verdict, instructor_verdict, violations from rule_results where evaluation_id=$1", ev)]


async def recompute(conn, goal_id: int) -> None:
    """Streak and (automatic) status from the goal's checks, in flight order."""
    g = await conn.fetchrow("select * from focus_goals where id=$1", goal_id)
    if g is None or not g["rule_title"]:
        return
    rows = await conn.fetch(
        "select c.outcome from focus_goal_checks c join sessions s on s.id = c.session_id "
        "where c.goal_id=$1 and coalesce(s.started_at, s.created_at) > $2 "
        "order by coalesce(s.started_at, s.created_at)", goal_id, g["count_from_at"])
    run, reached = streak_of([r["outcome"] for r in rows])
    status, done_at = g["status"], g["done_at"]
    manual = g["done_by_id"] is not None or g["status"] == "closed"
    if not manual:
        if g["status"] == "open" and reached is not None:
            status, done_at = "achieved", datetime.now().astimezone()
        elif g["status"] == "achieved" and reached is None:      # a sign-off taken back
            status, done_at = "open", None
    await conn.execute("update focus_goals set streak=$2, status=$3, done_at=$4 where id=$1",
                       goal_id, run, status, done_at)


async def create(conn, session_id, user: dict, focus: list[dict]) -> int:
    """Goals set when signing this flight off; they count from the next flight on."""
    trainee, at = await flight_of(conn, session_id)
    new = clean_new(focus)
    if trainee is None or not new:
        return 0
    for f in new:
        await conn.execute(
            "insert into focus_goals (trainee_id, set_on_session, set_on_at, count_from_at, set_by_id, text, rule_title) "
            "values ($1,$2,$3,$3,$4,$5,$6)", trainee, session_id, at, user.get("id"), f["text"], f["rule_title"])
    return len(new)


async def check_flight(conn, session_id) -> None:
    """At sign-off: how this flight went for each of the trainee's rule-linked goals set before it
    (open, or achieved automatically -- a sign-off out of order may move the count)."""
    trainee, at = await flight_of(conn, session_id)
    if trainee is None:
        return
    goals = await conn.fetch("select id, rule_title from focus_goals where trainee_id=$1 and rule_title is not null "
                             "and count_from_at < $2 and (status='open' or (status='achieved' and done_by_id is null))",
                             trainee, at)
    if not goals:
        return
    results = await results_of(conn, session_id)
    for g in goals:
        outcome, n = rule_outcome(results, g["rule_title"])
        await conn.execute(
            "insert into focus_goal_checks (goal_id, session_id, outcome, breaches) values ($1,$2,$3,$4) "
            "on conflict (goal_id, session_id) do update set outcome=excluded.outcome, breaches=excluded.breaches "
            "where focus_goal_checks.outcome in ('met', 'broken', 'not_applicable')",
            g["id"], session_id, outcome, n)
        await recompute(conn, g["id"])


async def checked_on(conn, session_id) -> list[int]:
    """The goals with a check on this flight (look them up BEFORE deleting the flight: the
    checks go with it, and the goals need their count worked out again afterwards)."""
    return [r["goal_id"] for r in await conn.fetch(
        "select distinct goal_id from focus_goal_checks where session_id=$1", session_id)]


async def uncheck_flight(conn, session_id) -> None:
    """A sign-off taken back: its rule checks no longer count."""
    ids = [r["goal_id"] for r in await conn.fetch(
        "delete from focus_goal_checks where session_id=$1 and outcome in ('met', 'broken', 'not_applicable') "
        "returning goal_id", session_id)]
    for gid in set(ids):
        await recompute(conn, gid)


async def for_flight(conn, session_id) -> list[dict]:
    """The goals that applied to this flight and how it went for each: its recorded check once
    signed off, else (rule-linked) what its rule check says now."""
    trainee, at = await flight_of(conn, session_id)
    if trainee is None:
        return []
    rows = await conn.fetch(
        "select g.*, c.outcome as checked, c.breaches as checked_n from focus_goals g "
        "left join focus_goal_checks c on c.goal_id = g.id and c.session_id = $2 "
        "where g.trainee_id=$1 and g.set_on_at < $3 and (c.goal_id is not null or g.status = 'open' "
        "or (g.status = 'achieved' and g.rule_title is not null)) order by g.created_at", trainee, session_id, at)
    results = await results_of(conn, session_id)
    out = []
    for g in rows:
        if g["checked"]:
            outcome, n = g["checked"], g["checked_n"] or 0
        elif g["rule_title"]:
            outcome, n = rule_outcome(results, g["rule_title"])
            if g["status"] != "open":                     # achieved: only shown if it came back
                if outcome != "broken":
                    continue
                outcome = "came_back"
        else:
            outcome, n = None, 0
        out.append(view(g) | {"outcome": outcome, "breaches": n})
    return out


def view(g) -> dict:
    g = dict(g)
    return {"id": g["id"], "text": g["text"], "rule_title": g["rule_title"], "status": g["status"],
            "streak": g["streak"], "needed": STREAK_TO_ACHIEVE, "reopened": g["reopened"],
            "set_on_session": str(g["set_on_session"]), "set_at": g["created_at"].isoformat(),
            "done_at": g["done_at"].isoformat() if g["done_at"] else None,
            "set_by": g.get("set_by"), "manual": g["done_by_id"] is not None}
