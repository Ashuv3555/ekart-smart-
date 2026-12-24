"""TMS CLIENT - relay tunnel se search (single + bulk, tracking + bag).

Flow: app -> byethost relay -> VPN laptop (DESKTOP-3631OUD) -> TMS 10.24.1.71

Relay secret env var se aata hai (EKART_RELAY_SECRET). Code me hard-coded
kuch nahi hai - public repo safe rehta hai.

SESSION: TMS BFF ko `session` cookie + `csrf-token` chahiye. Ye relay ke
`get_config` se aata hai (VPN worker regularly push karta hai). Token 1 ghante
ka hota hai - 401 aaye to app khud VPN laptop ko "SESSION REFRESH" bhej ke
naya session le aata hai (user ko kuch na karna padta).

Bulk search ek call me 3000 tracking IDs leta hai; chunk fail ho to
half-split karke retry hota hai. Bulk BAG search ka safe limit 150 hai
(300 pe server HTTP 500 deta hai).
"""
import base64
import json
import os
import re
import threading
import time

from core import relay as relay_client

try:
    from core import bagdata, paths
    from core import isttime
except ImportError:                     # direct module import
    from . import bagdata, paths  # type: ignore
    from . import isttime  # type: ignore

# ── TMS REQUEST GATE (17-Dec round-65) ─────────────────────────────────
# GLOBAL request manager: STOP switch + concurrency limit + metrics +
# multi-track dedup cache. Isse:
#   * admin WEB se saari TMS requests TURANT rok/resume kar sakta hai
#     (stopped gate par har call FAST-FAIL karti hai - koi hang nahi),
#   * concurrent TMS calls limit (default 2) - relay lane par stampede
#     nahi (LANE_BUSY kam),
#   * bulkbags/bagfollow/import ke REPEATED same-ID requests 10 min ke
#     andar CACHE se poorre hote hain (relay par bilkul nahi jaate).
_TMS_GATE = {"stopped": False, "reason": "", "at": 0.0}
_TMS_METRICS = {"calls": 0, "errors": 0, "lane_busy": 0,
                "stopped_blocks": 0, "cache_hits": 0}
_TMS_SEM = threading.BoundedSemaphore(
    int(os.environ.get("EKART_TMS_CONCURRENCY", "2")))
_TMS_GATE_LOCK = threading.Lock()
# multi-track dedup cache: sid -> {"t": ts, "rec": {...}}
_MT_CACHE = {}
_MT_CACHE_LOCK = threading.Lock()
_MT_CACHE_TTL = int(os.environ.get("EKART_TMS_CACHE_TTL", "600"))
_MT_CACHE_MAX = int(os.environ.get("EKART_TMS_CACHE_MAX", "30000"))


def tms_stop(reason="admin"):
    """Saari TMS requests TURANT rok do (fail-fast)."""
    with _TMS_GATE_LOCK:
        _TMS_GATE["stopped"] = True
        _TMS_GATE["reason"] = str(reason or "admin")[:120]
        _TMS_GATE["at"] = time.time()
    return {"ok": True, "stopped": True}


def tms_resume():
    """TMS requests wapas chalu (gate open)."""
    with _TMS_GATE_LOCK:
        _TMS_GATE["stopped"] = False
        _TMS_GATE["reason"] = ""
        _TMS_GATE["at"] = time.time()
    return {"ok": True, "stopped": False}


def tms_gate_check():
    """True = call allowed. False = STOPPED (caller fast-fail kare)."""
    if _TMS_GATE.get("stopped"):
        with _TMS_GATE_LOCK:
            _TMS_METRICS["stopped_blocks"] += 1
        return False
    return True


def tms_gate_status():
    with _TMS_GATE_LOCK:
        d = dict(_TMS_GATE)
    d.update(_TMS_METRICS)
    with _MT_CACHE_LOCK:
        d["cache_entries"] = len(_MT_CACHE)
    return d

# ── /TMS REQUEST GATE ──────────────────────────────────────────────────

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ⚠️ 06-Dec: PRIMARY = Hostinger (humanrightswing.in), fallback = byethost.
RELAY_URL = os.environ.get(
    "EKART_RELAY_URL", "https://humanrightswing.in/api/relay.php")
TMS_BASE = os.environ.get("EKART_TMS_BASE", "http://10.24.1.71")
PREFER_HOST = os.environ.get("EKART_PREFER_HOST", "DESKTOP-3631OUD")
MAX_CHUNK = int(os.environ.get("EKART_MAX_CHUNK", "3000"))
# Bag multi-track chunk size.
# ⚠️ 08-Dec LIVE BENCH (VPN ON) - ROOT CAUSE of "bag search slow":
#    chunk 300 -> 86.5 s / 1,000 bag (21 calls, 525 FAILED calls)
#    chunk 100 -> 36.4 s / 300 bags (300 failed calls)
#    chunk  50 -> 29.7 s / 300 bags (0 failed)  <-- SWEET SPOT
#    chunk  25 -> 11.1 s / 300 bags (0 failed)
#    chunk  25 -> 27.2 s / 1,000 bags (target < 60 s -> MET, 2.2x better)
#    chunk  50 -> 49.9 s / 1,000 bags (target met, par 2x calls)
#    Kyu: ek bag me ~46 shipments hote hain -> 300 bags = ~13,800 shipment
#    records ek call me = TMS ka response limit CROSS -> HTTP 500 "Bags
#    not found" -> phir 4-way split ladder (hundreds of failed calls).
#    Chhota chunk = ek call me data fit + ZERO failed calls.
#    Ab chunk 50 (env se badal sakte ho: EKART_BAG_MAX_CHUNK).
BAG_MAX_CHUNK = int(os.environ.get("EKART_BAG_MAX_CHUNK", "50"))
# chunk split hone par kitne halves parallel chalein
BAG_SPLIT_WORKERS = int(os.environ.get("EKART_BAG_SPLIT_WORKERS", "8"))
# ⚠️ TOP-LEVEL parallelism (06-Dec speed fix)
#    Puraha data: 6 parallel x 1000 IDs = 1037 s (347 IDs/min) - relay
#    ke PUSH_FAIL storm ki wajah se. Fix ke baad 2 parallel x 3000 =
#    375 IDs/s. Ab 6-12 parallel chunks -> 500+ IDs/s.
#    Har parallel chunk = 1 relay push + 1 TMS call (batched protocol
#    me poora wave 1 push + 1 fetch).
BULK_WORKERS = int(os.environ.get("EKART_BULK_WORKERS", "8"))
# Ek relay wave me kitne requests push/fetch kare (batched protocol)
# ⚠️ 06-Dec: 60 -> 100. Worker 24 threads me execute karta hai, par
#    RELAY 60+ requests ek push me rakh leta hai - app ko ek wave me
#    100 probes bhejni ho to 100 ki zaroorat hai (proxy_push_many me
#    PHP post_max_size 600 KB se bache rehte hain).
BATCH_MAX = int(os.environ.get("EKART_BATCH_MAX", "100"))
# kitni split rounds tak jaaye (300 -> 150 -> 75 -> ... 1)
BAG_MAX_DEPTH = int(os.environ.get("EKART_BAG_MAX_DEPTH", "12"))
# ⚠️ BAG SPLIT STRATEGY (06-Dec speed fix)
#    "Bags not found" = ALL-OR-NOTHING (ek galat ID se poora batch doob
#    jaata hai). Pehle har failing chunk ko 4-way todte the aur phir
#    wahi ladder 5-6 levels chala tha (300 -> 75 -> 19 -> 5 -> 2 -> 1).
#    Ab: chhote failing chunk ko 1-1 ID me tod kar EK parallel wave me
#    probe karte hain - 1 round trip me pata chalta hai kaunsa ID galat
#    hai. Bade chunk (>64) abhi bhi 4-way split (kam calls).
#    Isse "100 me se 99 sahi + 1 galat" wala case 1 round trip me solve
#    hota hai (pehle 4-5 levels = 1-2 min).
BAG_PROBE_MAX = int(os.environ.get("EKART_BAG_PROBE_MAX", "64"))
# ⚠️ TMS bade batch me PARTIAL data deta hai - 200 (success) aata hai par
#    sirf kuch hi bag/shipment IDs ka data hota hai (baaki chupke se drop).
#    Live proof (988 bag IDs, 4 calls): sent=300 -> got=16 / 69 / 52.
#    Is liye jo IDs response me nahi aaye unhe "missing" NAHI maante - wo
#    UNCONFIRMED hain: unhe chhote chunk me dobara check karte hain.
#    (chunk size -> chhota: 300 -> 75 -> 15 -> 5 -> 1)
BAG_SHRINK = (300, 75, 15, 5, 1)
# ek call-round me max kitne TMS calls (budget khatam par leftover queue
# me chala jata hai - background job usse baad me chhote chunk me check
# karta hai)
# ⚠️ 06-Dec: 60 -> 400. Individual-probe strategy me ek 300-ID chunk
#    poori tarah fail hone par 300 single probes lag sakte hain - 60 ka
#    budget beech me kat jata tha aur data "unconfirmed" chhod deta tha.
CALL_BUDGET = int(os.environ.get("EKART_TMS_CALL_BUDGET", "400"))
# same shipment multi-track ke liye
SHIP_MAX_CHUNK = int(os.environ.get("EKART_SHIP_MAX_CHUNK", "3000"))
CFG_TTL = int(os.environ.get("EKART_CFG_TTL", "240"))
CSRF_TTL = int(os.environ.get("EKART_CSRF_TTL", "3600"))
PROXY_WAIT = int(os.environ.get("EKART_PROXY_WAIT", "120"))
TERMINAL_DEFAULT = os.environ.get(
    "EKART_TERMINAL_ID", "01c22307-631f-4b0e-9c9a-7d3e1b9c8f2a")

_CFG = {"cfg": None, "at": 0.0, "csrf": "", "csrf_at": 0.0, "csrf_session": ""}
_REFRESH_LOCK = {"at": 0.0}
_LAST_ERR = {"code": 0, "text": "", "error": "", "detail": ""}
# CSRF page fetch ka last failure (reason) - debugging ke liye
_CSRF_ERR = {"error": "", "detail": ""}
# Worker online/offline check ka cache (CSRF page fetch se pehle use hota
# hai - har call par relay hit na ho).
_WORKER_ST = {"at": 0.0, "ok": True}
WORKER_CHECK_TTL = int(os.environ.get("EKART_WORKER_CHECK_TTL", "30"))
# Per-ID detail endpoint (/shipment/<id>/track) aksar 500 deta hai jabki
# multi-track chalta hai -> har search me 2 extra slow calls. Jab tak woh
# endpoint fail hota rahe, use skip karte hain (har 5 min me ek baar try).
_DETAIL_STATE = {"fail": 0, "broken_until": 0.0, "last_try": 0.0}
DETAIL_BROKEN_TTL = int(os.environ.get("EKART_DETAIL_BROKEN_TTL", "300"))
POLL_SLEEP = float(os.environ.get("EKART_POLL_SLEEP", "0.7"))
# Relay push kitni baar try ho (har attempt NAYA request_id ke saath).
PUSH_ATTEMPTS = int(os.environ.get("EKART_PUSH_ATTEMPTS", "3"))


def last_error():
    """Last TMS call ka error (VPN_OFF / TIMEOUT / RELAY_FAIL etc.)."""
    return dict(_LAST_ERR)


# ── relay priority lane ─────────────────────────────────────────────────
# VPN laptop ka relay ek time me ek hi kaam karta hai. Agar 5-6 jobs
# ek saath TMS call karein to har call 2-4 min me TIMEOUT ho jati hai
# (queue me atak ke) aur koi data nahi aata.
#
# Is liye "bulk bags" job chalte time relay USI ke liye reserve hota hai
# (file lock - app restart par bhi survive karta hai). Baaki jobs
# (pull / import / contact / bag-follow) uske liye wait karti hain -
# unka data safe rehta hai, bas thoda late aata hai.
PRIORITY_FILE = os.path.join(paths.PRIVATE_DIR, "relay_priority.json")
PRIORITY_TTL = int(os.environ.get("EKART_RELAY_PRIORITY_TTL", "1200"))
# Bulk calls ke liye relay me zyada der wait kar sakte hain (background
# job hai - nginx ka 60s limit us par nahi lagta).
BULK_PROXY_WAIT = int(os.environ.get("EKART_BULK_PROXY_WAIT", "300"))
# Interactive (web) request relay lane ka max wait (seconds). Isse zyada
# wait karne se nginx 60s par request kat deta hai (307) - user ko
# "Loading..." atak dikhta hai. 8s ke baad clear error message.
WEB_LANE_WAIT = int(os.environ.get("EKART_WEB_LANE_WAIT", "8"))
# ── LANE PREEMPT (07-Dec) ────────────────────────────────────────────────
# Purana rule: relay lane EXCLUSIVE hai - dusra job wait kare, phir
# LANE_BUSY error (180 s tak wait = bench/queue dono fail).
#
# Ab relay me proper request QUEUE hai (SQLite proxy_queue + 24 worker
# threads + 120 claim batch) - matlab relay ek hi waqt me 120 requests
# handle kar sakta hai. Is liye lane ko "starvation" ka reason banana
# galat hai: bench + daily job + contact job ek saath chal sakte hain.
#
# Naya rule:
#   * wait Bounded hai (LANE_WAIT_MAX) - 45 s se zyada koi nahi rukta,
#   * uske baad named owner (queue job / bench) lane PREEMPT kar leta
#     hai aur apna kaam chala deta hai (relay queue sambhal leta hai),
#   * anonymous (owner="") web request preempt nahi karta - useko
#     8 s baad saaf "background job relay use kar raha hai" message.
LANE_WAIT_MAX = int(os.environ.get("EKART_LANE_WAIT_MAX", "45"))
LANE_PREEMPT = str(os.environ.get("EKART_LANE_PREEMPT", "1")).lower() \
    not in ("0", "false", "no")
LANE_PREEMPT_AFTER = float(os.environ.get("EKART_LANE_PREEMPT_AFTER", "8"))
_LOCAL = threading.local()


# ── GLOBAL IN-FLIGHT BUDGET (06-Dec) ─────────────────────────────────────
# ⚠️ Ye zaroori hai: bulk-bags queue 24 chunks ek saath chala sakta hai,
#    aur har chunk apna wave (BULK_WORKERS=24 items) banata hai ->
#    24 x 24 = 576 concurrent TMS calls ek hi moment me. Relay SQLite
#    (write lock) + worker (32 threads) dono overload ho jate the ->
#    PUSH_FAIL / timeout / data loss ka risk.
#
#    Is liye ek GLOBAL budget: app ke POORE process me in-flight TMS
#    calls <= EKART_MAX_INFLIGHT (default 100). Relay ka claim limit
#    (120) aur worker threads (32) dono se match karta hai.
#
#    Wave chhota kar ke chalao - data safe, speed thodi kam par
#    RELIABLE (jo zaroori hai - 5000 bags/daily chalna hai).
MAX_INFLIGHT = int(os.environ.get("EKART_MAX_INFLIGHT", "100"))


class _InflightBudget(object):
    """Threads ke beech shared in-flight TMS-call budget."""

    def __init__(self, cap):
        self.cap = max(1, int(cap or 1))
        self.cur = 0
        self.cv = threading.Condition()

    def acquire(self, want, timeout=30.0, grace=1.5):
        """Kam se kam 1 permit le kar max `want` le lo.

        Poora `want` mile tab tak wait karta hai (grace = 1.5 s). Phir
        jo bhi available hai utna le lo (wave chhota ho jayega).
        Returns: permit count (0 = timeout).
        """
        want = max(1, int(want or 1))
        end = time.time() + max(0.5, float(timeout or 30.0))
        grace_end = time.time() + max(0.0, float(grace or 0.0))
        with self.cv:
            while True:
                free = self.cap - self.cur
                if free > 0 and (free >= want or time.time() >= grace_end):
                    take = min(want, free)
                    self.cur += take
                    return take
                left = end - time.time()
                if left <= 0:
                    return 0
                self.cv.wait(min(0.05, left))

    def release(self, n):
        with self.cv:
            self.cur = max(0, self.cur - max(0, int(n or 0)))
            self.cv.notify_all()

    def stats(self):
        with self.cv:
            return {"cap": self.cap, "cur": self.cur}


_INFLIGHT = _InflightBudget(MAX_INFLIGHT)


def set_web_request(flag=True):
    """Ye thread web request handle kar raha hai (background nahi)."""
    _LOCAL.web = bool(flag)


def in_web_request():
    """Current thread web request hai? (relay lane ka wait yahan se
    chhota hota hai - nginx 60s me request maar deta hai)"""
    return bool(getattr(_LOCAL, "web", False))


def _priority_read():
    try:
        with open(PRIORITY_FILE, encoding="utf-8") as f:
            return json.loads(f.read() or "{}")
    except Exception as e:
        print(f"[TMS] priority_read error: {e}", flush=True)
        return {}


