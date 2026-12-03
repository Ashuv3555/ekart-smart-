"""PRIVATE SETTINGS - runtime config jo gitignored folder me rehti hai.

Repo PUBLIC hai, isliye koi secret / staff number code me nahi hai.
Settings ka storage: data/private/settings.json (gitignored).

Keys:
  bridge_phone     : telecaller ka registered mobile (bridge-number API ke liye)
  exclude_prefixes : tracking-ID prefixes jo dashboard se hide karne hain
                     (list, jaise ["FMPP"])
"""
import threading
import json
import os
import time

try:
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE_DIR = paths.PRIVATE_DIR
SETTINGS_FILE = os.path.join(PRIVATE_DIR, "settings.json")


def _read():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = SETTINGS_FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SETTINGS_FILE)
        return True
    except Exception:
        return False


def get(key, default=""):
    env = os.environ.get("EKART_" + key.upper())
    if env:
        return env.strip()
    v = _read().get(key)
    return str(v).strip() if v is not None else default


def set_value(key, value):
    d = _read()
    d[key] = value
    d["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return _write(d)


def all_settings():
    d = _read()
    out = {"bridge_phone": get("bridge_phone"),
           "exclude_prefixes": exclude_prefixes(),
           "exclude_pos4": exclude_pos4()}
    for k in d:
        if k not in ("updated", "exclude_prefixes", "exclude_pos4"):
            out[k] = d[k]
    return out


# ── TRACKING-ID PREFIX EXCLUSION ─────────────────────────────────────────
def parse_prefixes(raw):
    """Raw text / list se clean prefix list (upper-case, unique, ordered).

    Accepts comma / semicolon / newline / tab separated text.
    """
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        parts = str(raw).replace(",", "\n").replace(";", "\n") \
            .replace("\t", "\n").replace("\r", "\n").split("\n")
    out = []
    seen = set()
    for p in parts:
        t = str(p or "").strip().upper()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


def exclude_prefixes():
    """Active excluded tracking-ID prefixes (upper-case list).

    Env override : EKART_EXCLUDE_PREFIXES (comma separated)
    """
    env = os.environ.get("EKART_EXCLUDE_PREFIXES")
    if env:
        return parse_prefixes(env)
    return parse_prefixes(_read().get("exclude_prefixes"))


def set_exclude_prefixes(raw):
    """Excluded prefix list save karo - returns the clean list."""
    prefs = parse_prefixes(raw)
    set_value("exclude_prefixes", prefs)
    return prefs


# ── 4th-POSITION RULE ────────────────────────────────────────────────────
# Tracking IDs ka 4th character "P" ho to wo ID dashboard se hide hota hai
# (FMPP..., MYEP..., SDLP... ). Position ka rule har prefix par lagta hai.
def parse_chars(raw):
    """Raw text / list se single-character list (upper-case, unique)."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        parts = str(raw).replace(",", "\n").replace(";", "\n") \
            .replace("\t", "\n").replace("\r", "\n").split("\n")
    out = []
    seen = set()
    for p in parts:
        t = str(p or "").strip().upper()
        if not t:
            continue
        ch = t[0]
        if ch not in seen:
            seen.add(ch)
            out.append(ch)
    return out


def exclude_pos4():
    """4th position par jo characters hide karne hain (e.g. ['P']).

    Env override : EKART_EXCLUDE_POS4
    """
    env = os.environ.get("EKART_EXCLUDE_POS4")
    if env:
        return parse_chars(env)
    return parse_chars(_read().get("exclude_pos4"))


def set_exclude_pos4(raw):
    """4th-position character list save karo - returns the clean list."""
    chars = parse_chars(raw)
    set_value("exclude_pos4", chars)
    return chars
