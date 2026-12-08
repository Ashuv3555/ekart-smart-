"""DURABLE engine flags - alag-alag chhoti files me (state JSON se independent).

⚠️ (07-Dec) BUG: engine state JSON me `admin_stopped` flag rakha tha.
   Running thread ke paas uska APNA stale in-memory state dict hota hai
   (jo `_run()` ne start par padha tha). Jab thread apna state write
   karta hai, to wo poora dict file se OVERWRITE kar deta hai - jisme
   admin ke `cancel()` ne likha hua `admin_stopped=True` NAHI hota.

   Result: admin ne "Stop queue" dabaya -> 5 second baad auto-resume
   (`resume_if_needed`) flag nahi dekha -> queue WAPAS chal pada.
   (Live me bulk-pull stop ke baad bhi `running=True` dikha raha tha.)

FIX: flag ab SEPARATE FILE me hai (`private/flags/<name>.flag`).
   - state JSON koi bhi stale ho, flag nahi mita.
   - flag file se `resume_if_needed()` check karta hai.
   - `resume()` (admin ne khud Resume dabaya) flag DELETE kar deta hai.

Usage:
    from core import flags
    flags.set("bulk-pull.stopped", True, note="admin stopped")
    if flags.is_set("bulk-pull.stopped"): ...
    flags.clear("bulk-pull.stopped")
"""
import json
import os
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                                     # pragma: no cover
    from . import paths                                # type: ignore
    from . import isttime  # type: ignore

_lock = threading.Lock()

FLAG_DIR = os.path.join(paths.PRIVATE_DIR, "flags")


def flag_path(name):
    """Flag file ka full path."""
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_"
                   for c in str(name or "").strip())
    return os.path.join(FLAG_DIR, "%s.flag" % safe)


def set_flag(name, value=True, note="", **extra):
    """Flag set karo (durable). `value=False` -> flag hata do."""
    if not value:
        return clear_flag(name)
    d = {"name": str(name), "at": isttime.stamp(),
         "note": str(note or "")[:200]}
    d.update(extra)
    p = flag_path(name)
    try:
        with _lock:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = "%s.%d.%d.tmp" % (p, os.getpid(), threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            # ⚠️ core/paths.py me os.replace globally PermissionError-retry
            #   wrapper hai - isliye safe replace automatically hota hai.
            os.replace(tmp, p)
        return True
    except Exception:
        return False


def get_flag(name):
    """Flag ka data (ya {} agar nahi hai)."""
    p = flag_path(name)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def is_set(name):
    """Flag set hai ya nahi."""
    return bool(get_flag(name))


def clear_flag(name):
    """Flag hata do (admin ne khud Resume dabaya)."""
    p = flag_path(name)
    try:
        with _lock:
            if os.path.exists(p):
                os.remove(p)
        return True
    except Exception:
        return False


def list_flags():
    """Saare flags (debug / UI)."""
    out = {}
    try:
        names = os.listdir(FLAG_DIR)
    except Exception:
        return out
    for n in names:
        if not n.endswith(".flag"):
            continue
        key = n[:-5]
        out[key] = get_flag(key)
    return out
