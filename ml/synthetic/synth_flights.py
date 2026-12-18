#!/usr/bin/env python3
"""Synthetic IRIS flights for testing the ML pipeline -- MADE-UP DATA, NOT REAL FLIGHTS.

Writes N flights (default 300) in the same format as IRIS's "Download all flight
data" export (backend/app/ml_raw_export.py), shaped after a real export: the
same two lessons (Steep Turns, Take-off) and their exact rule sets, 5 Hz sim
data, a 30 Hz eye tracker with the same AOI zones, dwell times, blinks,
dropouts and no-target share. Every flight is checked by MAVIS's own rule
engine (MAVIS/ai-instructor/sop/evaluate.py), live as MAVIS does, so its
breaches, MAVIS's callouts and the labels are what the real system would make.

    python ml/synthetic/synth_flights.py --out ml/synthetic/out/synth300 --flights 300 --seed 7
    python ml/synthetic/synth_flights.py --out ml/synthetic/out/null300 --null   # the "no signal" world (below)

(from the repo's root folder; MAVIS's code is found at MAVIS/ai-instructor)

How a flight is made (all of it an ASSUMPTION, not something measured):

  trainees   18 trainees, 3 instructors; each has a starting skill, a learning
             rate, scan discipline (how often they check the instruments), and
             their own eye-tracker baseline (blink rate, pupil size). Skill
             grows with every flight and slips after a break of 2+ weeks.
  aircraft   a simple point-mass model: pitch -> vertical speed, power and
             climb/dive -> airspeed, bank -> turn rate, power and speed -> RPM.
             Calibrated to the real export's ranges (e.g. full power ~ 2700 RPM,
             climb-out ~ 75 kt at ~ 9 deg pitch and ~ 1000 ft/min).
  pilot      holds each value only from what they last SAW: a correction fades a
             few seconds after the last look at the instrument that shows it.
             While the pilot isn't looking, the value drifts (pitch drift, the
             nose dropping in a steep turn, power left at full).
  attention  a scan of short looks (outside, instruments, no target) like the
             real data; now and then an attention LAPSE (6-20 s without checking
             the instruments), more likely for weak trainees and under high
             workload. Lapses are where most gradual breaches come from.
  workload   a latent value per second: higher in steep turns and the take-off
             roll, for weak trainees, and right after a callout. It shortens
             looks, holds back blinks, widens the pupil and adds control noise.
  gusts      sudden speed / bank jolts (no warning in the trend), more in some
             flights than others.
  MAVIS      speaks a WARNING-severity rule as soon as it's broken (as live), and
             the step instructions; after a callout the pilot looks at the
             instrument within ~1-2 s and corrects.
  instructor at sign-off, overrides some failed rules to "not a breach" (more
             often for near misses), signs most flights off via the queue.

--null: the same flights, but control no longer depends on where the pilot
looks, workload no longer affects control, and lapses and workload no longer
depend on the trainee's skill. Gaze and workload then carry no information
about breaches (beyond MAVIS's callouts, which are features of their own). The
full model should NOT beat the trend model there -- if it does, something leaks.

truth.csv says, per flight, the hidden settings (skill, lapses, gusts, flaps
mistake) and per breach whether it started in a lapse, after a gust, or neither.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

DT = 0.2                     # sim samples: 5 Hz, as the real export
EYE_HZ = 30
HERE = Path(__file__).resolve().parent

# AOI zones of the real panel (pixels), by instrument role
ZONES = {"airspeed": ("Airspeed", 476, 0, 814, 356), "attitude": ("Attitude Indicator", 816, 0, 1180, 354),
         "altimeter": ("Altimeter", 1182, 0, 1540, 354), "tach": ("Tachometer RPM", 1540, 4, 1918, 354),
         "turn": ("Turn Coordinator", 476, 356, 816, 732), "heading": ("Heading", 818, 358, 1182, 728),
         "vsi": ("Vertical speed indicator", 1182, 358, 1542, 728)}
INSTR = tuple(ZONES)
STEEP_STEPS = [("MEDIUM_TURN_LEFT", -30, 90), ("MEDIUM_TURN_RIGHT", 30, 90),
               ("STEEP_TURN_LEFT", -45, 180), ("STEEP_TURN_RIGHT", 45, 180)]
STEP_LINES = {"MEDIUM_TURN_LEFT": "Roll left to 30 degrees of bank and turn a quarter circle.",
              "MEDIUM_TURN_RIGHT": "Now the same to the right: 30 degrees.",
              "STEEP_TURN_LEFT": "Now a steep turn to the left: 45 degrees, half a circle. Add a little power.",
              "STEEP_TURN_RIGHT": "And a steep turn to the right, 45 degrees.",
              "PRE_TAKEOFF": "Set the flaps for take-off and line up.", "TAKEOFF_ROLL": "Full power, keep it straight.",
              "CLIMB_OUT": "Climb at 75 knots.", "CROSSWIND": "Turn left onto crosswind."}


def clamp(x, a, b):
    return a if x < a else b if x > b else x


# ======================================================================= people
def make_people(rnd: random.Random, n_trainees=18, n_instr=3):
    school = str(uuid.UUID(int=rnd.getrandbits(128), version=4))
    instr = [{"key": str(uuid.UUID(int=rnd.getrandbits(128), version=4)), "role": "instructor",
              "strict": rnd.uniform(0.6, 1.4)} for _ in range(n_instr)]
    tr = []
    for i in range(n_trainees):
        tr.append({"key": str(uuid.UUID(int=rnd.getrandbits(128), version=4)), "role": "trainee", "n": i + 1,
                   "instructor": instr[i % n_instr]["key"],
                   "skill0": clamp(rnd.gauss(0.35, 0.15), 0.05, 0.75), "learn": rnd.uniform(5, 18),
                   "discipline": clamp(rnd.gauss(0.6, 0.18), 0.2, 1.0),
                   "blink_rate": rnd.uniform(14, 28), "pupil": rnd.uniform(3.0, 4.6),
                   "full_power": rnd.random() < 0.4,           # tends to leave the power at full
                   "flaps_habit": rnd.random() < 0.45,         # flies the turns with flaps 10
                   "eye_q": rnd.uniform(0.55, 0.92)})
    return school, instr, tr


def schedule(rnd, trainees, n_flights, start=datetime(2026, 6, 15, tzinfo=timezone.utc), days=180):
    """Who flies when: each trainee starts on their own date, flies 1-3 times a week, some take a break."""
    weights = [rnd.uniform(0.5, 1.5) for _ in trainees]
    counts = [0] * len(trainees)
    for _ in range(n_flights):
        counts[rnd.choices(range(len(trainees)), weights)[0]] += 1
    out = []
    for t, n in zip(trainees, counts):
        day = rnd.uniform(0, days * 0.4)
        for k in range(n):
            day += rnd.expovariate(1 / 4.0) + (rnd.uniform(14, 30) if rnd.random() < 0.06 else 0)
            when = start + timedelta(days=min(day, days), hours=rnd.uniform(1, 9))
            out.append((when, t))
    out.sort(key=lambda x: x[0])
    return out


# ======================================================================= one flight
class Sim:
    """Aircraft + pilot + eye tracker + MAVIS's live rule checks, one step (0.2 s) at a time."""

    def __init__(self, rnd, trainee, skill, lesson, rules, t0, null, turb):
        self.r, self.tr, self.s, self.lesson, self.null, self.turb = rnd, trainee, skill, lesson, null, turb
        sys.path.insert(0, str(MAVIS))
        from sop.evaluate import RuleEvaluator
        self.ev = RuleEvaluator(rules, "standard")
        self.t0, self.t = t0, 0.0
        self.rows, self.eye, self.calls, self.events = [], [], [], []
        self.lapses, self.gusts = [], []
        self.spoken, self.last_any = {}, -99.0
        # aircraft
        self.ias = self.alt = self.vs = self.pitch = self.bank = self.hdg = 0.0
        self.thr, self.flaps, self.rpm, self.on_ground = 0.0, 0.0, 700.0, True
        self.elev = self.ail = self.rud = 0.0
        # pilot
        self.look = {k: -99.0 for k in INSTR + ("outside",)}
        self.gaze, self.gaze_left, self.fix_id, self.fix_start = "none", 0.0, 0, 0.0
        self.lapse_until, self.forced = -1.0, None        # forced: (role, at)
        self.pitch_drift, self.wl = 0.0, 0.0
        self.eye_ok = rnd.random() > 0.08                 # a few flights with no eye tracker at all
        self.drop_rate = rnd.uniform(0.0, 0.25)           # dropouts per second
        self.drop_until = -1.0
        self.next_blink = rnd.expovariate(trainee["blink_rate"] / 60)
        self.phase = "BRIEFING"

    # ---------------------------------------------------------- pilot attention
    def seen(self, *roles, mem=None):
        """How fresh the pilot's picture of a value is: 1 = just looked, -> 0 as it fades."""
        if self.null:
            return 1.0                                   # null world: corrections don't depend on looks
        mem = mem or (2.5 + 4.0 * self.s)
        last = max(self.look[r] for r in roles)
        return math.exp(-max(self.t - last, 0) / mem)

    def workload(self):
        demand = {"STEEP_TURN_LEFT": 1.0, "STEEP_TURN_RIGHT": 1.0, "MEDIUM_TURN_LEFT": 0.4,
                  "MEDIUM_TURN_RIGHT": 0.4, "TAKEOFF_ROLL": 0.9, "CLIMB_OUT": 0.6, "CROSSWIND": 0.7}.get(self.phase, -0.3)
        recent = 0.7 if self.calls and self.t - self.calls[-1]["t"] < 8 and self.calls[-1]["code"] == "SOP_RULE" else 0
        target = demand + 0.9 * (1 - self.s) + recent - 0.4
        if self.null:                                    # null world: workload says nothing about the pilot
            target = demand + 0.05
        self.wl += (target - self.wl) * DT / 4 + self.r.gauss(0, 0.08)
        return self.wl

    def pick_gaze(self):
        r, d = self.r, self.tr["discipline"]
        if self.forced and self.t >= self.forced[1]:
            role, self.forced = self.forced[0], None
            self.lapse_until = -1
            return role, r.uniform(0.6, 1.4)
        if self.t < self.lapse_until:                    # tunnelled: outside / attitude, no scan
            return (r.choice(["outside", "outside", "attitude", "none"]), r.uniform(1.0, 4.0))
        ground = self.on_ground and self.phase in ("BRIEFING", "PRE_TAKEOFF")
        w = {"none": 0.65 if ground else 0.55, "outside": 0.2 if ground else 0.16,
             "attitude": 0.10, "airspeed": 0.09 * d, "altimeter": 0.07 * d, "vsi": 0.04 * d, "tach": 0.04 * d,
             "heading": 0.03, "turn": 0.02}
        if self.phase in ("CLIMB_OUT", "TAKEOFF_ROLL"):
            w["airspeed"] *= 1.8
            w["outside"] *= 1.3
        role = r.choices(list(w), list(w.values()))[0]
        med = 0.30 if role == "none" else 0.52
        med *= 1 - 0.2 * clamp(self.wl, -1, 2) / 2
        return role, clamp(r.lognormvariate(math.log(med), 0.85), 0.05, 6.0)

    def maybe_lapse(self):
        if self.t < self.lapse_until or self.on_ground:
            return
        h = 0.010 * (1 + 2.0 * (1 - self.s)) * (1 + 0.8 * max(self.wl, 0)) * (1.3 - 0.6 * self.tr["discipline"])
        if self.null:                                    # null world: lapses at random, whoever flies
            h = 0.016
        if self.r.random() < h * DT:
            dur = self.r.uniform(6, 20)
            self.lapse_until = self.t + dur
            self.lapses.append((self.t, self.t + dur))

    # ---------------------------------------------------------- eye tracker samples (30 Hz)
    def eye_step(self):
        r = self.r
        n = int(round(DT * EYE_HZ))
        for i in range(n):
            te = self.t + i / EYE_HZ
            self.gaze_left -= 1 / EYE_HZ
            if self.gaze_left <= 0:
                self.gaze, self.gaze_left = self.pick_gaze()
                self.fix_id += 1
                self.fix_start = te
            if self.gaze in self.look:
                self.look[self.gaze] = te
            if not self.eye_ok:
                continue
            if te < self.drop_until:
                continue
            if r.random() < self.drop_rate / EYE_HZ:
                self.drop_until = te + r.uniform(0.1, 0.8)
                continue
            blink = False
            if te >= self.next_blink:
                blink = te < self.next_blink + 0.2
                if not blink:
                    rate = self.tr["blink_rate"] * (1 - 0.15 * clamp(self.wl, -1, 2))
                    self.next_blink = te + r.expovariate(max(rate, 4) / 60)
            q = clamp(r.gauss(self.tr["eye_q"], 0.18), 0, 1)
            valid = not blink and q >= 0.3
            pupil = self.tr["pupil"] + 0.35 * self.wl + r.gauss(0, 0.12)
            row = {"t": te, "blink": blink, "q": 0.0 if blink else q, "pupil": pupil, "aoi": "", "x": None, "y": None,
                   "fix": 0}
            if valid and self.gaze != "none":
                saccade = te - self.fix_start < 0.05
                row["fix"] = 0 if saccade else self.fix_id
                if self.gaze == "outside":
                    row["aoi"] = "OTW"
                else:
                    _, x1, y1, x2, y2 = ZONES[self.gaze]
                    row["aoi"] = "Instruments"
                    row["x"] = r.uniform(x1 + 10, x2 - 10)
                    row["y"] = r.uniform(y1 + 10, y2 - 10)
            self.eye.append(row)

    # ---------------------------------------------------------- aircraft
    def fly(self, bank_cmd, pitch_cmd, thr_cmd):
        r = self.r
        if self.on_ground:
            self.bank = 0.0
            self.thr += (thr_cmd - self.thr) * min(1, DT / 0.8)
            acc = 2.8 * self.thr - 0.006 * self.ias ** 1.5 if self.thr > 0.2 else -1.5
            self.ias = max(0.0, self.ias + acc * DT)
            self.pitch = 0.7
            self.vs = 0.0
            self.rpm = 650 + 1800 * self.thr + r.gauss(0, 8)
            return
        c = 1 / math.cos(math.radians(clamp(self.bank, -70, 70)))
        self.bank += (bank_cmd - self.bank) * DT / 0.9 + r.gauss(0, 0.25)
        self.pitch += (pitch_cmd - self.pitch) * DT / 0.7
        pitch0 = 1.5 + (95 - self.ias) * 0.15 + 6 * (c - 1) - 0.08 * self.flaps
        vs_t = 101.3 * self.ias * math.sin(math.radians(self.pitch - pitch0))
        self.vs += (clamp(vs_t, -3000, 3000) - self.vs) * DT / 1.5
        thrust = 6.0 * self.thr * (1 - self.ias / 170)
        drag = 1.6 * (self.ias / 100) ** 2 * (1 + 0.6 * (c - 1)) + 0.04 * self.flaps
        self.ias += (thrust - drag - 2.5 * self.vs / 1000) * DT
        self.ias = max(self.ias, 35)
        self.alt += self.vs / 60 * DT
        self.hdg = (self.hdg + 1091 * math.tan(math.radians(self.bank)) / max(self.ias, 40) * DT) % 360
        self.thr += (thr_cmd - self.thr) * min(1, DT / 1.0)
        self.rpm = 900 + 1500 * self.thr + 9.5 * (self.ias - 80) + r.gauss(0, 10)

    def gust(self):
        if self.on_ground or self.r.random() >= self.turb / 150 * DT:
            return
        self.ias += self.r.choice([-1, 1]) * self.r.uniform(5, 12)
        self.bank += self.r.choice([-1, 1]) * self.r.uniform(3, 10)
        self.gusts.append(self.t)

    # ---------------------------------------------------------- one step: record, check, speak
    def step(self, bank_cmd, pitch_cmd, thr_cmd):
        self.workload()
        self.maybe_lapse()
        self.gust()
        self.fly(bank_cmd, pitch_cmd, thr_cmd)
        self.eye_step()
        e = self.r.gauss
        cur = {"t": self.t0 + self.t, "phase": self.phase, "ias": self.ias + e(0, 0.3), "alt_msl": self.alt + e(0, 2),
               "alt_agl": self.alt - 65, "vs": self.vs + e(0, 15), "hdg": self.hdg, "bank": self.bank,
               "pitch": self.pitch + e(0, 0.1), "flaps_deg": self.flaps, "rpm": self.rpm, "throttle": self.thr,
               "on_ground": self.on_ground}
        self.elev = clamp((self.pitch - 2) / 25 + e(0, 0.02 + 0.03 * (1 - self.s)), -1, 1)
        self.ail = clamp(self.bank / 120 + e(0, 0.02 + 0.03 * (1 - self.s)), -1, 1)
        self.rud = clamp(e(0, 0.02), -1, 1)
        cur.update(elev=self.elev, ail=self.ail, rud=self.rud)
        self.rows.append(cur)
        for f in self.ev.step(cur) or []:
            if f["severity"] != "warning" or self.t - self.spoken.get(f["rule_id"], -99) < 30 or self.t - self.last_any < 15:
                continue
            self.spoken[f["rule_id"]] = self.last_any = self.t
            self.say("SOP_RULE", f"{f['title']}: {f['value_text']}", {k: f.get(k) for k in
                     ("rule_id", "title", "metric", "value", "requirement", "severity")})
            role = {"ias": "airspeed", "rpm": "tach", "flaps_deg": "outside", "bank": "attitude",
                    "alt_msl": "altimeter"}.get(f.get("metric"), "airspeed")
            self.forced = (role, self.t + self.r.uniform(0.7, 2.0))
        self.t += DT

    def say(self, code, text, data=None, severity="caution"):
        self.calls.append({"t": self.t, "code": code, "said": text, "details": data, "phase": self.phase,
                           "severity": severity})

    def set_phase(self, ph, kind="phase"):
        if self.events:
            self.events[-1]["t1"] = self.t
        self.phase = ph
        self.events.append({"event_id": ph, "kind": kind, "t0": self.t, "t1": None})
        if ph in STEP_LINES:
            self.say("FAM_STEP" if self.lesson == "basic04_steep" else "PHASE", STEP_LINES[ph], {"step": ph})

    def finish(self):
        if self.events:
            self.events[-1]["t1"] = self.t


