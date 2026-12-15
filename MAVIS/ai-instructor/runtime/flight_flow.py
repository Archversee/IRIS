"""How a flight is run around the trainee: briefing, sim clock / night, MSFS
connect + runway orientation, aircraft freeze and control lock, the airborne
start, and the familiarization demonstration (MAVIS flies each step once while
it explains, then hands over).

Every long-running step re-checks rt.run_gen so a Restart / Fly again
mid-sequence makes it stand down."""
from __future__ import annotations
import asyncio
import logging
import math
import time

from adapters.sim_base import Telemetry
from coach import phrases
from core.demo import DEMO_LONG_STEPS, NO_DEMO, DemoPilot
from core.events import CoachEvent
from core.familiarization import (STEP_TITLES, UPSET_HIGH, UPSET_STEPS, is_familiarization,
                                  runway_start, start_position)
from core.reference_profiles import ReferenceRegistry
from runtime.bootstrap import lesson_state, make_engine, make_scorer

log = logging.getLogger("main")     # same logger name as before the move: log lines unchanged


def build_flight_flow(rt):
    """Defines the flight-sequence helpers and publishes the ones the
    session actions and the tick loop call on rt."""
    def _lesson_text(block: dict | None) -> str:
        """Lesson-authored line in the session's jargon ({layman, pilot} variants)."""
        if not block:
            return ""
        return block.get(rt.session.get("jargon", "layman")) or block.get("layman") or ""

    def _rolling() -> bool:
        """The trainee has started the take-off (or is already flying)."""
        tel = rt.state.get("tel") or {}
        if not tel:
            return False
        if not tel.get("on_ground", True):
            return True
        # actually moving -- not just the throttle forward (parking brake on)
        gs = tel.get("gs")
        return (gs if gs is not None else tel.get("ias", 0.0)) > 8

    async def _brief(text: str) -> bool:
        """Speak one briefing line; False (and the line cut off) as soon as
        the trainee starts the take-off -- the lesson then starts at once."""
        if not text:
            return True
        line = asyncio.create_task(rt.coach.say(text))
        while not line.done():
            if _rolling():
                line.cancel()                  # waiting to speak, or speaking: either way, not any more
                rt.stop_speech()
                try:
                    await line
                except asyncio.CancelledError:
                    pass
                log.info("briefing cut short: the take-off has started")
                return False
            await asyncio.sleep(0.2)
        return True

    def _turn_by_turn() -> bool:
        return (rt.session.get("policy") or {}).get("coaching") == "turn_by_turn"

    def _intro_line() -> str:
        """Which lesson this is and the task, for the modes without a briefing."""
        return f"{rt.lesson.get('name', '')}. {rt.lesson.get('task_line', '')}".strip()

    def _briefing_texts() -> list[str]:
        """What the briefing will say, in order (also made ahead by rt.prewarm_speech)."""
        if not _turn_by_turn():
            return [_intro_line()]
        own = _lesson_text(rt.lesson.get("briefing"))
        if is_familiarization(rt.lesson):
            alt = (rt.lesson.get("airborne_start") or {}).get("alt_msl_ft", 0)
            return [own.replace("{alt}", f"{alt:,}")]
        if rt.session.get("reference_recording"):
            out = [phrases.render("BRIEFING_1_REF", {})]
        else:
            # no briefing of its own (Your First Circuit): name the lesson first
            out = [own] if own else [f"{rt.lesson.get('name', '')}.", phrases.render("BRIEFING_1", {})]
        if not rt.lesson.get("segment"):        # whole-circuit wording; Take-off/Landing have their own
            out.append(phrases.render("BRIEFING_2", {}))
        return [t for t in out if t]

    async def _briefing_lines():
        gen = rt.run_gen["n"]
        texts = _briefing_texts()
        if is_familiarization(rt.lesson):
            for t in texts:
                await rt.coach.say(t)
                if gen != rt.run_gen["n"]:
                    return
            rt.engine.start_flying()
            return
        # ground starts: if the trainee rolls during the briefing, the rest of
        # it is skipped and the lesson picks up where the aircraft is
        # (not the mock: its autopilot starts rolling straight away)
        brief = (rt.coach.say if rt.lesson.get("airborne_start") or rt.cfg["sim"]["adapter"] == "mock"
                 else _brief)
        for t in texts:
            done = await brief(t)
            if gen != rt.run_gen["n"]:
                return                        # restarted: the new run has its own briefing
            if done is False:
                break
        if rt.lesson.get("airborne_start"):
            await _set_frozen(False)          # held on final through the briefing
            if gen != rt.run_gen["n"]:
                return
        rt.engine.start_flying()

    def _lesson_clock() -> tuple[int, int]:
        """Sim local time the lesson is flown at: its night_event time when the
        lesson starts at night, otherwise mid-morning."""
        night = rt.lesson.get("night_event") or {}
        if night.get("at") == "start":
            h, m = map(int, night["local_time"].split(":"))
            return h, m
        return 10, 0

    async def _apply_lesson_clock():
        h, m = _lesson_clock()
        if not await rt.loop.run_in_executor(None, rt.sim.set_local_time, h, m):
            log.error("sim rejected time change - use fallback keybind")

    async def _connect_msfs_with_retries(attempts: int = 5, delay_s: float = 2.0) -> None:
        """Only called from start() -- i.e. only when a session is actually
        about to be minted, not at process boot. Raises (propagating as a
        500 through POST /demo/start) if every attempt fails, so the
        frontend's existing error handling shows it and no session gets
        minted; pressing Start again retries the whole thing."""
        last_err = None
        for i in range(attempts):
            try:
                await rt.loop.run_in_executor(None, rt.sim.connect)
                return
            except Exception as e:
                last_err = e
                log.warning("SimConnect connect attempt %d/%d failed: %s", i + 1, attempts, e)
                if getattr(e, "no_retry", False):
                    raise                   # e.g. MSFS at its main menu: say so now
                if i < attempts - 1:
                    await asyncio.sleep(delay_s)
        raise ConnectionError(
            f"Couldn't connect to MSFS after {attempts} attempts -- make sure it's "
            f"running with a flight loaded, then press Start again. (Last error: {last_err})"
        ) from last_err

    def _orient_lesson_to_aircraft(tel) -> None:
        """Live MSFS: the lesson YAML describes one runway end (e.g. RWY 02),
        but MSFS may spawn the aircraft on the other end (RWY 20, e.g. for
        wind). Without this the planned circuit, map and every turn callout
        are mirrored 180 deg. Same idea as replay's lesson_for_sim(), decided
        from the aircraft's heading -- but only when it's actually lined up on
        the runway (on the apron the heading says nothing about the runway)."""
        rw = rt.lesson["runway"]
        th = math.radians(rw["heading_true"])
        lat0, lon0 = rw["threshold"]["lat"], rw["threshold"]["lon"]
        n = (tel.lat - lat0) * 111320.0
        e = (tel.lon - lon0) * 111320.0 * math.cos(math.radians(lat0))
        along = e * math.sin(th) + n * math.cos(th)
        cross = -e * math.cos(th) + n * math.sin(th)
        if abs(cross) > 150 or not (-300 <= along <= rw["length_m"] + 300):
            log.warning("aircraft not on runway %s at start (along %.0f m, cross %.0f m) -- "
                        "keeping lesson geometry as configured", rw.get("ident"), along, cross)
            return
        diff = abs((tel.hdg - rw["heading_true"] + 180.0) % 360.0 - 180.0)
        if diff <= 90.0:
            return
        from adapters.sim_replay import reciprocal_runway
        rt.lesson = reciprocal_runway(rt.lesson)
        total = rt.engine.detector.total_circuits          # keep configure_session's choice
        rt.engine = make_engine(rt.cfg, rt.lesson, rt.aircraft)
        rt.engine.detector.total_circuits = total
        rt.scorer = make_scorer(rt.lesson, rt.aircraft)
        rt.refs = ReferenceRegistry(rt.lesson, rt.lesson_id)
        rt.state["lesson"] = lesson_state(rt.lesson)
        rt.state.update(**rt.refs.payload_for_state())
        rt._apply_reference(rt.session.get("reference", "planned"))
        log.info("aircraft is lined up on runway %s (heading %.0f): lesson geometry reversed",
                 rt.lesson["runway"]["ident"], tel.hdg)

    def _fam_freezes() -> bool:
        """Familiarization holds the aircraft still while it explains -- not in
        silent (Exam) coaching, where nothing is explained."""
        pol = rt.session.get("policy") or {}
        return (is_familiarization(rt.lesson) and bool(rt.lesson.get("freeze_during_instructions"))
                and pol.get("coaching") != "silent")

    # freeze / control-lock calls reach the sim one at a time, in the order they
    # were made: each runs in an executor thread, and a release must never be
    # overtaken by the freeze an old run had already asked for
    hold_lock = asyncio.Lock()

    async def _set_frozen(on: bool, gen: int | None = None) -> None:
        """gen: the run asking to freeze -- ignored once a newer run has begun."""
        async with hold_lock:
            if on and gen is not None and gen != rt.run_gen["n"]:
                return
            fn = getattr(rt.sim, "set_frozen", None)
            if fn and not await rt.loop.run_in_executor(None, fn, on):
                log.warning("sim did not confirm freeze=%s", on)

    async def _release_aircraft() -> None:
        """Whatever the run before left behind -- the aircraft frozen (briefing,
        explanation, end-of-lesson hold), the controls locked (demo) -- undo it.
        Every new run starts with this, whatever kind of lesson either one is;
        bump rt.run_gen first, so the old run's tasks can't freeze it again."""
        await _lock_controls(False)
        await _set_frozen(False)

    # a lesson ended held in the air (_fam_finish) and isn't back on the runway yet
    runway_due = {"on": False}

    async def _reposition_if_due() -> None:
        """A new run took over while the last lesson was still being scored, so
        _fam_finish stood down before its last step: put the aircraft back on
        the runway now, rather than let it go in mid-air with nobody flying."""
        if runway_due["on"]:
            await _to_runway_start()

    async def _set_vacuum(on: bool) -> None:
        """Partial Panel's failed attitude and heading gauges (lesson
        `vacuum_failure`): failed at the start, restored on every way out."""
        fn = getattr(rt.sim, "set_vacuum_failed", None)
        if fn and not await rt.loop.run_in_executor(None, fn, on):
            log.warning("sim did not take vacuum failure=%s", on)

    _speakable = phrases.speakable      # to-do text as MAVIS says it

    def _demos_wanted() -> bool:
        """Fly the whole airborne lesson once as a demonstration before the
        trainee's turn? Not in Exam (silent) coaching, not when the lesson
        says `demos: false`, not on a sim that can't be flown remotely."""
        pol = rt.session.get("policy") or {}
        return (bool(rt.lesson.get("demos", True)) and pol.get("coaching") != "silent"
                and hasattr(rt.sim, "demo_control"))

    async def _fam_instruct(ev):
        """Speak one familiarization step with the aircraft frozen, then hand
        over: "You have control", unfreeze, and start the step's clock."""
        gen, eng = rt.run_gen["n"], rt.engine
        phase = ev.data.get("phase")
        try:
            await _set_frozen(True, gen)
            if gen != rt.run_gen["n"]:
                return
            if ev.data.get("teleport"):
                ev = await _teleport_step(ev, eng)
            await rt.coach.say(phrases.render("LESSON_NOTE", ev.data), phase=phase, task=True)
            if gen == rt.run_gen["n"] and rt.started.is_set():
                await rt.coach.say(phrases.render("FAM_YOU_HAVE_CONTROL", {}), phase=phase)
        finally:
            if gen == rt.run_gen["n"] and eng is rt.engine:
                await _set_frozen(False)
                eng.release()
                if hasattr(rt.sim, "comply"):     # mock student flies the step from here
                    rt.sim.comply(f"PHASE_ENTER_{phase}", ev.data)

    async def _teleport_step(ev, eng):
        """A step that starts somewhere else (`teleport:` in its step note, same
        keys as airborne_start): move there, frozen, then word the step from
        there. No flying back: the lesson just carries on from the new place."""
        a = ev.data["teleport"]
        lat, lon = start_position({**rt.lesson, "airborne_start": a})
        ok = await rt.loop.run_in_executor(None, lambda: rt.sim.set_position(
            lat, lon, a["alt_msl_ft"], a["heading_true"], a["ias_kt"], throttle_pct=a.get("throttle_pct")))
        if not ok:
            log.warning("step %s: couldn't teleport -- carrying on from here", ev.data.get("phase"))
        await asyncio.sleep(0.8)                 # let telemetry catch up
        tel = await rt.loop.run_in_executor(None, rt.sim.get_telemetry)
        return CoachEvent(ev.code, ev.severity, {**ev.data, **eng.rebase(tel)}, cooldown_s=0)

    async def _place_upset(att: dict) -> bool:
        """Frozen: teleport back to the lesson's start height and heading (each
        upset starts from the same place), then set the step's attitude. The
        attitude freeze holds it until the hand-over. Read back to confirm it took
        -- set once more if not -- and False if the sim still shows it level."""
        a = rt.lesson.get("airborne_start") or {}
        lat, lon = start_position(rt.lesson)
        ok = await rt.loop.run_in_executor(None, lambda: rt.sim.set_position(
            lat, lon, a["alt_msl_ft"], a["heading_true"], att["ias"]))
        if not ok:
            return False
        if rt.cfg["sim"]["adapter"] == "mock" or not hasattr(rt.sim, "set_attitude"):
            return True                          # nothing to set or read back
        for _ in range(2):
            await asyncio.sleep(0.3)             # after the teleport (it levels the wings)
            if not await rt.loop.run_in_executor(None, rt.sim.set_attitude,
                                                 att["pitch"], att["bank"]):
                return False
            await asyncio.sleep(0.5)             # let telemetry catch up
            now = await rt.loop.run_in_executor(None, rt.sim.get_telemetry)
            if (now.pitch * att["pitch"] > 0 and abs(now.pitch) >= abs(att["pitch"]) / 2
                    and now.bank * att["bank"] > 0 and abs(now.bank) >= abs(att["bank"]) / 2):
                return True
            log.warning("unusual attitude reads back pitch %+.0f bank %+.0f (wanted %+.0f / %+.0f)",
                        now.pitch, now.bank, att["pitch"], att["bank"])
        return False

    def _title_lc(step: str, data: dict | None = None) -> str:
        t = (data or {}).get("title") or (rt.engine.notes.get(step) or {}).get("title") or STEP_TITLES.get(step, step)
        return t[:1].lower() + t[1:]

    async def _fam_upset(ev):
        """Unusual-attitude step, with every change of control said out loud:
        frozen, say which one it is (the full explanation if the demo didn't
        show it), "I have control, look down", set the attitude, "Look up. You
        have control." -- and only then unfreeze: the step's clock (and the
        order of the controls) starts there. Then what to do, said while they
        recover. If the sim won't take the attitude, say so and move on."""
        gen, eng = rt.run_gen["n"], rt.engine
        phase = ev.data.get("phase")
        silent = (rt.session.get("policy") or {}).get("coaching") == "silent"
        placed = False
        try:
            await _set_frozen(True, gen)
            if not silent:
                line = (phrases.render("FAM_UPSET_NEXT", {"title_lc": _title_lc(phase, ev.data)})
                        if phase in rt.demo_ctl["shown"] else phrases.render("LESSON_NOTE", ev.data))
                await rt.coach.say(line, phase=phase)
            if gen != rt.run_gen["n"] or not rt.started.is_set():
                return
            await rt.coach.say(phrases.render("FAM_UPSET_LOOK_DOWN", {}), phase=phase)
            if gen != rt.run_gen["n"]:
                return
            placed = await _place_upset(eng.upset_attitude(phase))
            if gen != rt.run_gen["n"]:
                return
            if not placed:
                log.warning("unusual attitude: the sim didn't take %s -- skipping it", phase)
                eng.skip_phase(void=True)        # not the trainee's fault: no score either way
            elif gen == rt.run_gen["n"]:
                # still frozen: it only moves once they've been told it's theirs
                await rt.coach.say(phrases.render("FAM_UPSET_HANDOVER", {}), phase=phase)
        finally:
            if gen == rt.run_gen["n"] and eng is rt.engine:
                await _set_frozen(False)
                eng.release()
                if hasattr(rt.sim, "comply"):     # mock student flies the step from here
                    rt.sim.comply(f"PHASE_ENTER_{phase}", ev.data)
        if gen == rt.run_gen["n"]:
            # what's happened and what to do -- not just "recover"
            code = (("FAM_UPSET_RECOVER_HIGH" if phase in UPSET_HIGH else "FAM_UPSET_RECOVER_LOW")
                    if placed else "FAM_UPSET_NOT_SET")
            await rt.coach.say(phrases.render(code, {}), phase=phase)

    async def _ease_attitude(frm: tuple, to: tuple, secs: float = 3.0) -> None:
        """Frozen: move the attitude from (pitch, bank) to (pitch, bank)
        smoothly, so the trainee can see it happen -- in the adapter's own
        thread where it can (steady, whatever MAVIS is saying meanwhile)."""
        if hasattr(rt.sim, "ease_attitude"):
            await rt.loop.run_in_executor(None, rt.sim.ease_attitude, frm, to, secs)
            return
        n = max(1, round(secs / 0.1))
        for i in range(1, n + 1):
            f = i / n
            await rt.loop.run_in_executor(None, rt.sim.set_attitude, frm[0] + (to[0] - frm[0]) * f,
                                          frm[1] + (to[1] - frm[1]) * f)
            await asyncio.sleep(secs / n)

    async def _demo_upset(step: str, gen: int) -> bool:
        """Demonstrate one unusual attitude: frozen, put the aircraft in it,
        then do each recovery action in order as it's said -- the throttle,
        then the nose and the wings eased round on the attitude, slowly enough
        to follow. (The autopilot can't fly an upset, so the attitude is moved
        directly.) False if skipped, restarted, or the sim didn't take it."""
        def stop() -> bool:
            return rt.demo_ctl["skip"].is_set() or gen != rt.run_gen["n"]

        await rt.coach.say(phrases.render("FAM_UPSET_DEMO_SET", {"title_lc": _title_lc(step)}), phase=step)
        att = rt.engine.upset_attitude(step)
        if stop() or not await _place_upset(att):
            return False
        cur = (att["pitch"], att["bank"])
        moves = ([("FAM_UPSET_DEMO_POWER", 1.0, None), ("FAM_UPSET_DEMO_NOSE_DOWN", None, (0.0, cur[1])),
                  ("FAM_UPSET_DEMO_WINGS", None, (0.0, 0.0)), ("FAM_UPSET_DEMO_DONE_HIGH", None, None)]
                 if step in UPSET_HIGH else
                 [("FAM_UPSET_DEMO_IDLE", 0.0, None), ("FAM_UPSET_DEMO_WINGS_FIRST", None, (cur[0], 0.0)),
                  ("FAM_UPSET_DEMO_NOSE_UP", None, (0.0, 0.0)), ("FAM_UPSET_DEMO_DONE_LOW", None, None)])
        can_move = rt.cfg["sim"]["adapter"] != "mock" and hasattr(rt.sim, "set_attitude")
        for code, throttle, to in moves:
            if stop():
                return False
            speak = asyncio.create_task(rt.coach.say(phrases.render(code, {}), phase=step))
            if throttle is not None:
                await rt.loop.run_in_executor(None, rt.sim.demo_control, {"throttle": throttle})
            if to and can_move:
                await _ease_attitude(cur, to)
                cur = to
            await speak
            await asyncio.sleep(0.6)             # a beat between actions
        return not stop()

    async def _lock_controls(on: bool, gen: int | None = None) -> None:
        """Trainee's stick/pedals/throttle/trim locked out while MAVIS flies
        the demo, handed back after. gen: as in _set_frozen."""
        async with hold_lock:
            if on and gen is not None and gen != rt.run_gen["n"]:
                return
            fn = getattr(rt.sim, "lock_controls", None)
            if fn and not await rt.loop.run_in_executor(None, fn, on):
                log.warning("sim did not take lock_controls(%s): the trainee's controls "
                            "may still move the aircraft during the demo", on)

    async def _fly_demo(pilot: DemoPilot, gen: int):
        """Feed the demo pilot live telemetry and send its commands to the sim."""
        last = time.time()
        while not pilot.done and gen == rt.run_gen["n"]:
            now = time.time()
            cmd = pilot.tick(rt.state.get("tel") or {}, now - last)
            last = now
            if cmd:
                await rt.loop.run_in_executor(None, rt.sim.demo_control, cmd)
            await asyncio.sleep(0.2)

    async def _fam_opening(briefing: bool):
        """Start of an airborne lesson: the briefing (other modes: name and task), the
        whole lesson flown once as a demonstration, then the hand-over, so the
        trainee then flies every step in one go."""
        gen = rt.run_gen["n"]
        # a demo is coming: "skip the demo" (chat) works from the briefing on
        rt.demo_ctl["skip"].clear()
        rt.demo_ctl["pending"] = {"gen": gen}
        try:
            if briefing:
                alt = (rt.lesson.get("airborne_start") or {}).get("alt_msl_ft", 0)
                await rt.coach.say(_lesson_text(rt.lesson.get("briefing")).replace("{alt}", f"{alt:,}"))
            else:
                await rt.coach.say(_intro_line())
            if gen != rt.run_gen["n"]:
                return
            await _fam_demo_all(gen)
            _no_demo_pending(gen)
            if gen != rt.run_gen["n"]:
                return
            # the demo's closing line ("Your turn now, same steps.") is the
            # hand-over: no separate "You have control" after it.
            # Controls stay locked from the demo's start until then.
            await _lock_controls(False)
            if gen != rt.run_gen["n"]:
                return
            # the ground track starts here, with the trainee's own flying:
            # nothing from the demo (skipped or not) or the reset back to the start
            rt.state["track"] = [[]]
            rt.state["demo_track"] = []
            rt.demo_ctl["no_track"] = False
            if rt.demo_ctl["shown"]:
                await _set_frozen(False)
                if gen != rt.run_gen["n"]:
                    return
            rt.engine.start_flying()
        finally:
            _no_demo_pending(gen)
            rt.demo_ctl["no_track"] = False
            await _lock_controls(False)     # whatever happened: never leave them locked

    def _no_demo_pending(gen: int):
        if (rt.demo_ctl.get("pending") or {}).get("gen") == gen:   # (not a newer run's)
            rt.demo_ctl["pending"] = None

    async def _wait_back_at(lat: float, lon: float, timeout_s: float = 6.0) -> float | None:
        """After set_position: the sim can keep reporting the old position for a
        moment. Waits (up to timeout_s) for telemetry within ~100 m of lat/lon and
        returns that sample's time, or None if it never arrived."""
        end = time.time() + timeout_s
        while time.time() < end:
            tel = await rt.loop.run_in_executor(None, rt.sim.get_telemetry)
            if abs(tel.lat - lat) + abs(tel.lon - lon) < 1e-3:
                return tel.t
            await asyncio.sleep(0.2)
        log.warning("demo: the sim didn't report the aircraft back at the start in %.0f s", timeout_s)
        return None

    async def _fam_demo_all(gen: int):
        """"I have control": the sim flies every step it can (not NO_DEMO) in
        order while MAVIS explains each, then the aircraft goes back to the start, frozen.
        Skip (state.demo, /demo/skip_demo) ends it there; steps not shown in
        full are explained the usual way (held still) when the trainee gets
        to them."""
        # fresh from the sim: right after the airborne start, state["tel"] can
        # still be the parked aircraft from before it
        tel0 = (await rt.loop.run_in_executor(None, rt.sim.get_telemetry)).as_dict()
        steps = [s for s in rt.engine.detector.ORDER[1:-1]
                 if s not in NO_DEMO and (rt.engine.notes.get(s) or {}).get("demo", True)]
        if not steps or not tel0 or tel0.get("on_ground", True):
            return
        if rt.demo_ctl["skip"].is_set():
            # skipped during the briefing: no demo at all, so every step is explained
            # in full (held still) when the trainee gets to it, starting with the first
            return
        mock = rt.cfg["sim"]["adapter"] == "mock"
        base_th = tel0.get("throttle", 0.7)
        # the whole demo in about two minutes (lesson demo_max_s): each step gets
        # an equal share of the flying time, less a little for the opening and
        # closing lines
        # steps that change height need longer to show than the steady ones
        weight = {s: (3.0 if s in DEMO_LONG_STEPS else 1.0) for s in steps}
        unit = (float(rt.lesson.get("demo_max_s", 120)) - 10.0) / sum(weight.values())
        rt.state["demo"] = {"n": 0, "of": len(steps), "title": "Getting ready"}
        # the to-do list follows the demo, step by step, as it will on the
        # trainee's turn (FamiliarizationEngine.demo_tracker)
        tracker = rt.engine.demo_tracker(steps) if hasattr(rt.engine, "demo_tracker") else None
        rt.demo_ctl["todo"] = tracker
        flew = skipped = False
        try:
            await rt.coach.say(phrases.render("FAM_DEMO_START", {}))
            if rt.demo_ctl["skip"].is_set() or gen != rt.run_gen["n"]:
                return
            await _lock_controls(True, gen)     # hands off: MAVIS has control
            await _set_frozen(False)
            if gen != rt.run_gen["n"]:
                return
            flew = True
            # MAVIS flies this stretch: marked as its own event so it is never mistaken for
            # (or graded as) the trainee's flying
            rt.event_log.observe("DEMO", rt._sim_now(), kind="demo")
            rt._publish_events()
            for i, step in enumerate(steps):
                if step in UPSET_STEPS:
                    # shown for real: put in the attitude and recovered, frozen
                    rt.state["demo"] = {"n": i + 1, "of": len(steps),
                                        "title": (rt.engine.notes.get(step) or {}).get("title") or step}
                    if tracker:
                        tracker.demo_step(step, Telemetry(**dict(rt.state.get("tel") or tel0)))
                    await _set_frozen(True, gen)
                    shown = await _demo_upset(step, gen)
                    skipped = rt.demo_ctl["skip"].is_set() or gen != rt.run_gen["n"]
                    if skipped:
                        rt.stop_speech()
                        break
                    if shown:
                        rt.demo_ctl["shown"].add(step)
                    continue
                tel = dict(rt.state.get("tel") or tel0)
                data = rt.engine.preview(step, Telemetry(**tel), demo=True)
                rt.state["demo"] = {"n": i + 1, "of": len(steps),
                                 "title": data.get("title") or STEP_TITLES.get(step, step)}
                rt.state["look_at"] = {"items": data.get("look") or [], "phase": step, "seq": time.time()}
                if tracker:
                    tracker.demo_step(step, Telemetry(**tel))
                pilot = DemoPilot(step, rt.engine, tel, mock=mock, base_throttle=base_th,
                                  max_s=max(4.0, unit * weight[step]))
                speak = asyncio.create_task(rt.coach.say(phrases.render("LESSON_NOTE", data), phase=step))
                fly = asyncio.create_task(_fly_demo(pilot, gen))
                skip_w = asyncio.create_task(rt.demo_ctl["skip"].wait())
                await asyncio.wait({fly, skip_w}, return_when=asyncio.FIRST_COMPLETED)
                if not rt.demo_ctl["skip"].is_set():
                    # flown: let the explanation finish (the autopilot holds it)
                    await asyncio.wait({speak, skip_w}, return_when=asyncio.FIRST_COMPLETED)
                skipped = rt.demo_ctl["skip"].is_set() or gen != rt.run_gen["n"]
                for t in (fly, skip_w) + ((speak,) if skipped else ()):
                    t.cancel()
                if skipped:
                    rt.stop_speech()
                    break
                if pilot.rescued:
                    log.warning("demo: %s abandoned near the stall (%.0f kt) -- recovered",
                                step, (rt.state.get("tel") or {}).get("ias", 0))
                rt.demo_ctl["shown"].add(step)
            skipped = skipped or rt.demo_ctl["skip"].is_set()
        finally:
            # the demo is over (flown or skipped): its track is wiped, and nothing
            # is tracked again until the trainee takes over (_fam_opening)
            if gen == rt.run_gen["n"]:          # not after a Restart: that run is already reset
                rt.demo_ctl["no_track"] = True
                rt.state["track"] = [[]]
            await rt.loop.run_in_executor(None, rt.sim.demo_control, {"ap": False, "rudder": 0.0})
            rt.state["demo"] = None
            rt.state["look_at"] = None
            if rt.demo_ctl.get("todo") is tracker:    # (not a newer run's: a Restart starts its own)
                rt.demo_ctl["todo"] = None
            if flew and gen == rt.run_gen["n"]:
                back_t = None
                try:
                    await _set_frozen(True, gen)
                    if gen == rt.run_gen["n"]:  # restarted meanwhile: never move the new run's aircraft
                        ok = await rt.loop.run_in_executor(None, lambda: rt.sim.set_position(
                            tel0["lat"], tel0["lon"], tel0["alt_msl"], tel0["hdg"], max(60.0, tel0["ias"]),
                            throttle_pct=base_th * 100.0))
                        if not ok:
                            log.warning("demo: couldn't put the aircraft back at the start")
                        else:
                            back_t = await _wait_back_at(tel0["lat"], tel0["lon"])
                finally:
                    # the demo event ends only once the sim reports the aircraft back
                    # at the start, so IRIS's ground track (which leaves the demo out)
                    # never draws the jump back from where the demo finished
                    if gen == rt.run_gen["n"]:  # a Restart has closed it already: this would be the new run's
                        rt.event_log.close(back_t or rt._sim_now(),
                                           "skipped" if (skipped or rt.demo_ctl["skip"].is_set()) else "completed")
                        rt._publish_events()
        if gen == rt.run_gen["n"] and rt.demo_ctl["shown"]:
            await rt.coach.say(phrases.render("FAM_DEMO_SKIPPED" if skipped else "FAM_DEMO_END", {}))

    async def _fam_finish():
        """End of the exercise: hold the aircraft while it's scored, then put
        it back at the start of the runway, stopped, ready for whatever's next."""
        gen = rt.run_gen["n"]
        runway_due["on"] = True
        await _set_frozen(True, gen)
        await _set_vacuum(False)
        try:
            await rt.finish_lesson(False)
        except Exception:
            log.exception("finishing the familiarization lesson failed")
        if gen != rt.run_gen["n"]:
            return                      # Fly again / reset already took over (and released it)
        await _set_frozen(False)
        if gen == rt.run_gen["n"]:
            await _to_runway_start()

    async def _to_runway_start() -> bool:
        """Aircraft lined up at the start of the lesson's runway, stopped,
        throttle idle."""
        fn = getattr(rt.sim, "set_position", None)
        lat, lon, hdg = runway_start(rt.lesson)
        elev = rt.lesson["airport"]["elevation_ft"]
        ok = fn is not None and await rt.loop.run_in_executor(
            None, lambda: fn(lat, lon, elev, hdg, 0, throttle_pct=0, on_ground=True))
        if ok:
            runway_due["on"] = False
            log.info("aircraft placed at the start of runway %s", rt.lesson["runway"]["ident"])
            # the sim reports the old place for a moment: a lesson begun on that would
            # think it's already flying (Take-off: already finished, and hold it again)
            deadline = time.time() + 6.0
            while time.time() < deadline:
                tel = await rt.loop.run_in_executor(None, rt.sim.get_telemetry)
                if tel.on_ground and abs(tel.lat - lat) + abs(tel.lon - lon) < 2e-3:
                    await asyncio.sleep(0.4)     # and the tick loop has it too
                    break
                await asyncio.sleep(0.1)
            else:
                log.warning("the sim didn't report the aircraft on the runway in 6 s, continuing")
        else:
            log.warning("couldn't put the aircraft at the start of the runway")
        return ok

    async def _airborne_start():
        """Familiarization: place the aircraft in the air before the session
        starts. Raises (a 500 on POST /demo/start, shown on the start menu)
        if the sim can't do it, so no session is minted."""
        a = rt.lesson.get("airborne_start") or {}
        lat, lon = start_position(rt.lesson)
        fn = getattr(rt.sim, "set_position", None)
        ok = fn is not None and await rt.loop.run_in_executor(
            None, lambda: fn(lat, lon, a["alt_msl_ft"], a["heading_true"],
                             a["ias_kt"], throttle_pct=a.get("throttle_pct")))
        if not ok:
            raise RuntimeError("Couldn't place the aircraft in the air for the "
                               "familiarization flight -- check MAVIS's log, then press Start again.")
        runway_due["on"] = False
        # wait for telemetry to show the new position, so the first exercise
        # snapshots the airborne altitude, not the ramp
        deadline = time.time() + 6.0
        while time.time() < deadline:
            tel = await rt.loop.run_in_executor(None, rt.sim.get_telemetry)
            if not tel.on_ground and tel.alt_agl > 500:
                return
            await asyncio.sleep(0.2)
        log.warning("airborne start: telemetry still not airborne after 6 s, continuing")

    async def night_sequence():
        if not rt.lesson.get("night_event"):
            return
        rt.engine.mark_night_done()
        silent = (rt.session.get("policy") or {}).get("coaching") == "silent"
        if not silent:
            await rt.coach.say(phrases.render("NIGHT_ANNOUNCE", {}))
        h, m = map(int, rt.lesson["night_event"]["local_time"].split(":"))
        if not await rt.loop.run_in_executor(None, rt.sim.set_local_time, h, m):
            log.error("sim rejected time change - use fallback keybind")
        await asyncio.sleep(2)
        if not silent:
            await rt.coach.say(phrases.render("NIGHT_AFTER", {}))

    async def skip_demo():
        rt.demo_ctl["skip"].set()

    rt._airborne_start = _airborne_start
    rt._apply_lesson_clock = _apply_lesson_clock
    rt._briefing_lines = _briefing_lines
    rt._briefing_texts = _briefing_texts
    rt._connect_msfs_with_retries = _connect_msfs_with_retries
    rt._demos_wanted = _demos_wanted
    rt._fam_finish = _fam_finish
    rt._fam_freezes = _fam_freezes
    rt._fam_instruct = _fam_instruct
    rt._fam_upset = _fam_upset
    rt._fam_opening = _fam_opening
    rt._lesson_text = _lesson_text
    rt._orient_lesson_to_aircraft = _orient_lesson_to_aircraft
    rt._release_aircraft = _release_aircraft
    rt._reposition_if_due = _reposition_if_due
    rt._set_frozen = _set_frozen
    rt._set_vacuum = _set_vacuum
    rt._speakable = _speakable
    rt._to_runway_start = _to_runway_start
    rt.night_sequence = night_sequence
    rt.skip_demo = skip_demo
