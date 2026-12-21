"""The sign-off checklist (docs/SIGNOFF_QUEUE.md §5.2, step 2): the moments in a
flight that need the instructor's answer before it's signed off from the queue.

  rule_assess  a rule only the instructor can judge (to assess: unmeasurable, no data, not tested)
  breach       a broken rule's moment: every one of a `warning` rule, and every near miss
               (the worst point past the limit by NEAR_MISS_FRAC of the tolerance or less)
  callout      a MAVIS callout that was ignored, came before a breach anyway (late), was
               part of a burst, or was cut off by a more urgent line (or never said); plus
               RANDOM_CALLOUTS picked at random from the rest (all of them when the flight
               had ALL_CALLOUTS_UP_TO or fewer). With MAVIS's voice kept (app/voice.py) a
               callout's time is when the trainee heard it, not when MAVIS decided to say it.
  debrief      the AI debrief, when it has numbers it couldn't back up or nobody rated it yet
  data         the eye tracker missing, covering under EYE_COVERAGE_MIN of the flight, or its
               clock not measured

Every item needs an answer; there is no limit on how many a flight gets (for now).

pick_items() is pure (data in, items out; signoff_selftest.py). The database side --
making the items once per rule check, answering them -- is below it.
"""
from __future__ import annotations

import json
import logging
import random
from typing import Any

from .progress import _goal, callout_label, callout_responses
from .incidents import _num, _t
from .voice import CUT_BY, clips_for
from . import focus

log = logging.getLogger(__name__)

NEAR_MISS_FRAC = 0.10        # past the limit by 10 % of the tolerance or less = near miss
# a limit rule ("at most 85 kt") has no tolerance of its own: these stand in for one
# (ACS-like, in MAVIS Telemetry units), so 10 % of it is the near-miss margin
LIMIT_TOLERANCE = {"ias": 10.0, "alt_msl": 100.0, "alt_agl": 100.0, "vs": 200.0, "bank": 5.0,
                   "pitch": 5.0, "hdg": 10.0, "rpm": 100.0, "flaps_deg": 5.0}
TOL_MULT = {"lenient": 1.5, "standard": 1.0, "strict": 1.0}   # MAVIS sop/evaluate.py STRICTNESS
LATE_S = 15.0                # a breach of what the callout was about starting this soon after = too late?
BURST_N, BURST_S = 3, 30.0   # this many callouts within this long = too much?
RANDOM_CALLOUTS = 2
ALL_CALLOUTS_UP_TO = 3
EYE_COVERAGE_MIN = 0.70
CARRY_T_S = 2.0              # a re-check's breach is "the same moment" if it starts this close

# flight_data column a callout is about -> the SOP metrics that measure it
GOAL_METRICS = {"airspeed_kt": {"ias"}, "altitude_ft": {"alt_msl", "alt_agl"}, "vertical_speed_fpm": {"vs"},
                "bank_deg": {"bank"}, "pitch_deg": {"pitch"}, "flaps_deg": {"flaps_deg"}, "rpm": {"rpm"}}

# the answers each kind of item takes
ANSWERS = {
    "rule_assess": ("pass", "fail", "not_applicable"),
    "breach": ("agree", "not_breach"),
    "callout": ("useful", "too_late", "too_early", "wrong", "too_much", "unsure"),
    "debrief": ("helpful", "not_helpful"),
    "data": ("noted",),
    "focus": ("still_working", "achieved", "reopen", "leave_closed"),     # by reason: FOCUS_ANSWERS
}
# a focus goal's item (app/focus.py): a rule-linked goal is checked by itself (shown, no answer
# needed); a typed one asks; an achieved goal whose mistake came back asks whether to reopen it
FOCUS_ANSWERS = {"rule": (), "typed": ("still_working", "achieved"), "came_back": ("reopen", "leave_closed")}


def answers_for(kind: str, reason: str | None) -> tuple:
    return FOCUS_ANSWERS.get(reason or "", ()) if kind == "focus" else ANSWERS.get(kind, ())
BREACH_REASONS = ("sim_glitch", "asked_for_it", "limit_too_tight", "other")

# display order: the trainee's focus goals first (how this flight went for them), warnings about
# the data, rules to assess, the flight's moments in time order, then the debrief
_GROUP = {"focus": 0, "data": 1, "rule_assess": 2, "breach": 3, "callout": 3, "debrief": 4}