def priority_owner():
    """Relay abhi kis job ke liye reserved hai? ('' = free)"""
    d = _priority_read()
    who = str(d.get("owner") or "").strip()
    if not who:
        return ""
    try:
        ts = float(d.get("at") or 0)
    except Exception:
        ts = 0.0
    if ts and (time.time() - ts) > PRIORITY_TTL:
        return ""
    return who


def hold_priority(owner, ttl=None):
    """Relay ko is job ke liye reserve karo (timestamp refresh bhi)."""
    who = str(owner or "").strip()
    if not who:
        return
    try:
        os.makedirs(os.path.dirname(PRIORITY_FILE), exist_ok=True)
        with open(PRIORITY_FILE, "w", encoding="utf-8") as f:
            json.dump({"owner": who, "at": time.time(),
                       "ttl": int(ttl or PRIORITY_TTL)}, f)
    except Exception as e:
        print(f"[TMS] priority_write error: {e}", flush=True)


def release_priority(owner):
    """Relay ka reservation chhod do (owner hi chhod sakta hai)."""
    if priority_owner() == str(owner or "").strip():
        try:
            os.remove(PRIORITY_FILE)
        except Exception as e:
            print(f"[TMS] priority_write error: {e}", flush=True)


# Ek owner ne lane "share" kar liya hai -> is window me usse dobara
# wait nahi karna (warna har wave me 45 s lag jayenge).
_LANE_SHARED = {}
_LANE_SHARED_TTL = float(os.environ.get("EKART_LANE_SHARED_TTL", "900"))


def lane_shared_now(owner):
    """Ye owner abhi lane share kar raha hai? (cache hit)"""
    me = str(owner or "").strip()
    if not me:
        return False
    exp = _LANE_SHARED.get(me) or 0
    if exp and time.time() < exp:
        return True
    if exp:
        _LANE_SHARED.pop(me, None)
    return False


def wait_for_lane(owner="", budget=0):
    """Relay lane wait - BOUNDED + starvation-proof.

    Purana behaviour: lane exclusive, 180 s wait, phir LANE_BUSY error
    (bench + daily job dono fail ho jate the).

    Naya behaviour:
      * lane free ya same owner  -> turant chalo,
      * doosra NAMED job (queue / bench) lane hold kare -> chhota wait
        (LANE_PREEMPT_AFTER) ke baad relay ka request QUEUE sambhal
        leta hai, is liye call chali jaati hai (starvation nahi),
      * ANONYMOUS (owner="") web request -> WEB_LANE_WAIT (8 s) baad
        saaf LANE_BUSY message (user ko pata chale background job
        relay use kar raha hai).

    Returns True = call chala sakte hain, False = nahi (LANE_BUSY).
    """
    me = str(owner or "").strip()
    t0 = time.time()
    waited = 0
    # ── budget: hamesha bounded (koi 180 s nahi rukega) ────────────────
    if not me:
        if in_web_request():
            budget = min(int(budget or 0) or WEB_LANE_WAIT, WEB_LANE_WAIT)
        else:
            budget = min(int(budget or 0) or LANE_WAIT_MAX, LANE_WAIT_MAX)
    else:
        budget = min(int(budget or 0) or LANE_WAIT_MAX, LANE_WAIT_MAX)
    # Already share kar raha hai? turant chalo
    if me and lane_shared_now(me):
        return True
    while True:
        who = priority_owner()
        if not who or who == me:
            if me:
                hold_priority(me)          # timestamp refresh
            return True
        # ── bounded wait ────────────────────────────────────────────────
        if me and LANE_PREEMPT and \
                (time.time() - t0) >= LANE_PREEMPT_AFTER:
            # Named background job: relay me request queue hai - doosre
            # job ke saath parallel push safe hai. Thoda wait karke apna
            # kaam chalao (starvation nahi, progress hai).
            # NOTE: priority file ka holder CHANGE nahi karte - original
            # holder (jaise daily bulk job) ko priority milegi.
            _LANE_SHARED[me] = time.time() + _LANE_SHARED_TTL
            return True
        if budget and (time.time() - t0) >= budget:
            return False
        time.sleep(2)
        waited += 2
        if waited > 300:                   # max 5 min wait (safety)
            return False


def secret():
    """Relay secret - env var ya private file (gitignored).

    Priority:
      1. env EKART_RELAY_SECRET
      2. data/private/relay_secret.txt   (FTP upload se set kar sakte ho,
         env var ki zaroorat nahi)

    ⚠️ UTF-8 BOM hataya jata hai - Windows se file upload karne par BOM
    lag jata hai aur relay "BAD_KEY" de deta tha.
    """
    e = os.environ.get("EKART_RELAY_SECRET")
    if e:
        return e.strip().lstrip("\ufeff")
    try:
        p = paths.private_file("relay_secret.txt")
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig") as f:
                return f.read().strip().lstrip("\ufeff")
    except Exception:
        pass
    return ""


def _post(payload, timeout=120):
    """Relay POST - SSL (expired cert fallback) + byethost JS challenge solve."""
    return relay_client.post_any(payload, timeout=timeout)


def relay(action, timeout=120, **extra):
    p = {"key": secret(), "action": action}
    p.update(extra)
    return _post(p, timeout=timeout)


# ══ SESSION ═════════════════════════════════════════════════════════════
def live_config(force=False):
    """Relay se live config (session cookie + csrf secret)."""
    now = time.time()
    if (not force and _CFG["cfg"] and _CFG["cfg"].get("session")
            and now - _CFG["at"] < CFG_TTL):
        return _CFG["cfg"]
    try:
        # jis relay par session config hai wahi chahiye - primary par
        # khaali config ho to standby se le lo
        def _has_session(r):
            cj = (r or {}).get("config_json") or ""
            if not cj:
                return False
            try:
                return bool(json.loads(cj).get("session"))
            except Exception:
                return False

        d = relay_client.post_any_with_session(
            {"key": secret(), "action": "get_config"}, timeout=45, retries=2,
            need=_has_session)
    except Exception:
        return _CFG["cfg"] or {}
    cj = d.get("config_json") or ""
    cfg = {}
    if cj:
        try:
            cfg = json.loads(cj)
        except Exception:
            cfg = {}
    if cfg.get("session"):
        _CFG["cfg"] = cfg
        _CFG["at"] = now
        # csrf token session se juda hota hai - naya session aaya to csrf
        # invalid ho jayega (tab 205 aakar reset hota hai). Yahan reset
        # nahi karte, warna har config refresh par 30-45s ka "active"
        # call dobara lag jata hai.
        if _CFG.get("csrf_session") and _CFG["csrf_session"] != cfg.get("session"):
            _CFG["csrf"] = ""
            _CFG["csrf_at"] = 0.0
    return cfg or _CFG["cfg"] or {}


def session_age(cfg):
    sess = (cfg or {}).get("session") or ""
    if not sess:
        return 10 ** 9
    try:
        d = json.loads(base64.b64decode(sess + "=" * (-len(sess) % 4))
                       .decode("utf-8", "replace"))
        at = (d.get("hub-ops") or {}).get("accessToken") or ""
        p = at.split(".")[1]
        pay = json.loads(base64.urlsafe_b64decode(
            p + "=" * (-len(p) % 4)).decode("utf-8", "replace"))
        return int(time.time()) - int(pay.get("iat") or 0)
    except Exception:
        return 10 ** 9


def session_expired(cfg):
    sess = (cfg or {}).get("session") or ""
    if not sess:
        return True
    try:
        d = json.loads(base64.b64decode(sess + "=" * (-len(sess) % 4))
                       .decode("utf-8", "replace"))
        at = (d.get("hub-ops") or {}).get("accessToken") or ""
        p = at.split(".")[1]
        pay = json.loads(base64.urlsafe_b64decode(
            p + "=" * (-len(p) % 4)).decode("utf-8", "replace"))
        return int(pay.get("exp") or 0) <= int(time.time())
    except Exception:
        return True


def trigger_session_refresh(target=None):
    """VPN laptop ko remote 'SESSION REFRESH' command bhejo."""
    tgt = target or PREFER_HOST
    try:
        return relay("send_command", timeout=60, command="SESSION REFRESH",
                     target=tgt)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def refresh_session(wait=150):
    """Session refresh trigger + naya config wait karo.

    Throttle: 90s ke andar ek hi refresh (har refresh 30-45s leta hai).
    """
    now = time.time()
    if now - (_REFRESH_LOCK.get("at") or 0) < 90:
        return live_config()
    _REFRESH_LOCK["at"] = now
    trigger_session_refresh()
    old = (_CFG["cfg"] or {}).get("session", "")
    deadline = time.time() + wait
    while time.time() < deadline:
        cfg = live_config(force=True)
        if cfg.get("session") and cfg.get("session") != old:
            return cfg
        time.sleep(4)
    return live_config(force=True)


# config ka "csrf" 24-char `csrfSecret` hai - page ka csrf-token 36-char.
# POST (multi-track) ke liye 24-char secret se 205 EBADCSRFTOKEN aata hai.
CSRF_MIN_LEN = 30


def _csrf_usable(tok, for_post=False):
    """Token POST ke liye usable hai?

    config ka 24-char `csrfSecret` GET ke liye chalta hai par POST ke liye
    205 EBADCSRFTOKEN deta hai - isliye POST par token >= 30 chars hona
    zaroori hai.
    """
    t = str(tok or "").strip()
    if not t:
        return False
    if for_post and len(t) < CSRF_MIN_LEN:
        return False
    return True


# ── 36-char CSRF page token: LOCAL FILE CACHE (07-Dec) ────────────────────
# LIVE PROBE (07-Dec): ek naye process me pehla POST 466 s tak latak jata
# tha (CSRF_UNAVAILABLE) - page GET slow/500 rehta hai aur relay lane
# busy hota hai. Phir wahi process 2nd attempt me 171 s me 998 bags la
# gaya. Matlab: token chahiye, but scrape karna unreliable hai.
#
# FIX: 36-char page token ko private folder me cache karo (session ke
# saath bound). Ab:
#   * app restart ke baad token turant available hai (no cold start)
#   * naya script / bench retry / P2 local flow - instant POST
#   * serve.py ka warm-up thread is file ko refresh karta rehta hai
CSRF_FILE = "csrf_page.json"
# Tests me file cache band karna zaroori hai (warna token file se aa
# jayega aur _proxy call hi nahi hoga - owner assertions fail honge).
CSRF_FILE_OK = str(os.environ.get("EKART_CSRF_FILE_CACHE", "1")).lower() \
    not in ("0", "false", "no", "off")


def csrf_cache_clear():
    """CSRF file cache hata do (test / manual recovery)."""
    try:
        p = paths.private_file(CSRF_FILE)
        if os.path.exists(p):
            os.remove(p)
        return True
    except Exception:
        return False


def _session_sig(sess):
    """Session ka short signature (cache key ke liye).

    ⚠️ Pehle sirf `len(session)` compare hota tha - naya session agar
       same length ka hua to purana (galat) token accept ho jata tha
       -> 205 EBADCSRFTOKEN. Ab SHA1 prefix use karte hain.
    """
    import hashlib
    return hashlib.sha1(str(sess or "").encode("utf-8",
                                               "replace")).hexdigest()[:16]


def _csrf_file_read(sess):
    """File cache se 36-char token (same session + fresh hona chahiye)."""
    if not CSRF_FILE_OK:
        return ""
    try:
        p = paths.private_file(CSRF_FILE)
        if not os.path.exists(p):
            return ""
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        tok = str(d.get("token") or "").strip()
        if not _csrf_usable(tok, True):
            return ""
        sig = str(d.get("session_sig") or "")
        if not sig:
            # purana format (sirf length) - backward compat
            if int(d.get("session_len") or 0) != len(str(sess or "")):
                return ""
        elif sig != _session_sig(sess):
            return ""                      # naya session -> purana token bekaar
        if time.time() - float(d.get("at") or 0) > CSRF_TTL:
            return ""                      # stale
        return tok
    except Exception:
        return ""


def _csrf_file_write(tok, sess):
    """36-char token ko private file me cache karo (best effort)."""
    if not CSRF_FILE_OK:
        return
    try:
        tok = str(tok or "").strip()
        if not _csrf_usable(tok, True):
            return
        p = paths.private_file(CSRF_FILE)
        d = {"token": tok, "at": time.time(),
             "session_len": len(str(sess or "")),
             "session_sig": _session_sig(sess),
             "ts": isttime.stamp()}
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        try:
            os.replace(tmp, p)
        except Exception:
            try:
                os.remove(p)
            except Exception:
                pass
            os.replace(tmp, p)
    except Exception:
        pass


def worker_available(timeout=15, stale_minutes=15):
    """VPN laptop worker online hai? (30 s cache ke saath)

    ⚠️ Ye CSRF page fetch se pehle use hota hai. VPN OFF laptop se request
       PUSH karna bekaar hai - koi usay claim nahi karta aur wo relay
       queue me PENDING atak jati hai. 10 aise stuck GETs dekh rahe the
       (URL: /hub-ops/runsheet/list-runsheet/active - yahi CSRF page hai).
       VPN on hone par bhi purane PENDING rows pehle process hote hain
       (worker FIFO order me claim karta hai) - isliye push hi nahi karna.

    Unknown (relay fail / device list nahi mili) -> True (block mat karo).
    """
    now = time.time()
    if now - (_WORKER_ST.get("at") or 0) < WORKER_CHECK_TTL:
        return bool(_WORKER_ST.get("ok"))
    ok = True
    try:
        st = worker_online(timeout=timeout, stale_minutes=stale_minutes)
        ok = bool(st.get("ok", True))
    except Exception:
        ok = True
    _WORKER_ST["at"] = now
    _WORKER_ST["ok"] = ok
    return ok


def csrf_token(cfg=None, owner="", for_post=False, attempts=2,
               page_timeout=120):
    """Asili CSRF token (36 chars) - app page ke meta csrf-token se.

    Cache session ke saath bind hota hai. Pehle har config refresh par token
    dobara fetch hota tha (30-45s per "active" call) - ab wahi token reuse
    hota hai jab tak session same hai.

    ⚠️ `owner` ZAROORI hai (06-Dec fix): page fetch `_proxy()` se hota hai
       aur pehle owner BHEJA HI NAHI jata tha. Jab koi background job relay
       lane hold karta tha to owner="" wala fetch LANE_BUSY de deta tha
       (72 s waste + 24-char csrfSecret par SILENT fallback) - phir har POST
       par 205 EBADCSRFTOKEN. Ab same owner jaata hai, to `wait_for_lane()`
       same-owner ko turant jaan deta hai aur 36-char token mil jaata hai.
    """
    now = time.time()
    cfg = cfg or live_config()
    sess = cfg.get("session") or ""
    cached_ok = (_CFG["csrf"]
                 and now - _CFG.get("csrf_at", 0) < CSRF_TTL
                 and (not _CFG.get("csrf_session")
                      or _CFG["csrf_session"] == sess))
    if cached_ok and _csrf_usable(_CFG["csrf"], for_post):
        return _CFG["csrf"]
    # ── FILE CACHE (07-Dec) ────────────────────────────────────────────
    #   36-char POST token ko private file me se lo (app restart / naya
    #   process me bhi turant usable). Session change ya stale ho to
    #   ignore hoga - niche normal page scrape chalta hai.
    if for_post:
        try:
            ftok = _csrf_file_read(sess)
        except Exception:
            ftok = ""
        if ftok:
            _CFG["csrf"] = ftok
            _CFG["csrf_at"] = now
            _CFG["csrf_session"] = sess
            return ftok
    if not sess:
        return _CFG.get("csrf", "") or ""
    # ⚠️ Worker offline hai to page fetch PUSH mat karo - wo relay queue
    #    me PENDING atak jati hai (koi claim nahi karta) aur VPN on hone
    #    par purani requests pehle process hoti hain (FIFO).
    if not worker_available():
        old = _CFG.get("csrf", "") or ""
        return old if _csrf_usable(old, for_post) else ""
    # page se 36-char token scrape karo (OWNER ke saath - lane safe)
    _CSRF_ERR.update({"error": "", "detail": ""})
    for attempt in range(max(1, int(attempts or 1))):
        try:
            r = _proxy("GET", TMS_BASE + "/hub-ops/runsheet/list-runsheet/active",
                       headers=_headers(cfg), timeout=page_timeout,
                       owner=owner)
            if int(r.get("status_code") or 0) == 200:
                html = r.get("text") or ""
                m = (re.search(r'<meta[^>]+name=["\']csrf-token["\'][^>]+'
                                r'content=["\']?([^"\']+)["\']?', html, re.I)
                     or re.search(r'<meta[^>]+content=["\']?([^"\']+)["\']?[^>]+'
                                  r'name=["\']csrf-token["\']', html, re.I))
                if m:
                    tok = (m.group(1) or "").strip()
                    if _csrf_usable(tok, for_post):
                        _CFG["csrf"] = tok
                        _CFG["csrf_at"] = now
                        _CFG["csrf_session"] = sess
                        if for_post:
                            _csrf_file_write(tok, sess)
                        return tok
                _CSRF_ERR.update({"error": "NO_TOKEN_IN_PAGE",
                                  "detail": (html or "")[:120]})
            else:
                _CSRF_ERR.update({
                    "error": r.get("error") or ("HTTP_%s" % r.get("status_code")),
                    "detail": (r.get("detail") or r.get("text") or "")[:200]})
        except Exception as e:
            _CSRF_ERR.update({"error": type(e).__name__,
                              "detail": str(e)[:200]})
        if attempt == 0:
            # cache clear + chhota wait - shayad lane free ho gaya
            _CFG["csrf_at"] = 0.0
            try:
                time.sleep(2)
            except Exception:
                pass
    # fetch fail hua -> purana (36-char) token use karo (TMS 205 dega to
    # reset hoga). 24-char csrfSecret POST par KABHI use nahi hota.
    old = _CFG.get("csrf", "") or ""
    if _csrf_usable(old, for_post):
        return old
    if for_post:
        return ""
    return old or cfg.get("csrf", "") or ""


