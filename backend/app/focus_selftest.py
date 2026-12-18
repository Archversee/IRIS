"""Self-test for focus goals (app/focus.py) -- no database.

Run:  python -m app.focus_selftest      (from backend/)
"""
from __future__ import annotations

import sys

from .focus import broken_rules, clean_new, rank_suggestions, rule_outcome, streak_of

_fails = 0


def check(name, cond, extra=""):
    global _fails
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    _fails += 0 if cond else 1


def main() -> int:
    res = [{"title": "Height", "verdict": "fail", "instructor_verdict": None, "violations": [{}, {}]},
           {"title": "Speed", "verdict": "fail", "instructor_verdict": "pass", "violations": [{}]},
           {"title": "Bank", "verdict": "pass", "instructor_verdict": None, "violations": []},
           {"title": "Flaps", "verdict": "not_applicable", "instructor_verdict": None, "violations": []}]
    check("broken twice", rule_outcome(res, "Height") == ("broken", 2))
    check("the instructor's verdict wins", rule_outcome(res, "Speed") == ("met", 0))
    check("met", rule_outcome(res, "Bank") == ("met", 0))
    check("didn't apply", rule_outcome(res, "Flaps") == ("not_applicable", 0))
    check("rule not in this lesson", rule_outcome(res, "Vfe") == ("not_applicable", 0))

    dup = [{"title": "Height in steep turns", "verdict": "pass", "violations": []},
           {"title": "  height in steep  turns.", "verdict": "fail", "violations": [{}, {}, {}]}]
    check("same rule worded slightly differently: counted together", rule_outcome(dup, "Height in Steep Turns") == ("broken", 3))
    check("... met when none broken", rule_outcome(dup[:1], "height in steep turns.") == ("met", 0))

    check("3 in a row -> achieved at the 3rd", streak_of(["met", "met", "met"]) == (3, 2))
    check("not applicable is skipped", streak_of(["met", "not_applicable", "met", "met"]) == (3, 3))
    check("broken starts again", streak_of(["met", "met", "broken", "met", "met"]) == (2, None))
    check("stays achieved if broken later", streak_of(["met", "met", "met", "broken"]) == (0, 2))
    check("nothing yet", streak_of([]) == (0, None))
    check("answers don't count either way", streak_of(["met", "still_working", "met", "came_back_left_closed", "met"]) == (3, 4))

    new = clean_new([{"text": "  Height in   steep turns ", "rule_title": "Height"}, {"text": "height in steep turns", "rule_title": "Height"},
                     {"text": ""}, {"text": "Smooth on the elevator"}, {"text": "a"}, {"text": "b"}])
    check("a repeat with the rule worded differently", len(clean_new([{"text": "Height", "rule_title": "Height."}, {"text": "height", "rule_title": "height"}])) == 1)
    check("trimmed, no blanks or repeats, at most 3", [n["text"] for n in new] == ["Height in steep turns", "Smooth on the elevator", "a"], new)
    check("rule link kept / none for typed", new[0]["rule_title"] == "Height" and new[1]["rule_title"] is None)

    # ---- suggested goals: came back, keeps happening, most broken
    flight = [{"title": "Speed on final", "verdict": "fail", "severity": "caution", "violations": [{}] * 5},
              {"title": "Bank", "verdict": "fail", "severity": "warning", "violations": [{}]},
              {"title": "Height", "verdict": "fail", "severity": "caution", "violations": [{}, {}]},
              {"title": "height.", "verdict": "fail", "severity": "advisory", "violations": [{}]},
              {"title": "Flaps", "verdict": "fail", "severity": "caution", "violations": [{}, {}, {}]},
              {"title": "Trim", "verdict": "fail", "severity": "caution", "violations": [{}]},
              {"title": "Met", "verdict": "pass", "violations": []},
              {"title": "Overridden", "verdict": "fail", "instructor_verdict": "pass", "violations": [{}]}]
    br = broken_rules(flight)
    check("broken rules: once each, overrides left out", sorted(br) == ["bank", "flaps", "height", "speed on final", "trim"], sorted(br))
    check("same rule worded differently: times added, most serious kept", br["height"]["times"] == 3 and br["height"]["rank"] == 1, br["height"])
    came = {"bank": {"id": 7, "text": "Keep the bank under 30", "status": "achieved", "done_at": "2026-12-12"}}
    recent = [{"height", "trim"}, {"height"}, {"speed on final"}]       # newest first; only 2 count
    got = rank_suggestions(br, {"flaps"}, came, recent)
    order = [(c["key"], c["reason"]) for c in got]
    check("order: came back, keeps happening (most flights first), then most broken",
          order == [("bank", "came_back"), ("height", "keeps_happening"), ("trim", "keeps_happening"), ("speed on final", "most_broken")], order)
    check("an open goal's rule left out", all(c["key"] != "flaps" for c in got))
    check("the first 2 are pre-filled", [c["suggested"] for c in got] == [True, True, False, False])
    check("came back keeps the old goal's text and id", got[0]["text"] == "Keep the bank under 30" and got[0]["goal"]["id"] == 7)
    check("keeps happening counts this flight", got[1]["flights_broken"] == 3 and got[1]["of_flights"] == 3, got[1])
    check("only 2 flights back count", next(c for c in got if c["key"] == "speed on final")["flights_broken"] == 1)
    first = rank_suggestions(br, set(), {}, [])
    check("first flight: just the most broken", [c["key"] for c in first[:2]] == ["speed on final", "flaps"] and
          all(c["reason"] == "most_broken" for c in first), [(c["key"], c["reason"]) for c in first])
    check("reopen id carried through", clean_new([{"text": "x", "rule_title": "Bank", "reopen_goal_id": "7"}])[0]["reopen_goal_id"] == 7)

    print("\n" + ("all passed" if not _fails else f"{_fails} FAILED"))
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
