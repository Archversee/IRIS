"""Prepar3D v6 adapter.

P3D's SDK has no SimConnect.dll for Python to load (only a static .lib and a
managed .NET assembly), so `pysimconnect` -- which the MSFS adapter uses --
can't talk to it. Instead this adapter runs adapters/p3d_bridge/P3DBridge.cs
(compiled on first use with the csc.exe that ships with Windows' .NET
Framework 4) as a child process and exchanges lines with it over
stdin/stdout. The bridge uses the SDK's managed SimConnect assembly.

Same public surface as MSFSAdapter (telemetry, time of day, weather theme,
airborne start, freeze, control lock, demo control), so the runtime treats
them alike. Run on the sim PC with a flight loaded (not the scenario menu).

config.yaml  sim:
    adapter: p3d
    p3d_sdk: "C:/Program Files/Lockheed Martin/Prepar3D v6 SDK 6.1.10.31609"   # optional, auto-found
"""
from __future__ import annotations
import glob
import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .sim_base import Telemetry
from .sim_msfs import _FREEZES, _LOCKED_EVENTS

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent / "p3d_bridge"
SRC = HERE / "P3DBridge.cs"
BIN = HERE / "bin"
MANAGED_DLL = "LockheedMartin.Prepar3D.SimConnect.dll"
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")

# telemetry key -> the bridge's _Telem field
_FREEZE_KEYS = {"IS LATITUDE LONGITUDE FREEZE ON": "frz_pos",
                "IS ALTITUDE FREEZE ON": "frz_alt",
                "IS ATTITUDE FREEZE ON": "frz_att"}


def _find_managed_dll(sdk: str | None) -> Path:
    rel = "lib/SimConnect/managed/" + MANAGED_DLL
    cands = []
    if sdk:
        cands.append(Path(sdk) / rel)
    for pat in ("C:/Program Files/Lockheed Martin/Prepar3D v*SDK*",
                "C:/Program Files (x86)/Lockheed Martin/Prepar3D v*SDK*"):
        cands += [Path(p) / rel for p in sorted(glob.glob(pat), reverse=True)]
    for c in cands:
        if c.is_file():
            return c
    raise FileNotFoundError(
        "Prepar3D SDK's managed SimConnect assembly not found. Install the P3D v6 SDK or set "
        "sim.p3d_sdk in config.yaml to its folder (the one containing lib/SimConnect/managed).")


