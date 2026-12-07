"""One way of writing units in the AI debrief text: "knots" not "kt", "degrees" not "deg" / "°".
(A copy of MAVIS/ai-instructor/voice/units.py, so the two write units the same way; keep them in step.)

standard_units(): what the chat / transcript shows (and what TTS gets as its input).
spoken_units():   the extra expansions only the voice needs ("RPM" -> "R P M", "%" -> "percent").
number_digits():  numbers the model wrote in words -> digits ("four and a half seconds" -> "4.5 seconds");
                  backend only (the debrief text), not in MAVIS's copy.

Only abbreviations that follow a number are touched ("70kt", "25 deg", "1,100 ft"), so
words like "aircraft" or "left" are never rewritten. The numbers themselves never change.
"""
from __future__ import annotations

import re

_N = r"(\d(?:[\d,]*\d)?(?:\.\d+)?)"          # 70 · 1,100 · 2.5
_RANGE = rf"{_N}(\s*(?:-|–|to)\s*{_N})?"      # 70-80 · 25 to 35


def _u(pattern: str, word: str, plural: str | None = None):
    """number + unit -> number + word (singular for exactly 1)."""
    rx = re.compile(rf"{_RANGE}\s*(?:{pattern})(?![\w/])", re.I)

    def repl(m):
        single = m.group(3) is None and m.group(1) in ("1", "1.0")
        return f"{m.group(1)}{m.group(2) or ''} {word if single or plural is None else plural}"
    return rx, repl


# order matters: "ft/min" before "ft", "°C" before "°"
_DISPLAY = [
    _u(r"ft\s*/\s*min|fpm|ft\s+per\s+min(?:ute)?|feet\s*/\s*min", "foot per minute", "feet per minute"),
    _u(r"kts?|kias|ktas|knots?", "knot", "knots"),
    _u(r"°\s*c\b|deg(?:rees?)?\s*c(?:elsius)?\b", "degree Celsius", "degrees Celsius"),
    _u(r"°\s*f\b|deg(?:rees?)?\s*f(?:ahrenheit)?\b", "degree Fahrenheit", "degrees Fahrenheit"),
    _u(r"°|degs?|degrees?", "degree", "degrees"),
    _u(r"ft|feet|foot", "foot", "feet"),
    _u(r"nmi?|nautical\s+miles?", "nautical mile", "nautical miles"),
    _u(r"secs?|seconds?", "second", "seconds"),
    _u(r"mins?|minutes?", "minute", "minutes"),
    _u(r"hrs?(?=\s|$|[.,;!?])", "hour", "hours"),
]
_WORDS = [
    (re.compile(r"\bV/S\b"), "vertical speed"),
    (re.compile(r"\bhdg\b", re.I), "heading"),
]

_SPOKEN = [
    (re.compile(r"(\d)\s*[-–]\s*(\d)"), r"\1 to \2"),       # "70-80 knots" -> "70 to 80 knots"
    (re.compile(r"(\d)\s*%"), r"\1 percent"),
    (re.compile(r"\brpm\b", re.I), "R P M"),
    (re.compile(r"\bAGL\b"), "above ground level"),
    (re.compile(r"\bMSL\b"), "above sea level"),
    (re.compile(r"\bQNH\b"), "Q N H"),
    (re.compile(r"\bIAS\b"), "indicated airspeed"),
    (re.compile(r"±\s*"), "plus or minus "),
]


def standard_units(text: str) -> str:
    """'Hold 70kt, bank 25 deg, 1,100 ft' -> 'Hold 70 knots, bank 25 degrees, 1,100 feet'."""
    if not text:
        return text
    out = text
    for rx, repl in _DISPLAY:
        out = rx.sub(repl, out)
    for rx, word in _WORDS:
        out = rx.sub(word, out)
    return out


# ---- numbers written as words -> digits ("four and a half seconds" -> "4.5 seconds")
# Only in the debrief text (the backend's copy; MAVIS's voice copy is left alone). A number in words is
# only rewritten when a unit follows it or it has a fraction ("and a half", "point five"), so
# "one concrete thing" or "a second look" stay as they are.
_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_NUMW = r"(?:" + "|".join(sorted([*_ONES, *_TENS, "hundred", "thousand"], key=len, reverse=True)) + r")"
_UNITW = (r"(?:seconds?|knots?|feet|foot|degrees?|percent|per\s+cent|minutes?|hours?|nautical\s+miles?|miles?"
          r"|metres?|meters?|rpm|times)")
_NUM_RX = re.compile(
    rf"\b(?P<n>{_NUMW}(?:(?:\s*-\s*|\s+(?:and\s+)?){_NUMW})*)"
    rf"(?P<frac>\s+and\s+a\s+half\b|\s+point(?:\s+(?:{'|'.join(list(_ONES)[:10])}))+\b)?"
    rf"(?P<unit>\s+{_UNITW}\b)?", re.I)
_HALF_RX = re.compile(rf"\bhalf\s+an?\s+(?P<unit>{_UNITW})\b", re.I)
_A_AND_HALF_RX = re.compile(rf"\b(?:an?|one)\s+(?P<unit>{_UNITW})\s+and\s+a\s+half\b", re.I)


