"""DAILY BRIDGE NUMBERS - roz delivery boy / telecaller ke bridge banao.

Bridge number + PIN DAY-SCOPED hai (IST midnight par expire - policy
`core.bridgevalid`). Kal ka number aaj dial karne se customer tak nahi
jaata - is liye har roz NAYA bridge banana padta hai.

Ye module:
  * roz ek baar check karta hai ki har DP/TC ke AAJ ke bridge ban gaye
  * worker (VPN laptop) offline ho to bilkul call nahi karta (skip)
  * HALKA chalta hai - sirf ASSIGNED orders (scope=assigned), 4 workers
    (12-Dec: 16 workers + 1,234 calls ne worker laptop ko crash kar diya)
  * state `private/daily_bridge.json` me (app restart-safe)
  * jo ban gaya wo `data/bridge.json` me save hota hai (wahi file jo
    app/web/delivery-boy app par dikhti hai)
  * INCREMENTAL save (har 10 record) - app 45 min me restart ho jata hai,
    beech me kaam khatam ho to bhi ban hua bridge save ho chuka hota hai

⚠️ (13-Dec round-28) Ek hi mobile jo DP bhi hai aur TC bhi (role=both)
   to UNKA bridge set SAME hi hota hai - is liye call DUPLICATE nahi hote.
   Module ek mobile ko ek hi baar process karta hai aur dono side ke
   bridge numbers usi result se set karta hai.

⚠️ User rule (12-Dec): "bridge number bana do ... sary phele vale hata
   dena new bana do sab" - purane (stale) bridge automatically replace
   hote hain kyunki `bridgevalid.active()` sirf AAJ ka record dikhata hai.
"""
import json
import os
import threading
import time

try:
    from core import (advance, bridgebulk, ingest, isttime, leads, paths,
                      store, tms)
except ImportError:                     # direct module import
    from . import (advance, bridgebulk, ingest, isttime, leads, paths,  # type: ignore
                   store, tms)

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "daily_bridge.json")

# Kitne parallel calls (12-Dec ke 16 workers ne worker laptop maar diya -
# uske liye halka rakha hai; relay bandwidth bhi bachta hai)
WORKERS = int(os.environ.get("EKART_DAILY_BRIDGE_WORKERS", "4"))
# Ek mobile ke liye ek din me kitne orders tak (safety cap)
MAX_PER_MOBILE = int(os.environ.get("EKART_DAILY_BRIDGE_MAX", "600"))
# Kitne records ke baad disk par save (restart-safe progress)
PERSIST_EVERY = int(os.environ.get("EKART_DAILY_BRIDGE_PERSIST", "10"))
# Din kitne baje se chalu (IST) - raat me nahi, subah se
START_HOUR = int(os.environ.get("EKART_DAILY_BRIDGE_START_HOUR", "7"))
# Worker offline ho to kitni der baad retry kare (seconds)
RETRY_SEC = int(os.environ.get("EKART_DAILY_BRIDGE_RETRY_SEC", "900"))

_lock = threading.RLock()
_bg = {"running": False, "at": 0.0, "error": ""}


def _stamp():
    return isttime.stamp()


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def state():
    return _read(STATE_FILE, {}) or {}


def _save(data):
    return _write(STATE_FILE, data)


def today():
    """Aaj ka IST din (YYYY-MM-DD)."""
    try:
        return isttime.today()
    except Exception:
        return time.strftime("%Y-%m-%d")