# ======================================================================= the two lessons
def fly_steep(sim: Sim):
    r, s, tr = sim.r, sim.s, sim.tr
    sim.on_ground = False
    sim.alt, sim.ias, sim.hdg, sim.thr = r.uniform(2950, 3050), 95.0, 90.0, 0.7
    sim.pitch = 2.0
    if tr["flaps_habit"] and r.random() < 0.7:
        sim.flaps = 10.0                                       # turns flown with flaps 10 (110 kt limit)
    elif r.random() < 0.12 * (1 - s) + 0.02:
        sim.flaps = r.choice([20.0, 30.0])                     # a lot of flap left out: 85 kt limit
    else:
        sim.flaps = 0.0
    alt_tgt = sim.alt
    base_thr = 1.0 if tr["full_power"] and r.random() < 0.7 else r.uniform(0.72, 0.85)
    if sim.flaps > 10:
        base_thr = r.uniform(0.5, 0.62)
    sim.set_phase("BRIEFING")
    for _ in range(int(r.uniform(25, 70) / DT)):               # MAVIS holds it level while briefing
        sim.step(0.0, 1.5 + (95 - sim.ias) * 0.15 - 0.08 * sim.flaps + (alt_tgt - sim.alt) * 0.01, 0.7)
    for step, bank_t, turn in STEEP_STEPS:
        sim.set_phase(step)
        steep = abs(bank_t) > 40
        thr_t = min(1.0, base_thr + (0.12 if steep else 0.0))
        start_hdg, rolled_out, settle = sim.hdg, None, r.uniform(3, 10)
        bias = r.gauss(0, 4 * (1 - s))                          # this pilot's bank error in this turn
        while True:
            c = 1 / math.cos(math.radians(clamp(sim.bank, -70, 70)))
            sim.pitch_drift += -sim.pitch_drift / 20 * DT + r.gauss(0, 0.25 + 0.45 * (1 - s)
                                                                    + (0.2 * max(sim.wl, 0) if not sim.null else 0))
            sim.pitch_drift = clamp(sim.pitch_drift, -5, 5)
            # pitch: hold height, from what the altimeter / VSI / outside last showed
            k = sim.seen("altimeter", "vsi", "outside")
            level = 1.5 + (95 - sim.ias) * 0.15 + 6 * (c - 1) * (0.3 + 0.7 * s) - 0.08 * sim.flaps
            corr = clamp((alt_tgt - sim.alt) * 0.02 - sim.vs * 0.003, -6, 6) * k
            pitch_cmd = level + corr + sim.pitch_drift
            # power: back off when the ASI / tach shows too much
            kp = sim.seen("airspeed", "tach")
            over = max(0.0, sim.ias - 105) / 20 + max(0.0, sim.rpm - 2550) / 400
            thr_cmd = clamp(thr_t - over * kp * (0.5 + 0.5 * s), 0.45, 1.0)
            if sim.t - sim.events[-1]["t0"] < settle:
                bank_cmd = 0.0                                    # listening to the instruction
            elif rolled_out is None:
                kb = sim.seen("attitude", "outside", "turn", mem=6)
                bank_cmd = bank_t + bias * (1.3 - kb)
                done = abs((sim.hdg - start_hdg + 540) % 360 - 180)
                if done >= turn - 8 * (1 - s) - 5 or sim.t - sim.events[-1]["t0"] > 120:
                    rolled_out = sim.t
            else:
                bank_cmd = 0.0
                if sim.t - rolled_out > r.uniform(4, 7):
                    break
            sim.step(bank_cmd, pitch_cmd, thr_cmd)
        alt_tgt = alt_tgt if abs(sim.alt - alt_tgt) < 300 else sim.alt
    sim.set_phase("DEBRIEF")
    for _ in range(int(r.uniform(15, 40) / DT)):
        sim.step(0.0, 1.5 + (95 - sim.ias) * 0.15 - 0.08 * sim.flaps, 0.65)
    sim.finish()


