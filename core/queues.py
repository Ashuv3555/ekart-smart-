"""QUEUE MANAGER - saari background queues ek jagah (list + stop + resume).

Dashboard me ek "Queues" view hai jahan user dekh sakta hai kaun sa
queue chal raha hai, kitna hua, aur:
  * ek particular queue STOP kar sakta hai,
  * ya "Stop all" se sab ek saath.
  * Priority mode - sirf ek queue ek time par chalegi.
  * Speed tracking - items per minute dikhega.

Safety:
  * Stop = pause karna (data delete NAHI hota) - checkpoint file bachi
    rehti hai, isliye Resume se wahi se chalta hai.
  * Jo engine ke paas cancel() nahi hai, uske liye can_stop=False
    dikhaya jaata hai (UI me button disabled).
"""
import threading
import time

QUEUES = [
    {"kind": "bulk-bags", "label": "Super bulk bag search",
     "module": "bulkbags", "hint": "10,000+ bag IDs (300 per relay call)"},
    {"kind": "bulk-import", "label": "Bulk import - tracking IDs",
     "module": "bulkimport", "hint": "50,000 to 1,00,000 tracking IDs"},
    {"kind": "bulk-pull", "label": "Bulk pull - linked shipments",
     "module": "bulkpull", "hint": "Bag se linked missing tracking IDs"},
    {"kind": "contact-bulk", "label": "Customer contact fill",
     "module": "contact_bulk", "hint": "Missing customer details (name/address)"},
    {"kind": "bag-follow", "label": "Bag shipments follow",
     "module": "bagfollow", "hint": "Bag ke saare shipments + details"},
]

_lock = threading.Lock()

# har engine ke counters alag-alag hain - common shape me map karte hain
_FIELDS = {
    "bulk-bags": ("total", "done", "found", "missing", "ship_total",
                  "ship_done", "errors"),
    "bulk-import": ("total", "multi_done", "detail_done", "multi_found",
                    "saved_new", "errors"),
    "bulk-pull": ("total", "multi_done", "detail_done", "pending_multi",
                  "pending_detail", "errors"),
    "contact-bulk": ("total", "done", "found", "no_contact", "errors"),
    "bag-follow": ("total", "done", "found", "errors"),
}

_RUNNING = ("running",)

# ── PRIORITY MODE (sirf ek queue ek time par chalegi) ─────────────────────
_PRIORITY_KIND = None  # kaun si queue priority par hai (None = sab chal sakti hain)
_PRIORITY_LOCK = threading.Lock()

# ── SPEED TRACKING (items per minute) ─────────────────────────────────────
# har queue ka start time aur us waqt kitne honge thay
_START_TIME = {}     # kind -> epoch time when started/resumed
_DONE_AT_START = {}  # kind -> done count at start time


def _mod(name):
    try:
        import importlib
        return importlib.import_module("core.%s" % name)
    except Exception:
        try:
            import importlib
            return importlib.import_module(name)
        except Exception:
            return None


