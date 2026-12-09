"""PINCODE -> TEAM MAPPING - kaun delivery boy / telecaller kaun pincode.

Yeh routing ka base hai. Admin isse:
  * pincode-wise DP / TC set kar sakta hai (drag order se route banta hai)
  * naye pincode add / remove kar sakta hai (bina filter dobara chalaye)
  * map ko turant assignments pe apply kar sakta hai

State: `private/pincode_team.json` (gitignored)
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
FILE = os.path.join(PRIVATE_DIR, "pincode_team.json")

_lock = threading.Lock()


def _stamp():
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


def _pins():
    d = _read()
    m = d.get("pincodes") or {}
    return m if isinstance(m, dict) else {}


def mapping():
    """{pincode: {dp, tc, note, at}}"""
    return _pins()


def set_pin(pincode, dp="", tc="", note=""):
    pin = str(pincode or "").strip()
    if not pin:
        return {"ok": False, "error": "pincode is required"}
    if len(pin) > 10:
        return {"ok": False, "error": "pincode is too long"}
    with _lock:
        d = _read()
        m = d.get("pincodes") or {}
        old = m.get(pin) or {}
        rec = {"dp": str(dp or "").strip(),
               "tc": str(tc or "").strip(),
               "note": str(note or "").strip(),
               "at": old.get("at") or _stamp(),
               "updated": _stamp()}
        m[pin] = rec
        d["pincodes"] = m
        d["count"] = len(m)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) BUG FIX: pehle `_write` ka result ignore hota tha -
        #    admin ko "saved" dikhta tha par private/pincode_team.json
        #    change nahi hua tha -> agla batch GALAT team ko route hota.
        if not _write(d):
            return {"ok": False,
                    "error": "Could not save the pincode map "
                             "(storage error)"}
    return {"ok": True, "pincode": pin, "record": rec}


def remove_pin(pincode):
    pin = str(pincode or "").strip()
    with _lock:
        d = _read()
        m = d.get("pincodes") or {}
        had = m.pop(pin, None) is not None
        d["pincodes"] = m
        d["count"] = len(m)
        d["updated"] = _stamp()
        # ⚠️ (09-Dec) write fail par "ok" mat bolo (pehle `ok: had`
        #    ka matlab tha "existed", par write fail par entry wahi rehti)
        if not _write(d):
            return {"ok": False, "pincode": pin,
                    "error": "Could not save the pincode map "
                             "(storage error)"}
    return {"ok": had, "pincode": pin}


def rows(q="", limit=0):
    """Map ki list - shipment count ke saath."""
    try:
        from core import store
        store.load()
        by_id = store.load().get("by_id") or {}
    except Exception:
        by_id = {}
    count = {}
    hub = {}
    for s in by_id.values():
        pin = str(s.get("delivery_pincode") or "").strip()
        if not pin:
            continue
        count[pin] = count.get(pin, 0) + 1
        h = s.get("delivery_hub") or ""
        if h:
            hub.setdefault(pin, h)
    ql = str(q or "").strip().lower()
    out = []
    for pin, rec in _pins().items():
        if ql and ql not in pin.lower():
            continue
        out.append({"pincode": pin,
                    "dp": rec.get("dp") or "",
                    "tc": rec.get("tc") or "",
                    "note": rec.get("note") or "",
                    "updated": rec.get("updated") or "",
                    "shipments": count.get(pin, 0),
                    "hub": hub.get(pin, "")})
    out.sort(key=lambda r: (-r["shipments"], r["pincode"]))
    if limit and limit > 0:
        out = out[:limit]
    return out


def counts():
    m = _pins()
    dps = len([r for r in m.values() if r.get("dp")])
    tcs = len([r for r in m.values() if r.get("tc")])
    return {"ok": True, "total": len(m), "with_dp": dps, "with_tc": tcs}


def apply_to_assignments(by="admin", only_missing=False):
    """Is map ko assignments pe apply karo (pincode-wise DP)."""
    try:
        from core import leads, store
    except Exception:
        return {"ok": False, "error": "modules not available"}
    store.load()
    by_id = store.load().get("by_id") or {}
    m = _pins()
    # ⚠️ (09-Dec) shared assignment lock - poora read-modify-write
    #    atomic (manual assign beech me aaya to change overwrite hota).
    with leads.assignment_lock():
        a = leads.assignments()
        now = _stamp()
        n = 0
        dp_n = 0
        tc_n = 0
        for sid, s in by_id.items():
            pin = str(s.get("delivery_pincode") or "").strip()
            rec = m.get(pin)
            if not rec:
                continue
            cur = a.get(sid) or {}
            if only_missing and cur.get("dp") and cur.get("tc"):
                continue
            changed = False
            if rec.get("dp") and cur.get("dp") != rec["dp"]:
                cur["dp"] = rec["dp"]
                dp_n += 1
                changed = True
            if rec.get("tc") and cur.get("tc") != rec["tc"]:
                cur["tc"] = rec["tc"]
                tc_n += 1
                changed = True
            if changed:
                cur["at"] = now
                cur["by"] = by
                a[sid] = cur
                n += 1
        leads.save_assignments(a)
    return {"ok": True, "shipments": n, "dp_changed": dp_n,
            "tc_changed": tc_n, "pincodes": len(m)}
