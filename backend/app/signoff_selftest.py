"""Self-test for the sign-off checklist (app/signoff.py) -- no database.

Run:  python -m app.signoff_selftest      (from backend/)
"""
from __future__ import annotations

import sys

from .signoff import flag_callouts, overshoot, pick_items, sort_key, to_assess

_fails = 0
T0 = 1_700_000_000.0


def check(name, cond, extra=""):
    global _fails
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    _fails += 0 if cond else 1


def call(i, t, code="SPEED_FAST", reaction=2.0, helped=True, data=None):
    return {"id": i, "t": T0 + t, "code": code, "reaction_s": reaction, "helped": helped, "data": data or {},
            "message": f"callout {i}", "phase": "DOWNWIND"}


def main() -> int:
    # ---- near misses
    band = {"kind": "band", "metric": "ias", "target": 70, "tol_hi": 10, "tol_lo": 5}
    check("band: 81 kt is 1 kt past +10", overshoot(band, 81) == (1.0, 10.0), overshoot(band, 81))
    check("band: low side uses tol_lo", overshoot(band, 64) == (1.0, 5.0), overshoot(band, 64))
    check("band: lenient x1.5", overshoot(band, 86, 1.5) == (1.0, 15.0), overshoot(band, 86, 1.5))
    check("band: one-sided rule, other side -> None",
          overshoot({"kind": "band", "metric": "ias", "target": 70, "tol_hi": 10}, 60) is None)
    hdg = {"kind": "band", "metric": "hdg", "target": 355, "tol_hi": 10, "tol_lo": 10}
    check("band: heading wraps (6 deg = 1 past)", overshoot(hdg, 6) == (1.0, 10.0), overshoot(hdg, 6))
    lim = {"kind": "limit", "metric": "ias", "max_value": 85}
    check("limit: 86 kt is 1 past, tolerance 10", overshoot(lim, 86) == (1.0, 10.0), overshoot(lim, 86))
    check("limit: unknown metric -> None", overshoot({"kind": "limit", "metric": "zzz", "max_value": 1}, 2) is None)
    check("event rule -> None", overshoot({"kind": "event", "metric": "ias"}, 80) is None)

    rules = {1: band, 2: lim, 3: {"kind": "limit", "metric": "bank", "max_value": 30}}
    results = [
        # caution band: one near miss (81 kt) and one clear breach (95 kt)
        {"id": 11, "rule_id": 1, "title": "Final speed", "verdict": "fail", "severity": "caution", "metric": "ias",
         "violations": [{"t0": T0 + 100, "peak": 81}, {"t0": T0 + 200, "peak": 95}]},
        # warning limit: every breach is an item, near or not
        {"id": 12, "rule_id": 2, "title": "Vfe", "verdict": "fail", "severity": "warning", "metric": "ias",
         "violations": [{"t0": T0 + 300, "peak": 99}]},
        # met, to assess, not tested, plain not applicable
        {"id": 13, "rule_id": 3, "title": "Bank", "verdict": "pass", "severity": "caution", "metric": "bank", "violations": []},
        {"id": 14, "title": "Radio call", "verdict": "instructor", "violations": []},
        {"id": 15, "title": "Flap speed", "verdict": "not_applicable", "metrics": {"not_tested": "Not tested"}, "violations": []},
        {"id": 16, "title": "Night", "verdict": "not_applicable", "summary": "phase never flown", "violations": []},
    ]
    check("to assess: instructor / not tested only",
          [r["id"] for r in results if to_assess(r)] == [14, 15], [r["id"] for r in results if to_assess(r)])

    items = pick_items(results, rules, "standard", [], None, {"has_eye": True, "eye_coverage": 0.95,
                                                              "clock_measured": True}, "s1")
    keys = sorted(i["key"] for i in items)
    check("items: 2 to assess + near miss + warning, no clear caution breach",
          keys == ["assess:14", "assess:15", "breach:11:0", "breach:12:0"], keys)
    nm = next(i for i in items if i["key"] == "breach:11:0")
    check("near miss reason and context", nm["reason"] == "near_miss" and nm["context"]["near_miss"], nm)
    check("warning reason", next(i for i in items if i["key"] == "breach:12:0")["reason"] == "warning")
    # lenient (x1.5): +15 kt; 86.5 kt is 1.5 kt past = exactly 10 %, still a near miss; 88 kt isn't
    len_res = [dict(results[0], violations=[{"t0": T0 + 100, "peak": 86.5}, {"t0": T0 + 200, "peak": 88}])]
    lenient = pick_items(len_res, rules, "lenient", [], None, {"has_eye": True, "eye_coverage": 1, "clock_measured": True}, "s1")
    check("lenient tolerance: 10 % of 15 kt", sorted(i["key"] for i in lenient) == ["breach:11:0"],
          sorted(i["key"] for i in lenient))

    # ---- callouts
    viol = [{"t0": T0 + 108, "metric": "ias", "title": "Final speed"}, {"t0": T0 + 500, "metric": "bank", "title": "Bank"}]
    calls = [call(1, 0, reaction=None, helped=False),              # ignored
             call(2, 100),                                          # speed breach 8 s later: late
             call(3, 490, code="ALT_LOW"),                          # bank breach 10 s later: not about it
             call(4, 600), call(5, 610), call(6, 620),              # burst
             call(7, 800), call(8, 900), call(9, 1000), call(10, 1100)]   # quiet: 2 picked at random
    out = {c["coaching_event_id"]: c for c in flag_callouts(calls, viol, "s1")}
    check("ignored", out.get(1, {}).get("reason") == "ignored", out.get(1))
    check("late (breach of what it was about)", out.get(2, {}).get("reason") == "late"
          and out[2]["context"]["breach_followed"] == "Final speed", out.get(2))
    check("not late when the breach is about something else", 3 not in out or out[3]["reason"] == "random", out.get(3))
    check("burst: all three", all(out.get(i, {}).get("reason") == "burst" for i in (4, 5, 6)), [out.get(i) for i in (4, 5, 6)])
    rnd = [i for i, c in out.items() if c["picked_by"] == "random"]
    check("exactly 2 random picks", len(rnd) == 2, rnd)
    again = {c["coaching_event_id"] for c in flag_callouts(list(reversed(calls)), viol, "s1")}
    check("random picks are stable for a flight", again == set(out), (again, set(out)))
    few = flag_callouts([call(1, 0), call(2, 400)], [], "s2")
    check("3 or fewer callouts: all of them", {c["coaching_event_id"] for c in few} == {1, 2}
          and all(c["reason"] == "few" for c in few), few)
    sop = flag_callouts([call(1, 0, code="SOP_RULE", data={"metric": "bank"}), call(2, 400), call(3, 800), call(4, 1200)],
                        [{"t0": T0 + 5, "metric": "bank", "title": "Bank"}], "s3")
    check("SOP_RULE callout matched by its metric", any(c["coaching_event_id"] == 1 and "late" in c["reason"] for c in sop), sop)

    # ---- MAVIS's voice: a cut-off callout is asked about; how it was said
    from .signoff import voice_of
    vc = flag_callouts([call(1, 0) | {"voice": {"status": "cut"}}, call(2, 400), call(3, 800), call(4, 1200)], [], "s6")
    check("cut-off callout flagged", any(c["coaching_event_id"] == 1 and "cut" in c["reason"] for c in vc), vc)
    clips = [{"line_t": T0, "t": T0 + 0.8, "status": "cut", "played_s": 1.2, "dur_s": 2.5, "cut_by": "BANK_STEEP",
              "heard": {"pc-1": T0 + 0.8, "tablet-2": T0 + 1.8}},
             {"line_t": T0, "t": None, "status": "not_said", "played_s": 0.0, "dur_s": 0.0, "cut_by": "BANK_STEEP"},
             {"line_t": T0 + 50, "t": T0 + 50.2, "status": "said", "played_s": 2.0, "dur_s": 2.0}]
    v = voice_of(clips, T0)
    check("voice: heard first on the PC, cut by bank", v["heard_t"] == T0 + 0.8 and v["status"] == "cut"
          and v["cut_by_label"] == "Bank too steep" and v["played_s"] == 1.2 and len(v["devices"]) == 2, v)
    check("voice: a line with no clips -> None", voice_of(clips, T0 + 10) is None)
    check("voice: said in full", voice_of(clips, T0 + 50)["status"] == "said")
    nv = voice_of([{"line_t": T0, "t": None, "status": "not_said", "played_s": 0.0, "dur_s": 0.0, "cut_by": "moved_on"}], T0)
    check("voice: never said", nv["status"] == "not_said" and nv["heard_t"] is None
          and nv["cut_by_label"] == "the lesson moving on", nv)

    # ---- debrief and data warnings
    it = pick_items([], {}, None, [], {"id": 7, "rating": None, "unsupported_numbers": []},
                    {"has_eye": True, "eye_coverage": 0.5, "clock_measured": False}, "s4")
    kinds = sorted((i["kind"], i["reason"]) for i in it)
    check("unrated debrief, low coverage, clock not measured",
          kinds == [("data", "eye_clock_unmeasured"), ("data", "low_eye_coverage"), ("debrief", "unrated")], kinds)
    it = pick_items([], {}, None, [], {"id": 7, "rating": "helpful", "unsupported_numbers": ["12"]}, {"has_eye": False}, "s4")
    kinds = sorted((i["kind"], i["reason"]) for i in it)
    check("rated debrief with unsupported numbers still asked; no eye data",
          kinds == [("data", "no_eye_data"), ("debrief", "unsupported_numbers")], kinds)
    it = pick_items([], {}, None, [], {"id": 7, "rating": "helpful", "unsupported_numbers": []},
                    {"has_eye": True, "eye_coverage": 0.9, "clock_measured": True}, "s4")
    check("rated clean debrief, good data: nothing", it == [], it)

    # ---- order: data, to assess, moments by time, debrief
    mixed = pick_items(results, rules, "standard", [call(1, 50), call(2, 250)], {"id": 7, "rating": None},
                       {"has_eye": True, "eye_coverage": 0.5, "clock_measured": True}, "s5")
    order = [i["key"] for i in sorted(mixed, key=sort_key)]
    check("display order", order == ["data:low_eye_coverage", "assess:15", "assess:14", "callout:1", "breach:11:0",
                                     "callout:2", "breach:12:0", "debrief:7"], order)

    # ---- what was seen
    from .signoff import merge, share_seen
    check("merge overlapping and touching", merge([(5, 10), (0, 3), (3, 4), (9, 12)]) == [(0, 4), (5, 12)],
          merge([(5, 10), (0, 3), (3, 4), (9, 12)]))
    check("share seen, clipped to the flight", share_seen([(-10, 25), (50, 75), (90, 200)], 0, 100) == 0.6,
          share_seen([(-10, 25), (50, 75), (90, 200)], 0, 100))
    check("share seen: nothing shown", share_seen([], 0, 100) == 0.0)
    check("share seen: no flight span", share_seen([(0, 1)], None, None) is None)

    print("\n" + ("all passed" if not _fails else f"{_fails} FAILED"))
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