def build_bridge(sdk: str | None = None) -> Path:
    """Compile P3DBridge.exe next to the SDK's assembly if missing or stale."""
    exe = BIN / "P3DBridge.exe"
    dll = _find_managed_dll(sdk)
    if exe.is_file() and (BIN / MANAGED_DLL).is_file() and exe.stat().st_mtime >= SRC.stat().st_mtime:
        return exe
    if not CSC.is_file():
        raise FileNotFoundError(f"{CSC} not found -- the .NET Framework 4 compiler is needed to build the P3D bridge")
    BIN.mkdir(exist_ok=True)
    shutil.copy2(dll, BIN / MANAGED_DLL)
    r = subprocess.run([str(CSC), "-nologo", "-platform:x64", f"-out:{exe}",
                        f"-reference:{BIN / MANAGED_DLL}", str(SRC)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("building P3DBridge failed:\n" + (r.stdout + r.stderr))
    log.info("built %s", exe)
    return exe


class P3DAdapter:
    def __init__(self, host: str = "127.0.0.1", port: int = 500, weather: dict | None = None,
                 sdk: str | None = None):
        self.host, self.port, self._sdk = host, port, sdk
        self._weather = weather or {}
        self._proc: subprocess.Popen | None = None
        self._tel: dict | None = None        # latest bridge frame
        self._ident: dict | None = None
        self._opened = False
        self._errors: list[str] = []
        self._write_lock = threading.Lock()
        self._freeze_lock = threading.Lock()
        self._freeze_unsure = False
        self._locked = False
        self._vacuum_failed = False
        self._prev_alt = None
        self._prev_t = 0.0
        self._vs = 0.0

    # ---- bridge plumbing -------------------------------------------------
    def _reader(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            tag, _, body = line.partition("|")
            try:
                if tag == "T":
                    self._tel = json.loads(body)
                elif tag == "I":
                    self._ident = json.loads(body)
                elif tag == "O":
                    self._opened = True
                    log.info("P3D bridge connected: %s", body)
                elif tag == "E":
                    log.warning("P3D bridge: %s", body)
                    self._errors.append(body)
            except Exception as e:
                log.debug("bad bridge line %r: %s", line, e)

    def _send(self, *parts) -> bool:
        p = self._proc
        if p is None or p.poll() is not None:
            return False
        try:
            with self._write_lock:
                p.stdin.write("|".join(str(x) for x in parts) + "\n")
                p.stdin.flush()
            return True
        except Exception as e:
            log.error("P3D bridge write failed: %s", e)
            return False

    def _wait_for(self, pred, timeout_s: float) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if pred():
                return True
            time.sleep(0.05)
        return pred()

    def _g(self, key: str, default=0.0):
        t = self._tel
        return default if t is None or key not in t else t[key]

    def connect(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._tel is not None:
            return                                   # idempotent: safe from a retry loop
        self.close()
        exe = build_bridge(self._sdk)
        if self.host not in ("127.0.0.1", "localhost"):
            # remote P3D: the SimConnect client reads SimConnect.cfg for where to go
            cfg = (f"[SimConnect]\nProtocol=IPv4\nAddress={self.host}\n"
                   f"Port={self.port}\nMaxReceiveSize=41088\n")
            for p in (BIN / "SimConnect.cfg", Path.home() / "Documents" / "SimConnect.cfg"):
                try:
                    p.write_text(cfg)
                except Exception as e:
                    log.warning("could not write %s: %s", p, e)
        self._tel = self._ident = None
        self._opened = False
        self._errors = []
        self._proc = subprocess.Popen([str(exe), "0"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, bufsize=1, cwd=str(BIN))
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()
        if not self._wait_for(lambda: self._opened or self._proc.poll() is not None, 10):
            self.close()
            raise ConnectionError("Prepar3D didn't answer SimConnect within 10s -- is P3D running?")
        if not self._wait_for(lambda: self._tel is not None or self._proc.poll() is not None, 10):
            self.close()
            err = ConnectionError("SimConnect connected but no telemetry arrived within 10s -- "
                                  "load a flight in Prepar3D (not the scenario menu).")
            err.no_retry = True
            raise err
        if self._tel is None:
            msg = "; ".join(self._errors) or "bridge exited"
            self.close()
            raise ConnectionError(f"P3D bridge failed: {msg}")
        log.info("Prepar3D connected via P3DBridge")

    def close(self) -> None:
        p = self._proc
        if p is None:
            return
        try:
            if p.poll() is None:
                self._send("lock", 0, "")
                self.set_frozen(False)
                self._send("quit")
                p.wait(timeout=2)
        except Exception:
            pass
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass
        self._proc = None

    # ---- telemetry -------------------------------------------------------
    def aircraft_ident(self) -> dict | None:
        if self._proc is None:
            return None
        self._ident = None
        self._send("ident")
        if self._wait_for(lambda: self._ident is not None, 2.0):
            out = {k: v for k, v in self._ident.items() if v}
            if out:
                log.info("sim aircraft: %s", out)
                return out
        return None

    @staticmethod
    def _brake(v: float) -> float:
        if v > 1.5:
            v = v / 16383.0
        return max(0.0, min(1.0, v))

    def get_telemetry(self) -> Telemetry:
        t = self._tel
        if t is None or self._proc is None:
            return Telemetry()
        g = self._g
        alt = g("alt_msl")
        now = time.time()
        if self._prev_alt is not None and now > self._prev_t:
            raw = max(-6000.0, min(6000.0, (alt - self._prev_alt) / (now - self._prev_t) * 60.0))
            self._vs += 0.25 * (raw - self._vs)
        self._prev_alt, self._prev_t = alt, now
        return Telemetry(
            lat=g("lat"), lon=g("lon"),
            alt_msl=alt, alt_agl=g("alt_agl"), ias=g("ias"), vs=self._vs,
            hdg=g("hdg") % 360,
            bank=-g("bank"),                     # sim: + left -> ours: + right
            pitch=-g("pitch"),
            flaps_deg=g("flaps_deg"),
            on_ground=bool(g("on_ground", 1)),
            rpm=g("rpm") or g("n1"),             # a jet reports N1 %, not engine RPM
            aileron=g("aileron"), elevator=g("elevator"), rudder=g("rudder"),
            throttle=g("throttle") / 100.0,
            brake_left=self._brake(g("brake_left")), brake_right=self._brake(g("brake_right")),
            local_time_h=g("local_time_s", 43200) / 3600.0,
            flaps_handle_pct=g("flaps_handle_pct", None),
            elevator_trim_pct=g("elev_trim", None),
            rudder_trim_pct=g("rudder_trim", None),
            aileron_trim_pct=g("ail_trim", None),
            nose_on_ground=bool(g("nose_gnd", 0)),
            gs=g("gs", None),
        )

    # ---- writes ----------------------------------------------------------
    def set_local_time(self, hour: int, minute: int) -> bool:
        if self._proc is None:
            return False
        want = (int(hour) * 60 + int(minute)) % 1440

        def landed() -> bool:
            d = abs((self._g("local_time_s") / 60.0) % 1440 - want)
            return min(d, 1440 - d) <= 2

        if landed():
            return True
        self._send("event", "CLOCK_HOURS_SET", int(hour) % 24)
        self._send("event", "CLOCK_MINUTES_SET", int(minute) % 60)
        if self._wait_for(landed, 2.0):
            log.info("sim local time -> %02d:%02d", hour, minute)
            return True
        offset = round((self._g("local_time_s") - self._g("zulu_s")) / 60.0)
        z = (want - offset) % 1440
        self._send("event", "ZULU_HOURS_SET", z // 60)
        self._send("event", "ZULU_MINUTES_SET", z % 60)
        if self._wait_for(landed, 2.0):
            log.info("sim local time -> %02d:%02d (via zulu)", hour, minute)
            return True
        log.warning("sim didn't take the time change to %02d:%02d", hour, minute)
        return False

    def set_weather(self, condition: str) -> bool:
        """config.yaml sim.weather presets; for P3D, `theme` names are the .wx
        theme files in Documents/Prepar3D v6 Files/Weather (and the install's
        Weather folder). True = request sent (the sim gives no confirmation)."""
        method = self._weather.get("method", "none")
        entry = (self._weather.get("presets") or {}).get((condition or "").lower())
        if self._proc is None or method == "none" or not entry:
            return False
        if method == "theme" and entry.get("theme"):
            ok = self._send("theme", entry["theme"])
        elif method == "event" and entry.get("event"):
            ok = self._send("event", entry["event"], int(entry.get("value", 0)))
        elif method == "simvar" and entry.get("var"):
            ok = self._send("setvar", entry["var"], entry.get("units", "number"), entry.get("value", 0))
        else:
            return False
        if ok:
            log.info("set_weather(%s) requested via %s", condition, method)
        return ok

    def set_position(self, lat: float, lon: float, alt_msl: float, hdg: float,
                     ias: float, throttle_pct: float | None = None,
                     on_ground: bool = False) -> bool:
        if self._proc is None:
            return False
        ok = self._send("initpos", f"{lat!r}", f"{lon!r}", f"{alt_msl!r}", 0.0, 0.0,
                        f"{hdg % 360.0!r}", 1 if on_ground else 0, 0 if on_ground else int(round(ias)))
        if ok and throttle_pct is not None:
            self._send("setvar", "GENERAL ENG THROTTLE LEVER POSITION:1", "percent", float(throttle_pct))
        self._prev_alt = None
        if ok:
            log.info("aircraft placed at %.4f,%.4f %.0f ft hdg %.0f %.0f kt", lat, lon, alt_msl, hdg, ias)
        return ok

    def set_vacuum_failed(self, on: bool) -> bool:
        if self._proc is None:
            return False
        if self._vacuum_failed != bool(on):
            if not self._send("event", "TOGGLE_VACUUM_FAILURE"):
                return False
            self._vacuum_failed = bool(on)
        return True

    def set_attitude(self, pitch: float, bank: float) -> bool:
        if self._proc is None:
            return False
        ok = (self._send("setvar", "PLANE PITCH DEGREES", "degrees", -float(pitch))
              and self._send("setvar", "PLANE BANK DEGREES", "degrees", -float(bank)))
        if ok:
            log.info("attitude set: pitch %+.0f bank %+.0f", pitch, bank)
        return ok

    def ease_attitude(self, frm: tuple, to: tuple, secs: float = 3.0, hz: float = 30.0) -> bool:
        if self._proc is None:
            return False
        t0 = time.time()
        while True:
            f = min(1.0, (time.time() - t0) / secs)
            e = f * f * (3.0 - 2.0 * f)
            if not (self._send("setvar", "PLANE PITCH DEGREES", "degrees", -(frm[0] + (to[0] - frm[0]) * e))
                    and self._send("setvar", "PLANE BANK DEGREES", "degrees", -(frm[1] + (to[1] - frm[1]) * e))):
                return False
            if f >= 1.0:
                return True
            time.sleep(1.0 / hz)

    def demo_control(self, cmd: dict) -> bool:
        """Same command set as the MSFS adapter (core/demo.py)."""
        if self._proc is None:
            return False
        ok = True

        def ev(name: str, value: int = 0) -> None:
            nonlocal ok
            ok = self._send("event", name, int(value) & 0xFFFFFFFF) and ok

        if "throttle" in cmd:
            pct = max(0.0, min(100.0, float(cmd["throttle"]) * 100.0))
            ok = self._send("setvar", "GENERAL ENG THROTTLE LEVER POSITION:1", "percent", pct) and ok
            ev("THROTTLE1_SET", round(pct / 100.0 * 16383))
        if "rudder" in cmd:
            ev("RUDDER_SET", round(max(-1.0, min(1.0, float(cmd["rudder"]))) * 16383))
        if cmd.get("ap") is False:
            ev("AUTOPILOT_OFF")
        elif cmd.get("ap") is True:
            ev("AUTOPILOT_ON")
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
                    ev("AP_VS_ON")
                    ev("AP_VS_VAR_SET_ENGLISH", round(float(cmd["vs"])))
                else:
                    ev("AP_ALT_HOLD_ON")
        return ok

    def lock_controls(self, on: bool) -> bool:
        if self._proc is None:
            return False
        if on == self._locked:
            return True
        if not self._send("lock", 1 if on else 0, ",".join(_LOCKED_EVENTS)):
            return False
        self._locked = on
        log.info("trainee controls %s", "locked for the demo" if on else "handed back")
        return True

    def set_frozen(self, on: bool) -> bool:
        """Hold the aircraft still; the sim only has FREEZE_*_TOGGLE events, so
        only what differs from the reported state is toggled. A release is
        retried: a trainee must never be left held."""
        if self._proc is None:
            return False

        def settled() -> bool:
            return all(bool(self._g(k, 0)) == on for k in _FREEZE_KEYS.values())

        with self._freeze_lock:
            for attempt in range(1 if on else 3):
                if self._freeze_unsure:
                    self._wait_for(lambda: False, 0.5)
                for var, event in _FREEZES:
                    if bool(self._g(_FREEZE_KEYS[var], 0)) != on:
                        self._send("event", event)
                self._freeze_unsure = not self._wait_for(settled, 1.5)
                if not self._freeze_unsure:
                    return True
                log.warning("sim didn't confirm freeze=%s within 1.5 s (try %d)", on, attempt + 1)
        return False