def _num(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def _state_of(q):
    """Engine ka state dict (best effort)."""
    m = _mod(q["module"])
    if m is None:
        return {}
    try:
        return m.status() or {}
    except Exception as e:
        return {"status": "error", "error": "%s: %s" % (type(e).__name__, e)}


def _row(q):
    st = _state_of(q)
    kind = q["kind"]
    status = str(st.get("status") or ("running" if st.get("running")
                                       else "idle")).lower()
    running = bool(st.get("running")) or status in _RUNNING
    done = 0
    total = 0
    for f in _FIELDS.get(kind, ()):
        if f == "total":
            total = max(total, _num(st.get(f)))
        elif f in ("done", "multi_done", "detail_done", "ship_done"):
            done = max(done, _num(st.get(f)))
    m = _mod(q["module"])
    can_stop = bool(m is not None and hasattr(m, "cancel"))
    can_resume = bool(m is not None and hasattr(m, "resume"))

    # ── SPEED CALCULATION (items per minute) ──────────────────────────
    speed = 0.0  # items per minute
    eta_sec = 0
    now = time.time()
    if running and kind in _START_TIME and kind in _DONE_AT_START:
        elapsed = now - _START_TIME[kind]
        if elapsed > 0:
            current_done = done
            done_since_start = current_done - _DONE_AT_START[kind]
            if done_since_start > 0:
                speed = done_since_start / elapsed * 60.0  # per minute
                remaining = total - current_done
                if speed > 0:
                    eta_sec = remaining / speed * 60.0

    # ── PRIORITY CHECK ──────────────────────────────────────────────
    is_priority = (kind == _PRIORITY_KIND)

    return {
        "kind": kind,
        "label": q["label"],
        "hint": q.get("hint") or "",
        "status": status,
        "running": running,
        "phase": st.get("phase") or "",
        "done": done,
        "total": total,
        "found": _num(st.get("found") or st.get("multi_found")),
        "missing": _num(st.get("missing")),
        "errors": _num(st.get("errors")),
        "updated": st.get("updated") or "",
        "started": st.get("started") or "",
        "error": str(st.get("error") or "")[:300],
        "can_stop": can_stop,
        "can_resume": can_resume,
        "active": running or status == "paused",
        # ── NEW FIELDS ────────────────────────────────────────────
        "priority": is_priority,
        "priority_active": _PRIORITY_KIND is not None,
        "speed": round(speed, 1),          # items per minute
        "speed_text": "%d / min" % int(speed) if speed > 0 else "--",
        "eta_sec": int(eta_sec) if eta_sec > 0 else 0,
        "eta_text": _format_eta(eta_sec) if eta_sec > 0 else "--",
    }


def _format_eta(sec):
    """seconds ko human readable mein badlo."""
    if sec <= 0:
        return "--"
    if sec < 60:
        return "%ds" % int(sec)
    if sec < 3600:
        return "%dm %ds" % (int(sec // 60), int(sec % 60))
    return "%dh %dm" % (int(sec // 3600), int((sec % 3600) // 60))


def list_queues():
    """Saari queues ka current state (UI + API dono use karte hain)."""
    out = []
    for q in QUEUES:
        try:
            out.append(_row(q))
        except Exception as e:
            out.append({"kind": q["kind"], "label": q["label"],
                        "status": "error", "running": False,
                        "error": "%s: %s" % (type(e).__name__, e),
                        "done": 0, "total": 0, "found": 0, "missing": 0,
                        "errors": 0, "updated": "", "started": "",
                        "phase": "", "hint": q.get("hint") or "",
                        "can_stop": False, "can_resume": False,
                        "active": False, "priority": False,
                        "priority_active": bool(_PRIORITY_KIND),
                        "speed": 0, "speed_text": "--",
                        "eta_sec": 0, "eta_text": "--"})
    return out


def _find(kind):
    for q in QUEUES:
        if q["kind"] == kind:
            return q
    return None


def stop(kind):
    """Ek queue stop (pause) karo - data safe."""
    q = _find(kind)
    if not q:
        return {"ok": False, "error": "Unknown queue: %s" % kind}
    m = _mod(q["module"])
    if m is None or not hasattr(m, "cancel"):
        return {"ok": False, "error": "This queue cannot be stopped"}
    with _lock:
        try:
            r = m.cancel()
        except Exception as e:
            return {"ok": False,
                    "error": "%s: %s" % (type(e).__name__, e)}
    # priority release agar yehi priority tha
    global _PRIORITY_KIND
    with _PRIORITY_LOCK:
        if _PRIORITY_KIND == kind:
            _PRIORITY_KIND = None
    return {"ok": True, "kind": kind, "result": r, "queue": _row(q)}


def stop_all():
    """Saari chal rahi queues stop karo (jo stop ho sakti hain)."""
    stopped = []
    failed = []
    for row in list_queues():
        if not row.get("can_stop"):
            continue
        if not (row.get("running") or row.get("status") == "paused"):
            continue
        r = stop(row["kind"])
        if r.get("ok"):
            stopped.append(row["kind"])
        else:
            failed.append("%s: %s" % (row["kind"], r.get("error")))
    # sab band hone ke baad relay lane release karo - interactive searches
    # turant chal sake (background job ka lane pakad ke na rahe).
    try:
        from core import tms
        owner = tms.priority_owner()
        if owner:
            tms.release_priority(owner)
    except Exception:
        pass
    return {"ok": True, "stopped": stopped, "failed": failed,
            "queues": list_queues()}


def resume(kind):
    """Ek paused queue wapas chalao.

    ⚠️ Stop ke turant baad resume dabane par purana job thread abhi
       unwinding me hota hai (engine ka lock held hai) - engine "already"
       deta hai. Tabhi hum kuch second wait karke dobara try karte hain
       (max ~20 s, nginx 60 s ke andar).
    """
    q = _find(kind)
    if not q:
        return {"ok": False, "error": "Unknown queue: %s" % kind}
    m = _mod(q["module"])
    if m is None or not hasattr(m, "resume"):
        return {"ok": False, "error": "This queue cannot be resumed"}
    r = {}
    for attempt in range(6):
        try:
            r = m.resume()
        except Exception as e:
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        if not (isinstance(r, dict) and r.get("already")):
            break
        time.sleep(4)
    # priority restore agar ye priority queue tha
    global _PRIORITY_KIND
    with _PRIORITY_LOCK:
        if _PRIORITY_KIND is None:
            _PRIORITY_KIND = kind
    return {"ok": True, "kind": kind, "result": r, "queue": _row(q)}


def set_priority(kind):
    """Sirf ek queue ko priority par daalo - sirf wo chalegi,
    baaki wait karenge."""
    q = _find(kind)
    if not q:
        return {"ok": False, "error": "Unknown queue: %s" % kind}
    with _PRIORITY_LOCK:
        _PRIORITY_KIND = kind
    return {"ok": True, "kind": kind, "priority": True}


def get_priority():
    """Current priority queue ka naam wapas kare."""
    with _PRIORITY_LOCK:
        return _PRIORITY_KIND


def get_speed(kind):
    """Ek queue ki current speed (items/minute) wapas kare."""
    q = _find(kind)
    if not q:
        return {"ok": False, "error": "Unknown queue: %s" % kind}
    r = _row(q)
    return {"ok": True, "kind": kind, "speed": r["speed"],
            "speed_text": r["speed_text"],
            "eta_sec": r["eta_sec"], "eta_text": r["eta_text"],
            "done": r["done"], "total": r["total"]}


def pause(kind):
    """Queue pause karo (same as stop)."""
    return stop(kind)


def resume_queue(kind):
    """Queue resume karo."""
    return resume(kind)