def _headers(cfg=None, csrf=None, content_type="application/json"):
    cfg = cfg or live_config()
    h = {
        "Cookie": ("session=%s; session.sig=%s; ab=%s; X-TERMINAL-ID=%s"
                   % (cfg.get("session", ""),
                      cfg.get("session_sig", ""),
                      cfg.get("ab_cookie", "prodcluster"),
                      cfg.get("terminal_id", TERMINAL_DEFAULT))),
        "csrf-token": csrf or cfg.get("csrf", ""),
        "Accept": "application/json, text/plain, */*",
        "X-TERMINAL-ID": cfg.get("terminal_id", TERMINAL_DEFAULT),
        "x_requested_by": "TRFrontEnd",
        "x_tenant_id": "TRANSPORT",
        "Origin": TMS_BASE,
        "Referer": TMS_BASE + "/hub-ops/tracking/shipments",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/140.0.0.0 Safari/537.36"),
    }
    if content_type:
        h["Content-Type"] = content_type
    return h


# ══ RELAY PROXY ═════════════════════════════════════════════════════════
def _proxy(method, url, headers=None, body=None, timeout=180, poll_sleep=None,
           owner="", stop_check=None, deadline=None):
    """relay proxy_push + proxy_fetch.

    Push/Fetch SAARE relay URLs par hota hai (byethost + apna standby relay):
    VPN laptop jis relay se claim karta hai, request wahi honi chahiye -
    warna request PENDING me atak jayegi.

    `stop_check` = callable - True return kare to chal raha relay poll
    ABHI band ho jata hai (admin ne queue stop ki) - request drop karke.
    Isse "Stop" turant kaam karta hai (worker tak wait nahi karta).

    ⚠️ (09-Dec) `deadline` = caller ka HARD time budget. Push phase
       (timeout=60 x PUSH_ATTEMPTS=3 = 180 s+) bhi isme se bound hai -
       warna push hi 180 s le rahi thi aur fetch shuru hi nahi hota tha.
    """
    import uuid

    def _stopped():
        if stop_check is None:
            return False
        try:
            return bool(stop_check())
        except Exception:
            return False

    # ── priority lane: bulk job chal raha hai to wait karo ───────────
    # Interactive (web) request: chhota wait + clear message. 30-60s
    # wait karne se nginx ka request 307/504 par kat jaata tha aur user
    # ko "Loading..." atak dikhta tha. Ab 8s baad clear error milta hai.
    if _stopped():
        return {"status_code": 0, "text": "", "error": "STOPPED"}
    # ⚠️ 07-Dec: pehle budget = timeout*0.6 (180 s) tha - isse ek
    #    background job pure 180 s tak block karta tha (LANE_BUSY).
    #    Ab wait Bounded hai (LANE_WAIT_MAX = 45 s) aur named owner
    #    8 s baad preempt karke chala jaata hai (relay queue sambhal
    #    leta hai) - starvation nahi.
    budget = min(max(30, int(timeout or 180) * 0.6), LANE_WAIT_MAX)
    if not owner and in_web_request():
        budget = min(budget, WEB_LANE_WAIT)
    if not wait_for_lane(owner, budget=budget):
        who = priority_owner()
        if who and who != str(owner or "").strip():
            return {"status_code": 0, "text": "",
                    "error": "LANE_BUSY", "lane_owner": who}
    if _stopped():
        return {"status_code": 0, "text": "", "error": "STOPPED"}
    # ⚠️ (09-Dec) Effective deadline - caller ke budget ko PUSH bhi
    #    follow karna hai (push + fetch dono).
    eff_deadline = float(deadline) if deadline else (time.time() + timeout)
    rid = uuid.uuid4().hex
    payload = {
        "key": secret(), "action": "proxy_push", "request_id": rid,
        "method": method.upper(), "url": url, "headers": headers or {},
        "body": base64.b64encode(body).decode() if body else "",
        "session_key": "", "follow": 0, "prefer_host": PREFER_HOST,
    }
    pushed = []
    errs = []
    # ⚠️ Push retry NAYA request_id ke saath - relay me request_id PRIMARY
    #    KEY hai (same id dobara = UNIQUE error -> 500 HTML -> PUSH_FAIL).
    #    Pehle sirf 1 push thi: ek read-timeout par poora request PUSH_FAIL
    #    ho jata tha (aur relay actually deliver kar chuka hota tha).
    for attempt in range(PUSH_ATTEMPTS):
        # ⚠️ (09-Dec) Push bhi deadline ke andar - 3 attempts x 60 s
        #    = 180 s (budget khatam hone ke baad bhi push chalta raha).
        _pl = eff_deadline - time.time()
        if _pl <= 2:
            return {"status_code": 0, "text": "", "error": "DEADLINE",
                    "detail": "time budget over (push)"}
        _pto = max(3, min(60, int(_pl)))
        payload["request_id"] = uuid.uuid4().hex
        try:
            for u, p in relay_client.post_all(payload, timeout=_pto, retries=1,
                                             post_retries=1):
                if p.get("ok"):
                    pushed.append(u)
                else:
                    errs.append("%s:%s" % (
                        relay_client._host(u),
                        (p.get("error") or p.get("_error")
                         or p.get("detail") or "?")))
        except Exception as e:
            errs.append("%s: %s" % (type(e).__name__, str(e)[:80]))
        if pushed:
            break
        if attempt + 1 < PUSH_ATTEMPTS:
            time.sleep(1.5)
    if not pushed:
        return {"status_code": 0, "text": "",
                "error": "PUSH_FAIL",
                "detail": ("relay push fail: " + "; ".join(errs))[:300]}
    rid = payload["request_id"]
    deadline = eff_deadline
    # Poll bahut tez karne se relay (free PHP hosting) saturate ho jata hai
    # - har poll ek extra request hai. Bulk pull me 1.5-2s rakhte hain
    # (worker 2s me claim karta hai).
    sleep = poll_sleep or POLL_SLEEP
    while time.time() < deadline:
        if _stopped():
            # admin ne queue stop kiya - pending request drop karo
            try:
                relay_client.post_all(
                    {"key": secret(), "action": "proxy_drop",
                     "request_id": rid}, timeout=20, retries=1)
            except Exception:
                pass
            return {"status_code": 0, "text": "", "error": "STOPPED"}
        # ⚠️ (09-Dec) Poll call ko BAAKI time se bound karo (timeout=45
        #    tha - ek slow poll 40 s ka budget 85 s tak le jata tha ->
        #    front.php 52 s par cut -> LiteSpeed HTML 503/504 page).
        _left = deadline - time.time()
        _fto = max(3, min(45, int(_left)))
        try:
            results = relay_client.post_all(
                {"key": secret(), "action": "proxy_fetch", "request_id": rid},
                timeout=_fto, retries=1)
        except Exception:
            results = []
        for u, r in results:
            if r.get("ok") and r.get("ready"):
                raw = base64.b64decode(r.get("body") or "") if r.get("body") else b""
                text = raw.decode("utf-8", "replace")
                code = int(r.get("status_code") or 0)
                # VPN OFF laptop claim kar lega -> 502 + connect error
                if code == 502 and _is_vpn_off(text):
                    return {"status_code": 502, "text": text, "error": "VPN_OFF"}
                return {"status_code": code, "text": text}
        # relay result polling - 2s granularity bahut slow thi
        time.sleep(sleep)
    try:
        relay_client.post_all(
            {"key": secret(), "action": "proxy_drop", "request_id": rid},
            timeout=20, retries=1)
    except Exception:
        pass
    return {"status_code": 0, "text": "", "error": "TIMEOUT"}


def _proxy_batch(requests, timeout=180, poll_sleep=None, owner="",
                 stop_check=None, deadline=None):
    """N requests ko 1 PUSH + batched FETCH se execute karo.

    ⚠️ 06-Dec SPEED FIX: pehle har request alag push + alag poll hota
       tha. 12 parallel chunks = 12 push + 12×N poll HTTP calls (relay
       par load + SQLite write lock). Ab:
         * push  -> EK call (proxy_push_many) me saare requests
         * fetch -> EK call (proxy_fetch_many) me saare results
       Isse 12-way parallel me bhi relay traffic ~15x kam.

    `requests` = [{method, url, headers, body(bytes|str), timeout}]
    Returns list of {status_code, text, error, detail} (same order).
    """
    import uuid

    reqs = list(requests or [])
    if not reqs:
        return []
    n = len(reqs)
    rids = [uuid.uuid4().hex for _ in range(n)]

    def _stopped():
        if stop_check is None:
            return False
        try:
            return bool(stop_check())
        except Exception:
            return False

    budget = min(max(30, int(timeout or 180) * 0.6), LANE_WAIT_MAX)
    if not owner and in_web_request():
        budget = min(budget, WEB_LANE_WAIT)
    if not wait_for_lane(owner, budget=budget):
        who = priority_owner()
        if who and who != str(owner or "").strip():
            return [{"status_code": 0, "text": "", "error": "LANE_BUSY",
                     "lane_owner": who, "detail": who} for _ in reqs]
    if _stopped():
        return [{"status_code": 0, "text": "", "error": "STOPPED"}
                for _ in reqs]

    # ── PUSH (chunked - PHP post_max_size safe) ────────────────────────
    items = []
    for i, r in enumerate(reqs):
        body = r.get("body")
        if isinstance(body, bytes):
            body = base64.b64encode(body).decode()
        elif body is None:
            body = ""
        items.append({
            "request_id": rids[i],
            "method": str(r.get("method") or "GET").upper(),
            "url": r.get("url") or "",
            "headers": r.get("headers") or {},
            "body": body,
            "session_key": r.get("session_key") or "",
            "follow": 1 if r.get("follow") else 0,
            "prefer_host": PREFER_HOST,
        })
    # ⚠️ PHP post_max_size limit - ek call me poora payload mat bhejo.
    #    BATCH_MAX requests ya 600 KB se zyada -> alag push groups.
    MAX_GROUP = max(1, int(BATCH_MAX or 60))
    MAX_BYTES = 600 * 1024
    groups = []
    cur = []
    cur_b = 0
    for it in items:
        b = len(it["body"]) + len(it["url"]) + 200
        if cur and (len(cur) >= MAX_GROUP or cur_b + b > MAX_BYTES):
            groups.append(cur)
            cur = []
            cur_b = 0
        cur.append(it)
        cur_b += b
    if cur:
        groups.append(cur)

    pushed = False
    errs = []
    use_many = True
    # ⚠️ (09-Dec) Effective deadline - caller ke budget ko PUSH bhi
    #    follow karna hai (push + fetch dono).
    eff_deadline = float(deadline) if deadline else (time.time() + timeout)
    for attempt in range(PUSH_ATTEMPTS):
        # ⚠️ (09-Dec) Push bhi deadline ke andar - 3 attempts x 60 s
        #    = 180 s (budget khatam hone ke baad bhi push chalta raha).
        _pl = eff_deadline - time.time()
        if _pl <= 2:
            return [{"status_code": 0, "text": "", "error": "DEADLINE",
                     "detail": "time budget over (push)"} for _ in reqs]
        _pto = max(3, min(60, int(_pl)))
        try:
            for g in groups:
                if use_many:
                    for u, p in relay_client.post_all(
                            {"key": secret(), "action": "proxy_push_many",
                             "requests": g}, timeout=_pto, retries=1,
                            post_retries=1):
                        if p.get("ok") and (p.get("pushed") or 0) > 0:
                            pushed = True
                        else:
                            e = (p.get("error") or p.get("_error")
                                 or p.get("detail") or "?")
                            errs.append("%s:%s" % (
                                relay_client._host(u), e))
                            # purana relay (batch action nahi jaanta) ->
                            # single push pe switch karo
                            if p.get("error") == "UNKNOWN_ACTION":
                                use_many = False
                if not use_many:
                    # ⚠️ Fallback: purana relay.php (batch nahi jaanta).
                    #    Ek-ek request push karo (slow par kaam karta hai).
                    for it in g:
                        for u, p in relay_client.post_all(
                                {"key": secret(), "action": "proxy_push",
                                 "request_id": it["request_id"],
                                 "method": it["method"], "url": it["url"],
                                 "headers": it["headers"], "body": it["body"],
                                 "session_key": it["session_key"],
                                 "follow": it["follow"],
                                 "prefer_host": it["prefer_host"]},
                                timeout=_pto, retries=1, post_retries=1):
                            if p.get("ok"):
                                pushed = True
                            else:
                                errs.append("%s:%s" % (
                                    relay_client._host(u),
                                    (p.get("error") or p.get("_error")
                                     or "?")))
        except Exception as e:
            errs.append("%s: %s" % (type(e).__name__, str(e)[:80]))
        if pushed:
            break
        if attempt + 1 < PUSH_ATTEMPTS:
            time.sleep(1.5)
    if not pushed:
        return [{"status_code": 0, "text": "", "error": "PUSH_FAIL",
                 "detail": ("relay push fail: " + "; ".join(errs))[:300]}
                for _ in reqs]

    # ── FETCH (batch poll) ─────────────────────────────────────────────
    out = [{"status_code": 0, "text": "", "error": "TIMEOUT"} for _ in reqs]
    left = set(range(n))
    ridx = {rids[i]: i for i in range(n)}
    deadline = eff_deadline
    sleep = poll_sleep or POLL_SLEEP
    while left and time.time() < deadline:
        if _stopped():
            for i in left:
                out[i] = {"status_code": 0, "text": "", "error": "STOPPED"}
            break
        want = sorted(left)
        # ⚠️ (09-Dec) Fetch call ko BAAKI time se bound karo. Pehle
        #    timeout=45 tha - ek slow relay poll 45 s le sakta tha, to
        #    40 s search budget 64-80 s tak chala jata tha (front.php ka
        #    52 s cutoff toot'ta tha -> LiteSpeed HTML 503/504 page).
        _left = deadline - time.time()
        _fto = max(3, min(45, int(_left)))
        # PHP `proxy_fetch_many` max 200 ids ek call me - chhote groups
        try:
            results = []
            for gi in range(0, len(want), 100):
                results.extend(relay_client.post_all(
                    {"key": secret(), "action": "proxy_fetch_many",
                     "request_ids": [rids[i] for i in want[gi:gi + 100]]},
                    timeout=_fto, retries=1))
        except Exception:
            results = []
        many_ok = False
        for u, r in results:
            if not isinstance(r, dict):
                continue
            if r.get("error") == "UNKNOWN_ACTION":
                continue          # purana relay -> fallback neeche
            rr = (r.get("results") or {})
            if not isinstance(rr, dict):
                continue
            many_ok = True
            for rid, val in rr.items():
                i = ridx.get(rid)
                if i is None or i not in left:
                    continue
                code = int((val or {}).get("status_code") or 0)
                raw = (val or {}).get("body") or ""
                try:
                    text = base64.b64decode(raw).decode("utf-8", "replace") \
                        if raw else ""
                except Exception:
                    text = raw
                if code == 502 and _is_vpn_off(text):
                    out[i] = {"status_code": 502, "text": text,
                              "error": "VPN_OFF"}
                else:
                    out[i] = {"status_code": code, "text": text}
                left.discard(i)
        # ⚠️ Fallback: purana relay.php (proxy_fetch_many nahi jaanta)
        if not many_ok and left:
            for i in sorted(left):
                try:
                    singles = relay_client.post_all(
                        {"key": secret(), "action": "proxy_fetch",
                         "request_id": rids[i]}, timeout=45, retries=1)
                except Exception:
                    continue
                for u, r in singles:
                    if not isinstance(r, dict) or not r.get("ready"):
                        continue
                    code = int(r.get("status_code") or 0)
                    raw = r.get("body") or ""
                    try:
                        text = base64.b64decode(raw).decode("utf-8", "replace") \
                            if raw else ""
                    except Exception:
                        text = raw
                    if code == 502 and _is_vpn_off(text):
                        out[i] = {"status_code": 502, "text": text,
                                  "error": "VPN_OFF"}
                    else:
                        out[i] = {"status_code": code, "text": text}
                    left.discard(i)
                    break
        if not left:
            break
        time.sleep(sleep)
    # pending requests relay se hata do (queue atka na rahe)
    if left:
        try:
            relay_client.post_all(
                {"key": secret(), "action": "proxy_drop",
                 "request_ids": [rids[i] for i in sorted(left)]},
                timeout=20, retries=1)
        except Exception:
            pass
    return out


