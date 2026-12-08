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
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE_DIR = paths.PRIVATE_DIR
SETTINGS_FILE = os.path.join(PRIVATE_DIR, "settings.json")

# ── PRE-FILLED DEFAULTS ──────────────────────────────────────────────────
# Ye list ek baar set ho jaati hai. Admin inhe "Exclusions" menu se add /
# remove kar sakta hai - koi bhi value manually clear karne par WO permanent
# rahegi (default wapas nahi aata).
#
# ⚠️ Defaults sirf tab lagte hain jab wo key settings file me KABHI save
#    nahi hui. Isse "Clear all" kaam karta hai - clear karne ke baad
#    default wapas nahi aata.
DEFAULT_EXCLUDE_PREFIXES = ["MYEC", "FMPC", "SDLC", "FMPP"]
# 4th character: P = prepaid, R = reverse (tehraniya shipment)
DEFAULT_EXCLUDE_POS4 = ["P", "R"]
# Already delivered / sirf update wale - kaam ke nahi
DEFAULT_EXCLUDE_STATUSES = ["Delivered", "Delivery_Update"]


# ── READ CACHE (mtime based) ──────────────────────────────────────────────
# ⚠️ (08-Dec) settings.json ko har call par parse karna bahut mehnga tha
# (/api/bags me 12,766 bags x 4 rules = 51,000 file reads!). Ab file ka
# mtime+size dekh kar cache hit milta hai (os.stat ~ file read se 50x
# sasta). File change hoti hai -> cache apne aap invalidate.
_cache = {"key": None, "data": {}}


def _read():
    """settings.json padho (mtime cache ke saath - bahut fast)."""
    try:
        st = os.stat(SETTINGS_FILE)
        key = (st.st_mtime_ns, st.st_size)
    except Exception:
        return {}
    if _cache["key"] == key:
        return _cache["data"]
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    _cache["key"] = key
    _cache["data"] = d
    return d


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = SETTINGS_FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SETTINGS_FILE)
        _cache["key"] = None          # cache invalidate (naya mtime aayega)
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
    d["updated"] = isttime.stamp()
    return _write(d)


def all_settings():
    d = _read()
    out = {"bridge_phone": get("bridge_phone"),
           "exclude_prefixes": exclude_prefixes(),
           "exclude_pos4": exclude_pos4(),
           "exclude_statuses": exclude_statuses(),
           "exclude_rto": exclude_rto()}
    for k in d:
        if k not in ("updated", "exclude_prefixes", "exclude_pos4",
                     "exclude_statuses", "exclude_rto"):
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
    Saved nahi hua to pre-filled default list (MYEC, FMPC, SDLC, FMPP).
    """
    env = os.environ.get("EKART_EXCLUDE_PREFIXES")
    if env:
        return parse_prefixes(env)
    d = _read()
    if "exclude_prefixes" not in d:
        return list(DEFAULT_EXCLUDE_PREFIXES)
    return parse_prefixes(d.get("exclude_prefixes"))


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
    Saved nahi hua to pre-filled default (P = prepaid, R = reverse).
    """
    env = os.environ.get("EKART_EXCLUDE_POS4")
    if env:
        return parse_chars(env)
    d = _read()
    if "exclude_pos4" not in d:
        return list(DEFAULT_EXCLUDE_POS4)
    return parse_chars(d.get("exclude_pos4"))


def set_exclude_pos4(raw):
    """4th-position character list save karo - returns the clean list."""
    chars = parse_chars(raw)
    set_value("exclude_pos4", chars)
    return chars


# ── STATUS-WISE EXCLUSION ────────────────────────────────────────────────
# Admin dashboard se unwanted STATUS hata sakta hai (jaise "Undelivered",
# "Not_Received", "Marked RTO"). Ye list PRIVATE settings file me rehti hai
# aur har view (shipments, items, leads, reports, app API) me lagti hai.
def parse_statuses(raw):
    """Raw text / list se clean status list (unique, ordered, as typed).

    Status names me spaces / underscores dono aate hain - isliye compare
    case-insensitive hota hai, par store me jaisa likha hai waisa hi rehta hai.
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
        t = str(p or "").strip()
        if not t:
            continue
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def exclude_statuses():
    """Active excluded status list.

    Env override : EKART_EXCLUDE_STATUSES (comma separated)
    Saved nahi hua to pre-filled default (Delivered, Delivery_Update).
    """
    env = os.environ.get("EKART_EXCLUDE_STATUSES")
    if env:
        return parse_statuses(env)
    d = _read()
    if "exclude_statuses" not in d:
        return list(DEFAULT_EXCLUDE_STATUSES)
    return parse_statuses(d.get("exclude_statuses"))


def set_exclude_statuses(raw):
    """Excluded status list save karo - returns the clean list."""
    sts = parse_statuses(raw)
    set_value("exclude_statuses", sts)
    return sts


def exclude_rto():
    """RTO / Marked RTO shipments hidden? (default ON - kaam ke nahi hain)."""
    env = os.environ.get("EKART_EXCLUDE_RTO")
    if env is not None and env.strip() != "":
        return str(env).strip().lower() in ("1", "true", "yes", "on")
    v = _read().get("exclude_rto")
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def set_exclude_rto(flag):
    """RTO exclusion on/off - returns the stored value."""
    val = bool(flag)
    set_value("exclude_rto", val)
    return val
