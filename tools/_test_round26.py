"""ROUND 26 - RELAY CIRCUIT BREAKER FIX (stale-connection + TTL + health).

LIVE root cause (12-Dec 2026):
  * User ne dekha: "primary relay.php -> skipped - relay abhi dead hai
    (circuit breaker), agli probe 1800 s baad" + "down" - jabki VPN ON
    tha aur relay bilkul HEALTHY tha (40 parallel POST -> sab 200, 40 ms).
  * Relay ek baar mark hua -> `_post_parallel` HAR dead mark ko CHHOTA
    (120 s) TTL de deta tha (long TTL downgrade) - par message hard-coded
    "1800 s" dikhata tha.
  * Health screen `probe=False` use karta tha -> dead relay kabhi probe
    hi nahi hota tha -> "down" message stale rehta tha.
  * Root cause of the dead-mark: STALE KEEP-ALIVE connection error
    (urllib3 "Connection aborted" / "RemoteDisconnected" / "Connection
    reset by peer") -> requests ConnectionError -> "max retries exceeded"
    keyword -> `_is_connect_error` TRUE -> relay DEAD. Ye connectivity
    problem hai hi nahi!

Is test me cover hota hai:
  1) stale connection error -> DEAD mark NAHI + retry fresh session se
  2) real connect failure -> DEAD + CHHOTA TTL (2 min, 30 min nahi)
  3) suspended/broken hosting page -> DEAD + LAMBA TTL (30 min)
  4) `_post_parallel` long TTL ko downgrade NAHI karta
  5) "agli probe N s" message me REAL time dikhta hai
  6) relay_states me dead_left + last_error
  7) relay_health dead relay ko half-open probe karta hai (probe=True)
  8) failure log disk par likha jaata hai
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r26_")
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
print("ROUND 26 - RELAY CIRCUIT BREAKER FIX (offline)")
print("=" * 76)

from core import relay as R  # noqa: E402

URL1 = "https://humanrightswing.in/api/relay.php"
URL2 = "https://ekart.byethost7.com/api/relay.php"

# ── 1) stale keep-alive connection -> DEAD NAHI ─────────────────────────
print("\n=== 1) stale keep-alive connection ===")
R._DEAD.clear()
R._STRIKE = {} if hasattr(R, "_STRIKE") else None

try:
    raise RuntimeError("HTTPSConnectionPool(host='humanrightswing.in', "
                       "port=443): Max retries exceeded with url: /api/relay.php "
                       "(Caused by ProtocolError('Connection aborted.', "
                       "RemoteDisconnected('Remote end closed connection "
                       "without response')))")
except Exception as e:
    ok("stale conn -> connect-error NAHI hai",
       R._is_connect_error(e) is False,
       "is_connect_error=%s" % R._is_connect_error(e))

try:
    raise RuntimeError("('Connection reset by peer',)")
except Exception as e:
    ok("'connection reset by peer' -> connect-error NAHI",
       R._is_connect_error(e) is False)

try:
    raise RuntimeError("Connection refused")
except Exception as e:
    ok("'connection refused' -> connect-error HAI",
       R._is_connect_error(e) is True)

# real flow: _post_inner se stale error aaye to dead nahi + retry
calls = {"n": 0}


def _stale_post_once(u, payload, timeout, cookie="", connect_timeout=None):
    calls["n"] += 1
    if calls["n"] == 1:
        raise RuntimeError("HTTPSConnectionPool: Max retries exceeded "
                           "(Caused by ProtocolError('Connection aborted.', "
                           "RemoteDisconnected('Remote end closed connection')))")
    return '{"ok": true, "pong": 1}'


R._DEAD.clear()
old_once = R._post_once
R._post_once = _stale_post_once
try:
    out = R.post(URL1, {"key": "k", "action": "ping"}, timeout=5, retries=2)
    ok("stale connection -> retry ke baad SUCCESS", out.get("ok") is True,
       str(out)[:120])
    ok("stale connection -> relay DEAD mark NAHI hua",
       not R.dead_hosts(), str(R.dead_hosts()))
    ok("stale connection -> 2 attempt use hue", calls["n"] >= 2,
       "attempts=%s" % calls["n"])
finally:
    R._post_once = old_once
    R._DEAD.clear()

# ── 2) real connect failure -> CHHOTA TTL ───────────────────────────────
print("\n=== 2) real connect failure -> short TTL (2 min) ===")
R._DEAD.clear()


def _conn_post_once(u, payload, timeout, cookie="", connect_timeout=None):
    raise RuntimeError("HTTPSConnectionPool(host='x'): Max retries exceeded "
                       "(Caused by ConnectTimeoutError(Connection to x timed "
                       "out. (connect timeout=5))")


R._post_once = _conn_post_once
try:
    R.post(URL1, {"key": "k", "action": "ping"}, timeout=5, retries=1)
    ok("connect failure -> exception aaya", False, "no exception")
except R.RelayError as e:
    ok("connect failure -> RelayError.connect True", e.connect is True)
    ok("connect failure -> long flag False (CHHOTA TTL)", e.long is False)
finally:
    R._post_once = old_once
d = R._dead_entry(R._host(URL1))
ok("connect failure -> DEAD mark hua", bool(d), str(d))
ok("connect failure -> TTL 120 s (30 min NAHI)",
   d and abs(float(d.get("ttl")) - 120.0) < 1, str(d))
ok("dead_hosts me dikha", R._host(URL1) in R.dead_hosts())

# ── 3) suspended hosting page -> LAMBA TTL ──────────────────────────────
print("\n=== 3) suspended hosting page -> long TTL ===")
R._DEAD.clear()
R._post_once = lambda u, p, t, cookie="", connect_timeout=None: (
    "<html><body>domain suspended</body></html>")
try:
    R.post(URL1, {"key": "k", "action": "ping"}, timeout=5, retries=1)
    ok("suspended page -> exception aaya", False, "no exception")
except R.RelayError as e:
    ok("suspended page -> connect=True", e.connect is True)
    ok("suspended page -> long=True (30 min TTL)", e.long is True)
finally:
    R._post_once = old_once
d = R._dead_entry(R._host(URL1))
ok("suspended page -> TTL 1800 s", d and abs(float(d.get("ttl")) - 1800.0) < 1,
   str(d))

# ── 4) _post_parallel long TTL downgrade NAHI karta ─────────────────────
print("\n=== 4) _post_parallel preserves long TTL ===")
R._DEAD.clear()
orig_post = R.post


def _long_fail_post(url, payload, timeout=120, retries=3, connect_timeout=None):
    raise R.RelayError("relay suspended", connect=True, long=True)


R.post = _long_fail_post
try:
    R._post_parallel([URL1], {"key": "k", "action": "ping"}, timeout=1,
                     first_ok=False, post_retries=1)
finally:
    R.post = orig_post
d = R._dead_entry(R._host(URL1))
ok("parallel path -> long TTL bacha (1800 s)",
   d and abs(float(d.get("ttl")) - 1800.0) < 1, str(d))

# ── 5) message me REAL time ─────────────────────────────────────────────
print("\n=== 5) 'agli probe N s' message = real time ===")
R._DEAD.clear()
R._mark_dead(URL1, long=False)
left = R._dead_left(URL1)
ok("_dead_left ~120 s", 110 <= left <= 120, "left=%s" % left)
res = R.post_all({"key": "k", "action": "ping"}, timeout=1, retries=1,
                  probe=False)
msg = ""
for u, r in res:
    if u == URL1:
        msg = (r or {}).get("_error") or ""
ok("skipped message me 'agli probe' hai", "agli probe" in msg, msg)
import re
_m = re.search(r"(\d+)\s*s\b", msg)
ok("skipped message me REAL seconds (1800 nahi)",
   bool(_m) and 100 <= int(_m.group(1)) <= 120, msg)
R._DEAD.clear()

# ── 6) relay_states me dead_left + last_error ──────────────────────────
print("\n=== 6) relay_states extra fields ===")
R._DEAD.clear()
R._mark_dead(URL1, long=False)
states = {s["url"]: s for s in R.relay_states()}
s1 = states.get(URL1) or {}
ok("relay_states -> dead flag", s1.get("dead") is True, str(s1)[:120])
ok("relay_states -> dead_left", int(s1.get("dead_left") or 0) > 0,
   str(s1.get("dead_left")))
# failure log
R._log_failure(URL1, "ping", "synthetic failure for test", "connect")
s2 = {s["url"]: s for s in R.relay_states()}
ok("relay_states -> last_error", bool((s2.get(URL1) or {}).get("last_error")),
   str(s2.get(URL1))[:150])
ok("failure log file bani", os.path.exists(R._FAIL_LOG or ""),
   str(R._FAIL_LOG))
R._DEAD.clear()

# ── 7) relay_health half-open probe (probe=True) ───────────────────────
print("\n=== 7) relay_health half-open probe ===")
from core import tms as T  # noqa: E402

seen = {}


def _fake_post_all(payload, timeout=120, retries=3, probe=False,
                   post_retries=2, dead_timeout=None):
    seen["probe"] = probe
    seen["dead_timeout"] = dead_timeout
    out = []
    for u in R.RELAY_URLS:
        if probe:
            out.append((u, {"ok": True, "devices": []}))
        else:
            out.append((u, {"_error": "skipped - relay abhi dead hai"}))
    return out


_orig_pa = T.relay_client.post_all
T.relay_client.post_all = _fake_post_all
try:
    T._HEALTH_CACHE["d"] = None
    T._HEALTH_CACHE["at"] = 0
    h = T.relay_health(timeout=12)
    ok("relay_health -> dead relay bhi probe hua (probe=True)",
       seen.get("probe") is True, "probe=%s" % seen.get("probe"))
    ok("relay_health -> dead relay ko chhota timeout (2.5 s)",
       abs(float(seen.get("dead_timeout") or 0) - 2.5) < 0.01,
       "dead_timeout=%s" % seen.get("dead_timeout"))
    ok("relay_health -> sab relays ok (half-open ne recover kiya)",
       h.get("ok") is True, str(h)[:150])
finally:
    T.relay_client.post_all = _orig_pa
    T._HEALTH_CACHE["d"] = None
    T._HEALTH_CACHE["at"] = 0

# ── 8) empty body -> retry + short TTL (not 'broken endpoint') ──────────
print("\n=== 8) empty response body ===")
R._DEAD.clear()
_empty_calls = {"n": 0}


def _empty_post_once(u, payload, timeout, cookie="", connect_timeout=None):
    _empty_calls["n"] += 1
    if _empty_calls["n"] == 1:
        return ""            # PHP fatal / killed worker
    return '{"ok": true}'


R._post_once = _empty_post_once
try:
    out = R.post(URL1, {"key": "k", "action": "ping"}, timeout=5, retries=2)
    ok("empty body -> retry ke baad SUCCESS", out.get("ok") is True,
       str(out)[:120])
    ok("empty body -> relay DEAD mark NAHI hua (retry ke baad)",
       not R.dead_hosts(), str(R.dead_hosts()))
finally:
    R._post_once = old_once
    R._DEAD.clear()

# empty body + no retry left -> SHORT ttl, not long
def _empty_always(u, payload, timeout, cookie="", connect_timeout=None):
    return ""


R._post_once = _empty_always
try:
    R.post(URL1, {"key": "k", "action": "ping"}, timeout=5, retries=1)
    ok("empty body (no retry left) -> exception", False, "no exception")
except R.RelayError as e:
    ok("empty body -> RelayError", True)
    ok("empty body -> long=False (CHHOTA TTL)", e.long is False)
finally:
    R._post_once = old_once
d = R._dead_entry(R._host(URL1))
ok("empty body -> TTL 120 s (30 min NAHI)",
   d and abs(float(d.get("ttl")) - 120.0) < 1, str(d))
R._DEAD.clear()

# ── 9) bagscreator backoff (round ke beech gap) ────────────────────────
print("\n=== 9) bagscreator recheck backoff ===")
from core import bagscreator as BC  # noqa: E402

ok("_recheck_delay monotonically badhta hai",
   BC._recheck_delay(1) <= BC._recheck_delay(2) <= BC._recheck_delay(30),
   "%s %s %s" % (BC._recheck_delay(1), BC._recheck_delay(2),
                 BC._recheck_delay(30)))
ok("recheck delay >= 2 min hai", BC._recheck_delay(30) >= 120,
   str(BC._recheck_delay(30)))

print("\n" + "=" * 76)
print("ROUND 26 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
