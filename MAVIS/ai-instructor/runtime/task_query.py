"""'What's my task?' -- answered from the lesson's own to-do list.

Before this, a task question went to the chat model with only the phase name
and the airspeed / height / heading. The model never saw the step the trainee
was on, so it made up an instruction from the heading ("turn left 30
degrees") instead of naming the task. Now:

  * a task question ("what's my task", "what should I be doing", "what's
    next", "remind me what to do") is answered straight from the to-do card
    the trainee sees: the active step's title, its checklist lines, its
    targets and any "now roll the wings level" progress line. No model.
  * every other question still goes to the model, but now with the current
    step written into its prompt (task_summary), so "how do I do this?" is
    about the right exercise.
"""
from __future__ import annotations
import re

from coach import phrases

# What the trainee may say: optional "hey Mavis", the question, then optional
# "now" / "again" / "for this step". Anchored at both ends so "what should I
# do IF THE ENGINE FAILS" or "what's the target speed ON FINAL" stay questions
# for the model.
_NOUN = r"(?:task|job|step|exercise|goal|objective|mission|instructions?|targets?|to-?do|assignment)"
_ALTS = "|".join((
    # "what's my task", "what is the current step", "tell me my task", "repeat the instructions"
    r"(?:what(?:'?s| is| was| are|'?re)?|tell me|remind me(?: of| about)?|repeat|say again|give me)"
    r" (?:my|the|our|this|current)(?: current| next)? " + _NOUN,
    # "what task am I doing", "what step is this", "which exercise are we on"
    r"(?:what|which) " + _NOUN + r" (?:am i|are we|is (?:this|it))(?: on| doing| flying| at| in)?",
    # "what am I doing", "what should I be doing", "what do I need to do", "what am I supposed to fly"
    r"what (?:am i|are we|should i|should we|do i|do we|was i|were we|must i|can i)"
    r"(?: supposed| meant| going| gonna| need| have| got)?(?: to)?(?: be)?"
    r" (?:do|doing|fly|flying|working on|practi[sc]ing)",
    # "what's next", "what now", "now what"
    r"what(?:'?s| is) (?:next|up next|the next (?:step|task|exercise|one))",
    r"what now", r"now what",
    # "remind me what to do", "remind me what I'm doing"
    r"remind me what (?:to do|i'?m (?:supposed to be )?doing|i am doing|we'?re doing|i (?:should|need to|have to) (?:be )?do(?:ing)?)",
))
_FILL = (r"(?:[\s,]+(?:now|right now|then|here|again|next|currently|exactly|at the moment|"
         r"in this (?:step|exercise|lesson|part)|for (?:this|the) (?:step|exercise|lesson|part)|mavis))*")
TASK_QUERY_RE = re.compile(
    r"^\W*(?:(?:hey|hi|ok(?:ay)?|so|um+|uh+|and|sorry)[\s,]+)*(?:mavis[\s,]+)?"
    rf"(?:{_ALTS}){_FILL}\W*$", re.I)
NEXT_RE = re.compile(r"\bnext\b", re.I)


def is_task_query(text: str) -> bool:
    return bool(TASK_QUERY_RE.search((text or "").strip().lower()))


# circuit legs (lessons without a to-do list), as MAVIS says them
_LEGS = {"PRE_TAKEOFF": "lined up, ready for the take-off", "TAKEOFF_ROLL": "the take-off run",
         "CLIMB_OUT": "the climb out after take-off", "CROSSWIND": "the crosswind leg",
         "DOWNWIND": "the downwind leg", "BASE": "the base leg", "FINAL": "final approach",
         "FLARE_TOUCHDOWN": "the flare and touchdown", "ROLLOUT": "the landing roll",
         "GO_AROUND": "the go-around"}


def _todo(rt) -> tuple[dict | None, bool]:
    """(the to-do card, is it MAVIS's demonstration). The same card the pilot
    view shows (runtime/tick_steps.publish_state)."""
    demo = rt.demo_ctl.get("todo")
    eng = demo or rt.engine
    fn = getattr(eng, "todo", None)
    try:
        return (fn() if fn else None), demo is not None
    except Exception:            # a half-built engine mid lesson switch: no card
        return None, False


