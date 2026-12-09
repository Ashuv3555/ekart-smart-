"""OFFLINE TEST - relay circuit breaker persistence + connect timeout (09-Dec).

BUG 1 (PERF): /api/status 5.1 s le raha tha. Root cause:
  * `dead_timeout` sirf READ timeout chhota karta tha - CONNECT timeout
    poora (5 s) chalta tha. Dead/blackholed standby relay ka connect
    blackhole 5 s leta tha.
  * Circuit breaker ka state sirf RAM me tha (`_DEAD = {}`). Hostinger
    har ~45 min app restart karta hai -> state reset -> har restart ke
    baad pehla /api/status 5+ s.

Ab:
  * `_DEAD` disk par persist hota hai (private/relay_dead.json)
  * connect-failure / suspended hosting -> LONG TTL (30 min)
  * `dead_timeout` connect timeout par bhi apply hota hai
  * `post()` / `_post_inner()` / `_post_once()` ko connect_timeout
    parameter mila

Offline: koi network call nahi (sirf in-process logic).
"""
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_relaycb_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

PASS = 0
FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


print("=" * 76)
print("RELAY CIRCUIT BREAKER (offline)")
print("=" * 76)

from core import relay as R  # noqa: E402

print("\n=== 1) dead state disk par persist ===")
ok("relay_dead.json path set hai", bool(R._DEAD_FILE), R._DEAD_FILE)
R._DEAD.clear()
R._mark_dead("https://blackhole.example.invalid/api/relay.php")
ok("dead file bani", os.path.exists(R._DEAD_FILE or ""),
   R._DEAD_FILE)
with open(R._DEAD_FILE, encoding="utf-8") as f:
    saved = json.load(f)
ok("file me host entry hai",
   "blackhole.example.invalid" in (saved or {}), saved)
ok("entry me at + ttl dono hain",
   isinstance((saved or {}).get("blackhole.example.invalid"), dict)
   and "at" in saved["blackhole.example.invalid"]
   and "ttl" in saved["blackhole.example.invalid"],
   saved)

print("\n=== 2) restart simulate (RAM clear + load) ===")
R._DEAD.clear()
R._load_dead()
ok("RAM clear karne ke baad bhi dead host yaad hai",
   "blackhole.example.invalid" in R.dead_hosts(), R.dead_hosts())
ok("_is_dead -> True (restart ke baad bhi)",
   R._is_dead("https://blackhole.example.invalid/api/relay.php"))
_alive = R._alive_urls(["https://blackhole.example.invalid/api/relay.php",
                        "https://live.example.invalid/api/relay.php"])
ok("restart ke baad dead relay skip hoti hai",
   _alive == ["https://live.example.invalid/api/relay.php"], _alive)

print("\n=== 3) long TTL (connect failure / suspended hosting) ===")
R._DEAD.clear()
R._mark_dead("https://suspended.example.invalid/api/relay.php", long=True)
_e = R._dead_entry("suspended.example.invalid")
ok("long TTL laga", float(_e.get("ttl") or 0) >= 900, _e)
ok("normal TTL chhota hai", R.DEAD_TTL < 900, R.DEAD_TTL)

print("\n=== 4) expired entry load nahi hoti ===")
R._DEAD.clear()
os.makedirs(os.path.dirname(R._DEAD_FILE), exist_ok=True)
with open(R._DEAD_FILE, "w", encoding="utf-8") as f:
    json.dump({"expired.example.invalid": {"at": 1.0, "ttl": 1}}, f)
R._load_dead()
ok("expired entry load nahi hui",
   "expired.example.invalid" not in R.dead_hosts(), R.dead_hosts())

print("\n=== 5) connect_timeout plumbed through ===")
import inspect  # noqa: E402

_sig = inspect.signature(R.post)
ok("post() me connect_timeout param hai", "connect_timeout" in _sig.parameters,
   list(_sig.parameters))
_sig2 = inspect.signature(R._post_inner)
ok("_post_inner() me connect_timeout param hai",
   "connect_timeout" in _sig2.parameters, list(_sig2.parameters))
_sig3 = inspect.signature(R._post_once)
ok("_post_once() me connect_timeout param hai",
   "connect_timeout" in _sig3.parameters, list(_sig3.parameters))

print("\n=== 6) dead relay par connect timeout chhota lagta hai ===")
# _post_parallel me dead relay ko chhota timeout jana chahiye - ye
# monkey-patch se verify karte hain (network nahi).
_calls = {}


def _fake_post(url, payload, timeout=120, retries=3, connect_timeout=None):
    _calls[url] = {"timeout": timeout, "connect": connect_timeout}
    return {"ok": True}


R._DEAD.clear()
R._mark_dead("https://dead.example.invalid/api/relay.php")
_old_post = R.post
R.post = _fake_post
try:
    R._post_parallel(["https://dead.example.invalid/api/relay.php",
                      "https://live.example.invalid/api/relay.php"],
                     {"a": 1}, 12, first_ok=False, post_retries=1,
                     dead_timeout=2.5)
finally:
    R.post = _old_post
_d = _calls.get("https://dead.example.invalid/api/relay.php") or {}
_l = _calls.get("https://live.example.invalid/api/relay.php") or {}
ok("dead relay ka read timeout chhota (2.5s)", _d.get("timeout") == 2.5, _d)
ok("dead relay ka CONNECT timeout bhi chhota (2.5s)",
   _d.get("connect") == 2.5, _d)
ok("live relay ka timeout normal (12s)", _l.get("timeout") == 12, _l)
ok("live relay ka connect timeout default (None)", _l.get("connect") is None,
   _l)

print("\n=== 6b) backward-compat: purana 4-arg post() bhi chalta hai ===")
_calls2 = {}


def _old_post(url, payload, timeout=120, retries=3):
    _calls2[url] = timeout
    return {"ok": True}


R._DEAD.clear()
_old_post2 = R.post
R.post = _old_post
try:
    R._post_parallel(["https://live2.example.invalid/api/relay.php"],
                     {"a": 1}, 12, first_ok=False, post_retries=1,
                     dead_timeout=2.5)
finally:
    R.post = _old_post2
ok("purana 4-arg post() monkey-patch bhi kaam karta hai",
   "https://live2.example.invalid/api/relay.php" in _calls2, _calls2)

print("\n=== 7) mark_alive se entry hat ti hai ===")
R._DEAD.clear()
R._mark_dead("https://x.example.invalid/api/relay.php")
R._mark_alive("https://x.example.invalid/api/relay.php")
ok("mark_alive ke baad dead nahi hai",
   not R._is_dead("https://x.example.invalid/api/relay.php"))
ok("disk se bhi hat gayi",
   "x.example.invalid" not in json.load(open(R._DEAD_FILE,
                                             encoding="utf-8")))

print("\n=== 8) backward compat (purana float format) ===")
R._DEAD.clear()
R._DEAD["legacy.example.invalid"] = __import__("time").time()
ok("purana float format bhi chalta hai",
   R._is_dead("https://legacy.example.invalid/api/relay.php"))
ok("dead_hosts legacy entry dikhata hai",
   "legacy.example.invalid" in R.dead_hosts(), R.dead_hosts())

R._DEAD.clear()
try:
    os.remove(R._DEAD_FILE)
except Exception:
    pass
shutil.rmtree(TMP, ignore_errors=True)

print("=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
sys.exit(1 if FAIL else 0)
