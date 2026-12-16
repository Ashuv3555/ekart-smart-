"""APP CRASH REPORTS - mobile app ke JavaScript errors ka record.

App ka ErrorBoundary crash hone par `POST /api/app/crash` bhejta hai.
Reports PRIVATE folder me jate hain (public repo me kabhi nahi) aur
admin web panel me dekh sakta hai - isse "app crash" ki asli wajah pata
chal jaati hai (guess nahi karna padta).

File: private/app_crashes.json
Shape: {"items": [{"at","app","mobile","role","where","message","stack"}]}
"""
import json
import os
import threading
import time

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
CRASH_FILE = os.path.join(PRIVATE_DIR, "app_crashes.json")

MAX_ITEMS = 200
_lock = threading.Lock()


def _read():
    try:
        with open(CRASH_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {"items": []}


def _write(d):
    try:
        os.makedirs(os.path.dirname(CRASH_FILE), exist_ok=True)
        tmp = CRASH_FILE + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CRASH_FILE)
    except Exception:
        pass


def add(payload=None):
    """Ek crash report add karo (last 200 rakho)."""
    p = payload or {}
    item = {
        "at": p.get("at") or isttime.stamp(),
        "app": str(p.get("app") or "unknown")[:30],
        "mobile": str(p.get("mobile") or "")[:20],
        "role": str(p.get("role") or "")[:20],
        "where": str(p.get("where") or "")[:60],
        "version": str(p.get("version") or "")[:40],
        "message": str(p.get("message") or "")[:800],
        "stack": str(p.get("stack") or "")[:4000],
        "component_stack": str(p.get("component_stack") or "")[:2000],
    }
    with _lock:
        d = _read()
        items = d.get("items") or []
        items.insert(0, item)
        d["items"] = items[:MAX_ITEMS]
        _write(d)
    return item


def list_reports(limit=50, app=None):
    """Latest crash reports (newest first)."""
    with _lock:
        d = _read()
    items = d.get("items") or []
    if app:
        items = [i for i in items if (i.get("app") or "") == app]
    try:
        limit = max(1, min(int(limit), MAX_ITEMS))
    except Exception:
        limit = 50
    return items[:limit]


def clear():
    with _lock:
        _write({"items": []})
    return {"ok": True}