def _is_vpn_off(text):
    t = (text or "").lower()
    return ("connecttimeout" in t or t.startswith("err:") or
            "newconnectionerror" in t or "refused" in t or
            "connection aborted" in t)


def _json(resp):
    try:
        return json.loads(resp.get("text") or "")
    except Exception:
        return {}


def _api(method, path, body=None, timeout=240, retries=2, allow_refresh=True,
         poll_sleep=None, owner="", wait_cap=None, stop_check=None,
         deadline=None):
    """(round-65) GATE wrapper - STOP switch + concurrency + metrics.

    Asli request `_api_inner` me hai. Gate STOPPED ho to turant
    fail-fast (koi hang nahi), concurrency semaphore relay lane par
    stampede rokta hai, metrics web card me dikhte hain.
    """
    if not tms_gate_check():
        return {"status_code": 0, "text": "",
                "error": "TMS_STOPPED",
                "detail": _TMS_GATE.get("reason") or "stopped by admin"}
    with _TMS_SEM:
        with _TMS_GATE_LOCK:
            _TMS_METRICS["calls"] += 1
        r = _api_inner(method, path, body=body, timeout=timeout,
                       retries=retries, allow_refresh=allow_refresh,
                       poll_sleep=poll_sleep, owner=owner,
                       wait_cap=wait_cap, stop_check=stop_check,
                       deadline=deadline)
        code = int((r or {}).get("status_code") or 0)
        err = str((r or {}).get("error") or "")
        with _TMS_GATE_LOCK:
            if code != 200 or err:
                _TMS_METRICS["errors"] += 1
            if "LANE_BUSY" in err or "LANE_BUSY" in str(
                    (r or {}).get("detail") or ""):
                _TMS_METRICS["lane_busy"] += 1
        return r


def _api_inner(method, path, body=None, timeout=240, retries=2,
               allow_refresh=True, poll_sleep=None, owner="", wait_cap=None,
               stop_check=None, deadline=None):
    """Central TMS call - session/cookie/csrf manage + auto refresh.

    ⚠️ POST (multi-track) par TMS 205 `EBADCSRFTOKEN` ("invalid csrf
       token") deta hai jab:
         * page ka csrf-token stale ho gaya (1 ghante se zyada purana), ya
         * relay ka session (JWT) expire ho gaya.
       Yahi asli wajah thi ki 200-300 bag wale calls "error" dete the aur
       sirf 30-40 bags aate the. Ab:
         1. 205 aaye to naya csrf-token scrape karke dobara try,
         2. phir bhi 205 -> naya SESSION (VPN laptop se refresh),
         3. session JWT expire ho chuka ho to POST se pehle hi refresh.

    allow_refresh=False -> 401/500 par session refresh mat karo (detail
    endpoint 500 deta hai jabki multi-track chalta hai - extra refresh
    har search me 30-45s extra leta tha).
    """
    url = TMS_BASE + path
    cap = int(wait_cap or PROXY_WAIT)
    wait = min(int(timeout), cap)
    # ── HARD TIME BUDGET (09-Dec "Unexpected token '<'" fix) ─────────────
    # Web server (LiteSpeed) 60 s par request kaat kar HTML 504 page
    # bhejta hai -> browser ko JSON nahi milta ("Unexpected token '<'").
    # Is liye EK bhi TMS call apne deadline se upar wait nahi karegi -
    # warna wave 300 s tak block ho jati thi (BULK_PROXY_WAIT) aur web
    # request HTML error page par mar jati thi.
    if deadline:
        left = deadline - time.time()
        if left <= 0:
            return {"status_code": 0, "text": "", "error": "DEADLINE",
                    "detail": "time budget over"}
        wait = min(wait, max(3, int(left)))
    last = {"status_code": 0, "text": "", "error": "NO_CALL"}
    is_post = method.upper() == "POST"

    def _refresh():
        """DEADLINE-aware session refresh (bounded wait).

        ⚠️ (09-Dec) `refresh_session(wait=150)` apna deadline khud banata
        tha - 50 s budget par bhi 74-93 s tak chal jaata tha. Ab wait
        bache hue budget se bound hai (refresh + retry fit ho tabhi).
        """
        left = _left_sec(deadline)
        wait = 150
        if left is not None:
            if left < 12:
                return False
            wait = max(10, min(wait, int(left) - 8))
        try:
            refresh_session(wait=wait)
            return True
        except Exception:
            return False

    for attempt in range(retries):
        # ⚠️ (09-Dec) DEADLINE ENFORCEMENT - retry loop apne deadline se
        #    bahar nahi jaana chahiye. Pehle har 500 par session refresh
        #    (56 s) + retry hota tha -> 50 s deadline par call 74-93 s
        #    chala tha aur LiteSpeed HTML 504 page bhej deta tha.
        _left = _left_sec(deadline)
        if _left is not None and _left <= 0:
            return {"status_code": 0, "text": "", "error": "DEADLINE",
                    "detail": "time budget over"}
        cfg = live_config(force=(attempt > 0))
        # expired session par POST turant 205 deta hai - pehle hi refresh
        if is_post and attempt == 0 and allow_refresh and session_expired(cfg):
            if _refresh_ok(deadline):
                try:
                    _refresh()
                    cfg = live_config(force=True)
                except Exception:
                    pass
        csrf = csrf_token(cfg, owner=owner, for_post=is_post)
        # ⚠️ POST par 24-char csrfSecret KABHI nahi bhejte - usse hamesha
        #    205 EBADCSRFTOKEN aata hai. Valid token nahi mila to request
        #    bhejne ka koi matlab nahi - infra error return karo (queue
        #    dobara try karegi, "not found" ki tarah split nahi hogi).
        if is_post and not _csrf_usable(csrf, True):
            _LAST_ERR.update({"code": 0, "text": "",
                              "error": "CSRF_UNAVAILABLE",
                              "detail": ("csrf fetch fail: %s %s"
                                         % (_CSRF_ERR.get("error") or "?",
                                            _CSRF_ERR.get("detail") or "")
                                         )[:300]})
            # ⚠️ Worker busy hone se page GET timeout ho sakta hai. Ek
            #    extra chance lo (SAME session - naya login expensive hai).
            if attempt < retries - 1:
                _CFG["csrf"] = ""
                _CFG["csrf_at"] = 0.0
                try:
                    csrf = csrf_token(cfg, owner=owner, for_post=is_post,
                                      attempts=1, page_timeout=90)
                except Exception:
                    csrf = ""
                if _csrf_usable(csrf, True):
                    pass                      # niche use ho jayega
                else:
                    # ── COLD START FIX (06-Dec server bench) ──────────
                    #   Pehla POST (app restart ke baad) 353 s tak
                    #   CSRF_UNAVAILABLE deta tha: session purana/stale
                    #   tha -> us page par 36-char csrf-token hi nahi
                    #   mila. Page GET dobara karne se kuch nahi hota -
                    #   NAYA SESSION chahiye (VPN laptop se fresh login).
                    #   Ab: refresh_session() + ek fresh page GET.
                    if _refresh_ok(deadline):
                        try:
                            _refresh()
                            cfg = live_config(force=True)
                        except Exception:
                            pass
                    try:
                        csrf = csrf_token(cfg, owner=owner, for_post=is_post,
                                          attempts=2, page_timeout=90)
                    except Exception:
                        csrf = ""
                    if _csrf_usable(csrf, True):
                        pass
                    else:
                        time.sleep(2)
                        continue             # config refresh + naya try
            return {"status_code": 0, "text": "",
                    "error": "CSRF_UNAVAILABLE",
                    "detail": _LAST_ERR.get("detail")}
        hdrs = _headers(cfg, csrf)
        payload = json.dumps(body).encode() if body is not None else None
        last = _proxy(method, url, headers=hdrs, body=payload, timeout=wait,
                      poll_sleep=poll_sleep, owner=owner,
                      stop_check=stop_check, deadline=deadline)
        _LAST_ERR.update({"code": last.get("status_code") or 0,
                          "text": (last.get("text") or "")[:300],
                          "error": last.get("error") or "",
                          "detail": (last.get("detail") or "")[:300]})
        if last.get("error") == "VPN_OFF":
            return last
        if last.get("error") == "STOPPED":
            return last
        code = last.get("status_code")
        if code == 401:
            # stale session -> VPN laptop se refresh karwao
            if not allow_refresh:
                return last
            # ⚠️ (09-Dec) refresh deadline se bound hota hai - warna
            #    50 s budget par call 74-93 s chala tha.
            if not _refresh_ok(deadline):
                return last
            try:
                _refresh()
            except Exception:
                pass
            continue
        if code == 205 and "csrf" in (last.get("text") or "").lower():
            # ── stale CSRF token ──────────────────────────────────────
            # 1) naya token page se scrape karke ek baar aur try
            _CFG["csrf"] = ""
            _CFG["csrf_at"] = 0.0
            try:
                meta = csrf_token(cfg, owner=owner, for_post=is_post)
            except Exception:
                meta = ""
            if meta and _csrf_usable(meta, is_post):
                hdrs = _headers(cfg, meta)
                last = _proxy(method, url, headers=hdrs, body=payload,
                              timeout=wait, poll_sleep=poll_sleep, owner=owner,
                              stop_check=stop_check, deadline=deadline)
                _LAST_ERR.update({"code": last.get("status_code") or 0,
                                  "text": (last.get("text") or "")[:300],
                                  "error": last.get("error") or "",
                                  "detail": (last.get("detail") or "")[:300]})
                if last.get("status_code") == 200:
                    return last
            # 2) token se kaam nahi bana -> naya session (JWT) le lo
            if attempt < retries - 1 and allow_refresh:
                if _refresh_ok(deadline):
                    try:
                        _refresh()
                    except Exception:
                        pass
                continue
            return last
        if code == 500 and attempt < retries - 1:
            # TMS expired session pe 500 bhi deta hai - ek baar refresh karo
            # ⚠️ (09-Dec) PEHLE yahan "null" keyword bhi tha - TMS ka
            #    generic INTERNAL_ERROR message me 'null' word aata hai,
            #    jisse HAR 500 par 56 s ka session refresh ho raha tha
            #    (refresh storm + deadline violate + data loss).
            #    Ab sirf ASLI auth signature pe refresh hota hai.
            if allow_refresh and _auth_text(last):
                if _refresh_ok(deadline):
                    try:
                        _refresh()
                    except Exception:
                        pass
                    continue
        # 401 ke alawa koi error ho to retry mat karo (time waste)
        # ⚠️ (09-Dec) 500 par dobara call = 2x time + 2x load. Auth
        #    signature wala 500 upar already refresh karke `continue`
        #    kar chuka hai - yahan aane wala 500 POISON hai (ek kharab
        #    bag ID ne pure batch maar diya) ya plain server error.
        #    Dono me retry se kuch nahi hota - split/recovery path
        #    (bag_multi_track) kaam karta hai.
        if code in (200, 205, 404) or code == 500 or attempt >= retries - 1:
            return last
    return last


def _api_many(method, path, bodies, timeout=240, retries=2, allow_refresh=True,
              owner="", wait_cap=None, stop_check=None, poll_sleep=None,
              deadline=None):
    """N TMS calls EK relay wave me (batched push + batched fetch).

    ⚠️ 06-Dec SPEED FIX: pehle har chunk apna alag `_api()` call karta
       tha (alag push + alag polling loop). 12 parallel chunks = 12 push
       + 12 polling loops. Ab 1 push + 1 fetch per wave.

    Returns list of responses (same order as `bodies`).
    """
    bodies = list(bodies or [])
    if not bodies:
        return []
    # 1 body -> normal path (CSRF/session logic ek jagah rehta hai)
    if len(bodies) == 1:
        return [_api(method, path, body=bodies[0], timeout=timeout,
                     retries=retries, allow_refresh=allow_refresh,
                     poll_sleep=poll_sleep, owner=owner, wait_cap=wait_cap,
                     stop_check=stop_check, deadline=deadline)]
    url = TMS_BASE + path
    cap = int(wait_cap or PROXY_WAIT)
    wait = min(int(timeout), cap)
    # ── HARD TIME BUDGET (09-Dec web 504 fix) ────────────────────────
    # LiteSpeed 60 s par request kaat kar HTML 504 page bhejta hai.
    # Is liye wave BULK_PROXY_WAIT (300 s) tak wait NAHI karegi.
    if deadline:
        left = deadline - time.time()
        if left <= 0:
            return [{"status_code": 0, "text": "", "error": "DEADLINE",
                     "detail": "time budget over"} for _ in bodies]
        wait = min(wait, max(3, int(left)))
    is_post = method.upper() == "POST"
    last = [{"status_code": 0, "text": "", "error": "NO_CALL"}
            for _ in bodies]
    def _refresh_many():
        """DEADLINE-aware session refresh (bounded wait)."""
        left = _left_sec(deadline)
        wait = 150
        if left is not None:
            if left < 12:
                return False
            wait = max(10, min(wait, int(left) - 8))
        try:
            refresh_session(wait=wait)
            return True
        except Exception:
            return False

    for attempt in range(retries):
        # ⚠️ (09-Dec) deadline check - retry loop bahar nahi jaana chahiye
        _left = _left_sec(deadline)
        if _left is not None and _left <= 0:
            return [{"status_code": 0, "text": "", "error": "DEADLINE",
                     "detail": "time budget over"} for _ in bodies]
        cfg = live_config(force=(attempt > 0))
        # expired session par POST turant 205 deta hai - pehle hi refresh
        if is_post and attempt == 0 and allow_refresh and session_expired(cfg):
            if _refresh_ok(deadline):
                try:
                    _refresh_many()
                    cfg = live_config(force=True)
                except Exception:
                    pass
        csrf = csrf_token(cfg, owner=owner, for_post=is_post)
        if is_post and not _csrf_usable(csrf, True):
            _LAST_ERR.update({"code": 0, "text": "",
                              "error": "CSRF_UNAVAILABLE",
                              "detail": ("csrf fetch fail: %s %s"
                                         % (_CSRF_ERR.get("error") or "?",
                                            _CSRF_ERR.get("detail") or "")
                                         )[:300]})
            # ⚠️ Worker busy hone se page GET timeout ho sakta hai. Ek
            #    extra chance lo (SAME session - naya login expensive hai).
            if attempt < retries - 1:
                _CFG["csrf"] = ""
                _CFG["csrf_at"] = 0.0
                try:
                    csrf = csrf_token(cfg, owner=owner, for_post=is_post,
                                      attempts=1, page_timeout=90)
                except Exception:
                    csrf = ""
                if _csrf_usable(csrf, True):
                    pass
                else:
                    # ── COLD START FIX (06-Dec server bench) ──────────
                    #   Pehla POST (app restart ke baad) 353 s tak
                    #   CSRF_UNAVAILABLE deta tha. Naya session chahiye.
                    #   ⚠️ (09-Dec) refresh deadline se bound.
                    if _refresh_ok(deadline):
                        try:
                            _refresh_many()
                            cfg = live_config(force=True)
                        except Exception:
                            pass
                    try:
                        csrf = csrf_token(cfg, owner=owner, for_post=is_post,
                                          attempts=2, page_timeout=90)
                    except Exception:
                        csrf = ""
                    if _csrf_usable(csrf, True):
                        pass
                    else:
                        time.sleep(2)
                        continue
            return [{"status_code": 0, "text": "",
                     "error": "CSRF_UNAVAILABLE",
                     "detail": _LAST_ERR.get("detail")} for _ in bodies]
        hdrs = _headers(cfg, csrf)
        reqs = []
        for b in bodies:
            payload = json.dumps(b).encode() if b is not None else None
            reqs.append({"method": method, "url": url, "headers": hdrs,
                         "body": payload})
        last = _proxy_batch(reqs, timeout=wait, poll_sleep=poll_sleep,
                            owner=owner, stop_check=stop_check,
                            deadline=deadline)
        # ── per-response retry (205 csrf / 401 session / 500 session) ──
        retry_idx = []
        for i, r in enumerate(last):
            code = int(r.get("status_code") or 0)
            txt = (r.get("text") or "").lower()
            if code == 205 and "csrf" in txt:
                retry_idx.append(i)
            elif code == 401:
                retry_idx.append(i)
            elif code == 500 and _auth_text(r):
                # ⚠️ (09-Dec) 'null' keyword hata diya - TMS ka generic
                #   INTERNAL_ERROR message me 'null' word aata hai jisse
                #   har 500 par extra retry (refresh storm) hota tha.
                retry_idx.append(i)
        if not retry_idx:
            return last
        # token stale -> naya token le kar dobara try
        if any(int(last[i].get("status_code") or 0) == 205 for i in retry_idx):
            _CFG["csrf"] = ""
            _CFG["csrf_at"] = 0.0
        for i in retry_idx:
            try:
                last[i] = _api(method, path, body=bodies[i], timeout=timeout,
                               retries=1, allow_refresh=allow_refresh,
                               owner=owner, wait_cap=wait_cap,
                               stop_check=stop_check, deadline=deadline)
            except Exception as e:
                last[i] = {"status_code": 0, "text": "",
                           "error": type(e).__name__, "detail": str(e)[:200]}
        return last
    return last


