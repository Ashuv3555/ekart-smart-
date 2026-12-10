"""EXACT PHRASE MATCHER  (round-14, 10-Dec-2026)

USER RULE: keyword POORA word / phrase hona chahiye - "alag-alag uske
letters nahi lene hain, alphabets nahi lene".

  "diabetic"           -> "Diabetic Patches Lower Blood Glucose"  MATCH
                       -> "Prediabetic Care"                     NO MATCH
  "detox foot patches" -> "Detox Foot Patches (Pack of 2)"        MATCH
                       -> "Detox"                                NO MATCH

Rules:
  * case-insensitive
  * word-boundary aware (alphanumeric hi boundary hai)
  * phrase ke andar whitespace flexible (kitne bhi spaces / newlines)
  * non-alphanumeric characters (hyphen, bracket, comma) separator
    maane jaate hain - "foot-patches" aur "foot patches" same hai

Zero dependencies - sab modules (itemfilter, store, stock) yahin se
matcher lete hain taaki LOGIC EK HI RAHE.
"""
import re

_CACHE = {}


def _pattern(phrase):
    """Compiled whole-word regex for a phrase (cached)."""
    key = str(phrase or "").strip().lower()
    if key in _CACHE:
        return _CACHE[key]
    parts = [p for p in re.split(r"[^0-9A-Za-z]+", key) if p]
    if not parts:
        _CACHE[key] = None
        return None
    rx = re.compile(
        r"(?<![0-9A-Za-z])"
        + r"[^0-9A-Za-z]+".join(re.escape(p) for p in parts)
        + r"(?![0-9A-Za-z])",
        re.IGNORECASE,
    )
    _CACHE[key] = rx
    return rx


def hit(text, phrase):
    """True jab POORA word/phrase text me aaye.

    >>> hit("Diabetic Patches Lower Blood", "diabetic")
    True
    >>> hit("Prediabetic Care", "diabetic")
    False
    >>> hit("Detox Foot Patches (Pack of 2)", "detox foot patches")
    True
    """
    rx = _pattern(phrase)
    if not rx:
        return False
    if not text:
        return False
    return bool(rx.search(str(text)))


def hit_any(text, phrases):
    """True jab list me se koi bhi POORA word/phrase match kare."""
    for p in (phrases or []):
        if hit(text, p):
            return True
    return False


def words(phrase):
    """Phrase ko list of words me tod do (normalized)."""
    return [p for p in re.split(r"[^0-9A-Za-z]+", str(phrase or "").strip().lower()) if p]


def normalize(phrase):
    """Normalized comparison key (spaces collapse)."""
    return " ".join(words(phrase))
