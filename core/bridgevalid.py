"""STRICT BRIDGE VALIDITY - current IST calendar day only.

Bridge numbers and PINs are operational secrets for one working day.  The
server clock is UTC while the team works in IST, so every read/write uses
``core.isttime`` as the canonical clock.

Rules (fail closed):
  * a record is valid only when ``date == isttime.today()``;
  * missing, malformed, stale and future dates are expired;
  * expired records never expose the bridge number or PIN;
  * ``EKART_BRIDGE_VALID_DAYS`` cannot extend validity.

This module has no dependency on Flask or the data store and is therefore
safe to use from API, labels, exports and background jobs alike.
"""
try:
    from core import isttime
except ImportError:                     # direct module import
    from . import isttime  # type: ignore


def today():
    """Current IST calendar day (YYYY-MM-DD)."""
    return isttime.today()


def stamp(rec, day=None):
    """Return a copy of ``rec`` stamped with the current IST day.

    The date is set unconditionally.  A caller cannot accidentally persist
    yesterday's date (or a future date supplied by an upstream response).
    """
    out = dict(rec or {})
    out["date"] = str(day or today())
    return out


def active(rec, day=None):
    """Normalize one bridge record for a response.

    Returns a dict with ``bridge``, ``pin``, ``display``, ``source``,
    ``date``, ``expired`` and ``valid``.  Invalid records contain blank
    bridge/PIN/display values, so a caller cannot leak a stale secret by
    accidentally reading the raw fields.
    """
    raw = rec if isinstance(rec, dict) else {}
    rec_date = str(raw.get("date") or "")
    want = str(day or today())
    bridge = str(raw.get("bridge") or "").strip()
    pin = str(raw.get("pin") or "").strip()
    valid = bool(bridge and rec_date == want)
    if not valid:
        bridge = ""
        pin = ""
    return {
        "bridge": bridge,
        "pin": pin,
        "display": (bridge + ("," + pin if pin else "")) if bridge else "",
        "source": str(raw.get("source") or ""),
        "date": rec_date,
        "expired": not valid,
        "valid": valid,
    }


def active_map(records, day=None):
    """Return only currently valid bridge records from a mapping."""
    out = {}
    for key, rec in (records or {}).items():
        view = active(rec, day=day)
        if view.get("valid"):
            out[key] = view
    return out


# ── RESPONSE SCRUBBING ────────────────────────────────────────────────────
# Keys jo bridge number / PIN carry karte hain.  In me se koi bhi value
# response me sirf tab dikhta hai jab record AAJ ka IST day ka ho.
BRIDGE_VALUE_KEYS = (
    "bridge", "bridge_pin", "bridge_display",
    "existing_bridge", "existing_bridge_display", "existing_bridge_pin",
)
DATE_KEYS = ("bridge_date", "existing_bridge_date", "date")


def _payload_date(rec):
    """Bridge record ka date (bridge_date / existing_bridge_date / date)."""
    for key in DATE_KEYS:
        val = str((rec or {}).get(key) or "").strip()
        if val:
            return val[:10]
    return ""


def scrub_payload(obj, day=None):
    """Remove stale / future bridge numbers + PINs from any payload.

    Read-time validation is authoritative: a payload that was built earlier
    (background job result, cached response) me stale bridge values ko
    blank kar deta hai.  Fail closed - date nahi hai to value expose nahi
    hoti.
    """
    want = str(day or today())
    if isinstance(obj, list):
        return [scrub_payload(x, day=want) for x in obj]
    if not isinstance(obj, dict):
        return obj
    has_bridge = any(k in obj for k in ("bridge", "existing_bridge"))
    rec_date = _payload_date(obj)
    valid = bool(has_bridge and rec_date and rec_date == want
                 and str(obj.get("bridge") or obj.get("existing_bridge") or "").strip())
    out = {}
    for key, val in obj.items():
        if key in BRIDGE_VALUE_KEYS:
            out[key] = val if valid else ""
        elif key == "pin" and has_bridge:
            out[key] = val if valid else ""
        elif key in ("bridge_expired", "existing_bridge_expired"):
            # Sirf tab override karo jab is dict me bridge value hai -
            # warna original flag (e.g. "no bridge at all") as-is rahe.
            out[key] = (not valid) if has_bridge else val
        else:
            out[key] = scrub_payload(val, day=want)
    return out