# ---------------------------------------------------------------- pure
def to_assess(r: dict) -> bool:
    """Under "To assess" on Review's SOP panel (RuleChecksPanel.jsx groupOf), going by
    MAVIS's own verdict: the checklist asks about what the automatic check couldn't settle."""
    v = r.get("verdict")
    if v in ("instructor", "insufficient_data"):
        return True
    metrics = r.get("metrics") or {}
    return v == "not_applicable" and (bool(metrics.get("not_tested"))
                                      or "never held" in (r.get("summary") or ""))


def overshoot(rule: dict | None, peak, tol_mult: float = 1.0) -> tuple[float, float] | None:
    """How far a breach's worst value went past the limit, and the tolerance it's measured
    against: (past, tolerance), or None when it can't be told (no rule, no peak, no tolerance)."""
    v = _num(peak)
    if not rule or v is None:
        return None
    k, m = rule.get("kind"), rule.get("metric")
    if k == "band":
        tgt = _num(rule.get("target"))
        if tgt is None:
            return None
        d = v - tgt
        if m == "hdg":
            d = (d + 180.0) % 360.0 - 180.0
        side = _num(rule.get("tol_hi") if d >= 0 else rule.get("tol_lo"))
        if side is None:
            return None
        tol = side * tol_mult
        return max(abs(d) - tol, 0.0), tol
    if k == "limit":
        lo, hi = _num(rule.get("min_value")), _num(rule.get("max_value"))
        past = max((lo - v) if lo is not None else 0.0, (v - hi) if hi is not None else 0.0, 0.0)
        tol = LIMIT_TOLERANCE.get(m or "")
        return (past, tol) if tol else None
    return None


def _breach_items(results: list[dict], rules_by_id: dict, tol_mult: float) -> list[dict]:
    out = []
    for r in results:
        if r.get("verdict") != "fail":
            continue
        rule = rules_by_id.get(r.get("rule_id")) or rules_by_id.get(("title", r.get("title")))
        for idx, v in enumerate(r.get("violations") or []):
            o = overshoot(rule, v.get("peak"), tol_mult)
            near = o is not None and o[1] > 0 and o[0] <= NEAR_MISS_FRAC * o[1]
            if r.get("severity") != "warning" and not near:
                continue
            out.append({
                "key": f"breach:{r['id']}:{idx}", "kind": "breach", "rule_result_id": r["id"], "violation_idx": idx,
                "t": _num(v.get("t0")), "reason": "warning" if r.get("severity") == "warning" else "near_miss",
                "picked_by": "rule",
                "context": {"title": r.get("title"), "severity": r.get("severity"), "requirement": r.get("requirement"),
                            "peak_text": v.get("peak_text"), "dur_s": v.get("dur_s"), "phase": v.get("phase"),
                            "past": round(o[0], 2) if o else None, "tolerance": round(o[1], 2) if o else None,
                            "near_miss": near, "of": len(r.get("violations") or [])},
            })
    return out


def _callout_metric(c: dict) -> set[str] | None:
    """The SOP metrics a callout was about, or None when it can't be told (then any breach counts)."""
    d = c.get("data") or {}
    if c.get("code") == "SOP_RULE" and d.get("metric"):
        return {d["metric"]}
    g = _goal(c)
    return GOAL_METRICS.get(g[0]) if g else None


def flag_callouts(calls: list[dict], violations: list[dict], seed: str) -> list[dict]:
    """calls: callout_responses() rows with their coaching event's id, code, data, message;
    violations: [{t0, metric, title}] of the flight's breaches -> the callouts to rate, each
    with its reasons and how it was picked."""
    calls = sorted(calls, key=lambda c: (c["t"], c["id"]))
    ts = [c["t"] for c in calls]
    picked = []
    for c in calls:
        reasons, follow = [], None
        if c.get("reaction_s") is None and not c.get("helped"):
            reasons.append("ignored")
        about = _callout_metric(c)
        for v in violations:
            if v.get("t0") is not None and 0 < v["t0"] - c["t"] <= LATE_S and (about is None or v.get("metric") in about):
                follow = v.get("title")
                reasons.append("late")
                break
        if any(sum(1 for t in ts if s <= t <= s + BURST_S) >= BURST_N for s in ts if s <= c["t"] <= s + BURST_S):
            reasons.append("burst")
        if (c.get("voice") or {}).get("status") in ("cut", "not_said"):
            reasons.append("cut")
        picked.append((c, reasons, follow))
    flagged = [(c, rs, f) for c, rs, f in picked if rs]
    rest = [(c, rs, f) for c, rs, f in picked if not rs]
    if len(calls) <= ALL_CALLOUTS_UP_TO:
        extra = [(c, ["few"], f) for c, _, f in rest]
    else:
        rng = random.Random(f"signoff:{seed}")
        extra = [(c, ["random"], f) for c, _, f in rng.sample(sorted(rest, key=lambda x: x[0]["id"]),
                                                                min(RANDOM_CALLOUTS, len(rest)))]
    out = []
    for c, reasons, follow in flagged + extra:
        out.append({
            "key": f"callout:{c['id']}", "kind": "callout", "coaching_event_id": c["id"], "t": c["t"],
            "reason": ",".join(reasons), "picked_by": "random" if reasons in (["random"], ["few"]) else "rule",
            "context": {"code": c.get("code"), "label": callout_label(c.get("code") or ""), "message": c.get("message"),
                        "phase": c.get("phase"), "reaction_s": c.get("reaction_s"), "helped": c.get("helped"),
                        "breach_followed": follow, "voice": c.get("voice")},
        })
    return out


