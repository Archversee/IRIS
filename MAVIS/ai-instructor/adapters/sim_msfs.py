"""MSFS (and Prepar3D) adapter via SimConnect.

Requires: pip install SimConnect   (Python-SimConnect)  -- via `pysimconnect`
(the `simconnect` package, note lowercase) instead, for now: the
`SimConnect` package's Open() call was failing with a generic E_FAIL on a
specific sim PC/Sim Update combination that `pysimconnect` connects to
successfully, so this adapter was ported to it. See git history for the
AircraftRequests/AircraftEvents-based version this replaced.

Writes to the sim: `set_local_time()` sends the CLOCK_*_SET events (ZULU_*
fallback) and confirms against LOCAL TIME; `set_weather()` applies a preset
named in config.yaml sim.weather (a weather theme by default -- EXPERIMENTAL,
MSFS may ignore it); `set_position()` writes
SimConnect's InitPosition struct (the airborne start used by the flight
familiarization lesson, and checkpoint retries), and `set_frozen()` sends the
FREEZE_* toggle events (held still while the instructor explains a step).

Run on the sim PC. Variable/event names may need per-sim-version tweaks --
this is the milestone-1 spike surface. Everything sim-specific lives here.
"""
from __future__ import annotations
import logging
import math

from .sim_base import Telemetry

log = logging.getLogger(__name__)

RAD2DEG = 180.0 / math.pi

# (canonical SimConnect name, unit string) -- pysimconnect's subscribe API
# takes both explicitly (no implicit radians-then-convert the AircraftRequests
# wrapper used to do), so angles are requested pre-converted to degrees here.
_SIMVARS = [
    ("PLANE LATITUDE", "degrees"),
    ("PLANE LONGITUDE", "degrees"),
    ("VELOCITY WORLD X", "feet per second"),     # eastward: fills in longitude (LonFill)
    ("PLANE ALTITUDE", "feet"),
    ("PLANE ALT ABOVE GROUND", "feet"),
    ("AIRSPEED INDICATED", "knots"),
    ("PLANE HEADING DEGREES TRUE", "degrees"),
    ("PLANE BANK DEGREES", "degrees"),
    ("PLANE PITCH DEGREES", "degrees"),
    ("TRAILING EDGE FLAPS LEFT ANGLE", "degrees"),
    ("SIM ON GROUND", "bool"),
    ("GENERAL ENG RPM:1", "Rpm"),
    ("AILERON POSITION", "Position"),
    ("ELEVATOR POSITION", "Position"),
    ("RUDDER POSITION", "Position"),
    ("GENERAL ENG THROTTLE LEVER POSITION:1", "Percent"),
    ("BRAKE LEFT POSITION", "Position"),
    ("BRAKE RIGHT POSITION", "Position"),
    ("LOCAL TIME", "seconds"),
    ("FLAPS HANDLE PERCENT", "Percent"),
    ("ELEVATOR TRIM PCT", "Percent"),
    ("RUDDER TRIM PCT", "Percent"),
    ("AILERON TRIM PCT", "Percent"),
    ("GEAR IS ON GROUND:0", "Bool"),          # index 0 = centre gear: the C172's nose wheel
    ("GROUND VELOCITY", "Knots"),             # "stopped" on the ground, whatever the wind
    ("IS LATITUDE LONGITUDE FREEZE ON", "Bool"),
    ("IS ALTITUDE FREEZE ON", "Bool"),
    ("IS ATTITUDE FREEZE ON", "Bool"),
]

# (state simvar, toggle event) -- set_frozen() reads the state and toggles only
# what differs, so it never depends on how a sim version reads FREEZE_*_SET's arg
_FREEZES = [
    ("IS LATITUDE LONGITUDE FREEZE ON", "FREEZE_LATITUDE_LONGITUDE_TOGGLE"),
    ("IS ALTITUDE FREEZE ON", "FREEZE_ALTITUDE_TOGGLE"),
    ("IS ATTITUDE FREEZE ON", "FREEZE_ATTITUDE_TOGGLE"),
]

