"""QUEUE MANAGER - saari background queues ek jagah (list + stop + resume).

Dashboard me ek "Queues" view hai jahan user dekh sakta hai kaun sa
queue chal raha hai, kitna hua, aur:
  * ek particular queue STOP kar sakta hai,
  * ya "Stop all" se sab ek saath.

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
    }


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
                        "active": False})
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
    # ⚠️ owner "" match nahi karta - file se current owner padh ke clear karo.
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
    return {"ok": True, "kind": kind, "result": r, "queue": _row(q)}
