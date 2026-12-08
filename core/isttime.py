"""IST (India) TIME HELPERS - ek hi source of truth.

⚠️ SITUATION (09-Dec):
   Server ka system timezone **UTC** hai (Hostinger default -
   `/usr/share/zoneinfo/UTC`). Team **IST (UTC+5:30)** me kaam karti hai.
   Is liye har `time.strftime()` / `time.mktime()` (jo server-local = UTC
   maante hain) GALAT wall-clock time deta tha:

     * call log / lead status / assignment ka "at" -> 5:30 peeche
     * callback ka due time -> 5:30 LATE fire hota tha
     * "aaj ka din" (settlement, DP capacity load, daily summary) ->
       raat 00:00-05:30 IST me kal ka din maana jata tha
       (night shift = galat din ka data!)

⚠️ SERVER TZ MAT BADLO:
   Kuch schedulers UTC par DESIGN kiye hain (jaise
   `bulkbags.DAILY_HOUR=4` UTC, `app.py` ka master-list job 3 UTC =
   08:30 IST). Server TZ IST kar doge to wo jobs galat time pe chalenge.
   Is liye server UTC hi rahega - sirf yahan IST use karo.

USE:
    from core import isttime
    isttime.stamp()          -> "2026-12-09 14:05:33" (IST)
    isttime.today()          -> "2026-12-09" (IST calendar day)
    isttime.parse("2026-12-09 14:05:33") -> epoch (IST maana gaya)
    isttime.hhmmss(ts)       -> "14:05:33" (IST, epoch se)
"""
import time
from datetime import datetime, timedelta, timezone

# IST = UTC + 5:30 (fixed offset - tzdata install kiye bina kaam karta hai)
IST = timezone(timedelta(hours=5, minutes=30))
OFFSET_SEC = 5 * 3600 + 30 * 60

# Parse karne ke liye accepted formats (order matters)
_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d",
    "%Y%m%d_%H%M%S",
    "%Y%m%d-%H%M%S",
)


def now():
    """Abhi ka IST-aware datetime."""
    return datetime.now(IST)


def stamp(fmt="%Y-%m-%d %H:%M:%S"):
    """Abhi ka IST time string (user-visible timestamps ke liye)."""
    return now().strftime(fmt)


def today(fmt="%Y-%m-%d"):
    """Aaj ki IST date (team ka calendar day)."""
    return now().strftime(fmt)


def epoch():
    """Current epoch seconds (timezone independent)."""
    return time.time()


def parse(value, fmt=None):
    """Naive IST string -> epoch seconds. 0.0 agar parse na ho sake.

    ⚠️ Ye IST maanta hai - kyunki app ke timestamps ab IST me stamp hote
       hain. (Purane UTC records isse 5:30 aage shift honge - sirf
       legacy rows par asar karta hai, naye data par nahi.)
    """
    s = str(value or "").strip()
    if not s:
        return 0.0
    if s.endswith("Z"):
        s = s[:-1]
    formats = (fmt,) if fmt else _FORMATS
    for f in formats:
        try:
            dt = datetime.strptime(s, f)
        except Exception:
            continue
        return dt.replace(tzinfo=IST).timestamp()
    return 0.0


def parse_utc(value):
    """Naive **UTC** string -> epoch seconds (relay heartbeat jaisa data)."""
    s = str(value or "").strip()
    if not s:
        return 0.0
    for f in _FORMATS:
        try:
            dt = datetime.strptime(s, f)
        except Exception:
            continue
        return dt.replace(tzinfo=timezone.utc).timestamp()
    return 0.0


def hhmmss(ts=None):
    """Epoch -> IST 'HH:MM:SS' (Logs screen / activity log)."""
    ts = time.time() if ts is None else ts
    try:
        return datetime.fromtimestamp(float(ts), IST).strftime("%H:%M:%S")
    except Exception:
        return ""


def full(ts=None):
    """Epoch -> IST 'YYYY-MM-DD HH:MM:SS'."""
    ts = time.time() if ts is None else ts
    try:
        return datetime.fromtimestamp(float(ts), IST).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return stamp()


def localtime_ist(ts=None):
    """Epoch -> IST `time.struct_time` (strftime ke liye)."""
    ts = time.time() if ts is None else ts
    return time.localtime(float(ts) + OFFSET_SEC)