def _words_value(words: str) -> int | None:
    """'one hundred and twenty-five' -> 125; None if it isn't one well-formed number."""
    toks = [t for t in re.split(r"[\s-]+", words.lower()) if t]
    total = cur = 0
    prev = None
    for t in toks:
        if t == "and":
            if prev not in ("hundred", "thousand"):
                return None
        elif t in _ONES:
            if prev in _ONES or (prev in _TENS and _ONES[t] >= 10) or (prev in _TENS and _ONES[t] == 0):
                return None
            cur += _ONES[t]
        elif t in _TENS:
            if prev in _ONES or prev in _TENS:
                return None
            cur += _TENS[t]
        elif t == "hundred":
            if prev not in _ONES:          # "five hundred", not "twenty hundred"
                return None
            cur *= 100
        elif t == "thousand":
            if prev is None or prev == "and":
                return None
            total += cur * 1000
            cur = 0
        prev = t
    if prev == "and":
        return None
    return total + cur


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:g}"


def number_digits(text: str) -> str:
    """'four and a half seconds' -> '4.5 seconds', 'twelve knots' -> '12 knots',
    'half a second' -> '0.5 seconds'. Words that aren't a measured amount are left alone."""
    if not text:
        return text

    def plural(unit: str, v: float) -> str:
        u = unit.strip()
        if v == 1 or not re.fullmatch(r"(?i)second|knot|degree|minute|hour|mile|nautical\s+mile|metre|meter", u):
            return u
        return u + "s"

    def repl(m):
        frac, unit = m.group("frac"), m.group("unit")
        if not frac and not unit:
            return m.group(0)
        v = _words_value(m.group("n"))
        if v is None:
            return m.group(0)
        val = float(v)
        if frac:
            f = frac.strip().lower()
            if f.startswith("and"):
                val += 0.5
            else:
                val = float(f"{v}." + "".join(str(_ONES[d]) for d in f.split()[1:]))
        if unit:
            u = unit.strip()
            if re.fullmatch(r"(?i)foot", u) and val != 1:
                u = "feet"
            return f"{_fmt(val)} {plural(u, val) if val != 1 else u}"
        return _fmt(val)

    out = _A_AND_HALF_RX.sub(lambda m: f"1.5 {plural(m.group('unit'), 1.5)}", text)
    out = _HALF_RX.sub(lambda m: f"0.5 {plural(m.group('unit'), 0.5)}", out)
    return _NUM_RX.sub(repl, out)


def spoken_units(text: str) -> str:
    out = standard_units(text)
    for rx, word in _SPOKEN:
        out = rx.sub(word, out)
    return out


if __name__ == "__main__":       # python -m app.units
    cases = {
        "Hold 70kt, bank 25 deg, climb to 1,100 ft.": "Hold 70 knots, bank 25 degrees, climb to 1,100 feet.",
        "Speed 70-80 KTS": "Speed 70-80 knots",
        "Sink 500 fpm": "Sink 500 feet per minute",
        "Descend at 500 ft/min": "Descend at 500 feet per minute",
        "Turn 1 deg left": "Turn 1 degree left",
        "Bank 25°": "Bank 25 degrees",
        "OAT 15°C": "OAT 15 degrees Celsius",
        "The aircraft is left of the line": "The aircraft is left of the line",
        "Hold for 5 secs, then 2 mins": "Hold for 5 seconds, then 2 minutes",
        "1400 hrs": "1400 hours",
        "3 nm final": "3 nautical miles final",
        "65 KIAS on final": "65 knots on final",
        "Hold 74 knots": "Hold 74 knots",
        "2,300 rpm": "2,300 rpm",
    }
    bad = 0
    for src, want in cases.items():
        got = standard_units(src)
        if got != want:
            bad += 1
            print(f"FAIL {src!r}: {got!r} != {want!r}")
    for src, want in {"2,300 rpm, 50% power, 1000 ft AGL": "2,300 R P M, 50 percent power, 1000 feet above ground level",
                      "Speed 70-80 kt": "Speed 70 to 80 knots"}.items():
        got = spoken_units(src)
        if got != want:
            bad += 1
            print(f"FAIL spoken {src!r}: {got!r} != {want!r}")
    for src, want in {
        "It stayed out for four and a half seconds.": "It stayed out for 4.5 seconds.",
        "Four and a half knots fast": "4.5 knots fast",
        "about twelve knots over": "about 12 knots over",
        "climbed one hundred and twenty feet": "climbed 120 feet",
        "within two point five degrees": "within 2.5 degrees",
        "for half a second": "for 0.5 seconds",
        "a second and a half later": "1.5 seconds later",
        "twenty-five degrees of bank": "25 degrees of bank",
        "broke it three times": "broke it 3 times",
        "one concrete thing to practise": "one concrete thing to practise",
        "take a second look": "take a second look",
        "one second": "1 second",
        "It went well, and one thing to work on": "It went well, and one thing to work on",
    }.items():
        got = number_digits(src)
        if got != want:
            bad += 1
            print(f"FAIL digits {src!r}: {got!r} != {want!r}")
    print("all passed" if not bad else f"{bad} failed")