def fly_takeoff(sim: Sim):
    r, s, tr = sim.r, sim.s, sim.tr
    sim.on_ground, sim.alt, sim.hdg = True, 47.0, 22.0
    sim.set_phase("BRIEFING")
    for _ in range(int(r.uniform(15, 30) / DT)):
        sim.step(0, 0, 0)
    sim.set_phase("PRE_TAKEOFF")
    mistake = r.random() < 0.25 * (1 - s) + 0.03
    sim.flaps = 20.0 if mistake else r.choice([0.0, 10.0, 10.0])
    fixed_at = None
    for _ in range(int(r.uniform(25, 60) / DT)):
        if mistake and fixed_at is None and sim.calls and sim.calls[-1]["code"] == "SOP_RULE":
            fixed_at = sim.t + r.uniform(3, 8)                   # MAVIS said it: set them back to 10
        if fixed_at is not None and sim.t >= fixed_at:
            sim.flaps = 10.0
        sim.step(0, 0, 0.0)
    sim.set_phase("TAKEOFF_ROLL")
    vr = 55 + r.gauss(0, 1 + 4 * (1 - s))
    while sim.ias < vr and sim.t < 400:
        if fixed_at is not None and sim.t >= fixed_at:
            sim.flaps = 10.0
        sim.step(0, 0, 1.0)
    sim.on_ground = False
    sim.set_phase("CLIMB_OUT")
    over = r.gauss(2.5 * (1 - s), 1.5)                        # over-rotation at lift-off
    pitch_hold = 9.0 + over
    alt_cross = r.uniform(700, 1000)
    flaps_up_at = r.uniform(250, 500)
    thr = 1.0
    while sim.alt < alt_cross + 47 and sim.t < 600:
        k = sim.seen("airspeed", mem=3 + 3 * s)
        pitch_hold += clamp((sim.ias - 75) * 0.08, -1.0, 1.0) * k * DT * (1 + s)
        sim.pitch_drift += -sim.pitch_drift / 15 * DT + r.gauss(0, 0.2 + 0.35 * (1 - s)
                                                                + (0.15 * max(sim.wl, 0) if not sim.null else 0))
        if sim.alt - 47 > flaps_up_at:
            sim.flaps = 0.0
        sim.step(r.gauss(0, 1), clamp(pitch_hold + sim.pitch_drift, 0, 25), thr)
    if r.random() < 0.3:
        sim.set_phase("CROSSWIND")
        start = sim.hdg
        while abs((sim.hdg - start + 540) % 360 - 180) < 85 and sim.t < 700:
            sim.step(-20 - 6 * (1 - s), pitch_hold - 2 + sim.pitch_drift, 0.9)
    sim.set_phase("DEBRIEF")
    for _ in range(int(r.uniform(15, 30) / DT)):
        sim.step(0, 1.5 + (95 - sim.ias) * 0.15, 0.75)
    sim.finish()


