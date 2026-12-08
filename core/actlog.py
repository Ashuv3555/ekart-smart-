"""ACTIVITY LOG - live server monitor (web requests, relay calls, data in).

Ek chhota, memory-bounded activity log. Har entry fixed-size deque me
jaati hai (maxlen) - kabhi unbounded growth nahi hota, kabhi disk pe
likha nahi jata (fast + crash-safe nahi chahiye).

Kaun use karta hai:
  * app.py        -> har web request (method, path, status, time)
  * core/relay.py -> har relay call (host, action, ms, ok/error)
  * core/ingest.py-> data aa raha hai (new/updated rows)
  * core/jobs.py  -> background job start/finish

UI: "Logs" menu (System group) -> /api/logs se live snapshot.
"""
import collections
import os
import threading
import time

try:
    from core import isttime
except ImportError:                     # direct module import
    from . import isttime  # type: ignore

MAX_REQ = 800
MAX_EVT = 600
MAX_RELAY = 300

_lock = threading.Lock()
_reqs = collections.deque(maxlen=MAX_REQ)
_evts = collections.deque(maxlen=MAX_EVT)
_relays = collections.deque(maxlen=MAX_RELAY)

# in-flight requests (server "busy" tracking)
_inflight = {}
_inflight_lock = threading.Lock()

# per-minute counters (last 20 minutes)
_minutes = collections.deque(maxlen=20)

_start = time.time()
# ⚠️ (09-Dec) IST - server UTC hai. Logs screen ke times ab IST me.
_boot = isttime.stamp()


# ── helpers ──────────────────────────────────────────────────────────────
def _hhmmss(ts):
    try:
        return isttime.hhmmss(ts)
    except Exception:
        return ""


def _stamp(ts=None):
    ts = time.time() if ts is None else ts
    return {"t": round(ts, 3),
            "time": _hhmmss(ts),
            "dt": isttime.full(ts)}


