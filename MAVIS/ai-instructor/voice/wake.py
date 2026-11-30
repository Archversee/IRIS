"""Hands-free "Hey Mavis": find the wake phrase at the start of a Whisper transcript.

The tablet listens all the time in hands-free mode and sends every stretch of speech it
hears to /voice/wake. Whisper writes it out; this decides whether it was meant for MAVIS
(it begins with "hey mavis" or something Whisper makes of it) and what was asked after it.
Anything else said in the cockpit (ATC, reading a checklist aloud) is dropped.

Whisper spells an unfamiliar name in many ways ("Mavis", "Mavus", "Maybes", "Mae Vis"),
so the name is matched loosely, and only among the first few words."""
from __future__ import annotations
import re

GREETINGS = {"hey", "hi", "hay", "hei", "heh", "ok", "okay", "a", "eh", "hello", "yo", "oi"}
# a filler-only remainder ("Hey Mavis, um.") means "I'm about to ask": not a question yet
FILLER = {"um", "uh", "er", "erm", "hmm", "so", "please", "yes", "yeah", "ok", "okay", "right"}
_WORD = re.compile(r"[a-z0-9']+")


def _lev(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _like(word: str, name: str) -> bool:
    """'mavis' ~ 'mavis', 'mavus', 'maviss', 'mavis's', 'maybes', 'mavic'."""
    w = word.replace("'", "")
    if w.endswith("s") and w[:-1] == name:     # "mavis's", "maviss"
        return True
    if len(w) < len(name) - 1 or len(w) > len(name) + 2:
        return False
    if w[0] != name[0]:                         # the "m": keeps "davis", "avis", "thesis" out
        return False
    return _lev(w, name) <= (1 if len(name) <= 4 else 2)


def match_wake(text: str, name: str = "mavis", max_lead: int = 2) -> tuple[bool, str]:
    """(heard, remainder). heard: the transcript starts with the wake phrase, at most
    max_lead greeting words before the name ("hey mavis", "ok hey mavis", or just
    "mavis"). remainder: what was said after it, as Whisper wrote it, for the chat."""
    name = (name or "mavis").strip().lower()
    spans = [(m.group(0), m.start(), m.end()) for m in _WORD.finditer((text or "").lower())]
    lead = 0
    for k, (w, _s, end) in enumerate(spans):
        # the name split in two: "mae vis", "may vis", "ma vis"
        joined = w + spans[k + 1][0] if k + 1 < len(spans) else None
        if _like(w, name):
            return True, _rest(text, end)
        if joined and len(w) <= 3 and _like(joined, name):
            return True, _rest(text, spans[k + 1][2])
        if w in GREETINGS and lead < max_lead:
            lead += 1
            continue
        break
    return False, ""


def _rest(text: str, end: int) -> str:
    rest = text[end:].lstrip(" ,.;:!?-–—'\"").strip()
    words = _WORD.findall(rest.lower())
    if not words or all(w in FILLER for w in words):
        return ""
    return rest


def strip_wake(text: str, name: str = "mavis") -> str:
    """The question said straight after a bare "Hey Mavis" may repeat it: drop it then."""
    heard, rest = match_wake(text, name)
    return rest if heard else (text or "").strip()