def _next_size(n):
    """Chunk size `n` se CHHOTA next size (shrink ladder)."""
    for s in BAG_SHRINK:
        if s < n:
            return s
    return 0


def _split_parts(ch, parts=4):
    """Chunk ko N equal parts me todo (parallel split).

    ⚠️ 06-Dec speed fix: pehle BINARY split tha (2 parts). 300 bags ->
        150 -> 75 -> 37 -> 18 -> 9 -> 4 -> 2 -> 1 = 8-9 LEVELS, aur har
        level ek wave (≈15 s) = 82 s sirf 300 bags ke liye.
        4-way split se depth log4(300) ≈ 4 levels -> ~2x faster, aur
        worst-case call count bhi kam (2^9=512 vs 4^5=1024 leaves par
        clustering se bahut kam calls).
    """
    n = len(ch)
    if n <= 1:
        return []
    p = max(2, min(int(parts or 4), 8, n))
    size = n // p
    if size < 1:
        size = 1
    out = []
    for i in range(0, n, size):
        out.append(ch[i:i + size])
    return out


# ══ BULK / SINGLE SHIPMENT SEARCH ══════════════════════════════════════
def multi_track(ids, chunk=None, timeout=300, progress=None, deadline=None,
                stats=None, missing=None, partial=None, owner="",
                stop_check=None, split=True, call_budget=None):
    """(round-65) DEDUP CACHE wrapper - 10 min ke andar same ID ka result
    cache se (relay par bilkul nahi jaata). bulkbags/bagfollow/import ke
    repeated requests isse collapse ho jaate hain. Asli call
    `_multi_track_impl` me hai."""
    ids = [str(i or "").strip() for i in (ids or []) if i and str(i).strip()]
    if not ids or not secret():
        return {}
    now = time.time()
    cached_out = {}
    fresh = []
    with _MT_CACHE_LOCK:
        for i in ids:
            hit = _MT_CACHE.get(i)
            if hit and now - hit.get("t", 0) < _MT_CACHE_TTL:
                cached_out[i] = hit.get("rec") or {}
                _TMS_METRICS["cache_hits"] += 1
            else:
                fresh.append(i)
    if not fresh:
        return cached_out
    res = _multi_track_impl(fresh, chunk=chunk, timeout=timeout,
                            progress=progress, deadline=deadline,
                            stats=stats, missing=missing, partial=partial,
                            owner=owner, stop_check=stop_check, split=split,
                            call_budget=call_budget)
    # successful records cache karo (purane/expired prune)
    with _MT_CACHE_LOCK:
        for k, v in (res or {}).items():
            if isinstance(v, dict) and (v.get("status") or v.get("found")):
                _MT_CACHE[k] = {"t": time.time(), "rec": v}
        if len(_MT_CACHE) > _MT_CACHE_MAX:
            cut = now - _MT_CACHE_TTL
            for k in [k for k, h in _MT_CACHE.items()
                      if h.get("t", 0) < cut][:len(_MT_CACHE) - _MT_CACHE_MAX]:
                _MT_CACHE.pop(k, None)
    if not cached_out:
        return res
    merged = dict(cached_out)
    merged.update(res or {})
    return merged


def _multi_track_impl(ids, chunk=None, timeout=300, progress=None,
                      deadline=None, stats=None, missing=None, partial=None,
                      owner="", stop_check=None, split=True,
                      call_budget=None):
    """Bulk search. Returns dict of shipment_id -> record.

    ⚠️ TMS ka shipment/multi-track bhi ALL-OR-NOTHING hai - batch me
       ek bhi unknown tracking ID ho to poora batch fail ho jaata hai.
       Is liye fail hone par chunk aadhe me todo kar dono halves
       PARALLEL me chalao - ek missing ID poori batch ko na duba de.

    ⚠️ 200 (success) par bhi TMS PARTIAL data deta hai - sirf kuch IDs
       ka data aata hai. Un IDs ko "missing" nahi maante - `partial`
       set me daale hain (wahi set IN-PLACE update hota hai) aur unhe
       chhote chunk me dobara check karte hain.

    `missing` me woh IDs daale jate hain jo TMS me nahi mile (confirmed).
    `partial` me woh IDs jo is call me confirm nahi ho paye.

    ⚙️ split=False -> internal half-split BAND (caller khud manage kare).
       Kyun: internal split + CALL_BUDGET(60) + 6 parallel workers ek
       saath = budget depth ~6 pe khatam, aur chunk ka data BINA mile
       20+ minute me khatam ho jaata tha (ek bad ID pure 1000-chunk ko
       dubao deti thi). split=False me ek call = ek attempt, to caller
       apni ladder (1000 -> 100 -> 10 -> 1) chala sakta hai - har level
       parallel, cost predictable.

    ⚙️ call_budget -> is call ka apna budget (default: global CALL_BUDGET).
    """
    ids = [i.strip() for i in ids if i and i.strip()]
    if not ids or not secret():
        return {}
    chunk = int(chunk or MAX_CHUNK)
    out = {}
    miss = set() if missing is None else missing
    part = set() if partial is None else partial
    budget = int(call_budget) if call_budget else CALL_BUDGET
    counters = {"calls": 0, "split": 0, "failed": 0, "missing": 0,
                "partial": 0, "auth_retry": 0, "lane_retry": 0,
                "lane_busy": 0}
    if stats is not None:
        stats.setdefault("calls", 0)
        stats.setdefault("split", 0)
        stats.setdefault("failed", 0)
        stats.setdefault("missing", 0)
        stats.setdefault("partial", 0)
        stats.setdefault("lane_retry", 0)
        stats.setdefault("lane_busy", 0)

    def _bump(k, n=1):
        counters[k] = counters.get(k, 0) + n
        if stats is not None:
            stats[k] = stats.get(k, 0) + n

    def _diag(code, r):
        """Per-response diagnostics (benchmark + future debugging).

        ⚠️ 06-Dec: 3 parallel x 1000 me 1001 IDs gayab ho gaye - kaunsa
        chunk, kaunsa HTTP code, kya message? Ab stats me code histogram
        + pehla error sample (digits scrubbed - PII/IDs nahi jaate).
        """
        if stats is None:
            return
        key = "code_%s" % code
        stats[key] = stats.get(key, 0) + 1
        if int(code or 0) != 200 and not stats.get("first_error"):
            txt = str((r or {}).get("text") or (r or {}).get("error")
                      or (r or {}).get("detail") or "")[:160]
            txt = re.sub(r"\d{8,}", "<id>", txt)
            stats["first_error"] = "HTTP%s: %s" % (code, txt)

    def call(ch):
        r = _api("POST", "/hub-ops-routes-api/sal-proxy/v1/shipment/multi-track",
                 body=ch, timeout=timeout, owner=owner,
                 wait_cap=BULK_PROXY_WAIT, stop_check=stop_check,
                 deadline=deadline)
        _bump("calls")
        d = _json(r)
        return r.get("status_code") == 200, d, r

    def collect(d):
        n = 0
        for s in (d.get("shipments") or []):
            sid = s.get("shipment_id")
            if sid:
                out[sid] = s
                n += 1
        return n

    def solve_one(item):
        ch, depth, may_split_empty = item
        if not ch:
            return []
        if stop_check is not None:
            try:
                if stop_check():
                    if stats is not None:
                        stats["stopped"] = True
                    return []
            except Exception:
                pass
        if deadline and time.time() >= deadline:
            if stats is not None:
                stats["deadline_hit"] = True
            return []
        ok, d, r = call(ch)
        return solve_response(ch, depth, may_split_empty, r)

    def solve_response(ch, depth, may_split_empty, r):
        """Response se next-items (split/partial/missing) decide karo."""
        ok = int(r.get("status_code") or 0) == 200
        _diag(r.get("status_code") or 0, r)
        d = _json(r)
        if ok:
            got = collect(d)
            leftover = [s for s in ch if s not in out]
            if not leftover:
                if progress:
                    progress(len(out))
                return []
            if len(ch) == 1:
                # single ID + successful response + data nahi -> confirmed
                miss.add(ch[0])
                _bump("missing", 1)
                return []
            # ── PARTIAL: TMS ne sirf kuch IDs ka data diya ─────────────
            # leftover "missing" NAHI hai - wo abhi confirm nahi hua.
            _bump("partial", len(leftover))
            part.update(leftover)
            if not split:
                return []
            if counters.get("calls", 0) >= budget or depth >= BAG_MAX_DEPTH:
                return []
            # ⚠️ 06-Dec SPEED FIX: chhota leftover -> 1-1 ID parallel probe
            #    (1 round trip) - ladder (300->75->15->5->1) me 4-5 levels
            #    lagte the.
            if len(leftover) <= BAG_PROBE_MAX:
                return [([x], depth + 1, True) for x in leftover]
            nxt = _next_size(len(ch))
            if nxt and nxt < len(ch):
                _bump("split")
                return [(leftover[i:i + nxt], depth + 1, True)
                        for i in range(0, len(leftover), nxt)]
            return []
        code = int(r.get("status_code") or 0)
        err = (r.get("error") or "")
        if err == "STOPPED":
            # admin ne queue stop kiya - error nahi, normal exit
            if stats is not None:
                stats["stopped"] = True
            return []
        if code == 500 and _not_found_text(
                r, ("shipments not found", "shipment not found",
                    "tracking id not found")):
            if not split:
                # caller khud ladder chalayega - bas ye attempt fail
                part.update(ch)
                _bump("failed", len(ch))
                return []
            if len(ch) > 1 and depth < BAG_MAX_DEPTH:
                # ⚠️ Binary split ka budget: 500 "not found" me 2N-1 calls
                #    lag sakte hain (300 ID = ~600 calls = 30 min, bina
                #    kisi checkpoint ke). Budget khatam hote hi in IDs ko
                #    "unconfirmed" chhod do - queue ladder unhe CHHOTE
                #    chunk me dobara check karegi (data safe, progress
                #    dikhta rahega).
                if counters.get("calls", 0) >= budget:
                    part.update(ch)
                    return []
                _bump("split")
                # ⚠️ 06-Dec SPEED FIX: chhota failing chunk -> 1-1 ID
                #    parallel probe (1 round trip) - ladder nahi.
                if len(ch) <= BAG_PROBE_MAX:
                    return [([x], depth + 1, True) for x in ch]
                # 4-way split (06-Dec speed fix) - depth 8-9 levels ->
                # 4-5 levels. Wave = 4 parallel calls.
                parts = _split_parts(ch, 4)
                return [(p, depth + 1, True) for p in parts]
            miss.update(ch)
            _bump("missing", len(ch))
            return []
        if code in (401, 403) and counters.get("auth_retry", 0) < 2:
            counters["auth_retry"] = counters.get("auth_retry", 0) + 1
            return [(ch, depth, may_split_empty)]
        if (code == 205 and "csrf" in (r.get("text") or "").lower()
                and counters.get("auth_retry", 0) < 3):
            counters["auth_retry"] = counters.get("auth_retry", 0) + 1
            return [(ch, depth, False)]
        if err == "VPN_OFF":
            raise TmsSearchError(502, "VPN_OFF", r.get("text") or "")
        if err == "LANE_BUSY":
            # Relay kisi background job ke liye busy hai. 07-Dec fix:
            #   * ye HARD FAIL nahi - chunk ko 3 baar chhota wait ke
            #     saath dobara try karo (retry same chunk),
            #   * phir bhi nahi hua to chunk "unconfirmed" (partial) me
            #     chala jaye - agle round me dobara try hoga. Job
            #     PAUSE nahi hoga, data nahi kho jayega.
            who = r.get("lane_owner") or "a background search"
            if counters.get("lane_retry", 0) < 3:
                counters["lane_retry"] = counters.get("lane_retry", 0) + 1
                time.sleep(5)
                return [(ch, depth, may_split_empty)]
            _bump("lane_busy", len(ch))
            part.update(ch)
            if stats is not None:
                stats["lane_owner"] = who
            return []
        if code == 0:
            _bump("failed", len(ch))
            # ⚠️ (09-Dec) TIMEOUT / DEADLINE + time budget khatam ->
            #    HARD FAIL nahi. Jo data aa chuka hai use user ko dikhao
            #    (partial) - pehle poora search 500 error de deta tha
            #    ("TmsSearchError: 0: TIMEOUT") aur partial data bhi
            #    gayab ho jata tha.
            if err in ("TIMEOUT", "DEADLINE") and deadline is not None \
                    and time.time() >= deadline - 2:
                part.update(ch)
                if stats is not None:
                    stats["deadline_hit"] = True
                    stats["timeout"] = stats.get("timeout", 0) + len(ch)
                return []
            raise TmsSearchError(0, err or "RELAY_FAIL",
                                 r.get("detail") or r.get("text") or "")
        # dusra server error - TRANSIENT: "missing" mat bolo, unconfirmed
        # rakho (queue dobara try karegi) - doosre chunks ka data safe.
        _bump("failed", len(ch))
        part.update(ch)
        if not may_split_empty:
            return []
        if not split:
            return []
        # ⚠️ (09-Dec) TMS 5xx (server down / overloaded) par SPLIT mat karo.
        #    Server down me har extra call 10-15 s leti hai - 4-way split
        #    se search ka 40 s budget khatam ho jata tha aur user ko
        #    "TmsSearchError: 0: TIMEOUT" milta tha (poora data gayab).
        if code >= 500:
            if stats is not None:
                stats["server_error"] = stats.get("server_error", 0) + len(ch)
            return []
        if counters.get("calls", 0) >= budget or depth >= BAG_MAX_DEPTH:
            return []
        if len(ch) > 1 and depth < BAG_MAX_DEPTH:
            _bump("split")
            # 4-way split (06-Dec speed fix)
            parts = _split_parts(ch, 4)
            return [(p, depth + 1, True) for p in parts]
        return []

    items = [(ids[i:i + chunk], 0, True)
             for i in range(0, len(ids), chunk)]
    while items:
        if stop_check is not None:
            try:
                if stop_check():
                    if stats is not None:
                        stats["stopped"] = True
                    break
            except Exception:
                pass
        if deadline and time.time() >= deadline:
            if stats is not None:
                stats["deadline_hit"] = True
            break
        nxt = []
        # ── BATCHED WAVE (06-Dec speed fix) ────────────────────────────
        # Ek wave = BULK_WORKERS chunks (default 12) - sab ek relay push
        # + ek relay fetch me. Worker unhe parallel execute karta hai
        # (24 threads) to wall-clock = sabse slow call.
        # ⚠️ Wave size limit zaroori: 60 chunks ek saath TMS pe jaate to
        #    TMS throttle / timeout karta hai.
        wave_max = max(1, int(BULK_WORKERS or 12))
        # ── GLOBAL in-flight budget (24 chunks x 24 wave = 576 calls
        #    nahi bhejne) ────────────────────────────────────────────────
        w0 = 0
        waits = 0
        while w0 < len(items):
            want = min(wave_max, len(items) - w0)
            got = _INFLIGHT.acquire(want, timeout=30.0)
            if got <= 0:
                waits += 1
                if waits > 20:
                    raise TmsSearchError(503, "INFLIGHT_BUSY",
                                         "too many parallel TMS calls")
                time.sleep(0.25)
                continue
            waits = 0
            wave = items[w0:w0 + got]
            w0 += got
            try:
                try:
                    if len(wave) == 1:
                        _rs = [_api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                                    "shipment/multi-track",
                                    body=wave[0][0], timeout=timeout, owner=owner,
                                    wait_cap=BULK_PROXY_WAIT,
                                    stop_check=stop_check,
                                    deadline=deadline)]
                    else:
                        _rs = _api_many("POST",
                                        "/hub-ops-routes-api/sal-proxy/v1/"
                                        "shipment/multi-track",
                                        [it[0] for it in wave], timeout=timeout,
                                        owner=owner, wait_cap=BULK_PROXY_WAIT,
                                        stop_check=stop_check,
                                        deadline=deadline)
                    _bump("calls", len(wave))
                except TmsSearchError:
                    raise
                except Exception:
                    _rs = []
                for it, r in zip(wave, _rs):
                    try:
                        nxt.extend(solve_response(it[0], it[1], it[2], r))
                    except TmsSearchError:
                        raise
                    except Exception:
                        pass
            finally:
                _INFLIGHT.release(len(wave))
        items = nxt
    if miss:
        counters["missing"] = len(miss)
        if stats is not None:
            stats["missing"] = len(miss)
    # jo IDs ab confirm ho gaye (found / missing) wo partial se hatao
    if part:
        part.difference_update(out.keys())
        part.difference_update(miss)
        counters["partial"] = len(part)
        if stats is not None:
            stats["partial"] = len(part)
    # ⚠️ 07-Dec: LANE_BUSY ki wajah se KUCH nahi mila to CHUP-CHAP empty
    #    mat do - caller ko "infra fail" pata hona chahiye. Warna
    #    `ingest.merge_shipments` un IDs ke liye KHAALI shipment rows bana
    #    deta tha (items ka data chhup jata tha) - ye hi "9 assigned
    #    orders ka data nahi aaya" wala bug tha.
    if not out and counters.get("lane_busy"):
        raise TmsSearchError(
            503, "LANE_BUSY",
            "relay lane busy (%s) - %d ID fetch nahi hua, retry karo"
            % (counters.get("lane_owner") or "background job",
               len(part or ())))
    return out


