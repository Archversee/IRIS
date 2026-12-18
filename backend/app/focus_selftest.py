"""Self-test for focus goals (app/focus.py) -- no database.

Run:  python -m app.focus_selftest      (from backend/)
"""
from __future__ import annotations

import sys

from .focus import clean_new, rule_outcome, streak_of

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

    print("\n" + ("all passed" if not _fails else f"{_fails} FAILED"))
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