# ======================================================================= writing
def cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if isinstance(v, float):
        return f"{v:.6g}" if abs(v) < 1e5 else f"{v:.10g}"
    return v


class Out:
    def __init__(self, d: Path):
        d.mkdir(parents=True, exist_ok=True)
        self.d, self.files = d, {}

    def w(self, name, header):
        if name not in self.files:
            f = open(self.d / name, "w", newline="", encoding="utf-8")
            wr = csv.writer(f)
            wr.writerow(header)
            self.files[name] = (f, wr, header)
        return self.files[name][1]

    def row(self, name, d: dict):
        f, wr, header = self.files[name]
        wr.writerow([cell(d.get(k)) for k in header])

    def close(self):
        for f, _, _ in self.files.values():
            f.close()


H = {
    "sessions.csv": ["id", "aircraft", "sim_source", "started_at", "ended_at", "created_at", "lesson_id", "mode", "source",
                     "eye_clock_corrected", "school_id", "aircraft_profile", "sim_adapter", "mavis_version",
                     "instructor_key", "trainee_key"],
    "people.csv": ["key", "role", "instructor_key", "school_id"],
    "session_flights.csv": ["session_id", "flight", "lesson_id", "title", "curriculum", "module", "mode", "start_ts",
                            "end_ts", "outcome"],
    "flight_events.csv": ["session_id", "seq", "flight", "event_id", "label", "kind", "phase", "attempt", "start_ts",
                          "end_ts", "outcome"],
    "flight_data.csv": ["session_id", "ts", "altitude_ft", "airspeed_kt", "vertical_speed_fpm", "heading_true_deg",
                        "pitch_deg", "bank_deg", "throttle_pct", "elevator_position", "rudder_position",
                        "flaps_handle_pct", "sim_running", "sim_paused", "phase", "rpm", "aileron_position", "flaps_deg",
                        "on_ground"],
    "eye_tracking_data.csv": ["session_id", "ts", "gaze_dir_x", "gaze_dir_y", "gaze_dir_z", "gaze_point_x", "gaze_point_y",
                              "pupil_diam_left_mm", "pupil_diam_right_mm", "blink", "gaze_quality", "aoi",
                              "fixation_id", "pupil_raw_m", "pupil_raw_q"],
    "coaching_events.csv": ["session_id", "ts", "code", "severity", "who", "phase", "said", "details"],
    "flight_evaluations.csv": ["id", "session_id", "source", "strictness", "strictness_why", "aircraft_profile",
                               "lesson_id", "lesson_type", "elevation_ft", "rule_set_ids", "rules", "summary",
                               "n_samples", "t_first", "t_last", "created_at", "signed_off_at", "signed_off_by_key",
                               "signed_off_via", "review_seconds", "seen_share"],
    "rule_results.csv": ["evaluation_id", "session_id", "rule_id", "sort_order", "title", "kind", "severity", "metric",
                         "layer", "requirement", "verdict", "summary", "metrics", "violations", "checks",
                         "source_quote", "source_page", "instructor_verdict", "instructor_note", "reviewed_at",
                         "reviewed_by_key"],
    "truth.csv": ["session_id", "trainee_key", "flight_no", "lesson_id", "skill", "discipline", "turbulence",
                  "full_power", "flaps_habit", "flaps_mistake", "eye_tracker", "lapses", "gusts", "breaches",
                  "null_world"],
}