def pick_items(results: list[dict], rules_by_id: dict, strictness: str | None, calls: list[dict],
               summary: dict | None, data: dict, seed: str) -> list[dict]:
    """results: the evaluation's rule_results rows (id, rule_id, title, verdict, severity, metric,
    requirement, summary, metrics, violations); rules_by_id: the evaluation's rule snapshot by id
    (and by ("title", title)); calls: callout_responses() rows + id/code/data/message;
    summary: the latest flight_summaries row (id, rating, unsupported_numbers) or None;
    data: {has_eye, eye_coverage, clock_measured} -> checklist items (unsorted)."""
    items = []
    for r in results:
        if to_assess(r):
            items.append({"key": f"assess:{r['id']}", "kind": "rule_assess", "rule_result_id": r["id"], "t": None,
                          "reason": r.get("verdict"), "picked_by": "rule",
                          "context": {"title": r.get("title"), "requirement": r.get("requirement"),
                                      "summary": r.get("summary"), "severity": r.get("severity"),
                                      "not_tested": (r.get("metrics") or {}).get("not_tested")}})
    items += _breach_items(results, rules_by_id, TOL_MULT.get(strictness or "", 1.0))
    viol = [{"t0": _num(v.get("t0")), "metric": r.get("metric"), "title": r.get("title")}
            for r in results if r.get("verdict") == "fail" for v in (r.get("violations") or [])]
    items += flag_callouts(calls, viol, seed)
    if summary is not None:
        unsupported = list(summary.get("unsupported_numbers") or [])
        if unsupported or not summary.get("rating"):
            items.append({"key": f"debrief:{summary['id']}", "kind": "debrief", "summary_id": summary["id"], "t": None,
                          "reason": "unsupported_numbers" if unsupported else "unrated", "picked_by": "rule",
                          "context": {"unsupported_numbers": unsupported, "rating": summary.get("rating")}})
    if not data.get("has_eye"):
        reasons = [("no_eye_data", "No eye-tracking data in this flight: the scan figures and gaze findings are missing.")]
    else:
        reasons = []
        cov = data.get("eye_coverage")
        if cov is not None and cov < EYE_COVERAGE_MIN:
            reasons.append(("low_eye_coverage", f"The eye tracker covered {cov:.0%} of the flight: the scan figures may be off."))
        if not data.get("clock_measured"):
            reasons.append(("eye_clock_unmeasured", "The eye tracker's clock wasn't measured: gaze may be shifted "
                            "against the flight data."))
    for reason, text in reasons:
        items.append({"key": f"data:{reason}", "kind": "data", "t": None, "reason": reason, "picked_by": "rule",
                      "context": {"text": text, "eye_coverage": data.get("eye_coverage")}})
    for it in items:
        it["priority"] = _GROUP[it["kind"]]
    return items


def sort_key(it: dict) -> tuple:
    """Focus goals, data warnings, rules to assess, the flight's moments in time order, the debrief."""
    return (_GROUP.get(it["kind"], 9), it.get("t") if it.get("t") is not None else 0.0,
            (it.get("context") or {}).get("title") or "", it.get("id") or 0)


# ---------------------------------------------------------------- database
_FLIGHT = ("ts, airspeed_kt, altitude_ft, vertical_speed_fpm, bank_deg, pitch_deg, throttle_pct, "
           "elevator_position, rudder_position")