def save_result(records, out_dir):
    """Fetched records -> app data (MERGE - purana dataset safe rehta hai).

    ⚠️ Pehle ye function poora shipments.json OVERWRITE kar deta tha - sirf
    latest search ka result bachta tha. Ab data SQLite me merge hota hai
    (core/sq.py), purane rows kabhi nahi mitte.
    """
    try:
        from core import ingest
    except ImportError:                     # direct module import
        from . import ingest  # type: ignore
    r = ingest.merge_shipments(records, out_dir)
    return os.path.join(out_dir, "ekart.db"), int(r.get("shipments") or 0)


# ══ BULK / SINGLE BAG SEARCH ════════════════════════════════════════════
class TmsSearchError(Exception):
    """TMS call fail hui - caller ko batana hai (pause/retry)."""

    def __init__(self, code=0, error="", text=""):
        super().__init__("%s: %s" % (code, error or ""))
        self.code = int(code or 0)
        self.error = error or ""
        self.text = text or ""


def _not_found_text(resp, words=("bags not found",)):
    """TMS ka 'Bags not found!!' / 'Shipments not found!!' message.

    Iska matlab: batch me koi ID exist nahi karta - poora batch doob
    gaya. Aise batch ko AADHE me todna padta hai.
    """
    txt = (resp.get("text") or "").lower()
    for w in words:
        if w in txt:
            return True
    try:
        d = json.loads(resp.get("text") or "")
        m = str(d.get("message") or "").lower()
        for w in words:
            if w in m:
                return True
    except Exception:
        pass
    return False


# ── 500 signature helpers (09-Dec live fix) ───────────────────────────────
# TMS ka bag/multi-track endpoint ALL-OR-NOTHING hai - batch me ek bhi
# "kharab" bag ID ho to poora batch HTTP 500 de deta hai aur EK call me
# KUCH nahi milta.
#
# ⚠️ LIVE PROOF (09-Dec, VPN ON, TMS reachable):
#   raw multi-track:
#     [good]                 -> 200, got 1
#     [good, good]           -> 200, got 2
#     [good, good, POISON]   -> 500 "Error while getting tracking details
#                                of the bags 500 {"message":null,...}"
#     [POISON]               -> 500 (sirf wahi ID)
#   GET /load-service/bag/{id} (single endpoint) -> POISON ID ka data
#   BHI de deta hai!
#
# Is liye ye 500 "server down" NAHI hai - ise SPLIT karna padta hai ( warna
# 25-ID ka chunk 0 result de deta tha), aur split ke bottom par single-bag
# GET se data RECOVER karna padta hai.
POISON_WORDS = ("while getting tracking details of the bags",
                "tracking details of the bags")


def _poison_text(resp):
    """Ye response 'batch poisoning' hai? (ek kharab ID ne poora batch maar
    diya - split + single GET fallback se recover hota hai)."""
    txt = (resp.get("text") or "").lower()
    for w in POISON_WORDS:
        if w in txt:
            return True
    try:
        d = json.loads(resp.get("text") or "")
        m = str(d.get("message") or "").lower()
        for w in POISON_WORDS:
            if w in m:
                return True
    except Exception:
        pass
    return False


def _auth_text(resp):
    """Ye 500/4xx AUTH (session / csrf / token) related hai?

    ⚠️ (09-Dec) pehle 'null' keyword bhi refresh trigger karta tha - TMS ka
    generic INTERNAL_ERROR message me 'null' word aata hai, jisse har 500
    par 56 s ka session refresh ho raha tha (deadline violate + data loss).
    Ab sirf ASLI auth signature pe refresh hota hai.
    """
    txt = (resp.get("text") or "").lower()
    for w in ("session", "csrf", "token", "expired", "unauthor", "login"):
        if w in txt:
            return True
    return False


def _left_sec(deadline):
    """Deadline tak bache hue second (None = koi deadline nahi)."""
    if not deadline:
        return None
    try:
        return float(deadline) - time.time()
    except Exception:
        return None


def _refresh_ok(deadline, need=25):
    """Session refresh karne layak time bacha hai?

    ⚠️ (09-Dec) refresh_session(wait=150) apna deadline khud banata tha -
    50 s deadline par bhi call 74-93 s chala tha (LiteSpeed 60 s par HTML
    504 page bhej deta tha). Ab refresh sirf tab, aur sirf bache hue budget
    me fit hoke.
    """
    left = _left_sec(deadline)
    if left is None:
        return True
    return left >= need


def _bag_get_one(bag_id, deadline=None, timeout=60, owner=""):
    """SINGLE bag GET endpoint se data (multi-track ka fallback).

    ⚠️ (09-Dec) kuch bag IDs par `bag/multi-track` 500 deta hai, lekin
    `GET /load-service/bag/{id}` unka data DE deta hai. Split ladder ke
    bottom par ye fallback data RECOVER kar leti hai (warna wo bag
    "not found" dikhta tha jabki wo TMS me exist karta hai).

    Returns: (record_dict, http_code)
      * (rec, 200)  -> data mila
      * ({}, 404)   -> bag TMS me hai hi nahi
      * ({}, 0/502/...) -> infra error (timeout / VPN off / etc)
    """
    bid = str(bag_id or "").strip()
    if not bid or not secret():
        return {}, 0
    try:
        r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/load-service/bag/%s"
                 % bid, timeout=timeout, owner=owner, deadline=deadline)
    except Exception:
        return {}, 0
    code = int(r.get("status_code") or 0)
    if code != 200:
        return {}, code
    d = _json(r)
    res = d.get("results")
    if isinstance(res, list) and res:
        res = res[0]
    if not isinstance(res, dict) or not res:
        return {}, 404
    res = bagdata.normalize_bag_record(res, bid)
    res.setdefault("bag_status", res.get("status"))
    return res, 200


def bag_multi_track(bag_ids, chunk=None, timeout=420, progress=None,
                    deadline=None, stats=None, missing=None, partial=None,
                    owner="", stop_check=None):
    """Bulk bag search - ROBUST version.

    ⚠️ TMS ka bag/multi-track endpoint ALL-OR-NOTHING hai:
       batch me ek bhi unknown bag ID ho to poora batch HTTP 500
       "Bags not found!!" de deta hai aur ek call me KUCH nahi milta.

    ⚠️ 200 (success) par bhi TMS PARTIAL data deta hai - sirf kuch bag
       IDs ka data aata hai (live proof: sent=300 -> got=16 / 69 / 52).
       Is liye response me nahi aaye IDs ko "missing" NAHI maante -
       wo UNCONFIRMED hain: `partial` set me daale hain aur unhe
       chhote chunk me dobara check karte hain (300 -> 75 -> 15 -> 5 -> 1).

       Sirf tab "missing" hota hai jab TMS ne SUCCESS diya aur us
       SINGLE ID ka data nahi mila (size 1 probe) - ya jab 500 "Bags
       not found" binary split ke bottom par pahunch gaya.

    Is liye:
      * chunk (default 300) ek call me bheja jata hai,
      * 500 "Bags not found" aaye to chunk AADHE me toda jata hai
        aur dono halves PARALLEL me chalte hain (taaki ek missing ID
        poori batch ko na duba de),
      * 200 + PARTIAL data -> leftover chhote chunk me dobara check,
      * size 1 par bhi data nahi -> wo ID "missing" list me chala jata hai,
      * jo bhi data mila wo turant `out` me chala jata hai - kuch bhi
        lose nahi hota,
      * VPN OFF / relay down par TmsSearchError uthata hai (job pause
        ho sake, data na kho jaye).

    `missing` (optional list/set) me wo IDs daale jate hain jo TMS me
    nahi mile. `partial` me wo IDs jo is call me confirm nahi ho paye.
    `stats` me counters aate hain (calls, split, missing, partial...).
    """
    ids = [i.strip() for i in bag_ids if i and i.strip()]
    if not ids or not secret():
        return {}
    chunk = int(chunk or BAG_MAX_CHUNK)
    out = {}
    # TMS occasionally changes letter case in the response. Keep the
    # requested spelling as the queue key so a valid bag is not mistaken
    # for a missing ID.
    requested_by_upper = {str(i).strip().upper(): str(i).strip()
                          for i in ids if str(i or "").strip()}
    # `missing` set ko IN-PLACE update hota hai - caller ko pata chal jata
    # hai ki kaunse IDs TMS me nahi mile (set wapas milta hai).
    miss = set() if missing is None else missing
    # `partial` set - un IDs ke liye jinke liye TMS ne data nahi diya
    # par confirm bhi nahi kiya ki wo exist nahi karte (partial response).
    part = set() if partial is None else partial
    counters = {"calls": 0, "split": 0, "failed": 0, "missing": 0,
                "partial": 0, "auth_retry": 0, "lane_retry": 0,
                "lane_busy": 0}
    if stats is not None:
        stats.setdefault("calls", 0)
        stats.setdefault("split", 0)
        stats.setdefault("failed", 0)
        stats.setdefault("missing", 0)
        stats.setdefault("partial", 0)
        stats.setdefault("lane_retry", 0)
        stats.setdefault("lane_busy", 0)
        stats.setdefault("poison_single", 0)
        stats.setdefault("recovered", 0)
        stats.setdefault("unconfirmed", 0)

    def _bump(k, n=1):
        counters[k] = counters.get(k, 0) + n
        if stats is not None:
            stats[k] = stats.get(k, 0) + n

    # Single-ID par 500 aaya -> multi-track ne nahi diya. Ye list me
    # jaate hain aur main loop ke BAAD single-GET se recover hote hain
    # (parallel). 404 -> sach me missing, error -> unconfirmed (partial).
    single_500 = []

    def call(ch):
        r = _api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                 "loadservice/bag/multi-track",
                 body={"bag_tracking_ids": ch}, timeout=timeout, owner=owner,
                 wait_cap=BULK_PROXY_WAIT, stop_check=stop_check,
                 deadline=deadline)
        _bump("calls")
        d = _json(r)
        return r.get("status_code") == 200, d, r

    def collect(d):
        n = 0
        for grp in (d.get("results") or []):
            for b in (grp.get("data") or []):
                if not isinstance(b, dict):
                    continue
                raw_bid = str(b.get("bag_tracking_id") or
                              b.get("bag_id") or "").strip()
                if not raw_bid:
                    continue
                bid = requested_by_upper.get(raw_bid.upper(), raw_bid)
                out[bid] = bagdata.normalize_bag_record(b, bid)
                n += 1
        return n

    def solve_response(ch, depth, may_split_empty, r):
        """Response se next-items (split/partial/missing) decide karo."""
        ok = int(r.get("status_code") or 0) == 200
        d = _json(r)
        if ok:
            got = collect(d)
            leftover = [b for b in ch if b not in out]
            if not leftover:
                # poora data mil gaya
                if progress:
                    progress(len(out))
                return []
            if len(ch) == 1:
                # single ID + successful response + data nahi -> confirmed
                miss.add(ch[0])
                _bump("missing", 1)
                return []
            # ── PARTIAL: TMS ne sirf kuch bags ka data diya ─────────────
            # leftover "missing" NAHI hai - abhi confirm nahi hua.
            _bump("partial", len(leftover))
            part.update(leftover)
            if counters.get("calls", 0) >= CALL_BUDGET or depth >= BAG_MAX_DEPTH:
                return []
            nxt = _next_size(len(ch))
            if nxt and nxt < len(ch):
                _bump("split")
                return [(leftover[i:i + nxt], depth + 1, True)
                        for i in range(0, len(leftover), nxt)]
            return []
        # ── call fail ────────────────────────────────────────────────
        code = int(r.get("status_code") or 0)
        err = (r.get("error") or "")
        if err == "STOPPED":
            # admin ne queue stop kiya - error nahi, normal exit
            if stats is not None:
                stats["stopped"] = True
            return []
        if code == 500 and (_not_found_text(r, ("bags not found",))
                            or _poison_text(r)):
            # ── BATCH POISONING / UNKNOWN ID (09-Dec live proof) ────────
            #   multi-track ALL-OR-NOTHING hai - ek kharab bag ID pure
            #   chunk ko 500 maar deta hai ("Error while getting tracking
            #   details of the bags 500 {...}"). Is liye chunk ko chhote
            #   parts me todo aur bottom par single-GET se data RECOVER
            #   karo (warna 24 sahi bags ka data bhi 500 me chala jata).
            _poison = _poison_text(r)
            if len(ch) > 1 and depth < BAG_MAX_DEPTH:
                # ⚠️ Binary split ka budget: 500 "not found" me 2N-1 calls
                #    lag sakte hain (300 ID = ~600 calls = 30 min, bina
                #    kisi checkpoint ke). Budget khatam hote hi in IDs ko
                #    "unconfirmed" chhod do - queue ladder unhe CHHOTE
                #    chunk me dobara check karegi (data safe, progress
                #    dikhta rahega).
                if counters.get("calls", 0) >= CALL_BUDGET:
                    part.update(ch)
                    return []
                _bump("split")
                # ── 06-Dec SPEED FIX: individual parallel probe ──────────
                #   Chhota failing chunk (≤ BAG_PROBE_MAX) -> har ID ko
                #   ALAG call me bhejo, sab EK parallel wave me.
                #   Worker 24 threads me chala hai -> 64 IDs = ~3 rounds.
                #   Isse "100 me 99 sahi + 1 galat" 1-2 round trip me
                #   solve hota hai (pehle 4-5 levels = 1-2 MINUTE).
                if len(ch) <= BAG_PROBE_MAX:
                    return [([x], depth + 1, True) for x in ch]
                # Bade chunk: 4-way split (depth 8-9 levels -> 4-5 levels)
                parts = _split_parts(ch, 4)
                return [(p, depth + 1, True) for p in parts]
            # single ID par bhi 500 -> agar POISON signature hai to GET
            # endpoint se data RECOVER karne ki koshish karo (live proof:
            # multi-track 500 deta hai lekin single GET data deta hai).
            # Plain "bags not found" = ID sach me nahi hai -> missing.
            if len(ch) == 1 and _poison:
                single_500.append(ch[0])
                _bump("poison_single", 1)
                return []
            miss.update(ch)
            _bump("missing", len(ch))
            return []
        if code in (401, 403) and counters.get("auth_retry", 0) < 2:
            counters["auth_retry"] = counters.get("auth_retry", 0) + 1
            return [(ch, depth, may_split_empty)]
        if (code == 205 and "csrf" in (r.get("text") or "").lower()
                and counters.get("auth_retry", 0) < 3):
            # stale CSRF / session - chunk TODA MAT (wahi chunk dobara
            # try karo), warna calls 2x ho jate hain
            counters["auth_retry"] = counters.get("auth_retry", 0) + 1
            return [(ch, depth, False)]
        if err == "VPN_OFF":
            raise TmsSearchError(502, "VPN_OFF", r.get("text") or "")
        if err == "LANE_BUSY":
            # 07-Dec: LANE_BUSY = retry (chunk ko 3 baar dobara try),
            # phir "unconfirmed" (partial) - job PAUSE nahi hota.
            who = r.get("lane_owner") or "a background search"
            if counters.get("lane_retry", 0) < 3:
                counters["lane_retry"] = counters.get("lane_retry", 0) + 1
                time.sleep(5)
                return [(ch, depth, may_split_empty)]
            _bump("lane_busy", len(ch))
            part.update(ch)
            if stats is not None:
                stats["lane_owner"] = who
            return []
        if code == 0:
            _bump("failed", len(ch))
            # ⚠️ (09-Dec) TIMEOUT / DEADLINE + time budget khatam ->
            #    HARD FAIL nahi. Jo data aa chuka hai use user ko dikhao
            #    (partial) - pehle poora search 500 error de deta tha
            #    ("TmsSearchError: 0: TIMEOUT") aur partial data bhi
            #    gayab ho jata tha.
            if err in ("TIMEOUT", "DEADLINE") and deadline is not None \
                    and time.time() >= deadline - 2:
                part.update(ch)
                if stats is not None:
                    stats["deadline_hit"] = True
                    stats["timeout"] = stats.get("timeout", 0) + len(ch)
                return []
            raise TmsSearchError(0, err or "RELAY_FAIL",
                                 r.get("detail") or r.get("text") or "")
        # dusra server error (TMS 500 / timeout) - ye TRANSIENT hai, ID ko
        # "missing" mat bolo - unconfirmed rakho taaki queue use dobara
        # try kare (aur doosre chunks ka data na kho jaye).
        _bump("failed", len(ch))
        part.update(ch)
        if not may_split_empty:
            return []
        # ⚠️ (09-Dec) TMS 5xx (server down / overloaded) par SPLIT mat karo.
        #    Server down me har extra call 10-15 s leti hai - 4-way split
        #    se search ka 40 s budget khatam ho jata tha aur user ko
        #    "TmsSearchError: 0: TIMEOUT" milta tha (poora data gayab).
        if code >= 500:
            if stats is not None:
                stats["server_error"] = stats.get("server_error", 0) + len(ch)
            return []
        if counters.get("calls", 0) >= CALL_BUDGET or depth >= BAG_MAX_DEPTH:
            return []
        nxt = _next_size(len(ch))
        if nxt and nxt < len(ch):
            _bump("split")
            # 4-way split (06-Dec speed fix)
            parts = _split_parts(ch, 4)
            return [(p, depth + 1, True) for p in parts]
        return []

    # ── top level: BATCHED WAVE (06-Dec speed fix) ─────────────────────
    # Poora wave EK relay push + EK relay fetch me - thread pool ki
    # zaroorat nahi (Hostinger thread limit bhi safe).
    items = [(ids[i:i + chunk], 0, True)
             for i in range(0, len(ids), chunk)]
    while items:
        if stop_check is not None:
            try:
                if stop_check():
                    if stats is not None:
                        stats["stopped"] = True
                    break
            except Exception:
                pass
        if deadline and time.time() >= deadline:
            if stats is not None:
                stats["deadline_hit"] = True
            break
        nxt = []
        wave_max = max(1, int(BULK_WORKERS or 12))
        # ── GLOBAL in-flight budget (24 chunks x 24 wave = 576 calls
        #    nahi bhejne) ────────────────────────────────────────────────
        w0 = 0
        waits = 0
        while w0 < len(items):
            want = min(wave_max, len(items) - w0)
            got = _INFLIGHT.acquire(want, timeout=30.0)
            if got <= 0:
                waits += 1
                if waits > 20:
                    raise TmsSearchError(503, "INFLIGHT_BUSY",
                                         "too many parallel TMS calls")
                time.sleep(0.25)
                continue
            waits = 0
            wave = items[w0:w0 + got]
            w0 += got
            try:
                try:
                    if len(wave) == 1:
                        _rs = [_api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                                    "loadservice/bag/multi-track",
                                    body={"bag_tracking_ids": wave[0][0]},
                                    timeout=timeout, owner=owner,
                                    wait_cap=BULK_PROXY_WAIT,
                                    stop_check=stop_check,
                                    deadline=deadline)]
                    else:
                        _rs = _api_many("POST",
                                        "/hub-ops-routes-api/sal-proxy/v1/"
                                        "loadservice/bag/multi-track",
                                        [{"bag_tracking_ids": it[0]}
                                         for it in wave],
                                        timeout=timeout, owner=owner,
                                        wait_cap=BULK_PROXY_WAIT,
                                        stop_check=stop_check,
                                        deadline=deadline)
                    _bump("calls", len(wave))
                except TmsSearchError:
                    raise
                except Exception:
                    _rs = []
                for it, r in zip(wave, _rs):
                    try:
                        nxt.extend(solve_response(it[0], it[1], it[2], r))
                    except TmsSearchError:
                        raise
                    except Exception:
                        pass
            finally:
                _INFLIGHT.release(len(wave))
        items = nxt
    # ── SINGLE-GET RECOVERY (09-Dec) ─────────────────────────────────
    # multi-track 500 de chuke IDs ka data `GET /load-service/bag/{id}`
    # se aata hai. Ye parallel me fetch karte hain (6 at a time).
    if single_500:
        if deadline and time.time() >= deadline - 2:
            part.update(single_500)
            if stats is not None:
                stats["deadline_hit"] = True
        else:
            from concurrent.futures import ThreadPoolExecutor

            def _get_one(bid):
                try:
                    rec, code = _bag_get_one(bid, deadline=deadline,
                                             timeout=45, owner=owner)
                    return bid, rec, code
                except Exception:
                    return bid, {}, 0

            try:
                with ThreadPoolExecutor(max_workers=min(6, len(single_500))) as ex:
                    for bid, rec, code in ex.map(_get_one, single_500):
                        if rec:
                            out[bid] = rec
                            _bump("recovered", 1)
                        elif int(code or 0) == 404:
                            miss.add(bid)
                            _bump("missing", 1)
                        else:
                            part.add(bid)
                            _bump("unconfirmed", 1)
            except Exception:
                part.update(single_500)
    if miss:
        counters["missing"] = len(miss)
        if stats is not None:
            stats["missing"] = len(miss)
    # jo IDs ab confirm ho gaye (found / missing) wo partial se hatao
    if part:
        part.difference_update(out.keys())
        part.difference_update(miss)
        counters["partial"] = len(part)
        if stats is not None:
            stats["partial"] = len(part)
    return out


