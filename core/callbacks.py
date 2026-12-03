"""CALLBACK QUEUE - "aaj dobara call karna hai" ki list.

Telecaller customer se baat karke bolta hai "kal call karunga" - wo lead
dobara call queue me aa jaata hai. Due time aane par wo lead telecaller ke
next-lead list me sabse pehle dikhta hai.

State: `private/callbacks.json` (gitignored - private data)
"""
import json
import os
import threading
import time

try:
    from core import paths
except ImportError:                     # direct module import
    from . import paths  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "callbacks.json")

_lock = threading.Lock()

STATUS_OPEN = "open"
STATUS_DONE = "done"


def _stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read():
    try:
        with open(FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, FILE)
        return True
    except Exception:
        return False


def _all():
    d = _read()
    items = d.get("callbacks") or []
    return items if isinstance(items, list) else []


def _due_ts(due_at):
    """due_at string -> epoch seconds (best effort)."""
    s = str(due_at or "").strip()
    if not s:
        return 0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except Exception:
            continue
    return 0


def add(tracking_id, due_at="", tc="", note="", by="admin"):
    """Callback schedule karo.

    due_at : "YYYY-MM-DD HH:MM" (blank = abhi)
    """
    sid = str(tracking_id or "").strip()
    if not sid:
        return {"ok": False, "error": "tracking_id is required"}
    due = str(due_at or "").strip() or _stamp()
    with _lock:
        items = _all()
        rec = {"id": "cb%d%03d" % (int(time.time()), len(items) % 1000),
               "tracking_id": sid, "due_at": due, "tc": str(tc or "").strip(),
               "note": str(note or "").strip(), "by": by,
               "status": STATUS_OPEN, "created": _stamp(), "done_at": ""}
        items.append(rec)
        _write({"updated": _stamp(), "count": len(items), "callbacks": items})
    return {"ok": True, "callback": rec}


def complete(cb_id, by=""):
    with _lock:
        items = _all()
        hit = None
        for r in items:
            if str(r.get("id")) == str(cb_id):
                r["status"] = STATUS_DONE
                r["done_at"] = _stamp()
                r["done_by"] = by
                hit = r
                break
        if hit:
            _write({"updated": _stamp(), "count": len(items),
                    "callbacks": items})
    if not hit:
        return {"ok": False, "error": "callback not found"}
    return {"ok": True, "callback": hit}


def remove(cb_id):
    with _lock:
        items = _all()
        keep = [r for r in items if str(r.get("id")) != str(cb_id)]
        removed = len(items) - len(keep)
        if removed:
            _write({"updated": _stamp(), "count": len(keep),
                    "callbacks": keep})
    return {"ok": removed > 0, "removed": removed}


def rows(status=STATUS_OPEN, due_only=False, tc="", limit=0):
    """Callback list (newest first)."""
    items = _all()
    now = time.time()
    out = []
    for r in items:
        if status and (r.get("status") or STATUS_OPEN) != status:
            continue
        if tc and str(r.get("tc") or "") != str(tc):
            continue
        if due_only:
            ts = _due_ts(r.get("due_at"))
            if ts and ts > now:
                continue
        out.append(r)
    out.sort(key=lambda r: (str(r.get("due_at") or ""), str(r.get("id"))),
             reverse=True)
    if limit and limit > 0:
        out = out[:limit]
    return out


def counts():
    items = _all()
    now = time.time()
    open_n = 0
    due_n = 0
    for r in items:
        if (r.get("status") or STATUS_OPEN) != STATUS_OPEN:
            continue
        open_n += 1
        ts = _due_ts(r.get("due_at"))
        if not ts or ts <= now:
            due_n += 1
    return {"total": len(items), "open": open_n, "due": due_n,
            "done": len(items) - open_n}


def due_for_tc(mobile, limit=20):
    """Telecaller ke due callbacks (app ke next-lead list me sabse pehle)."""
    out = []
    now = time.time()
    for r in _all():
        if (r.get("status") or STATUS_OPEN) != STATUS_OPEN:
            continue
        if str(r.get("tc") or "") != str(mobile):
            continue
        ts = _due_ts(r.get("due_at"))
        if ts and ts > now:
            continue
        out.append(r)
    out.sort(key=lambda r: str(r.get("due_at") or ""))
    return out[:limit]


def due_ids(mobile=None):
    """Due callback ke tracking IDs (set)."""
    out = set()
    for r in rows(due_only=True):
        if mobile and str(r.get("tc") or "") != str(mobile):
            continue
        out.add(r.get("tracking_id"))
    return out
