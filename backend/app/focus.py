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
# suggested goals at sign-off (suggest()): which broken rules first
SUGGEST = 2                 # pre-filled
RECENT_FLIGHTS = 3          # "keeps happening": this flight and the trainee's 2 checked flights before it ...
KEEPS_HAPPENING = 2         # ... broken on at least this many of them
SEVERITY_RANK = {"warning": 0, "caution": 1, "advisory": 2}
REASON_ORDER = {"came_back": 0, "keeps_happening": 1, "most_broken": 2}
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
    """The goals typed / picked at sign-off: trimmed, no blanks, no repeats, at most a few.
    reopen_goal_id: a suggested goal that "came back" -- keeping it reopens that goal."""
    out, seen = [], set()
    for f in focus or []:
        text = " ".join(str(f.get("text") or "").split())[:MAX_TEXT]
        rule = (str(f.get("rule_title")).strip()[:300] or None) if f.get("rule_title") else None
        key = (text.lower(), title_key(rule))
        if text and key not in seen:
            seen.add(key)
            try:
                reopen = int(f["reopen_goal_id"]) if f.get("reopen_goal_id") is not None else None
            except (TypeError, ValueError):
                reopen = None
            out.append({"text": text, "rule_title": rule, "reopen_goal_id": reopen})
    return out[:MAX_NEW_PER_SIGNOFF]


def broken_rules(results: list[dict]) -> dict[str, dict]:
    """The rules broken in a flight, each once (by title_key), with how many times and the most
    serious severity: {key: {key, title, times, rank}}."""
    out: dict[str, dict] = {}
    for r in results:
        if (r.get("instructor_verdict") or r.get("verdict")) != "fail":
            continue
        k = title_key(r.get("title"))
        if not k:
            continue
        n = max(1, len(r.get("violations") or []))
        rank = SEVERITY_RANK.get(r.get("severity") or "", 3)
        if k in out:
            out[k]["times"] += n
            out[k]["rank"] = min(out[k]["rank"], rank)
        else:
            out[k] = {"key": k, "title": " ".join((r.get("title") or "").split()), "times": n, "rank": rank}
    return out


def rank_suggestions(broken: dict[str, dict], open_keys: set[str], came_back: dict[str, dict],
                     recent: list[set[str]]) -> list[dict]:
    """Which broken rules to suggest as goals, best first:
      came_back        a goal the trainee had for it (achieved, or closed) and it's broken again
      keeps_happening  broken on this flight and on enough of the last few checked flights
      most_broken      the rest: most times broken on this flight, then the most serious
    Rules an open goal already follows are left out. recent: the broken rules (title keys) of the
    trainee's checked flights before this one, newest first. The first SUGGEST are pre-filled."""
    out = []
    window = recent[:RECENT_FLIGHTS - 1]
    for b in broken.values():
        if b["key"] in open_keys:
            continue
        n = 1 + sum(1 for keys in window if b["key"] in keys)
        of = 1 + len(window)
        if b["key"] in came_back:
            reason = "came_back"
        elif n >= KEEPS_HAPPENING:
            reason = "keeps_happening"
        else:
            reason = "most_broken"
        g = came_back.get(b["key"])
        out.append(b | {"reason": reason, "flights_broken": n, "of_flights": of,
                        "goal": g, "text": g["text"] if g else b["title"]})
    out.sort(key=lambda c: (REASON_ORDER[c["reason"]], -c["flights_broken"] if c["reason"] == "keeps_happening" else 0,
                            -c["times"], c["rank"], c["title"].casefold()))
    for i, c in enumerate(out):
        c["suggested"] = i < SUGGEST
    return out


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


async def suggest(conn, session_id) -> list[dict]:
    """The broken rules of this flight to suggest as goals, ranked (rank_suggestions)."""
    trainee, at = await flight_of(conn, session_id)
    if trainee is None:
        return []
    broken = broken_rules(await results_of(conn, session_id))
    if not broken:
        return []
    goals = await conn.fetch(
        "select g.id, g.text, g.rule_title, g.status, g.done_at, g.reopened, "
        "exists (select 1 from focus_goal_checks c where c.goal_id = g.id and c.session_id = $2 "
        "        and c.outcome = 'came_back_left_closed') as left_closed "
        "from focus_goals g where g.trainee_id=$1 and g.rule_title is not null order by g.created_at", trainee, session_id)
    open_keys = {title_key(g["rule_title"]) for g in goals if g["status"] == "open"}
    came_back: dict[str, dict] = {}
    for g in goals:                      # the latest goal per rule wins
        k = title_key(g["rule_title"])
        if g["status"] in ("achieved", "closed") and k in broken and not g["left_closed"]:
            came_back[k] = {"id": g["id"], "text": g["text"], "status": g["status"], "reopened": g["reopened"],
                            "done_at": g["done_at"].isoformat() if g["done_at"] else None}
    prev = await conn.fetch(
        "select s.id from sessions s where s.pilot_user_id=$1 and coalesce(s.started_at, s.created_at) < $2 "
        "and exists (select 1 from flight_evaluations e where e.session_id = s.id) "
        "order by coalesce(s.started_at, s.created_at) desc limit $3", trainee, at, RECENT_FLIGHTS - 1)
    recent = [set(broken_rules(await results_of(conn, p["id"]))) for p in prev]
    return rank_suggestions(broken, open_keys, came_back, recent)


