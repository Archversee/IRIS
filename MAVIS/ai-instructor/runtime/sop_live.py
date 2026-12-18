"""SOP / handbook rules checked live during a flight.

The SOP for the aircraft actually being flown is resolved at every lesson
start (sop/runtime.py) and its rules run through the same evaluator IRIS's
Review re-runs post-flight (sop/evaluate.py), so the two never disagree.
The tick loop calls rt._check_rules_live(tel) once per tick."""
from __future__ import annotations
import asyncio
import logging
import sys
import time
import uuid
from pathlib import Path

from core.events import CoachEvent

log = logging.getLogger("main")     # same logger name as before the move: log lines unchanged


def _flightfeatures():
    """The shared ML feature code (repo's ml/flightfeatures, also used by IRIS after the flight),
    or None when MAVIS runs without the rest of the repo beside it."""
    root = Path(__file__).resolve().parents[3] / "ml"
    if not (root / "flightfeatures" / "__init__.py").is_file():
        return None
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import flightfeatures
    return flightfeatures


def build_sop_live(rt):
    """Sets up the SOP runtime and the live rule checks (at startup, in the
    same order as before) and publishes their actions on rt."""
    # SOP for the aircraft actually being flown (sop/runtime.py): resolved at
    # every lesson start from the sim's aircraft; rules kept in sop_rt.active.
    try:
        from sop.runtime import SopRuntime
        sop_rt = SopRuntime(rt.cfg, rt.cfg["aircraft_profile"])
    except ImportError as e:
        log.info("SOP rules disabled (%s)", e)
        sop_rt = None
    rt.state["sop"] = None

    def _publish_aircraft(ident: dict | None) -> None:
        """The aircraft loaded in the sim (MSFS TITLE, e.g. "Cessna Skyhawk G1000
        Asobo"), else the configured profile's name -- IRIS stores it on the
        session and the leaderboard entry."""
        ident = ident or {}
        rt.state["sim_aircraft"] = (ident.get("title") or ident.get("atc_model")
                                    or rt.aircraft.get("name") or None)

    async def _load_sop():
        if sop_rt is None:
            _publish_aircraft(None)
            rt.state["sop_live"] = _rules_off("SOP rules are disabled in MAVIS (see the startup log).")
            return
        ident = None
        if hasattr(rt.sim, "aircraft_ident"):
            try:
                ident = await rt.loop.run_in_executor(None, rt.sim.aircraft_ident)
            except Exception as e:
                log.info("aircraft ident failed: %s", e)
        _publish_aircraft(ident)
        # the lesson actually selected says which kind of rules it uses (normal / emergency / instrument)
        rt.state["sop"] = await sop_rt.load(ident, (rt.lesson or {}).get("rules_lesson_type"))
        log.info("SOP for this flight: %s", rt.state["sop"])
        try:
            await _start_rule_checks()
        except Exception as e:          # runs as a background task: never fail silently
            log.exception("starting live rule checks failed")
            live_rules["ev"] = None
            rt.state["sop_live"] = _rules_off(f"Rule checks failed to start: {e}")

    # SOP / handbook rules checked live (sop/evaluate.py) -- the same engine
    # IRIS's Review re-runs post-flight, so the two never disagree. Cautions
    # and advisories are shown; a broken WARNING rule is also spoken
    # (not in exam mode, at most once per rule every RULE_REPEAT_S).
    RULE_REPEAT_S = 30.0
    # ...and at most one rule (any rule) every RULE_GAP_S: with many broken at
    # once, the rest wait their turn (one fixed meanwhile is never said), so
    # MAVIS's lesson instructions still get through. All are shown and scored.
    RULE_GAP_S = 15.0
    # eye samples reach IRIS's database in batches: wait this long after the flight before reading them
    EYE_FLUSH_WAIT_S = 3.0
    live_rules: dict = {"ev": None, "ctx": None, "spoken": {}, "phases": [], "waiting": {}, "last_any": 0.0,
                        "shadow": None}
    rt.state["sop_live"] = None
    try:
        from sop.evaluate import RuleEvaluator, sample_from_telemetry, summarize
        from sop.results import ResultStore, aircraft_note, snapshot
        from sop.lesson_plans import LessonPlans
        rule_results = ResultStore(sop_rt.store, rt.cfg) if sop_rt is not None else None
        lesson_plans = LessonPlans(sop_rt.store) if sop_rt is not None else None
    except ImportError as e:
        log.info("live rule checks disabled (%s)", e)
        rule_results = None

    def _rules_disabled() -> dict:
        """Switched off on purpose for this lesson (SOP Rules > Rules per lesson): the live views show nothing."""
        log.info("rule checks switched off for lesson %s (SOP Rules > Rules per lesson)", rt.lesson_id)
        return {"status": "disabled", "reason": "Rule checks are switched off for this lesson.",
                "n_rules": 0, "active": [], "recent": [], "n_findings": 0, "summary": None}

    def _rules_off(reason: str) -> dict:
        """state["sop_live"] when nothing is being checked: the live views say why."""
        log.warning("live rule checks off: %s", reason)
        return {"status": "off", "reason": reason, "n_rules": 0, "active": [], "recent": [],
                "n_findings": 0, "summary": None}

    def _why_no_rules() -> str:
        sop = rt.state.get("sop") or {}
        st, plane = sop.get("status"), sop.get("aircraft_name") or sop.get("aircraft_id") or "this aircraft"
        if st == "unavailable":
            return f"Rules database unavailable: {sop.get('error') or 'Postgres not reachable'}"
        if st == "no_profile":
            return (f"Aircraft not recognised ({sop.get('detected') or 'nothing reported'}) and no training "
                    "handbook rule set is active.")
        lt = sop.get("lesson_type") or "normal"
        if st == "none":
            return (f"No active rule set for {plane} and no active training handbook. "
                    "Activate one on the SOP Rules page.")
        return (f"The active rule sets have no enabled rules for {lt} lessons "
                f"({sop.get('n_unresolved') or 0} left out for a missing aircraft speed).")

    def _start_shadow(rules: list, strictness: str):
        """The early-warning predictor, SILENT: it runs on the same feature code IRIS replays after
        the flight (ml/flightfeatures) and only counts what it would have said -- nothing is spoken,
        shown or stored here. IRIS's Progress page reports how it did (docs/ML_DATA_FORMAT.md)."""
        try:
            ff = _flightfeatures()
            if ff is None:
                return None
            return {"ff": ff, "fs": ff.FeatureStream(rules, strictness=strictness), "model": ff.TimeToLimit(),
                    "wt": ff.WarningTracker(), "info": {"model": ff.TimeToLimit.version, "would_warn": 0}}
        except Exception as e:          # never let it stop the real rule checks
            log.warning("silent early-warning predictor not started: %s", e)
            return None

    def _shadow_step(tel, phase) -> None:
        sh = live_rules.get("shadow")
        if sh is None:
            return
        try:
            for row in sh["fs"].step(sh["ff"].sample_from_telemetry(tel.as_dict(), phase)):
                if sh["wt"].feed(row, sh["model"].predict(row)):
                    sh["info"]["would_warn"] += 1
        except Exception as e:          # a bug in it must not touch the flight: switch it off
            log.warning("silent early-warning predictor stopped: %s", e)
            live_rules["shadow"] = None

    async def _start_rule_checks():
        live_rules.update(ev=None, ctx=None, spoken={}, phases=[], waiting={}, last_any=0.0, shadow=None)
        rt.state["sop_live"] = None
        if rule_results is None:
            rt.state["sop_live"] = _rules_off("Rule checks are disabled in MAVIS (needs asyncpg; see the startup log).")
            return
        act = sop_rt.active if sop_rt is not None else None
        if not act or not act.get("rules"):
            rt.state["sop_live"] = _rules_off(_why_no_rules())
            return
        rules, plan = act["rules"], None
        # A curriculum lesson checks only the rules on its own list (SOP Rules > Rules per lesson),
        # or none if its checks are switched off. Free Flight is always checked against every rule.
        if not rt.session.get("free_flight") and lesson_plans is not None:
            try:
                rules, plan = await lesson_plans.rules_for_flight(rt.lesson_id, rules)
            except Exception as e:      # DB hiccup: say so rather than silently check everything
                rt.state["sop_live"] = _rules_off(f"Couldn't read this lesson's rule list: {e}")
                return
            if rules is None:
                rt.state["sop_live"] = _rules_disabled()
                return
            if not rules:
                rt.state["sop_live"] = _rules_off("No rules are on this lesson's list (SOP Rules > Rules per lesson).")
                return
        strictness, why = await rule_results.strictness_for(
            rt.session.get("name"), rt.session.get("mode"), rt.session.get("strictness"))
        live_rules["ctx"] = {
            "aircraft_profile": (rt.state.get("sop") or {}).get("aircraft_id"), "lesson_id": rt.lesson_id,
            "lesson_type": (rt.state.get("sop") or {}).get("lesson_type"),
            "elevation_ft": (rt.lesson.get("airport") or {}).get("elevation_ft"),
            "rule_set_ids": [x["rule_set_id"] for x in act.get("layers") or []], "rules": snapshot(rules),
            "aircraft_note": aircraft_note(rt.state.get("sop")), "strictness": strictness, "why": why}
        live_rules["ev"] = RuleEvaluator(rules, strictness)
        live_rules["shadow"] = _start_shadow(rules, strictness)
        rt.state["sop_live"] = {"status": "checking", "strictness": strictness, "strictness_why": why,
                             "aircraft_note": live_rules["ctx"]["aircraft_note"],
                             "n_rules": len(rules), "lesson_plan": plan,
                             "active": [], "recent": [], "n_findings": 0, "summary": None}
        log.info("checking %d rule(s) live, %s (%s)%s", len(rules), strictness, why,
                 f"; lesson list: {plan['n_left_off']} rule(s) left off" if plan else "")

    def _check_rules_live(tel) -> None:
        ev = live_rules["ev"]
        sl = rt.state.get("sop_live")
        if ev is None or sl is None:
            return
        sample = sample_from_telemetry(tel.as_dict(), rt._flight_phase())
        # phase changes over time, for the eye-tracking rules judged after the flight (sop/gaze.py)
        ph = live_rules["phases"]
        if not ph or ph[-1][1] != sample["phase"]:
            ph.append((sample["t"], sample["phase"]))
        live_rules["last_t"] = sample["t"]
        found = ev.step(sample)
        _shadow_step(tel, sample["phase"])
        sl["active"] = ev.active()
        pol = rt.session.get("policy") or {}
        now = time.time()
        waiting = live_rules["waiting"]
        for f in found or []:
            sl["n_findings"] += 1
            sl["recent"] = ([f] + sl["recent"])[:8]
            if f["severity"] != "warning" or pol.get("coaching") == "silent":
                continue
            if now - live_rules["spoken"].get(f["rule_id"], 0.0) < RULE_REPEAT_S:
                continue
            waiting.setdefault(f["rule_id"], f)          # first broken, first said
        if not waiting or now - live_rules["last_any"] < RULE_GAP_S:
            return
        broken = {a["rule_id"] for a in sl["active"]}
        for rid in [r for r in waiting if r not in broken]:
            del waiting[rid]                             # fixed while it waited: nothing to say
        if not waiting:
            return
        rid = next(iter(waiting))
        f = waiting.pop(rid)
        live_rules["spoken"][rid] = live_rules["last_any"] = now
        rt.coach.submit(CoachEvent("SOP_RULE", severity="safety", data={**f, "phase": rt._flight_phase()}))
        if live_rules.get("shadow") is not None:          # the predictor knows MAVIS spoke about it
            live_rules["shadow"]["fs"].add_callout(sample["t"], "SOP_RULE", f.get("metric"))

    async def _finish_rule_checks() -> None:
        """End of a run: the live results go to the state (scorecard view) and,
        for an IRIS session, into flight_evaluations (Review re-checks from
        flight_data whenever asked)."""
        ev, ctx = live_rules["ev"], live_rules["ctx"]
        live_rules["ev"] = None
        sh, live_rules["shadow"] = live_rules.get("shadow"), None
        if sh is not None:
            log.info("silent early-warning predictor (%s): would have warned %d time(s) -- not spoken",
                     sh["info"]["model"], sh["info"]["would_warn"])
        if ev is None or ctx is None:
            return
        res = ev.results()
        sid = rt.session.get("session_id")
        res = await _judge_gaze(res, ctx, sid, ev)
        if rt.state.get("sop_live") is not None:
            rt.state["sop_live"].update(active=[], summary=summarize(res))
        if not sid or rule_results is None:
            return
        try:
            await rule_results.save(uuid.UUID(sid), source="live", strictness=ctx["strictness"], why=ctx["why"],
                                    context=ctx, results=res, n_samples=ev.n_samples,
                                    t_first=ev.t_first, t_last=ev.t_last)
        except Exception as e:      # IRIS not running (no sessions row) / DB down: live view still has it
            log.warning("couldn't store this flight's rule checks: %s", e)

    async def _judge_gaze(res: list, ctx: dict, sid: str | None, ev) -> list:
        """Eye-tracking rules can't be judged tick by tick (the eye samples go to
        IRIS, not MAVIS): once the flight is over, read them back with the AOI
        zones and judge each gaze rule over its phases (sop/gaze.py)."""
        rules = [r for r in ctx.get("rules") or [] if r.get("kind") == "gaze"]
        if not rules or not sid or sop_rt is None or ev.t_first is None:
            return res
        try:
            from sop.evaluate import STRICTNESS
            from sop.gaze import judge_all, load_eye, phase_spans
            await asyncio.sleep(EYE_FLUSH_WAIT_S)
            async with sop_rt.store.acquire() as c:
                eye, zones = await load_eye(c, uuid.UUID(sid), ev.t_first, ev.t_last)
            spans = phase_spans(list(live_rules["phases"]) + [(live_rules.get("last_t") or ev.t_last, None)])
            gaze = judge_all(rules, spans, eye, zones, float(STRICTNESS[ctx["strictness"]]["tol_mult"]))
            log.info("eye-tracking rules judged from %d eye sample(s): %s", len(eye),
                     ", ".join(f"{g['title']}={g['verdict']}" for g in gaze.values()))
            return [gaze.get(x["rule_id"], x) for x in res]
        except Exception as e:      # DB down / no eye table: they stay "not checked"
            log.warning("couldn't judge the eye-tracking rules: %s", e)
            return res

    rt._check_rules_live = _check_rules_live
    rt._finish_rule_checks = _finish_rule_checks
    rt._load_sop = _load_sop
    rt.live_rules = live_rules