# Our own data-definition id for the InitPosition write -- well clear of the
# small sequential ids pysimconnect's DataDefinition hands out (0, 1, 2...).
_INITPOS_DEF_ID = 900

# Trainee controls locked out while MAVIS flies a demonstration: the key
# events a stick, pedals, throttle, trim wheel or keyboard send. lock_controls()
# puts them in a maskable notification group, so SimConnect hands them to us
# and the sim never sees them. MAVIS's own demo input avoids these: throttle is
# a simvar write, the rudder RUDDER_SET, the rest the autopilot. A name a sim
# version doesn't know is just a logged SimConnect exception, nothing more.
_LOCK_GROUP_ID = 77
_LOCK_EVENT_BASE = 5000    # client event ids, well clear of pysimconnect's own (0, 1, 2...)
_LOCKED_EVENTS = [
    # pitch / roll
    "AXIS_ELEVATOR_SET", "ELEVATOR_SET", "ELEV_UP", "ELEV_DOWN",
    "AXIS_AILERONS_SET", "AILERON_SET", "AILERONS_LEFT", "AILERONS_RIGHT", "CENTER_AILER_RUDDER",
    # yaw
    "AXIS_RUDDER_SET", "RUDDER_LEFT", "RUDDER_RIGHT", "RUDDER_CENTER",
    "RUDDER_AXIS_PLUS", "RUDDER_AXIS_MINUS",
    # power
    # (THROTTLE1_SET is left out on purpose: it's how MAVIS sets the demo's power)
    "AXIS_THROTTLE_SET", "AXIS_THROTTLE1_SET", "THROTTLE_SET",
    "THROTTLE_AXIS_SET_EX1", "THROTTLE1_AXIS_SET_EX1",
    "THROTTLE_INCR", "THROTTLE_DECR", "THROTTLE_INCR_SMALL", "THROTTLE_DECR_SMALL",
    "THROTTLE1_INCR", "THROTTLE1_DECR", "THROTTLE_FULL", "THROTTLE_CUT",
    # trim
    "AXIS_ELEV_TRIM_SET", "ELEVATOR_TRIM_SET", "ELEV_TRIM_UP", "ELEV_TRIM_DN",
    # knocking the autopilot off mid-demo
    "AP_MASTER", "AUTOPILOT_DISENGAGE_TOGGLE",
]


LON_STEP = 1.05e-4      # degrees (~11.6 m): how coarsely MSFS has been seen to report longitude


class LonFill:
    """MSFS reports longitude in LON_STEP jumps (latitude is fine), which drew
    the ground track as stairs. Between jumps, carry the position on with the
    eastward speed; a jump marks the point halfway between the two values.
    The result never strays more than half a step from what the sim says, and
    finely-reported or relocated positions pass straight through."""

    def __init__(self):
        self.seen = self.est = self.t = None

    def __call__(self, lon: float, lat: float, east_fps: float, t: float) -> float:
        dt = 0.0 if self.t is None else t - self.t
        jump = 0.0 if self.seen is None else abs(lon - self.seen)
        # first sample, a teleport, a gap, or fine-grained data: take it as is
        if (self.seen is None or dt > 1.0 or jump > 3 * LON_STEP
                or 0 < jump < LON_STEP / 2):
            self.est = lon
        else:
            east = east_fps * 0.3048 * dt / (111320.0 * math.cos(math.radians(lat)))
            # a jump: the value flipped halfway between the two, on average
            # half a sample ago
            self.est = (lon + self.seen) / 2 + east / 2 if jump else self.est + east
            self.est = max(lon - LON_STEP / 2, min(lon + LON_STEP / 2, self.est))
        self.seen, self.t = lon, t
        return self.est


