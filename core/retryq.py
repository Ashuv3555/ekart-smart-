"""RELAY RETRY QUEUE - jo request fail ho gayi usko baad me dobara bhejo.

VPN / relay kabhi-kabhi 1-2 minute ke liye gir jaata hai. Is module se
fail hua work (customer detail fetch, bag shipment fetch) queue me chala
jaata hai aur app har minute unhe wapas try karta hai - exponential
backoff ke saath (5 min, 15 min, 60 min, ...).

State: `private/retry_queue.json` (gitignored)
"""
import json
import os
import threading
import time
import uuid

try:
    from core import paths
    from core import isttime
except ImportError:                     # direct module import
    from . import paths  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
FILE = os.path.join(PRIVATE_DIR, "retry_queue.json")

MAX_ATTEMPTS = int(os.environ.get("EKART_RETRY_MAX", "6"))
BACKOFF = (60, 300, 900, 3600, 7200)     # 1 min, 5 min, 15 min, 1 h, 2 h

_lock = threading.Lock()
_stop = threading.Event()


def _stamp():
    # ⚠️ (09-Dec) IST
    return isttime.stamp()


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


def _items():
    d = _read()
    items = d.get("items") or []
    return items if isinstance(items, list) else []


def enqueue(kind, payload=None, note=""):
    """Queue me daalo. kind = 'contact' | 'bag' | 'custom'."""
    item = {
        # ⚠️ (09-Dec) ID collision fix: pehle id = "rq{epoch}{len%1000}"
        # tha - ek hi second me do enqueue par SAME id ban jata tha ->
        # pump() ka `by_id` dict us item ko hata deta tha (retry kabhi
        # nahi hota tha). Ab uuid (collision-proof).
        "id": "rq" + uuid.uuid4().hex[:14],
        "kind": str(kind or "custom"),
        "payload": payload if payload is not None else {},
        "note": str(note or "")[:200],
        "attempts": 0,
        "next_at": _stamp(),
        "last_error": "",
        "created": _stamp(),
        "updated": _stamp(),
        "state": "pending",
    }
    with _lock:
        d = _read()
        items = d.get("items") or []
        items.append(item)
        d["items"] = items
        d["count"] = len(items)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) BUG FIX: `_write` fail hone par bhi "ok" bol
        #    diya jata tha -> queued item turant gayab (retry kabhi
        #    hota hi nahi).
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the queue item (storage error)."}
    return {"ok": True, "item": item}


def stats():
    items = _items()
    pending = [i for i in items if i.get("state") == "pending"]
    failed = [i for i in items if i.get("state") == "failed"]
    done = [i for i in items if i.get("state") == "done"]
    by_kind = {}
    for i in pending:
        k = i.get("kind") or "custom"
        by_kind[k] = by_kind.get(k, 0) + 1
    return {"ok": True, "total": len(items), "pending": len(pending),
            "failed": len(failed), "done": len(done), "by_kind": by_kind}


def rows(limit=100):
    out = sorted(_items(), key=lambda i: str(i.get("next_at") or ""))
    return out[:limit] if limit else out


def clear_done():
    with _lock:
        d = _read()
        items = [i for i in (d.get("items") or []) if i.get("state") != "done"]
        d["items"] = items
        d["count"] = len(items)
        if not _write(d):
            return {"ok": False,
                    "error": "Could not clear the queue (storage error)."}
    return {"ok": True, "remaining": len(items)}


def _due(items):
    # ⚠️ (09-Dec) IST - "next_at" bhi IST me stamp hota hai.
    now = isttime.stamp()
    return [i for i in items
            if i.get("state") == "pending"
            and str(i.get("next_at") or "") <= now]


def _handle(item):
    """Ek item process karo - True = success, False = phir try karo."""
    kind = item.get("kind")
    pl = item.get("payload") or {}
    if kind == "contact":
        try:
            from core import contact_bulk
            r = contact_bulk.start([pl.get("shipment_id")])
            return bool(r.get("ok"))
        except Exception:
            return False
    if kind == "bag":
        try:
            from core import bagfollow
            r = bagfollow.start([pl.get("bag_id")])
            return bool(r.get("ok"))
        except Exception:
            return False
    # custom kind - handler nahi hai to done mark (spam na ho)
    return True


def pump(max_items=20):
    """Due items process karo (background thread har minute call karti hai)."""
    items = _items()
    due = _due(items)[:max_items]
    if not due:
        return {"ok": True, "processed": 0, "done": 0, "retry": 0}
    done = 0
    retry = 0
    with _lock:
        d = _read()
        all_items = d.get("items") or []
        by_id = {i.get("id"): i for i in all_items}
        for it in due:
            rec = by_id.get(it.get("id"))
            if not rec:
                continue
            ok = _handle(rec)
            rec["attempts"] = int(rec.get("attempts") or 0) + 1
            rec["updated"] = _stamp()
            if ok:
                rec["state"] = "done"
                done += 1
            else:
                n = int(rec.get("attempts") or 1)
                if n > MAX_ATTEMPTS:
                    rec["state"] = "failed"
                else:
                    wait = BACKOFF[min(n - 1, len(BACKOFF) - 1)]
                    rec["next_at"] = isttime.full(time.time() + wait)
                retry += 1
        d["items"] = all_items
        d["count"] = len(all_items)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) same fix - pump ka result save nahi hua to
        #    item state (done/failed/attempts) turant revert ho jata.
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the queue (storage error)."}
    return {"ok": True, "processed": len(due), "done": done, "retry": retry}


def scheduler_thread():
    """Har minute queue pump karo."""
    while not _stop.is_set():
        try:
            pump()
        except Exception:
            pass
        _stop.wait(60)


def stop():
    _stop.set()