def save_bags(records, out_dir):
    """Bag records -> data/bags.json (web app ke liye).

    ⚠️ Purane bags MERGE hote hain - sirf naye bags se purana bag data
    overwrite nahi hota.
    """
    try:
        from core import ingest
    except ImportError:                     # direct module import
        from . import ingest  # type: ignore
    r = ingest.merge_bags(records, out_dir)
    return os.path.join(out_dir, "bags.json"), int(r.get("bags") or 0), \
        int(r.get("shipments") or 0)


# ══ SINGLE ITEM SEARCH ═════════════════════════════════════════════════
def _attrs_of(v):
    """attributes: [{name,value}] -> dict."""
    out = {}
    for a in ((v or {}).get("attributes") or []):
        if isinstance(a, dict) and a.get("name"):
            out[str(a["name"])] = a.get("value")
    return out


def detail_many(ids, timeout=180, owner="", stop_check=None,
                poll_sleep=None, wave=24):
    """N tracking IDs ka per-shipment detail EK relay wave me.

    ⚠️ 06-Dec SPEED FIX - bulk-pull ka ASLI bottleneck yahi tha:
       detail phase me har ID apna alag `_proxy()` call karta tha
       (1 push + N poll) aur 10 threads me chalta tha. Relay pe
       SQLite write lock + polling storm -> ~2 IDs/s (120 IDs/min).

       Ab: ek wave me `wave` IDs push hoti hain (1 HTTP call) aur
       result bhi ek call me aata hai (proxy_fetch_many). Worker
       unhe parallel threads me execute karta hai.

    Returns: list of (tracking_id, detail_dict_or_error, seconds).
    """
    ids = [str(i).strip() for i in (ids or []) if str(i or "").strip()]
    if not ids:
        return []
    wave = max(1, min(int(wave or 24), 60))
    out = []
    for i in range(0, len(ids), wave):
        grp = ids[i:i + wave]
        t0 = time.time()
        cfg = live_config()
        hdrs = _headers(cfg, cfg.get("csrf") or "")
        reqs = []
        for sid in grp:
            reqs.append({
                "method": "GET",
                "url": TMS_BASE + "/hub-ops-routes-api/sal-proxy/v1/"
                       "shipment/%s/track" % sid,
                "headers": hdrs, "body": None})
        try:
            rs = _proxy_batch(reqs, timeout=timeout, poll_sleep=poll_sleep,
                              owner=owner, stop_check=stop_check)
        except Exception as e:
            rs = [{"status_code": 0, "text": "",
                   "error": type(e).__name__, "detail": str(e)[:160]}
                  for _ in grp]
        el = round(time.time() - t0, 1)
        for sid, r in zip(grp, rs):
            code = int(r.get("status_code") or 0)
            if code != 200:
                out.append((sid, {"_error": "HTTP %s %s"
                                  % (code, (r.get("text") or "")[:160])}, el))
                continue
            d = _json(r)
            res = d.get("results")
            if isinstance(res, list) and res:
                det = res[0] if isinstance(res[0], dict) else {}
            elif isinstance(res, dict) and res:
                det = res
            else:
                det = {}
            out.append((sid, det, el))
    return out


def _detail_raw(sid, timeout=300, circuit=True, poll_sleep=None,
                stop_check=None, owner="", deadline=None):
    """Per-ID full detail (events, customer, hubs) - raw.

    Ye endpoint aksar 500 deta hai (multi-track chalta hai). Do fail ke baad
    use 5 min ke liye skip kar dete hain - warna har single search me 2 extra
    slow calls (30-45s each) lagte hain.

    `circuit=False` -> wo 5-min ka global skip nahi lagta (bulk pull me
    chahiye - wahan har ID apni retry paas me rakhti hai).

    `stop_check` -> callable; admin ne queue stop ki to relay poll turant
    ruk jata hai (us call ka wait nahi hota).

    ⚠️ `owner` (07-Dec): background job ke liye NAMED owner dena zaroori
       hai - anonymous (owner="") caller ko LANE_BUSY milta hai aur
       `_detail_raw` chup-chaap `{}` return kar deta tha (customer data
       "aa gaya" dikhta tha par hota nahi tha).
    """
    now = time.time()
    if circuit and now < (_DETAIL_STATE.get("broken_until") or 0):
        return {"_error": "detail endpoint temporarily unavailable"}
    _DETAIL_STATE["last_try"] = now
    r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/shipment/%s/track" % sid,
             timeout=timeout, allow_refresh=False, retries=1,
             poll_sleep=poll_sleep, stop_check=stop_check, owner=owner,
             deadline=deadline)
    if r.get("status_code") != 200:
        if r.get("error") == "STOPPED":
            return {"_error": "stopped"}
        if circuit:
            _DETAIL_STATE["fail"] = (_DETAIL_STATE.get("fail") or 0) + 1
            if _DETAIL_STATE["fail"] >= 2:
                _DETAIL_STATE["broken_until"] = now + DETAIL_BROKEN_TTL
                _DETAIL_STATE["fail"] = 0
        return {"_error": "HTTP %s %s" % (r.get("status_code"),
                                          (r.get("text") or "")[:160])}
    _DETAIL_STATE["fail"] = 0
    d = _json(r)
    res = d.get("results")
    if isinstance(res, list) and res:
        return res[0] if isinstance(res[0], dict) else {}
    if isinstance(res, dict) and res:
        return res
    return {}


def merge_shipment(mt_s, dt):
    """multi-track record + per-ID detail -> ek complete record."""
    rec = dict(mt_s or {})
    if not dt or dt.get("_error"):
        rec["_detail_error"] = (dt or {}).get("_error")
        return rec
    rec.update({k: dt.get(k) for k in (
        "customer_info", "events", "event_current_status", "attributes",
        "hub_info", "source_hub_info", "assigned_hub_info", "seller_info",
        "receiver_info", "pickup_info", "eta_info", "number_of_attempts",
        "number_of_cd_attempts", "number_of_ncd_attempts",
        "is_rto_verification_completed", "is_tradein", "obd_details",
        "doorstep_payment_details", "fe_app_notes") if dt.get(k) is not None})
    a = _attrs_of(dt)
    if a.get("tier_type"):
        rec["tier_type"] = a["tier_type"]
    if a.get("customer_promise_date"):
        rec["customer_promise_date"] = a["customer_promise_date"]
    if dt.get("shipment_type") and not rec.get("type"):
        rec["type"] = dt["shipment_type"]
    if dt.get("total_price") is not None and rec.get("total_price") is None:
        rec["total_price"] = dt["total_price"]
    if dt.get("cod_amount") is not None:
        rec["cod_amount"] = dt["cod_amount"]
    hi = dt.get("hub_info") or {}
    if hi.get("hub_name") and not rec.get("current_hub"):
        rec["current_hub"] = hi["hub_name"]
    ai = dt.get("assigned_hub_info") or {}
    if ai.get("hub_name") and not rec.get("delivery_hub"):
        rec["delivery_hub"] = ai["hub_name"]
    ci = dt.get("customer_info") or {}
    if ci.get("pincode") and not rec.get("delivery_pincode"):
        rec["delivery_pincode"] = ci["pincode"]
    ecs = dt.get("event_current_status")
    if isinstance(ecs, list):
        ecs = (ecs[0] if ecs else {}) or {}
    if isinstance(ecs, dict):
        if ecs.get("event_date_time") and not rec.get("latest_update_time"):
            rec["latest_update_time"] = ecs["event_date_time"]
        if not rec.get("status") and ecs.get("status"):
            rec["status"] = ecs["status"]
    bi = dt.get("bag_info") or {}
    if bi.get("tracking_id") and not rec.get("bag_id"):
        rec["bag_id"] = bi["tracking_id"]
    if bi.get("bag_status") and not rec.get("bag_status"):
        rec["bag_status"] = bi["bag_status"]
    return rec


def track_one(shipment_id, timeout=300, with_detail=True, owner="",
              deadline=None):
    """SINGLE tracking ID - complete record.

    2 calls (parallel): multi-track (status/items/hubs) + per-ID track
    (customer/events/timeline).  Merge karke ek record return hota hai.

    ⚠️ `owner` (07-Dec): background job ke liye NAMED owner dena zaroori
       hai - anonymous caller ko LANE_BUSY milta tha aur record chup-chaap
       khaali aa jata tha.
    """
    sid = str(shipment_id or "").strip()
    if not sid or not secret():
        return {}
    from concurrent.futures import ThreadPoolExecutor
    mts = {}
    dt = {}
    skip_detail = time.time() < (_DETAIL_STATE.get("broken_until") or 0)
    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(multi_track, [sid], None, timeout, None, deadline,
                           owner=owner)
            f2 = (ex.submit(_detail_raw, sid, timeout, owner=owner,
                            deadline=deadline)
                  if (with_detail and not skip_detail) else None)
            mts = f1.result() or {}
            dt = f2.result() if f2 is not None else {}
    except Exception as e:
        return {"_error": "%s: %s" % (type(e).__name__, e)}
    if not mts and not dt:
        return {}
    rec = merge_shipment(mts.get(sid) or {}, dt)
    if not rec:
        return {}
    rec.setdefault("shipment_id", sid)
    return rec


def track_many(ids, workers=None, timeout=300, progress=None, deadline=None,
               owner=""):
    """BULK single search - full customer record for every tracking ID.

    1 multi-track call (status/items/hubs for all IDs) + per-ID detail call
    (customer name/address/events) in parallel. Yahi "single search" hai -
    bas ek request me, background job ke andar.

    ⚠️ `owner` (07-Dec): background job NAMED owner de - anonymous caller
       ko LANE_BUSY milta tha (search chup-chaap "0 found" ban jata tha).
    """
    ids = [i.strip() for i in ids if i and i.strip()]
    if not ids or not secret():
        return {}
    n = workers or int(os.environ.get("EKART_DETAIL_WORKERS", "6"))
    n = max(1, min(n, len(ids)))
    mts = multi_track(ids, timeout=timeout, owner=owner, deadline=deadline)
    if progress:
        progress(0, len(ids), "status fetched")

    def one(sid):
        if deadline and time.time() >= deadline:
            return sid, {"_error": "skipped - time limit"}
        try:
            dt = _detail_raw(sid, timeout=timeout, owner=owner,
                             deadline=deadline)
        except Exception as e:
            dt = {"_error": "%s: %s" % (type(e).__name__, e)}
        return sid, dt

    out = {}
    done = 0
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=n) as ex:
        for sid, dt in ex.map(one, ids):
            rec = merge_shipment(mts.get(sid) or {}, dt)
            if rec:
                rec.setdefault("shipment_id", sid)
                out[sid] = rec
            done += 1
            if progress:
                progress(done, len(ids), sid)
    return out