_FLIGHT_MAVIS = ", phase, aileron_position, flaps_deg, on_ground"


def _j(v):
    return json.loads(v) if isinstance(v, str) else v


async def latest_evaluation(conn, session_id) -> dict | None:
    row = await conn.fetchrow("select id, strictness, rules, t_first, t_last from flight_evaluations "
                              "where session_id=$1 order by created_at desc limit 1", session_id)
    return dict(row) if row else None


async def _callouts(conn, session_id) -> list[dict]:
    calls = [dict(c) | {"data": _j(c["data"])} for c in await conn.fetch(
        "select id, ts, code, severity, who, phase, message, data from coaching_events "
        "where session_id=$1 and code is not null order by ts", session_id)]
    if not calls:
        return []
    try:
        rows = await conn.fetch(f"select {_FLIGHT}{_FLIGHT_MAVIS} from flight_data where session_id=$1 order by ts",
                                session_id)
    except Exception:          # CSV-only setup without MAVIS's columns
        rows = await conn.fetch(f"select {_FLIGHT} from flight_data where session_id=$1 order by ts", session_id)
    fl = [dict(r) for r in rows]
    for r in fl:
        r["_t"] = _t(r["ts"])
    clips = await clips_for(conn, session_id)
    out = []
    for c in calls:         # one at a time, so each answer keeps its coaching event's id
        v = voice_of(clips, _t(c["ts"]))
        # heard later than MAVIS decided to say it (queue, synthesis, the tablet): time it from then
        res = callout_responses(fl, [c | {"ts": v["heard_t"]} if v and v.get("heard_t") else c])
        if res:
            out.append(res[0] | {"id": c["id"], "code": c["code"], "data": c["data"], "message": c["message"],
                                 "voice": v})
    return out


def voice_of(clips: list[dict], line_t: float) -> dict | None:
    """How a transcript line was actually said (app/voice.py clip_view rows): when it was first
    heard (and on which devices), whether it was cut off, after how long and by what. None when
    the flight has no voice clips (recorded before they were kept, or text only)."""
    mine = [c for c in clips if c.get("line_t") is not None and abs(c["line_t"] - line_t) < 0.01
            and c.get("status") != "text_only"]
    if not mine:
        return None
    heard = [c for c in mine if c["status"] != "not_said" and c.get("t") is not None]
    first = heard[0] if heard else None
    cut = next((c for c in mine if c["status"] in ("cut", "not_said")), None)
    status = "not_said" if not heard else ("cut" if cut else "said")
    by = cut.get("cut_by") if cut else None
    return {"heard_t": first["t"] if first else None, "devices": first.get("heard") if first else {},
            "status": status, "played_s": round(sum(c["played_s"] for c in mine), 1),
            "dur_s": round(sum(c["dur_s"] or 0 for c in mine), 1),
            "cut_by": by, "cut_by_label": CUT_BY.get(by) or (callout_label(by) if by else None)}


async def _data_quality(conn, session_id, ev: dict) -> dict:
    t0, t1 = ev.get("t_first"), ev.get("t_last")
    has_eye = bool(await conn.fetchval("select exists (select 1 from eye_tracking_data where session_id=$1)", session_id))
    cov = None
    if has_eye and t0 and t1 and (t1 - t0).total_seconds() > 0:
        secs = await conn.fetchval(
            "select count(distinct floor(extract(epoch from ts))) from eye_tracking_data "
            "where session_id=$1 and ts between $2 and $3", session_id, t0, t1)
        cov = round(min(1.0, (secs or 0) / max(1.0, (t1 - t0).total_seconds())), 2)
    try:
        clock = await conn.fetchval("select eye_clock_checked_at is not null from sessions where id=$1", session_id)
    except Exception:          # eye_clock columns not added
        clock = None
    return {"has_eye": has_eye, "eye_coverage": cov, "clock_measured": bool(clock)}


async def _latest_summary(conn, session_id) -> dict | None:
    try:
        row = await conn.fetchrow("select id, rating, unsupported_numbers from flight_summaries where session_id=$1 "
                                  "order by created_at desc, id desc limit 1", session_id)
    except Exception:          # debrief table not created
        return None
    return dict(row) if row else None