def status():
    """UI / API ke liye - kya aaj ke bridge ban gaye."""
    st = state()
    day = today()
    done = st.get("done") or {}
    sides = needed_sides()
    pending = []
    for side, mob in sides:
        if not (done.get("%s:%s" % (side, mob)) or {}).get("date") == day:
            pending.append("%s:%s" % (side, mob))
    try:
        w = tms.worker_online()
    except Exception:
        w = {}
    return {"ok": True, "date": day, "done": done,
            "sides": ["%s:%s" % (s, m) for s, m in sides],
            "pending": pending, "all_done": not pending,
            "running": bool(_bg.get("running")),
            "last_run": st.get("last_run") or "",
            "last_error": st.get("last_error") or "",
            "made": int(st.get("made") or 0),
            "failed": int(st.get("failed") or 0),
            "worker_online": bool(w.get("ok")),
            "worker_reason": w.get("reason") or "",
            "workers": WORKERS}


def needed_sides():
    """(side, mobile) list - jinhe bridge chahiye.

    Team me jo member ACTIVE hai:
      * role dp / both  -> "dp" side
      * role tc / both  -> "tc" side
    """
    out = []
    try:
        members = leads.team() or []
    except Exception:
        members = []
    for m in members:
        if m.get("active", True) is False:
            continue
        mob = str(m.get("mobile") or "").strip()
        if not mob:
            continue
        role = str(m.get("role") or "").lower()
        if role in ("dp", "both"):
            out.append(("dp", mob))
        if role in ("tc", "both"):
            out.append(("tc", mob))
    return out


def needed_mobiles():
    """[(mobile, [side, ...]), ...] - ek mobile ek hi baar process hota hai."""
    out = []
    index = {}
    for side, mob in needed_sides():
        if mob not in index:
            index[mob] = []
            out.append((mob, index[mob]))
        index[mob].append(side)
    return out


def _worker_ok():
    try:
        w = tms.worker_online()
        return bool(w.get("ok")), (w.get("reason") or "")
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


def _run_mobile(mob, sides):
    """Ek mobile ke assigned orders ke bridge banao (blocking).

    `sides` = ["dp"] / ["tc"] / ["dp", "tc"] - same mobile ke liye bridge
    SAME hota hai, is liye call ek hi baar hote hain aur dono side ke
    bridge numbers usi result se set hote hain.
    """
    ids = []
    for side in sides:
        try:
            t = bridgebulk.target_ids(mob, scope="assigned",
                                       limit=MAX_PER_MOBILE, side=side)
        except Exception:
            t = {}
        if not t.get("ok"):
            continue
        ids.extend(t.get("ids") or [])
    ids = sorted(set(ids))
    if not ids:
        return {"ok": True, "made": 0, "failed": 0, "total": 0, "error": ""}

    good = {}
    acc = {}
    side_set = False
    err = ""

    def _flush():
        nonlocal acc, side_set
        if not acc:
            return
        try:
            ingest.merge_bridge(dict(acc), store.DATA_DIR)
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
        if not side_set:
            for s in sides:
                try:
                    advance.set_bridges(s, mob, dict(acc))
                except Exception as e:
                    err = "%s: %s" % (type(e).__name__, e)
                    print("[DAILY-BRIDGE] set_bridges failed for %s:%s: %s"
                          % (s, mob, err), flush=True)
            side_set = True
        acc = {}

    def _on_record(sid, rec):
        nonlocal acc
        if (rec or {}).get("bridge"):
            good[sid] = rec
            acc[sid] = rec
            if len(acc) >= PERSIST_EVERY:
                _flush()

    res = tms.bridge_many(ids, phone=mob, timeout=180, workers=WORKERS,
                          on_record=_on_record, owner="daily-bridge")
    _flush()
    # final (authoritative) save - saare good records ek saath
    try:
        if good:
            ingest.merge_bridge(dict(good), store.DATA_DIR)
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    for s in sides:
        try:
            if good:
                advance.set_bridges(s, mob, dict(good))
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
    made = len(good)
    return {"ok": not err, "made": made, "failed": len(ids) - made,
            "total": len(ids), "error": err}