def _lc(title: str) -> str:
    """A step title said mid-sentence: "Straight & level" -> "straight and level"."""
    title = (title or "").replace(" & ", " and ")
    return title[:1].lower() + title[1:] if title and not title[:2].isupper() else title


def _step_text(row: dict) -> str:
    """'Steep turn left. Bank 45 degrees. Hold 2,000 feet.' as MAVIS says it."""
    lines = [ln.strip().rstrip(".") for ln in row.get("lines") or [] if ln and ln.strip()]
    said = ". ".join(lines)
    targets = phrases.spoken_targets(row.get("meters"), said=f"{row.get('title', '')} {said}")
    parts = [phrases.speakable(said) + "." if said else "", targets]
    prog = (row.get("progress") or "").strip()
    if prog and not prog.lower().startswith(("listen to mavis", "done")):
        parts.append("Right now: " + phrases.speakable(prog).rstrip(".") + ".")
    return " ".join(p for p in parts if p).strip()


def task_answer(rt, text: str = "") -> str:
    """The spoken answer to a task question, from the live to-do card."""
    if rt.session.get("free_flight"):
        return ("This is free flight, so there's no set task. "
                "Fly wherever you like, and ask me anything on the way.")
    want_next = bool(NEXT_RE.search(text or ""))
    card, demo = _todo(rt)
    steps = (card or {}).get("steps") or []
    if not steps:
        # a lesson without a to-do list (the circuit lessons): the leg we're on
        phase = getattr(rt.engine, "phase", None)
        leg = _LEGS.get(phase or "")
        if not leg:
            return ("We haven't started flying yet. Listen to the briefing, "
                    "then I'll tell you each step as we go.")
        tg = {}
        try:
            tg = rt.engine.targets() or {}
        except Exception:
            pass
        aims = [f"{tg['alt']:,.0f} feet" if tg.get("alt") else "",
                f"{tg['speed']:.0f} knots" if tg.get("speed") else "",
                f"flaps {tg['flaps']:.0f}" if tg.get("flaps") else ""]
        aims = [a for a in aims if a]
        return (f"We're on {leg} of the circuit." +
                (f" Aim for {', '.join(aims)}." if aims else "") +
                " I'll call each turn for you.")
    if card.get("complete"):
        return card.get("done_text") or "That's every step done. Well flown."
    cur = next((i for i, s in enumerate(steps) if s.get("status") == "active"), None)
    if cur is None:              # still in the briefing: nothing active yet
        first = next((s for s in steps if s.get("status") == "todo"), steps[0])
        return (f"We're still in the briefing. Your first task will be "
                f"{_lc(first.get('title', 'the first step'))}, and I'll talk you through it.")
    row = steps[cur]
    title = row.get("title") or "this step"
    nxt = next((s for s in steps[cur + 1:] if s.get("status") == "todo"), None)
    if demo:
        out = (f"Right now I'm demonstrating {_lc(title)}. "
               "Just watch for now, you'll fly it yourself after.")
    elif want_next:
        out = (f"Next up is {_lc(nxt['title'])}, once you've finished {_lc(title)}."
               if nxt else f"{title} is the last one, then we're done.")
        return out
    else:
        out = f"Your task right now is {_lc(title)}. {_step_text(row)}".strip()
    if want_next and nxt:
        out += f" After that comes {_lc(nxt['title'])}."
    return out


def task_summary(rt) -> str:
    """The current step in a line, for the chat model's prompt ('' if none)."""
    if rt.session.get("free_flight"):
        return "Free flight: no set task, the student flies wherever they like."
    card, demo = _todo(rt)
    steps = (card or {}).get("steps") or []
    if not steps:
        leg = _LEGS.get(getattr(rt.engine, "phase", None) or "")
        return f"Flying a circuit, now on {leg}." if leg else ""
    if card.get("complete"):
        return "All steps of this lesson are done."
    row = next((s for s in steps if s.get("status") == "active"), None)
    if row is None:
        return "Still in the briefing, no step started yet."
    lines = "; ".join(ln for ln in row.get("lines") or [] if ln)
    who = "MAVIS is demonstrating" if demo else "The student is flying"
    return f"{who} the step '{row.get('title', '')}'" + (f" (to do: {lines})" if lines else "") + "."