class MSFSAdapter:
    def __init__(self, host: str = "127.0.0.1", port: int = 500, weather: dict | None = None):
        self._lon_fill = LonFill()
        self.host, self.port = host, port
        self._sm = None
        self._datadef = None
        self._initpos_defined = False
        self._vacuum_failed = False    # TOGGLE_VACUUM_FAILURE sent and not yet undone
        self._lock_mapped = False      # _LOCKED_EVENTS mapped to client ids yet
        self._locked = False
        self._freeze_unsure = False    # the last freeze / release wasn't confirmed in time
        # the tick loop and a teleport both run in executor threads -- one
        # SimConnect call at a time on the shared handle
        import threading
        self._lock = threading.Lock()
        self._freeze_lock = threading.Lock()   # one set_frozen() at a time (its events are toggles)
        self._weather = weather or {}      # config.yaml sim.weather -- unused for now, see module docstring
        self._prev_alt = None   # for self-computed, smoothed vertical speed
        self._prev_t = 0.0
        self._vs = 0.0

    def _write_simconnect_cfg(self) -> None:
        """For remote MSFS (app on laptop, sim on another PC).
        The SimConnect DLL does NOT read the working directory - it looks for
        SimConnect.cfg next to the running executable (python.exe!) and in the
        user's Documents folder. Write to every candidate location."""
        import sys
        from pathlib import Path
        cfg = (f"[SimConnect]\nProtocol=IPv4\nAddress={self.host}\n"
               f"Port={self.port}\nMaxReceiveSize=41088\n")
        targets = [Path(sys.executable).parent / "SimConnect.cfg",   # venv Scripts dir
                   Path.home() / "Documents" / "SimConnect.cfg",
                   Path("SimConnect.cfg")]
        for p in targets:
            try:
                p.write_text(cfg)
                log.info("wrote %s -> %s:%s", p, self.host, self.port)
            except Exception as e:
                log.warning("could not write %s: %s", p, e)

    def connect(self) -> None:
        if self._sm is not None:
            return  # idempotent -- safe to call again from a retry loop once already connected
        from simconnect import SimConnect, PERIOD_VISUAL_FRAME
        # Always rewritten, regardless of host -- a previous bug here skipped
        # this for host in (127.0.0.1, localhost), which let a bad value
        # written before a config fix get permanently frozen (the DLL kept
        # reading the stale file forever, since nothing ever touched it
        # again once host "looked" local). Every connect() call now
        # guarantees these files match config.yaml's current sim.host/port.
        self._write_simconnect_cfg()
        if self.host not in ("127.0.0.1", "localhost"):
            # fail fast with a useful message if the sim PC isn't reachable
            import socket
            try:
                with socket.create_connection((self.host, self.port), timeout=4):
                    log.info("sim PC %s:%s is reachable", self.host, self.port)
            except OSError as e:
                raise ConnectionError(
                    f"Cannot reach {self.host}:{self.port} - MSFS's network SimConnect "
                    "isn't answering. On the sim PC check: (1) SimConnect.xml has the "
                    "global IPv4/port 500 section, (2) MSFS was RESTARTED after editing "
                    "it, (3) firewall allows TCP 500. Verify with: "
                    f"Test-NetConnection {self.host} -Port {self.port}") from e
        # Built in locals and only kept once telemetry is flowing: a failure
        # half-way (e.g. the subscription raising) used to leave self._sm set
        # with no subscription, so every retry returned "connected" and the
        # first telemetry read crashed MAVIS ("no attribute 'simdata'").
        import time as _time
        sm = SimConnect()
        try:
            # pysimconnect only reports a value that moved by `epsilon` (default
            # 0.0001): in degrees that's ~11 m, so the ground track came out as
            # stairs. Position is reported on any change.
            subscribe_list = [dict(name=n, units=u, **({"epsilon": 0} if n in
                                   ("PLANE LATITUDE", "PLANE LONGITUDE") else {}))
                              for n, u in _SIMVARS]
            dd = sm.subscribe_simdata(subscribe_list, period=PERIOD_VISUAL_FRAME)
            deadline = _time.time() + 10
            while not dd.simdata and _time.time() < deadline:
                sm.receive()
                _time.sleep(0.05)
            if not dd.simdata:
                err = ConnectionError(
                    "SimConnect connected but no telemetry arrived within 10s -- "
                    "make sure MSFS has an active flight loaded, not just the main menu.")
                err.no_retry = True         # retrying won't load a flight
                raise err
        except Exception:
            try:
                sm.Close()
            except Exception:
                pass
            raise
        self._sm, self._datadef = sm, dd
        log.info("SimConnect connected (pysimconnect) -- flaps handle %s%%, trim: elevator %s%%, "
                 "rudder %s%%, aileron %s%% (a rudder/aileron trim stuck at 0 means this aircraft "
                 "doesn't implement it)",
                 self._get("FLAPS HANDLE PERCENT", None), self._get("ELEVATOR TRIM PCT", None),
                 self._get("RUDDER TRIM PCT", None), self._get("AILERON TRIM PCT", None))

    def _get(self, name: str, default=0.0):
        dd = self._datadef
        v = ((dd.simdata if dd is not None else None) or {}).get(name)
        return default if v is None else v

    def aircraft_ident(self) -> dict | None:
        """Which aircraft is loaded -- used to pick the matching SOP (sop/runtime.py).
        String simvars go in their own data definition so a sim/pysimconnect
        version that can't serve them can never break the telemetry one.
        Returns None if nothing could be read; callers fall back to config."""
        if self._sm is None:
            return None
        import time as _time
        names = ("TITLE", "ATC MODEL", "ATC TYPE")
        for spec in ([dict(name=n) for n in names], [dict(name=n, units="string") for n in names]):
            try:
                from simconnect import PERIOD_VISUAL_FRAME
                dd = self._sm.subscribe_simdata(spec, period=PERIOD_VISUAL_FRAME)
                deadline = _time.time() + 2.0
                while not dd.simdata and _time.time() < deadline:
                    self._sm.receive()
                    _time.sleep(0.05)
                out = {k.lower().replace(" ", "_"): (v.decode(errors="ignore") if isinstance(v, bytes) else str(v))
                       for k, v in (dd.simdata or {}).items() if v not in (None, "", b"")}
                if out:
                    log.info("sim aircraft: %s", out)
                    return out
            except Exception as e:
                log.info("aircraft ident via %s failed: %s", spec[0], e)
        return None

    def _brake(self, v: float) -> float:
        """Toe-brake position normalized to 0..1. SimConnect reports brake
        position either as 0..1 or as a 0..16383 integer depending on version;
        normalize both so the UI threshold is stable."""
        if v > 1.5:
            v = v / 16383.0
        return max(0.0, min(1.0, v))

    def get_telemetry(self) -> Telemetry:
        import time as _time
        if self._sm is None or self._datadef is None:
            # Not connected yet -- connect() is deferred to start() now, but
            # the tick loop polls telemetry continuously from process boot
            # regardless of whether a lesson has started. A default/zeroed
            # Telemetry is a safe placeholder; crashing here would take the
            # whole asyncio.gather()'d process down (confirmed by testing).
            return Telemetry()
        # Drain any buffered messages so self._datadef.simdata reflects the
        # latest frame -- same pump pattern the old LiveAdapter.py used.
        with self._lock:
            while self._sm.receive():
                pass
        g = self._get
        alt = g("PLANE ALTITUDE")
        # vertical speed: computed from altitude ourselves (sim var units are
        # inconsistent across versions and were reading garbage) + smoothing
        now = _time.time()
        if self._prev_alt is not None and now > self._prev_t:
            raw = (alt - self._prev_alt) / (now - self._prev_t) * 60.0  # ft/min
            raw = max(-6000.0, min(6000.0, raw))
            self._vs += 0.25 * (raw - self._vs)
        self._prev_alt, self._prev_t = alt, now
        return Telemetry(
            lat=g("PLANE LATITUDE"),
            lon=self._lon_fill(g("PLANE LONGITUDE"), g("PLANE LATITUDE"),
                               g("VELOCITY WORLD X"), now),
            alt_msl=alt,
            alt_agl=g("PLANE ALT ABOVE GROUND"),
            ias=g("AIRSPEED INDICATED"),
            vs=self._vs,
            hdg=g("PLANE HEADING DEGREES TRUE") % 360,
            bank=-g("PLANE BANK DEGREES"),           # sim: + left -> ours: + right
            pitch=-g("PLANE PITCH DEGREES"),
            flaps_deg=g("TRAILING EDGE FLAPS LEFT ANGLE"),
            on_ground=bool(g("SIM ON GROUND", 1)),
            rpm=g("GENERAL ENG RPM:1"),
            aileron=g("AILERON POSITION"),
            elevator=g("ELEVATOR POSITION"),
            rudder=g("RUDDER POSITION"),
            throttle=g("GENERAL ENG THROTTLE LEVER POSITION:1") / 100.0,
            brake_left=self._brake(g("BRAKE LEFT POSITION", 0.0)),
            brake_right=self._brake(g("BRAKE RIGHT POSITION", 0.0)),
            local_time_h=g("LOCAL TIME", 43200) / 3600.0,
            flaps_handle_pct=g("FLAPS HANDLE PERCENT", None),
            elevator_trim_pct=g("ELEVATOR TRIM PCT", None),
            rudder_trim_pct=g("RUDDER TRIM PCT", None),
            aileron_trim_pct=g("AILERON TRIM PCT", None),
            nose_on_ground=(None if g("GEAR IS ON GROUND:0", None) is None
                            else bool(g("GEAR IS ON GROUND:0", None))),
            gs=g("GROUND VELOCITY", None),
        )

    def _wait_for(self, pred, timeout_s: float) -> bool:
        """Pump SimConnect until pred() holds. Takes the lock per pump, never
        across the wait, so the tick loop's telemetry keeps flowing meanwhile
        (the map/tablet would otherwise stall while the sim confirms)."""
        import time as _time
        deadline = _time.time() + timeout_s
        while _time.time() < deadline:
            with self._lock:
                self._sm.receive()
            if pred():
                return True
            _time.sleep(0.05)
        return pred()

    def _drain(self) -> None:
        with self._lock:
            while self._sm.receive():
                pass

    def set_local_time(self, hour: int, minute: int) -> bool:
        """Set the sim's local time of day (sky, sun, lighting all follow).
        Tries CLOCK_HOURS/MINUTES_SET first, then the ZULU_* events using the
        sim's own local-vs-zulu offset. True only once LOCAL TIME reads back
        within two minutes of what was asked."""
        if self._sm is None:
            return False
        want = (int(hour) * 60 + int(minute)) % 1440

        def landed() -> bool:
            d = abs((self._get("LOCAL TIME", 0) / 60.0) % 1440 - want)
            return min(d, 1440 - d) <= 2

        try:
            self._drain()
            if landed():
                return True
            with self._lock:
                self._sm.send_event("CLOCK_HOURS_SET", int(hour) % 24)
                self._sm.send_event("CLOCK_MINUTES_SET", int(minute) % 60)
            if self._wait_for(landed, 2.0):
                log.info("sim local time -> %02d:%02d", hour, minute)
                return True
            with self._lock:
                zulu = self._sm.get_simdatum("ZULU TIME", "seconds", timeout_seconds=1)
            if zulu is None:
                log.warning("time change: sim didn't report ZULU TIME, can't use the zulu fallback")
                return False
            offset = round((self._get("LOCAL TIME", 0) - zulu) / 60.0)
            z = (want - offset) % 1440
            with self._lock:
                self._sm.send_event("ZULU_HOURS_SET", z // 60)
                self._sm.send_event("ZULU_MINUTES_SET", z % 60)
            if self._wait_for(landed, 2.0):
                log.info("sim local time -> %02d:%02d (via zulu %02d:%02d)",
                         hour, minute, z // 60, z % 60)
                return True
        except Exception as e:
            log.error("SimConnect set_local_time failed: %s", e)
            return False
        log.warning("sim didn't take the time change to %02d:%02d", hour, minute)
        return False

    def set_weather(self, condition: str) -> bool:
        """Apply a weather preset from config.yaml sim.weather. EXPERIMENTAL:
        method "theme" calls SimConnect_WeatherSetModeTheme (the sim may accept
        the call yet not change the sky -- there's no simvar to confirm it);
        "event"/"simvar" fire a key event / set a var you've confirmed at the
        sim. True means the request was sent without error. Never raises."""
        method = self._weather.get("method", "none")
        entry = (self._weather.get("presets") or {}).get((condition or "").lower())
        if self._sm is None or method == "none" or not entry:
            return False
        try:
            with self._lock:
                if method == "theme" and entry.get("theme"):
                    self._sm.WeatherSetModeTheme(entry["theme"])
                elif method == "event" and entry.get("event"):
                    self._sm.send_event(entry["event"], int(entry.get("value", 0)))
                elif method == "simvar" and entry.get("var"):
                    self._sm.set_simdatum(entry["var"], entry.get("value", 0))
                else:
                    return False
        except Exception as e:
            log.warning("set_weather(%s) via %s failed: %s", condition, method, e)
            return False
        log.info("set_weather(%s) requested via %s", condition, method)
        return True

    def set_position(self, lat: float, lon: float, alt_msl: float, hdg: float,
                     ias: float, throttle_pct: float | None = None,
                     on_ground: bool = False) -> bool:
        """Place the aircraft at lat/lon/alt (ft MSL), true heading, already
        flying at `ias` knots, wings level -- SimConnect's InitPosition with
        OnGround=0, the same mechanism MSFS's own airborne starts use
        (on_ground=True instead parks it on the surface, for runway checkpoints).
        Optionally sets throttle too (a hardware throttle overrides it as soon
        as it's moved). Returns False if the sim refused or isn't connected."""
        if self._sm is None:
            return False
        from ctypes import byref, c_void_p, cast, sizeof
        from simconnect.scdefs import (DATA_INITPOSITION, DATATYPE_INITPOSITION,
                                       OBJECT_ID_USER, UNUSED)
        try:
            with self._lock:
                if not self._initpos_defined:
                    self._sm.AddToDataDefinition(_INITPOS_DEF_ID, "Initial Position", "",
                                                 DATATYPE_INITPOSITION, 0.0, UNUSED)
                    self._initpos_defined = True
                ip = DATA_INITPOSITION(Latitude=lat, Longitude=lon, Altitude=alt_msl,
                                       Pitch=0.0, Bank=0.0, Heading=hdg % 360.0,
                                       OnGround=1 if on_ground else 0,
                                       Airspeed=0 if on_ground else int(round(ias)))
                self._sm.SetDataOnSimObject(_INITPOS_DEF_ID, OBJECT_ID_USER, 0, 0,
                                            sizeof(ip), cast(byref(ip), c_void_p))
                if throttle_pct is not None:
                    self._sm.set_simdatum("GENERAL ENG THROTTLE LEVER POSITION:1",
                                          float(throttle_pct), "percent")
        except Exception as e:
            log.error("SimConnect set_position failed: %s", e)
            return False
        self._prev_alt = None        # don't turn the jump into a vertical-speed spike
        log.info("aircraft placed at %.4f,%.4f %.0f ft hdg %.0f %.0f kt",
                 lat, lon, alt_msl, hdg, ias)
        return True

    def set_vacuum_failed(self, on: bool) -> bool:
        """Fail / restore the vacuum system (attitude and heading gauges on a
        dial-gauge aircraft). The sim only has a toggle, so it's sent only when
        this differs from what we last set."""
        if self._sm is None:
            return False
        try:
            with self._lock:
                if self._vacuum_failed != bool(on):
                    self._sm.send_event("TOGGLE_VACUUM_FAILURE")
                    self._vacuum_failed = bool(on)
                    log.info("vacuum system %s", "failed" if on else "restored")
        except Exception as e:
            log.error("SimConnect set_vacuum_failed(%s) failed: %s", on, e)
            return False
        return True

    def set_attitude(self, pitch: float, bank: float) -> bool:
        """Set the aircraft's attitude directly (unusual attitudes): pitch
        + nose up, bank + right, degrees. Written to PLANE PITCH / BANK DEGREES
        in the sim's own sense (+ nose down, + left) -- the same mapping
        get_telemetry() reads them with. Best done frozen: the attitude freeze
        then holds it there until set_frozen(False)."""
        if self._sm is None:
            return False
        try:
            with self._lock:
                self._sm.set_simdatum("PLANE PITCH DEGREES", -float(pitch), "degrees")
                self._sm.set_simdatum("PLANE BANK DEGREES", -float(bank), "degrees")
        except Exception as e:
            log.error("SimConnect set_attitude failed: %s", e)
            return False
        log.info("attitude set: pitch %+.0f bank %+.0f", pitch, bank)
        return True

    def ease_attitude(self, frm: tuple, to: tuple, secs: float = 3.0, hz: float = 30.0) -> bool:
        """Move the attitude smoothly from (pitch, bank) to (pitch, bank) over
        `secs` (frozen: the unusual-attitude demo). Runs on its own clock in
        this thread and goes by elapsed time, so a late write never makes it
        lag and then jump."""
        if self._sm is None:
            return False
        import time as _time
        t0 = _time.time()
        try:
            while True:
                f = min(1.0, (_time.time() - t0) / secs)
                e = f * f * (3.0 - 2.0 * f)          # ease in and out
                with self._lock:
                    self._sm.set_simdatum("PLANE PITCH DEGREES", -(frm[0] + (to[0] - frm[0]) * e), "degrees")
                    self._sm.set_simdatum("PLANE BANK DEGREES", -(frm[1] + (to[1] - frm[1]) * e), "degrees")
                if f >= 1.0:
                    break
                _time.sleep(1.0 / hz)
        except Exception as e:
            log.error("SimConnect ease_attitude failed: %s", e)
            return False
        log.info("attitude eased to pitch %+.0f bank %+.0f", to[0], to[1])
        return True

    def demo_control(self, cmd: dict) -> bool:
        """Fly an instructor demonstration (core/demo.py command): the
        aircraft's own autopilot for heading / altitude / vertical speed, the
        throttle lever, and the rudder axis. Only the keys present change.
        A hardware control the trainee moves overrides it, so it's hands off
        while MAVIS has control. Returns False if any write failed."""
        if self._sm is None:
            return False

        def ev(name: str, value: int = 0) -> None:
            self._sm.send_event(name, int(value) & 0xFFFFFFFF)   # negatives as DWORD

        try:
            with self._lock:
                if "throttle" in cmd:
                    pct = max(0.0, min(100.0, float(cmd["throttle"]) * 100.0))
                    # both the lever simvar and the key event (an event the lock
                    # doesn't mask): a hardware throttle that keeps reasserting
                    # its own position has to be overridden, and MAVIS re-sends
                    # this every tick while a demo step sets the power
                    self._sm.set_simdatum("GENERAL ENG THROTTLE LEVER POSITION:1", pct, "percent")
                    ev("THROTTLE1_SET", round(pct / 100.0 * 16383))
                if "rudder" in cmd:
                    # RUDDER_SET, not the pedals' AXIS_RUDDER_SET: that one is
                    # masked while the controls are locked for the demo
                    ev("RUDDER_SET", round(max(-1.0, min(1.0, float(cmd["rudder"]))) * 16383))
                if cmd.get("ap") is False:
                    ev("AUTOPILOT_OFF")
                elif cmd.get("ap") is True:
                    ev("AUTOPILOT_ON")
                    # basic modes: wings level (ROL) / hold the nose attitude
                    # (PIT) -- the autopilot keeps hold of the aircraft (the
                    # trainee's stick can't fly it) while the rudder or the
                    # throttle shows its effect
                    if cmd.get("lateral") == "roll":
                        ev("AP_HDG_HOLD_OFF")
                    if cmd.get("vertical") == "pitch":
                        ev("AP_ALT_HOLD_OFF")
                        ev("AP_VS_OFF")
                    if cmd.get("hdg") is not None:
                        ev("HEADING_BUG_SET", round(float(cmd["hdg"])) % 360)
                        ev("AP_HDG_HOLD_ON")
                    if cmd.get("alt") is not None:
                        ev("AP_ALT_VAR_SET_ENGLISH", round(float(cmd["alt"])))
                        if cmd.get("vs"):
                            # mode first, then the rate: the G1000 autopilot
                            # engages VS at the CURRENT vertical speed (0 when
                            # level), which would overwrite a rate set before
                            ev("AP_VS_ON")
                            ev("AP_VS_VAR_SET_ENGLISH", round(float(cmd["vs"])))
                        else:
                            ev("AP_ALT_HOLD_ON")
        except Exception as e:
            log.error("SimConnect demo_control(%s) failed: %s", cmd, e)
            return False
        return True

    def lock_controls(self, on: bool) -> bool:
        """Lock the trainee's stick, pedals, throttle and trim out of the sim
        while MAVIS flies a demonstration (on=True), hand them back after.
        SimConnect masks the events for us: a maskable notification group at
        the highest maskable priority receives them first and they go no
        further. Masking also ends on its own if MAVIS disconnects. Returns
        False if the sim refused or isn't connected."""
        if self._sm is None:
            return False
        from simconnect.scdefs import GROUP_PRIORITY_HIGHEST_MASKABLE, RECV_EVENT
        try:
            with self._lock:
                if on and not self._locked:
                    if not self._lock_mapped:
                        for i, name in enumerate(_LOCKED_EVENTS):
                            self._sm.MapClientEventToSimEvent(_LOCK_EVENT_BASE + i, name)
                        # the masked events are delivered to us: swallow them
                        # quietly (pysimconnect warns about unhandled ones)
                        self._sm.add_receiver(RECV_EVENT, lambda recv: True)
                        self._lock_mapped = True
                    for i in range(len(_LOCKED_EVENTS)):
                        self._sm.AddClientEventToNotificationGroup(
                            _LOCK_GROUP_ID, _LOCK_EVENT_BASE + i, True)
                    self._sm.SetNotificationGroupPriority(_LOCK_GROUP_ID, GROUP_PRIORITY_HIGHEST_MASKABLE)
                    self._locked = True
                elif not on and self._locked:
                    self._sm.ClearNotificationGroup(_LOCK_GROUP_ID)
                    self._locked = False
        except Exception as e:
            log.error("SimConnect lock_controls(%s) failed: %s", on, e)
            return False
        log.info("trainee controls %s", "locked for the demo" if on else "handed back")
        return True

    def set_frozen(self, on: bool) -> bool:
        """Hold the aircraft still (position, altitude and attitude) while the
        instructor explains, like MSFS's own lessons; on=False hands it back.
        Returns True once the sim reports the requested state. A release is
        tried again if the sim doesn't report it: a trainee must never be left
        held."""
        if self._sm is None:
            return False

        def settled() -> bool:
            return all(bool(self._get(var, 0)) == on for var, _ in _FREEZES)

        with self._freeze_lock:
            try:
                for attempt in range(1 if on else 3):
                    if self._freeze_unsure:     # a toggle may still be on its way: read the state after it
                        self._wait_for(lambda: False, 0.5)
                    self._drain()
                    with self._lock:
                        for var, event in _FREEZES:
                            if bool(self._get(var, 0)) != on:
                                self._sm.send_event(event)
                    self._freeze_unsure = not self._wait_for(settled, 1.5)
                    if not self._freeze_unsure:
                        return True
                    log.warning("sim didn't confirm freeze=%s within 1.5 s (try %d)", on, attempt + 1)
            except Exception as e:
                log.error("SimConnect set_frozen(%s) failed: %s", on, e)
        return False

    def close(self) -> None:
        if self._sm:
            try:
                self.set_vacuum_failed(False)    # never leave the sim with dead gauges
                self.set_frozen(False)           # ... or the aircraft held
                self._sm.Close()
            except Exception:
                pass