def run(force=False):
    """Aaj ke pending bridge banao (blocking - background thread me chalao).

    Worker offline ho to skip (koi call nahi).
    """
    with _lock:
        if _bg.get("running"):
            return {"ok": True, "skipped": "already running"}
    day = today()
    sides = needed_sides()
    st = state()
    done = st.get("done") or {}
    todo = []
    for mob, msides in needed_mobiles():
        pending = [s for s in msides
                   if not (done.get("%s:%s" % (s, mob)) or {}).get("date") == day]
        if force or pending:
            todo.append((mob, msides))
    if not todo:
        return {"ok": True, "skipped": "all done today", "date": day}
    ok, reason = _worker_ok()
    if not ok:
        with _lock:
            _bg["error"] = "worker offline: %s" % reason
        return {"ok": False, "skipped": "worker offline", "reason": reason}
    with _lock:
        _bg.update({"running": True, "at": time.time(), "error": ""})
    made = failed = 0
    err = ""
    try:
        for mob, msides in todo:
            try:
                r = _run_mobile(mob, msides)
                made += int(r.get("made") or 0)
                failed += int(r.get("failed") or 0)
                if r.get("ok") is False and r.get("error"):
                    err = str(r.get("error"))
            except Exception as e:
                err = "%s: %s" % (type(e).__name__, e)
                print("[DAILY-BRIDGE] %s failed: %s" % (mob, err), flush=True)
                continue
            st = state()
            d = st.get("done") or {}
            for s in msides:
                d["%s:%s" % (s, mob)] = {"date": day, "at": _stamp(),
                                         "made": int(r.get("made") or 0),
                                         "failed": int(r.get("failed") or 0)}
            st["done"] = d
            st["last_run"] = _stamp()
            st["last_error"] = err
            st["made"] = int(st.get("made") or 0) + int(r.get("made") or 0)
            st["failed"] = int(st.get("failed") or 0) + int(r.get("failed") or 0)
            _save(st)
            print("[DAILY-BRIDGE] %s (%s) - %s bridge bana (failed %s)"
                  % (mob, ",".join(msides), r.get("made"), r.get("failed")),
                  flush=True)
    finally:
        with _lock:
            _bg.update({"running": False, "at": time.time(), "error": err})
    st = state()
    st["last_run"] = _stamp()
    st["last_error"] = err
    _save(st)
    return {"ok": not err, "made": made, "failed": failed, "error": err,
            "date": day}


def tick():
    """Scheduler tick (har 5 min) - khud decide karta hai chalna hai ya nahi."""
    st = state()
    day = today()
    # rat me nahi (subah 7 baje se)
    try:
        hour = int(isttime.stamp().split(" ")[1].split(":")[0])
    except Exception:
        hour = 12
    if hour < START_HOUR:
        return {"ok": True, "skipped": "too early"}
    if status().get("all_done"):
        return {"ok": True, "skipped": "all done today"}
    # failed hua tha to thoda wait
    last_err = str(st.get("last_error") or "")
    last_at = float(st.get("last_try_ts") or 0)
    if last_err and last_at and (time.time() - last_at) < RETRY_SEC:
        return {"ok": True, "skipped": "retry backoff"}
    with _lock:
        if _bg.get("running"):
            return {"ok": True, "skipped": "running"}
    st["last_try_ts"] = time.time()
    _save(st)

    def _work():
        try:
            r = run()
            if r.get("made"):
                print("[DAILY-BRIDGE] aaj ke %d bridge ban gaye"
                      % r.get("made"), flush=True)
        except Exception as e:
            print("[DAILY-BRIDGE] tick failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
    try:
        threading.Thread(target=_work, daemon=True,
                         name="daily-bridge").start()
    except Exception:
        pass
    return {"ok": True, "started": True}


def scheduler_thread():
    """Background thread - app ke saath chalti hai (restart-safe)."""
    while True:
        time.sleep(300)
        try:
            tick()
        except Exception as e:
            print("[DAILY-BRIDGE] scheduler failed: %s: %s"
                  % (type(e).__name__, e), flush=True)