async def _insert(conn, session_id, evaluation_id, items: list[dict]) -> list[int]:
    """Insert the items not there yet (by key); returns the new ids."""
    new = []
    for it in items:
        iid = await conn.fetchval(
            "insert into review_items (session_id, evaluation_id, item_key, kind, rule_result_id, violation_idx, "
            "coaching_event_id, summary_id, t, reason, required, priority, picked_by, context) "
            "values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$14,$11,$12,$13) "
            "on conflict (evaluation_id, item_key) do nothing returning id",
            session_id, evaluation_id, it["key"], it["kind"], it.get("rule_result_id"), it.get("violation_idx"),
            it.get("coaching_event_id"), it.get("summary_id"), it.get("t"), it["reason"], it["priority"],
            it["picked_by"], json.dumps(it.get("context") or {}), it.get("required", True))
        if iid is not None:
            new.append(iid)
    return new


async def ensure_items(conn, session_id) -> dict | None:
    """Make the checklist for the flight's latest rule check, once; later calls only add a
    debrief written since. A new rule check (re-run) gets its own checklist, with the answers
    to the same moments carried over. -> the evaluation, or None if never checked."""
    ev = await latest_evaluation(conn, session_id)
    if ev is None:
        return None
    have = await conn.fetchval("select count(*) from review_items where evaluation_id=$1", ev["id"])
    summary = await _latest_summary(conn, session_id)
    await _focus_items(conn, session_id, ev["id"])     # every time: a goal's result follows overrides
    if have:
        if summary is not None:        # the debrief is often written after the flight was first opened
            await _insert(conn, session_id, ev["id"],
                          [it for it in pick_items([], {}, None, [], summary, {"has_eye": True, "clock_measured": True},
                                                   str(session_id)) if it["kind"] == "debrief"])
        return ev
    results = [dict(r) | {"metrics": _j(r["metrics"]) or {}, "violations": _j(r["violations"]) or []}
               for r in await conn.fetch(
                   "select id, rule_id, title, kind, severity, metric, requirement, verdict, summary, metrics, violations "
                   "from rule_results where evaluation_id=$1 order by sort_order, id", ev["id"])]
    rules_by_id: dict[Any, dict] = {}
    for r in _j(ev["rules"]) or []:
        if r.get("id") is not None:
            rules_by_id[r["id"]] = r
        rules_by_id[("title", r.get("title"))] = r
    items = pick_items(results, rules_by_id, ev.get("strictness"), await _callouts(conn, session_id), summary,
                       await _data_quality(conn, session_id, ev), str(session_id))
    async with conn.transaction():
        await _insert(conn, session_id, ev["id"], items)
        await _carry_over(conn, session_id, ev["id"])
    return ev


async def _focus_items(conn, session_id, evaluation_id) -> None:
    """The trainee's focus goals for this flight, first on the checklist (step 4): added when
    missing, and their result brought up to date (it follows the rules' final verdicts)."""
    try:
        goals = await focus.for_flight(conn, session_id)
    except Exception:          # focus tables not created yet
        return
    for g in goals:
        if g["rule_title"] and g["outcome"] == "came_back":
            reason = "came_back"
        elif g["rule_title"]:
            reason = "rule"
        elif g["status"] == "open" or g["outcome"] in ("still_working", "achieved"):
            reason = "typed"
        else:
            continue
        ctx = {"goal_id": g["id"], "title": g["text"], "text": g["text"], "rule_title": g["rule_title"],
               "outcome": g["outcome"], "breaches": g["breaches"], "streak": g["streak"], "needed": g["needed"],
               "done_at": g["done_at"], "set_at": g["set_at"]}
        it = {"key": f"focus:{g['id']}", "kind": "focus", "t": None, "reason": reason, "picked_by": "rule",
              "priority": _GROUP["focus"], "required": reason != "rule", "context": ctx}
        if not await _insert(conn, session_id, evaluation_id, [it]):
            await conn.execute("update review_items set context=$3 where evaluation_id=$1 and item_key=$2",
                               evaluation_id, it["key"], json.dumps(ctx))