def _minute_key(ts):
    return int(ts // 60)


# ── request log ──────────────────────────────────────────────────────────
def req_start(path, method="GET", user=""):
    """Request shuru - in-flight track karne ke liye. Token wapas deta hai."""
    token = "%s-%d-%d" % (id(path), int(time.time() * 1000),
                          threading.get_ident())
    rec = {"path": path, "method": method, "user": user,
           "started": time.time()}
    with _inflight_lock:
        _inflight[token] = rec
    return token


def req_end(token, status=None, ms=None):
    """Request khatam - in-flight se hatao."""
    if not token:
        return
    with _inflight_lock:
        _inflight.pop(token, None)


def note_req(method, path, status, ms, user="", ip="", note=""):
    """Web request entry (bounded)."""
    rec = _stamp()
    rec.update({"method": method, "path": path, "status": status,
                "ms": round(float(ms or 0), 1), "user": user,
                "ip": ip, "note": note})
    with _lock:
        _reqs.append(rec)
        key = _minute_key(rec["t"])
        if _minutes and _minutes[-1][0] == key:
            m = list(_minutes[-1])
            m[1] += 1
            if int(status or 0) >= 500:
                m[2] += 1
            m[3] += rec["ms"]
            _minutes[-1] = tuple(m)
        else:
            _minutes.append((key, 1, 1 if int(status or 0) >= 500 else 0,
                             rec["ms"]))
    return rec


# ── app events ───────────────────────────────────────────────────────────
def note_event(kind, msg, **fields):
    """App-level event (job start/stop, data ingest, error...)."""
    rec = _stamp()
    rec["kind"] = str(kind or "info")[:24]
    rec["msg"] = str(msg or "")[:400]
    if fields:
        rec["f"] = {k: v for k, v in fields.items() if v is not None}
    with _lock:
        _evts.append(rec)
    return rec


# ── relay traffic ────────────────────────────────────────────────────────
def note_relay(host, action, ms, ok=True, err="", extra=""):
    """Relay call entry (host, action, time, result)."""
    rec = _stamp()
    rec.update({"host": str(host or "")[:80],
                "action": str(action or "")[:40],
                "ms": round(float(ms or 0), 1),
                "ok": bool(ok),
                "err": str(err or "")[:200],
                "extra": str(extra or "")[:120]})
    with _lock:
        _relays.append(rec)
    return rec


# ── readers ──────────────────────────────────────────────────────────────
def requests_log(limit=100):
    limit = max(1, min(int(limit or 100), MAX_REQ))
    with _lock:
        items = list(_reqs)
    items.reverse()
    return items[:limit]


def events_log(limit=100):
    limit = max(1, min(int(limit or 100), MAX_EVT))
    with _lock:
        items = list(_evts)
    items.reverse()
    return items[:limit]


def relay_log(limit=100):
    limit = max(1, min(int(limit or 100), MAX_RELAY))
    with _lock:
        items = list(_relays)
    items.reverse()
    return items[:limit]


def clear():
    with _lock:
        _reqs.clear()
        _evts.clear()
        _relays.clear()
        _minutes.clear()
    return True


# ── server status (load / memory / disk / busy) ──────────────────────────
def _mem_info():
    out = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition(":")
                parts = v.strip().split()
                if parts and parts[0].isdigit():
                    out[k] = int(parts[0]) * 1024
    except Exception:
        pass
    if out:
        return out
    # windows fallback
    try:
        import ctypes
        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        ms = _MS()
        ms.dwLength = ctypes.sizeof(_MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        out["MemTotal"] = int(ms.ullTotalPhys)
        out["MemAvailable"] = int(ms.ullAvailPhys)
    except Exception:
        pass
    return out


def _self_rss():
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def server_status():
    """Server ka live status - load, memory, disk, busy, requests/min."""
    now = time.time()
    st = {"boot": _boot, "uptime": round(now - _start, 1),
          "pid": os.getpid(), "threads": threading.active_count()}
    try:
        l1, l5, l15 = os.getloadavg()
        st["load1"], st["load5"], st["load15"] = (round(l1, 2), round(l5, 2),
                                                  round(l15, 2))
    except Exception:
        st["load1"] = st["load5"] = st["load15"] = 0.0
    try:
        st["cpus"] = os.cpu_count() or 1
    except Exception:
        st["cpus"] = 1
    st["load_pct"] = round(100.0 * st["load1"] / max(1, st["cpus"]))
    st["busy"] = "busy" if st["load_pct"] >= 80 else (
        "warm" if st["load_pct"] >= 40 else "idle")
    mi = _mem_info()
    st["mem_total"] = mi.get("MemTotal", 0)
    st["mem_avail"] = mi.get("MemAvailable", 0)
    if st["mem_total"]:
        st["mem_pct"] = round(100.0 * (1 - st["mem_avail"] / st["mem_total"]))
    else:
        st["mem_pct"] = 0
    st["rss"] = _self_rss()
    try:
        import shutil
        du = shutil.disk_usage(os.path.dirname(os.path.abspath(__file__)))
        st["disk_total"] = du.total
        st["disk_free"] = du.free
        st["disk_pct"] = round(100.0 * (1 - du.free / max(1, du.total)))
    except Exception:
        st["disk_total"] = st["disk_free"] = 0
        st["disk_pct"] = 0
    with _inflight_lock:
        # stale entries (request beech me hi mar gaya) hatao - 10 min stale
        cut = now - 600
        for k in [k for k, r in _inflight.items()
                  if r.get("started", now) < cut]:
            _inflight.pop(k, None)
        st["inflight"] = len(_inflight)
        st["inflight_list"] = [
            {"path": r.get("path"), "method": r.get("method"),
             "for": round(now - r.get("started", now), 1)}
            for r in sorted(_inflight.values(),
                            key=lambda x: x.get("started", 0))[-8:]]
    with _lock:
        mins = list(_minutes)
        st["per_min"] = [{"minute": _hhmmss(m[0] * 60), "n": m[1],
                          "err": m[2], "avg_ms": round(m[3] / max(1, m[1]), 1)}
                         for m in mins]
        st["req_total"] = sum(m[1] for m in mins)
        st["err_total"] = sum(m[2] for m in mins)
        st["req_count"] = len(_reqs)
        st["evt_count"] = len(_evts)
        st["relay_count"] = len(_relays)
    st["now"] = _stamp(now)
    return st