# ---- decisions made on a flight (its checklist, or keeping a "came back" suggestion at sign-off)
# Reopening a goal, or marking a typed one achieved, is tied to the flight it was decided on: the
# goal's state before it is kept with that flight's check (undo), so answering differently on the
# same flight, or deleting the flight, puts the goal back as it was.
_STATE = ("status", "done_at", "done_by_id", "count_from_at", "streak", "reopened")


async def _state(conn, goal_id: int) -> dict | None:
    r = await conn.fetchrow(f"select {', '.join(_STATE)} from focus_goals where id=$1", goal_id)
    if r is None:
        return None
    d = dict(r)
    for k in ("done_at", "count_from_at"):
        d[k] = d[k].isoformat() if d[k] else None
    d["done_by_id"] = str(d["done_by_id"]) if d["done_by_id"] else None
    return d


async def _restore(conn, goal_id: int, undo: dict) -> None:
    def ts(v):
        return datetime.fromisoformat(v) if v else None
    await conn.execute(
        "update focus_goals set status=$2, done_at=$3, done_by_id=$4::uuid, count_from_at=$5, streak=$6, reopened=$7 "
        "where id=$1", goal_id, undo["status"], ts(undo["done_at"]), undo["done_by_id"], ts(undo["count_from_at"]),
        undo["streak"], undo["reopened"])


async def decide_on_flight(conn, goal_id: int, session_id, outcome: str, user_id=None) -> None:
    """Record what was decided about a goal on a flight (outcome: still_working | achieved |
    came_back_reopened | came_back_left_closed) and apply it: achieved closes a typed goal;
    came_back_reopened opens the goal again, counting afresh from this flight. An earlier,
    different answer on the same flight is undone first."""
    old = await conn.fetchrow("select undo from focus_goal_checks where goal_id=$1 and session_id=$2", goal_id, session_id)
    if old and old["undo"]:
        await _restore(conn, goal_id, _j(old["undo"]))
    before = await _state(conn, goal_id)
    if before is None:
        return
    changes = outcome in ("achieved", "came_back_reopened")
    await conn.execute(
        "insert into focus_goal_checks (goal_id, session_id, outcome, undo) values ($1,$2,$3,$4) "
        "on conflict (goal_id, session_id) do update set outcome=excluded.outcome, undo=excluded.undo, at=now()",
        goal_id, session_id, outcome, json.dumps(before) if changes else None)
    if outcome == "achieved":
        await conn.execute("update focus_goals set status='achieved', done_at=now(), done_by_id=$2 where id=$1",
                           goal_id, user_id)
    elif outcome == "came_back_reopened":
        await conn.execute(
            "update focus_goals set status='open', streak=0, done_at=null, done_by_id=null, reopened=reopened+1, "
            "count_from_at=(select coalesce(started_at, created_at) from sessions where id=$2) where id=$1",
            goal_id, session_id)
    await recompute(conn, goal_id)


async def undo_flight(conn, session_id) -> list[int]:
    """Before a flight is deleted: put back every goal a decision on it changed (reopened, marked
    achieved). -> those goals."""
    rows = await conn.fetch("select goal_id, undo from focus_goal_checks where session_id=$1 and undo is not null",
                            session_id)
    for r in rows:
        await _restore(conn, r["goal_id"], _j(r["undo"]))
    return [r["goal_id"] for r in rows]


async def reopen_from_signoff(conn, goal_id: int, trainee, session_id, at) -> bool:
    """A suggested goal that came back, kept at sign-off: that goal is reopened (one goal per rule,
    its history kept), counting afresh from this flight -- unless this flight's checklist said
    Leave closed, or it's open already (reopened on the checklist)."""
    g = await conn.fetchrow("select status from focus_goals where id=$1 and trainee_id=$2", goal_id, trainee)
    left = await conn.fetchval("select 1 from focus_goal_checks where goal_id=$1 and session_id=$2 "
                               "and outcome='came_back_left_closed'", goal_id, session_id)
    if g is None or g["status"] == "open" or left:
        return False
    await decide_on_flight(conn, goal_id, session_id, "came_back_reopened")
    return True


async def create(conn, session_id, user: dict, focus: list[dict]) -> int:
    """Goals set when signing this flight off; they count from the next flight on. A suggestion
    that came back reopens its old goal instead of adding a second one for the same rule."""
    trainee, at = await flight_of(conn, session_id)
    new = clean_new(focus)
    if trainee is None or not new:
        return 0
    for f in new:
        if f["reopen_goal_id"] is not None:
            await reopen_from_signoff(conn, f["reopen_goal_id"], trainee, session_id, at)
            continue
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