async def _carry_over(conn, session_id, evaluation_id) -> None:
    """A re-check made a new checklist: copy the answers given to the same moments in the
    previous one (same rule and breach start, same callout, debrief or data warning)."""
    prev = await conn.fetchval(
        "select evaluation_id from review_items where session_id=$1 and evaluation_id<>$2 "
        "order by created_at desc limit 1", session_id, evaluation_id)
    if prev is None:
        return
    def ident(r):
        c = _j(r["context"]) or {}
        if r["kind"] in ("rule_assess", "breach"):
            return (r["kind"], c.get("title"), r["reason"] if r["kind"] == "rule_assess" else None)
        return (r["kind"], r["coaching_event_id"], r["summary_id"], r["reason"] if r["kind"] == "data" else None)
    old = await conn.fetch(
        "select i.id, i.kind, i.t, i.reason, i.context, i.coaching_event_id, i.summary_id, a.user_id, a.action, "
        "a.value, a.reason as why, a.note from review_items i join lateral (select * from review_actions "
        "where item_id=i.id order by at desc, id desc limit 1) a on true where i.evaluation_id=$1", prev)
    new = await conn.fetch("select id, kind, t, reason, context, coaching_event_id, summary_id from review_items "
                           "where evaluation_id=$1", evaluation_id)
    for n in new:
        for o in old:
            if ident(o) != ident(n):
                continue
            if n["kind"] == "breach" and (o["t"] is None or n["t"] is None or abs(o["t"] - n["t"]) > CARRY_T_S):
                continue
            await conn.execute(
                "insert into review_actions (item_id, user_id, action, value, reason, note) values ($1,$2,$3,$4,$5,$6)",
                n["id"], o["user_id"], o["action"], o["value"], o["why"],
                ((o["note"] + " · ") if o["note"] else "") + "carried over from the earlier rule check")
            break


async def list_items(conn, evaluation_id) -> list[dict]:
    rows = await conn.fetch(
        "select i.*, a.value as answer, a.reason as answer_reason, a.note as answer_note, a.at as answered_at, "
        "a.action as answer_action from review_items i left join lateral (select * from review_actions "
        "where item_id=i.id order by at desc, id desc limit 1) a on true where i.evaluation_id=$1", evaluation_id)
    out = []
    for r in rows:
        d = dict(r)
        d["context"] = _j(d["context"]) or {}
        d["session_id"] = str(d["session_id"])
        d["evaluation_id"] = str(d["evaluation_id"]) if d["evaluation_id"] else None
        for k in ("created_at", "answered_at"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        d["answers"] = list(answers_for(d["kind"], d["reason"]))
        out.append(d)
    out.sort(key=sort_key)
    return out


async def unanswered(conn, session_id) -> int:
    """Required checklist items still without an answer (makes the checklist first)."""
    ev = await ensure_items(conn, session_id)
    if ev is None:
        return 0
    return await conn.fetchval(
        "select count(*) from review_items i where i.evaluation_id=$1 and i.required "
        "and not exists (select 1 from review_actions a where a.item_id=i.id)", ev["id"])


def action_of(kind: str, value: str) -> str:
    if value == "unsure":
        return "unsure"
    return {"rule_assess": "verdict", "breach": "agree" if value == "agree" else "override",
            "callout": "rate", "debrief": "rate", "data": "noted", "focus": "focus"}.get(kind, "answer")


# ---------------------------------------------------------------- what was seen (step 3)
def merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Overlapping or touching stretches -> one."""
    out: list[list[float]] = []
    for a, b in sorted((a, b) for a, b in intervals if b > a):
        if out and a <= out[-1][1] + 0.05:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def share_seen(intervals: list[tuple[float, float]], t0: float | None, t1: float | None) -> float | None:
    """Share of the flight [t0, t1] covered by the stretches shown (0..1)."""
    if t0 is None or t1 is None or t1 <= t0:
        return None
    seen = sum(min(b, t1) - max(a, t0) for a, b in merge(intervals) if b > t0 and a < t1)
    return round(min(1.0, seen / (t1 - t0)), 3)


async def flight_span(conn, session_id) -> tuple[float | None, float | None]:
    ev = await conn.fetchrow("select t_first, t_last from flight_evaluations where session_id=$1 "
                             "order by created_at desc limit 1", session_id)
    if ev and ev["t_first"] and ev["t_last"]:
        return ev["t_first"].timestamp(), ev["t_last"].timestamp()
    r = await conn.fetchrow("select min(ts) as a, max(ts) as b from flight_data where session_id=$1", session_id)
    return (r["a"].timestamp(), r["b"].timestamp()) if r and r["a"] else (None, None)


async def seen_by(conn, session_id, user_id) -> tuple[list[tuple[float, float]], float | None]:
    """The stretches this user has been shown, merged, and the share of the flight they cover."""
    rows = await conn.fetch("select t0, t1 from review_views where session_id=$1 and user_id=$2", session_id, user_id)
    iv = merge([(r["t0"], r["t1"]) for r in rows])
    return iv, share_seen(iv, *(await flight_span(conn, session_id)))