def bag_one(bag_id, timeout=300, deadline=None):
    """SINGLE bag ID - bag detail + shipment list.

    Bulk endpoint (loadservice/bag/multi-track) hi use hota hai - 1 ID ke
    liye bhi wahi rich shape deta hai (hub names + shipment ids).
    """
    bid = str(bag_id or "").strip()
    if not bid or not secret():
        return {}
    recs = bag_multi_track([bid], chunk=1, timeout=timeout, owner="bag-one",
                            deadline=deadline)
    b = recs.get(bid)
    if b:
        return b
    # ⚠️ (09-Dec) multi-track 500 de chuke bags ka data single GET se
    #    aata hai - is liye yahan GET fallback ZAROORI hai.
    rec, code = _bag_get_one(bid, deadline=deadline, timeout=timeout,
                              owner="bag-one")
    if rec:
        return rec
    return {"_error": "HTTP %s %s" % (code, "bag not found in TMS"
                                       if int(code or 0) == 404 else
                                       "TMS error")}


def bridge_one(shipment_id, phone="", timeout=180, owner="",
                 deadline=None):
    """Bridge number + PIN (single shipment ke liye).

    1) GET /v1/get-bridge-details/{id}?number={phone}  -> {bridge_number, pin}
    2) fallback GET /v1/shipment/{id}/bridge-number

    ⚠️ `owner` (07-Dec): background job ke liye NAMED owner dena zaroori
       hai - anonymous caller ko LANE_BUSY milta tha aur bridge number
       CHUP-CHAUP khaali aa jata tha (UI me "expired" dikhta raha).
    """
    sid = str(shipment_id or "").strip()
    if not sid or not secret():
        return {"bridge": "", "pin": "", "source": ""}
    ph = str(phone or "").strip()
    out = {"bridge": "", "pin": "", "source": ""}
    if ph:
        r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/get-bridge-details/"
                 "%s?number=%s" % (sid, ph), timeout=timeout, owner=owner,
                 deadline=deadline)
        d = _json(r)
        res = d.get("results")
        if isinstance(res, list) and res and isinstance(res[0], dict):
            out["bridge"] = (res[0].get("bridge_number")
                             or res[0].get("bridge") or "")
            out["pin"] = res[0].get("pin") or ""
            out["source"] = "get-bridge-details"
        elif isinstance(res, dict) and res:
            out["bridge"] = (res.get("bridge_number") or res.get("bridge") or "")
            out["pin"] = res.get("pin") or ""
            out["source"] = "get-bridge-details"
    if not out["bridge"]:
        r = _api("GET", "/hub-ops-routes-api/sal-proxy/v1/"
                 "shipment/%s/bridge-number" % sid, timeout=timeout, owner=owner,
                 deadline=deadline)
        d = _json(r)
        v = (d.get("bridge_number") or d.get("bridge")
             or d.get("phone_number") or "")
        res = d.get("results")
        if not v and isinstance(res, list) and res and isinstance(res[0], dict):
            v = (res[0].get("bridge_number") or res[0].get("bridge")
                 or res[0].get("phone_number") or "")
        if v:
            out["bridge"] = v
            out["source"] = "shipment/bridge-number"
    out["shipment_id"] = sid
    out["at"] = isttime.stamp()
    # ⚠️ (08-Dec) IST date - bridge DAY-SCOPED hai (raat 12 baje expire).
    #    Bina date ke naye din ka bridge fetch skip ho jata tha.
    try:
        out["date"] = isttime.today()
    except Exception:
        out["date"] = time.strftime("%Y-%m-%d")
    return out


def bridge_many(shipment_ids, phone="", timeout=180, progress=None,
                workers=None, deadline=None, stats=None, owner="",
                on_record=None):
    """Multiple bridge numbers (parallel - 6 at a time, server safe).

    Worker side bhi parallel proxy execution karta hai (EKART_PROXY_WORKERS),
    isliye yahan zyada concurrency = proportionally fast bulk bridge.

    `deadline` (epoch seconds) ke baad naye bridge calls start nahi hote -
    nginx front proxy 60s par request maar deta hai.

    ⚠️ (13-Dec round-28) `on_record(sid, record)` - har record COMPLETE
    hote hi call hota hai (parallel waves ke andar). Daily-bridge module
    isse INCREMENTAL save karta hai - app 45 min me restart ho jata hai,
    to beech me kaam khatam hone par progress wapas na ude.
    """
    out = {}
    ids = [i.strip() for i in shipment_ids if i and i.strip()]
    if not ids:
        return out
    n = workers or int(os.environ.get("EKART_BRIDGE_WORKERS", "6"))
    n = max(1, min(n, len(ids)))
    from concurrent.futures import ThreadPoolExecutor, as_completed
    done = 0
    skipped = 0
    with ThreadPoolExecutor(max_workers=n) as ex:
        # Wave by wave - har wave se pehle deadline check, taaki time
        # bache to naye bridge calls start na hon.
        for i in range(0, len(ids), n):
            if deadline and time.time() >= deadline:
                skipped = len(ids) - i
                break
            wave = ids[i:i + n]
            futs = {ex.submit(bridge_one, sid, phone, timeout, owner,
                               deadline): sid
                    for sid in wave}
            for f in as_completed(futs):
                sid = futs[f]
                try:
                    out[sid] = f.result()
                except Exception as e:
                    out[sid] = {"bridge": "", "pin": "", "shipment_id": sid,
                                "error": "%s: %s" % (type(e).__name__, e)}
                done += 1
                if progress:
                    progress(done, len(ids), sid)
                if on_record:
                    try:
                        on_record(sid, out.get(sid) or {})
                    except Exception:
                        pass
    if stats is not None:
        stats["bridge_total"] = len(ids)
        stats["bridge_done"] = done
        stats["bridge_skipped"] = skipped
    return out


def client_status(timeout=25):
    try:
        d = relay("client_status", timeout=timeout)
        devs = d.get("devices") or []
        return {"ok": bool(d.get("ok")), "devices": [
            {"host": v.get("host"), "vpn": v.get("vpn"), "last_seen": v.get("last_seen")}
            for v in devs]}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


_HEALTH_CACHE = {"d": None, "at": 0.0}
# ⚠️ (09-Dec) TTL 12s -> 30s. Health screen har kholne par ek live
#    probe chalta tha; VPN laptop band hone par har probe 5s leta tha
#    (user ko "Loading..." dikhta raha). 30s cache se screen turant
#    khulta hai, data max 30s purana hota hai (acceptable for health).
_HEALTH_TTL = float(os.environ.get("EKART_RELAY_HEALTH_TTL", "30") or 30)
_HEALTH_LOCK = threading.RLock()


def relay_health(timeout=12):
    """Relay health - SAARI relay URLs ka status (kabhi hang nahi).

    Circuit breaker respect hota hai: jo relay abhi mar gaya hai use
    dobara probe nahi karte (warna har page load 5-12s lagta). Uska
    status cache se report hota hai - 120s baad wapas probe hota hai.

    ⚠️ (09-Dec) PERF: teen fixes -
       1) recently MAR GAYE relay ko chhota timeout (2.5 s) - pehle uska
          full timeout (12 s) har probe me lagta tha -> /api/status 5 s
          tak atak jata tha (byethost fallback suspended hai).
       2) poora result 30 s cache hota hai - Relay Health screen kholne
          par dobara probe nahi hota.
       3) circuit breaker state DISK par persist hoti hai (relay.py)
          - app restart ke baad bhi pata hai kaunsa relay mar chuka
          hai, warna har restart ke baad pehla probe 5s leta.
    """
    now = time.time()
    with _HEALTH_LOCK:
        c = _HEALTH_CACHE.get("d")
        if c is not None and (now - _HEALTH_CACHE.get("at", 0)) < _HEALTH_TTL:
            return c
    t0 = time.time()
    states = {s["url"]: s for s in relay_client.relay_states()}
    try:
        # ⚠️ (12-Dec round-26) HALF-OPEN PROBE: pehle `probe=False` tha -
        #    dead relay ko BILKUL probe nahi kiya jata tha, is liye health
        #    screen "skipped - relay abhi dead hai" dikhata rehta tha
        #    (jabki relay bilkul healthy tha - 40 parallel POST sab 200).
        #    Ab dead relay ko bhi CHHOTA timeout (2.5 s) ke saath probe
        #    karte hain - alive hua to `_mark_alive` dead flag hata deta
        #    hai aur status screen SACH dikhata hai.
        res = relay_client.post_all({"key": secret(), "action": "client_status"},
                                     timeout=timeout, retries=2, probe=True,
                                     dead_timeout=2.5)
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                "relays": [], "secs": round(time.time() - t0, 1)}
    out = []
    for i, (u, r) in enumerate(res):
        r = r or {}
        devs = r.get("devices") or []
        st = states.get(u) or {}
        err = r.get("_error") or r.get("error") or ""
        if st.get("dead") and not err and not r.get("ok"):
            err = ("unreachable (last checked %.0fs ago)"
                   % (st.get("dead_for") or 0))
        row = {
            "url": u,
            "host": st.get("host") or relay_client._host(u),
            "role": st.get("role") or ("primary" if i == 0 else "standby"),
            "ok": bool(r.get("ok")) and not r.get("_error"),
            "error": err,
            "devices": [{"host": v.get("host"), "vpn": v.get("vpn"),
                         "last_seen": v.get("last_seen"),
                         "version": v.get("version")}
                        for v in devs],
            "counts": r.get("counts") or [],
        }
        # ⚠️ (12-Dec round-26) dead flag + last error - UI me dikhane ke
        #    liye (circuit breaker state + reason).
        if st.get("dead"):
            row["dead"] = True
            row["dead_left"] = st.get("dead_left")
            row["last_error"] = st.get("last_error") or ""
        # ⚠️ half-open probe ne recover kar liya -> dead flag ab stale hai
        if row.get("ok") and st.get("dead"):
            row["dead"] = False
            row["recovered"] = True
        out.append(row)
    live = [r for r in out if r["ok"]]
    out_d = {"ok": bool(live), "relays": out,
             "active": live[0]["url"] if live else "",
             "dead": relay_client.dead_hosts(),
             "secs": round(time.time() - t0, 1)}
    with _HEALTH_LOCK:
        _HEALTH_CACHE["d"] = out_d
        _HEALTH_CACHE["at"] = time.time()
    return out_d


def vpn_canary(timeout=10):
    """Chhota LIVE test - kya VPN tunnel sach me UP hai?

    Heartbeat note ("VPN OFF ...") kabhi kabhi stale ya galat hota hai -
    Accops ka track endpoint slow hone par monitor bhi "VPN OFF" bol
    deta tha jabki tunnel UP tha. Isliye relay se ek chhota request
    push karke dekhte hain: koi bhi HTTP response (200/401/404/500)
    matlab tunnel UP hai, 502/timeout matlab tunnel DOWN.
    """
    url = TMS_BASE + "/favicon.ico"
    t0 = time.time()
    try:
        r = _proxy("GET", url, headers={"User-Agent": "Mozilla/5.0"},
                   timeout=timeout, poll_sleep=1.0)
    except Exception as e:
        return {"ok": False, "code": 0,
                "error": "%s: %s" % (type(e).__name__, e),
                "secs": round(time.time() - t0, 1)}
    code = int(r.get("status_code") or 0)
    if code > 0:
        return {"ok": True, "code": code,
                "secs": round(time.time() - t0, 1)}
    return {"ok": False, "code": 0, "error": r.get("error") or "",
            "secs": round(time.time() - t0, 1)}


def _device_age_min(last_seen):
    """Heartbeat ki age (minute) - UTC parse karke."""
    try:
        import calendar
        ls = str(last_seen or "")
        t = time.strptime(ls[:19], "%Y-%m-%d %H:%M:%S")
        # last_seen UTC me hota hai - calendar.timegm use karo
        # (time.mktime local time maanta hai -> age galat nikalta hai)
        return round((time.time() - calendar.timegm(t)) / 60.0, 1)
    except Exception:
        return None


def worker_online(timeout=25, target=None, stale_minutes=10):
    """VPN laptop worker abhi ONLINE hai? (relay heartbeat se, LIVE)

    Bulk jobs (import / pull / contact fill) ke liye - agar worker offline
    hai to relay pe request pile up hoti hai aur har ID 4 minute wait
    karke fail hota hai. Isliye job ruk jaata hai aur user ko message
    dikhata hai.

    ⚠️ Ye canary NAHI chalata (canary ko worker chahiye hi) - sirf
    heartbeat age + VPN note dekhta hai.
    """
    tgt = (target or PREFER_HOST).lower()
    try:
        st = client_status(timeout=timeout)
    except Exception as e:
        return {"ok": True, "host": tgt, "reason": "", "unknown": True,
                "error": "%s: %s" % (type(e).__name__, e)}
    devs = st.get("devices") or []
    if not devs:
        # device list nahi mili - block mat karo (relay version mismatch)
        return {"ok": True, "host": tgt, "reason": "", "unknown": True}
    for d in devs:
        if str(d.get("host") or "").lower() != tgt:
            continue
        vpn = str(d.get("vpn") or "")
        age = _device_age_min(d.get("last_seen"))
        low = vpn.lower()
        if "vpn off" in low:
            return {"ok": False, "host": d.get("host"), "vpn": vpn,
                    "age_min": age,
                    "reason": "%s reports the VPN is OFF" % d.get("host")}
        if age is not None and age > stale_minutes:
            return {"ok": False, "host": d.get("host"), "vpn": vpn,
                    "age_min": age,
                    "reason": ("%s has not sent a heartbeat for %.0f minutes"
                               % (d.get("host"), age))}
        return {"ok": True, "host": d.get("host"), "vpn": vpn, "age_min": age,
                "reason": ""}
    return {"ok": True, "host": tgt, "reason": "", "unknown": True}


def vpn_ready(target=None, stale_minutes=12, timeout=12):
    """VPN laptop ka live status - search se pehle check (2-3 second).

    VPN OFF hua to TMS tak request pahunchegi hi nahi (relay pe job
    pending reh jata hai) - isliye pehle hi rok dete hain.

    ⚠️ Heartbeat note akela bharosa nahi - note "VPN OFF" bole to ek
    live canary chalti hai (8-10s). Canary pass = tunnel UP.
    ⚠️ LEKIN: heartbeat FRESH ho (2 min se naya) to wo note reliable
       hota hai - canary ki 9s mat lo. Pehle web search VPN-OFF me
       39s lag raha tha (client_status 25s + canary 9s) - ab ~10s.
    """
    tgt = (target or PREFER_HOST).lower()
    st = client_status(timeout=timeout)
    devs = st.get("devices") or []
    for d in devs:
        if str(d.get("host") or "").lower() != tgt:
            continue
        vpn = str(d.get("vpn") or "")
        age_min = _device_age_min(d.get("last_seen"))
        low = vpn.lower()
        off = "vpn off" in low
        # worker "VPN ON (server HTTP 500)" bolta hai matlab tunnel UP hai,
        # error TMS server-side hai (expired session) - search block nahi hona
        # chahiye, warna SESSION REFRESH auto-repair path hi nahi chalega.
        degraded = ("vpn on" in low and "http 5" in low) or \
                   ("vpn on" in low and "error" in low)
        ok = (not off)
        reason = ""
        if off:
            fresh = (age_min is not None and age_min <= 2)
            if fresh:
                # naya heartbeat = reliable note -> canary mat chalao
                return {"ok": False, "host": d.get("host"), "vpn": vpn,
                        "last_seen": d.get("last_seen"), "age_min": age_min,
                        "degraded": False,
                        "reason": "%s reports the VPN is OFF" % d.get("host")}
            # NOTE stale ho sakta hai - asli test karo (canary)
            cn = vpn_canary(timeout=6)
            if cn.get("ok"):
                return {"ok": True, "host": d.get("host"), "vpn": vpn,
                        "last_seen": d.get("last_seen"), "age_min": age_min,
                        "degraded": True,
                        "reason": "VPN note was stale - live check passed "
                                  "(HTTP %s)" % cn.get("code"),
                        "canary": cn}
            reason = vpn or "VPN OFF"
        elif age_min is not None and age_min > stale_minutes:
            # ⚠️ (09-Dec) STALE HEARTBEAT ko pehle check karo.
            #    Pehle "degraded" (VPN ON + server HTTP 500) branch pehle
            #    aata tha -> 188 min purana heartbeat hone par bhi search
            #    ALLOW ho jati thi -> relay pe 60 s tak atak jati thi.
            #    Laptop so gaya hai to seedha block (turant 503).
            ok = False
            reason = ("worker %s min se stale - heartbeat nahi aaya "
                      "(laptop band/sleep hai?)" % age_min)
        elif degraded:
            reason = vpn or "worker degraded"
        return {"ok": ok, "host": d.get("host"), "vpn": vpn,
                "last_seen": d.get("last_seen"), "age_min": age_min,
                "degraded": degraded, "reason": reason}
    # device list me nahi mila -> assume ok (worker abhi connect ho raha ho)
    return {"ok": True, "host": PREFER_HOST, "vpn": "", "last_seen": None,
            "age_min": None, "reason": ""}