LESSON_TITLE = {"basic04_steep": ("Steep Turns", "Basic Flight"), "basic06_takeoff": ("Take-off", "Basic Flight")}


def near_miss(res: dict, rule: dict) -> bool:
    """Every breach of this rule within 10 % of its limit (the sign-off checklist's near miss)."""
    lim = [x for x in (rule.get("min_value"), rule.get("max_value")) if x is not None]
    if not lim or not res["violations"]:
        return False
    span = max(abs(l) for l in lim) * 0.1
    return all(min(abs((v.get("peak") or 0) - l) for l in lim) <= span for v in res["violations"])


def generate(flights=300, seed=7, null=False, lessons=None, mavis=None):
    """Made-up flights in memory. -> (people, iterator of flights); people = (school, instructors, trainees).
    Each flight: {session_id, trainee, instructor, school, when, end, lesson, rules (the lesson's rule set),
    mode, skill, flight_no, sim (Sim: rows, eye, calls, events, lapses, gusts, eye_ok, turb), results (MAVIS's
    post-flight check, with the instructor's override in instructor_verdict), evaluation {id, signed,
    signed_off_at, review_seconds, seen_share}, causes [{rule, t, cause}]}. Same seed -> same flights."""
    global MAVIS
    MAVIS = Path(mavis) if mavis else HERE.parents[1] / "MAVIS" / "ai-instructor"
    if str(MAVIS) not in sys.path:
        sys.path.insert(0, str(MAVIS))
    from sop.evaluate import evaluate
    lessons = lessons or json.loads((HERE / "real_rules.json").read_text())
    rnd = random.Random(seed)
    school, instr, trainees = make_people(rnd)

    def it():
        flown: dict[str, list] = {}
        for when, tr in schedule(rnd, trainees, flights):
            prev = flown.setdefault(tr["key"], [])
            k = len(prev)
            skill = tr["skill0"] + (0.95 - tr["skill0"]) * (1 - math.exp(-k / tr["learn"]))
            if prev and (when - prev[-1]).days >= 14:
                skill -= 0.08                                      # rusty after a break
            skill = clamp(skill + rnd.gauss(0, 0.04), 0.02, 0.98)
            prev.append(when)
            lesson = rnd.choices(["basic04_steep", "basic06_takeoff"], [0.58, 0.42])[0]
            L = lessons[lesson]
            sid = str(uuid.UUID(int=rnd.getrandbits(128), version=4))
            frnd = random.Random(rnd.getrandbits(64))
            sim = Sim(frnd, tr, skill, lesson, L["rules"], when.timestamp(), null, turb=frnd.uniform(0, 1.6))
            (fly_steep if lesson == "basic04_steep" else fly_takeoff)(sim)
            end = when + timedelta(seconds=sim.t)
            mode = rnd.choices(["trainee", "visitor", "pilot"], [0.85, 0.1, 0.05])[0]
            # the post-flight check (the same engine, over the recorded samples)
            res = evaluate(L["rules"], sim.rows, "standard")
            eid = str(uuid.UUID(int=rnd.getrandbits(128), version=4))
            inst = next(i for i in instr if i["key"] == tr["instructor"])
            signed = rnd.random() < 0.85
            ev = {"id": eid, "signed": signed}
            ev["signed_off_at"] = end + timedelta(hours=rnd.uniform(2, 30)) if signed else None
            ev["review_seconds"] = rnd.uniform(90, 400) if signed else None
            ev["seen_share"] = rnd.uniform(0.5, 1.0) if signed else None
            rules_by_id = {r.get("id"): r for r in L["rules"]}
            causes = []
            for x in res:
                x["instructor_verdict"] = x["instructor_note"] = x["reviewed_at"] = None
                if x["verdict"] == "fail" and x["kind"] in ("limit", "band"):
                    p = (0.3 if near_miss(x, rules_by_id.get(x["rule_id"], {})) else 0.05) * inst["strict"]
                    if signed and rnd.random() < p:
                        x["instructor_verdict"], x["instructor_note"] = "pass", "Checklist: not a breach"
                        x["reviewed_at"] = end + timedelta(hours=3)
                for v in x["violations"]:
                    t0 = v["t0"] - when.timestamp()
                    why = ("lapse" if any(a <= t0 <= b for a, b in sim.lapses) else
                           "gust" if any(0 <= t0 - g <= 4 for g in sim.gusts) else "drift")
                    causes.append({"rule": x["title"], "t": round(t0, 1), "cause": why})
            yield {"session_id": sid, "trainee": tr, "instructor": inst, "school": school, "when": when, "end": end,
                   "lesson": lesson, "rules": L, "mode": mode, "skill": skill, "flight_no": k + 1, "sim": sim,
                   "results": res, "evaluation": ev, "causes": causes, "null_world": null}

    return (school, instr, trainees), it()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--flights", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--null", action="store_true", help="gaze and workload carry no signal (leak check)")
    ap.add_argument("--rules", default=str(HERE / "real_rules.json"), help="rule sets per lesson (from a real export)")
    ap.add_argument("--mavis", default=str(HERE.parents[1] / "MAVIS" / "ai-instructor"),
                    help="MAVIS/ai-instructor folder (its sop/evaluate.py checks the flights)")
    a = ap.parse_args()
    (school, instr, trainees), flights = generate(a.flights, a.seed, a.null, json.loads(Path(a.rules).read_text()),
                                                  a.mavis)
    from sop.evaluate import summarize
    out = Out(Path(a.out))
    for name, h in H.items():
        out.w(name, h)
    for p in instr + trainees:
        out.row("people.csv", {"key": p["key"], "role": p["role"], "instructor_key": p.get("instructor"),
                               "school_id": school})
    for n, f in enumerate(flights):
        sid, tr, when, end, lesson, L, sim = (f["session_id"], f["trainee"], f["when"], f["end"], f["lesson"],
                                              f["rules"], f["sim"])
        mode, inst, ev, res = f["mode"], f["instructor"], f["evaluation"], f["results"]
        out.row("sessions.csv", {"id": sid, "aircraft": "Cessna Skyhawk Asobo", "sim_source": "MSFS", "started_at": when,
                                 "ended_at": end, "created_at": when, "lesson_id": lesson, "mode": mode, "source": "mavis",
                                 "eye_clock_corrected": True if sim.eye_ok else None, "school_id": school,
                                 "aircraft_profile": L["aircraft_profile"], "sim_adapter": "msfs",
                                 "mavis_version": "0.2.0", "instructor_key": tr["instructor"], "trainee_key": tr["key"]})
        title, module = LESSON_TITLE[lesson]
        out.row("session_flights.csv", {"session_id": sid, "flight": 1, "lesson_id": lesson, "title": title,
                                        "curriculum": "lesson", "module": module, "mode": mode, "start_ts": when,
                                        "end_ts": end, "outcome": "completed"})
        for i, e in enumerate(sim.events):
            out.row("flight_events.csv", {"session_id": sid, "seq": i, "flight": 1, "event_id": e["event_id"],
                                          "label": e["event_id"].replace("_", " ").capitalize(), "kind": e["kind"],
                                          "phase": e["event_id"], "attempt": 1,
                                          "start_ts": when + timedelta(seconds=e["t0"]),
                                          "end_ts": when + timedelta(seconds=e["t1"]), "outcome": "completed"})
        ts = lambda t: datetime.fromtimestamp(t, tz=timezone.utc)   # noqa: E731
        for x in sim.rows:
            out.row("flight_data.csv", {"session_id": sid, "ts": ts(x["t"]), "altitude_ft": x["alt_msl"],
                                        "airspeed_kt": x["ias"], "vertical_speed_fpm": x["vs"],
                                        "heading_true_deg": x["hdg"], "pitch_deg": x["pitch"], "bank_deg": x["bank"],
                                        "throttle_pct": x["throttle"] * 100, "elevator_position": x["elev"],
                                        "rudder_position": x["rud"], "flaps_handle_pct": x["flaps_deg"] / 30 * 100,
                                        "sim_running": True, "sim_paused": False, "phase": x["phase"], "rpm": x["rpm"],
                                        "aileron_position": x["ail"], "flaps_deg": x["flaps_deg"],
                                        "on_ground": x["on_ground"]})
        for e in sim.eye:
            out.row("eye_tracking_data.csv", {
                "session_id": sid, "ts": ts(when.timestamp() + e["t"]), "gaze_dir_x": 0.02, "gaze_dir_y": -0.03,
                "gaze_dir_z": -0.999, "gaze_point_x": e["x"], "gaze_point_y": e["y"], "pupil_diam_left_mm": e["pupil"],
                "pupil_diam_right_mm": e["pupil"] * 0.95, "blink": e["blink"], "gaze_quality": e["q"],
                "aoi": e["aoi"], "fixation_id": e["fix"], "pupil_raw_m": e["pupil"] / 1000, "pupil_raw_q": 0.7})
        for c in sim.calls:
            out.row("coaching_events.csv", {"session_id": sid, "ts": ts(when.timestamp() + c["t"]), "code": c["code"],
                                            "severity": "warning" if c["code"] == "SOP_RULE" else "info",
                                            "who": "coach", "phase": c["phase"], "said": c["said"],
                                            "details": c["details"]})
        out.row("flight_evaluations.csv", {
            "id": ev["id"], "session_id": sid, "source": "postflight", "strictness": "standard",
            "strictness_why": "default", "aircraft_profile": L["aircraft_profile"], "lesson_id": lesson,
            "lesson_type": L["lesson_type"], "elevation_ft": L["elevation_ft"],
            "rule_set_ids": json.loads(L["rule_set_ids"]), "rules": L["rules"], "summary": summarize(res),
            "n_samples": len(sim.rows), "t_first": when, "t_last": end, "created_at": end + timedelta(seconds=5),
            "signed_off_at": ev["signed_off_at"], "signed_off_by_key": inst["key"] if ev["signed"] else None,
            "signed_off_via": "queue" if ev["signed"] else None, "review_seconds": ev["review_seconds"],
            "seen_share": ev["seen_share"]})
        for i, x in enumerate(res):
            out.row("rule_results.csv", {
                "evaluation_id": ev["id"], "session_id": sid, "rule_id": x["rule_id"], "sort_order": i,
                "title": x["title"], "kind": x["kind"], "severity": x["severity"], "metric": x["metric"],
                "layer": x.get("layer"), "requirement": x["requirement"], "verdict": x["verdict"],
                "summary": x["summary"], "metrics": x["metrics"], "violations": x["violations"], "checks": x["checks"],
                "source_quote": x.get("source_quote"), "source_page": x.get("source_page"),
                "instructor_verdict": x["instructor_verdict"], "instructor_note": x["instructor_note"],
                "reviewed_at": x["reviewed_at"], "reviewed_by_key": inst["key"] if x["instructor_verdict"] else None})
        out.row("truth.csv", {"session_id": sid, "trainee_key": tr["key"], "flight_no": f["flight_no"],
                              "lesson_id": lesson, "skill": round(f["skill"], 3), "discipline": round(tr["discipline"], 3),
                              "turbulence": round(sim.turb, 2), "full_power": tr["full_power"],
                              "flaps_habit": tr["flaps_habit"],
                              "flaps_mistake": lesson == "basic06_takeoff" and any(
                                  r["flaps_deg"] > 10 for r in sim.rows),
                              "eye_tracker": sim.eye_ok, "lapses": [[round(a, 1), round(b, 1)] for a, b in sim.lapses],
                              "gusts": [round(g, 1) for g in sim.gusts], "breaches": f["causes"], "null_world": a.null})
        if (n + 1) % 25 == 0:
            print(f"{n + 1} flights", flush=True)
    out.close()
    (Path(a.out) / "aoi_zones.csv").write_text("name,x1,y1,x2,y2\n" + "".join(
        f"{n},{x1},{y1},{x2},{y2}\n" for n, x1, y1, x2, y2 in ZONES.values()))
    (Path(a.out) / "manifest.json").write_text(json.dumps({
        "format": "raw-1", "synthetic": True, "generator": "synth_flights.py", "seed": a.seed, "flights": a.flights,
        "null_world": a.null, "note": "MADE-UP DATA for testing the ML pipeline -- not real flights"}, indent=2))


MAVIS = None
if __name__ == "__main__":
    main()
