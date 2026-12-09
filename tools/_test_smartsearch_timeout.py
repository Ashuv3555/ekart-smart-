"""OFFLINE TEST - smart-search TIMEOUT / lane-leak fixes (09-Dec).

USER report: "SMART SEARCH MAI BULK BAGS SEARCH KARNE PR NEW ERROR AYA
HAI - TmsSearchError: 0: TIMEOUT".

Root causes (ye test in sab cover karta hai):
  1) search budget (40 s) khatam hone par last wave ka TIMEOUT HARD error
     ban jata tha -> user ko raw "TmsSearchError: 0: TIMEOUT" + HTTP 500
     dikhta tha, aur jo data aa chuka tha wo bhi gayab.
     FIX: deadline ke paas TIMEOUT/DEADLINE = PARTIAL (no exception).
  2) TMS 5xx (server down) par 4-way split hoti thi -> har extra call
     10-15 s -> budget khatam -> TIMEOUT.
     FIX: 5xx par split nahi (server_error stat).
  3) smart-search ka generic exception handler raw exception text dikhata
     tha. FIX: _tms_error_message() -> saaf message + sahi status code.
  4) Relay LANE LEAK: 4 background modules (bag-follow / bulk-pull /
     bulk-import / contact-bulk) job khatam hone par lane release nahi
     karte the -> priority file 20 min tak hold -> har web search 8 s
     extra wait -> budget khatam.
     FIX: _run() ke finally me release_priority(LANE).

Offline: koi network / sheet / Chrome / Telegram nahi.
"""
import inspect
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_ss_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ALL_BAG_IDS_AUTO"] = "0"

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


def head(t):
    print("\n=== %s ===" % t)


def src(rel):
    with open(os.path.join(APP, rel), encoding="utf-8") as f:
        return f.read()


# ═══════════════════════════════════════════════════════════════════
head("1) TIMEOUT + deadline -> partial (no hard exception)")
# ═══════════════════════════════════════════════════════════════════
from core import tms  # noqa: E402

SAVED_API = tms._api
SAVED_API_MANY = tms._api_many
SAVED_SECRET = tms.secret

CALLS = {"n": 0}


def fake_api(method, path, body=None, **kw):
    """Relay ne TIMEOUT diya (worker ne claim nahi kiya)."""
    CALLS["n"] += 1
    return {"status_code": 0, "text": "", "error": "TIMEOUT", "detail": ""}


def fake_api_many(method, path, bodies, **kw):
    CALLS["n"] += len(bodies or [])
    return [{"status_code": 0, "text": "", "error": "TIMEOUT", "detail": ""}
            for _ in (bodies or [])]


tms._api = fake_api
tms._api_many = fake_api_many
tms.secret = lambda: "TEST_SECRET"
try:
    # deadline PAST hai -> TIMEOUT partial ban jana chahiye
    stats = {}
    dl = time.time() - 1
    try:
        out = tms.multi_track(["SHPTEST-A", "SHPTEST-B"], chunk=25,
                               deadline=dl, stats=stats, owner="test-web")
        ok("multi_track: deadline par TIMEOUT par exception nahi", True)
        ok("multi_track: deadline_hit set hua",
           stats.get("deadline_hit") is True, stats)
        ok("multi_track: output empty (koi data nahi mila)", not out, out)
    except Exception as e:
        ok("multi_track: deadline par TIMEOUT par exception nahi", False,
           "%s: %s" % (type(e).__name__, e))

    stats2 = {}
    dl2 = time.time() - 1
    try:
        out2 = tms.bag_multi_track(["BAGTEST-A", "BAGTEST-B"], chunk=25,
                                    deadline=dl2, stats=stats2,
                                    owner="test-web-bag")
        ok("bag_multi_track: deadline par TIMEOUT par exception nahi", True)
        ok("bag_multi_track: deadline_hit set hua",
           stats2.get("deadline_hit") is True, stats2)
    except Exception as e:
        ok("bag_multi_track: deadline par TIMEOUT par exception nahi", False,
           "%s: %s" % (type(e).__name__, e))
finally:
    tms._api = SAVED_API
    tms._api_many = SAVED_API_MANY
    tms.secret = SAVED_SECRET

# ═══════════════════════════════════════════════════════════════════
head("2) deadline NAHI kehta (budget bacha) -> hard error (retry-able)")
# ═══════════════════════════════════════════════════════════════════
tms._api = fake_api
tms._api_many = fake_api_many
tms.secret = lambda: "TEST_SECRET"
try:
    raised = False
    try:
        tms.multi_track(["SHPTEST-C"], chunk=25,
                        deadline=time.time() + 300, stats={},
                        owner="test-web2")
    except tms.TmsSearchError as e:
        raised = True
        ok("budget bache hue me TIMEOUT = TmsSearchError",
           e.error == "TIMEOUT", e.error)
    ok("budget bache hue me exception aaya", raised)
finally:
    tms._api = SAVED_API
    tms._api_many = SAVED_API_MANY
    tms.secret = SAVED_SECRET

# ═══════════════════════════════════════════════════════════════════
head("3) TMS 5xx par SPLIT nahi (server down = jaldi fail)")
# ═══════════════════════════════════════════════════════════════════
SPLIT_CALLS = {"n": 0}


def fake_api_500(method, path, body=None, **kw):
    SPLIT_CALLS["n"] += 1
    return {"status_code": 500, "text": "Internal Server Error",
            "error": "", "detail": ""}


tms._api = fake_api_500
tms._api_many = fake_api_many
tms.secret = lambda: "TEST_SECRET"
try:
    SPLIT_CALLS["n"] = 0
    stats3 = {}
    try:
        tms.multi_track(["SHPTEST-%03d" % i for i in range(20)], chunk=25,
                        deadline=time.time() + 300, stats=stats3,
                        owner="test-web3")
    except Exception:
        pass
    ok("500 par 1 hi call lagi (split nahi hua)",
       SPLIT_CALLS["n"] == 1, SPLIT_CALLS)
    ok("server_error stat set hua",
       int(stats3.get("server_error") or 0) > 0, stats3)
finally:
    tms._api = SAVED_API
    tms._api_many = SAVED_API_MANY
    tms.secret = SAVED_SECRET

# ═══════════════════════════════════════════════════════════════════
head("4) smart-search error message (raw text nahi)")
# ═══════════════════════════════════════════════════════════════════
import app as app_mod  # noqa: E402

for code, want_http, needle in (
        ("TIMEOUT", 504, "relay did not respond"),
        ("VPN_OFF", 503, "VPN"),
        ("INFLIGHT_BUSY", 503, "parallel"),
        ("RELAY_FAIL", 502, "relay connection failed"),
        ("CSRF_UNAVAILABLE", 503, "session"),
        ("WEIRD_ERR", 502, "TMS search failed")):
    msg, http = app_mod._tms_error_message(code, None)
    ok("%s -> HTTP %s" % (code, want_http), http == want_http, http)
    ok("%s -> saaf message" % code, needle.lower() in msg.lower(), msg[:90])
    ok("%s -> raw exception text nahi" % code,
       "TmsSearchError" not in msg and ":" not in msg.split(".")[0], msg[:90])

msg2, http2 = app_mod._tms_error_message(
    "TIMEOUT", tms.TmsSearchError(0, "TIMEOUT", "raw detail text"))
ok("exception text user message me nahi gaya",
   "raw detail text" not in msg2, msg2[:120])
ok("exception text se HTTP 504", http2 == 504, http2)

a_src = src("app.py")
ok("smart-search handler _tms_error_message use karta hai",
   "_tms_error_message(err_code, e)" in a_src, "")

# ═══════════════════════════════════════════════════════════════════
head("5) relay lane LEAK fix (4 modules me finally release)")
# ═══════════════════════════════════════════════════════════════════
for mod, lane in (("bagfollow", "bag-follow"), ("bulkpull", "bulk-pull"),
                  ("bulkimport", "bulk-import"),
                  ("contact_bulk", "contact-bulk")):
    s = src("core/%s.py" % mod)
    ok("%s: release_priority call hai" % mod,
       "tms.release_priority(LANE)" in s, "")
    # _run() ke andar finally block hona chahiye
    fn = s[s.find("def _run(progress"):]
    fn = fn[:fn.find("\ndef ", 5)] if "\ndef " in fn[5:] else fn
    ok("%s: _run me finally + release" % mod,
       "finally:" in fn and "release_priority" in fn, "")

# ═══════════════════════════════════════════════════════════════════
head("6) bag-follow functional: job khatam par lane release")
# ═══════════════════════════════════════════════════════════════════
from core import bagfollow as bf  # noqa: E402

rel = {"n": 0}
SAVED_REL = bf.tms.release_priority
SAVED_MULTI = bf.tms.multi_track
SAVED_DETAIL = bf.tms.detail_many
SAVED_RELOAD = bf.store.reload
bf.tms.release_priority = lambda owner: rel.__setitem__("n", rel["n"] + 1)
bf.tms.multi_track = lambda ids, **kw: {i: {"shipment_id": i} for i in ids}
bf.tms.detail_many = lambda ids, **kw: []
bf.store.reload = lambda: True
try:
    st = {"status": "running", "phase": "multi", "total": 0,
          "pending": [], "detail_pending": [], "done": 0, "found": 0,
          "errors": 0}
    bf._write_state(st)
    bf._run(None)
    ok("job khatam par lane release hua", rel["n"] >= 1, rel)
finally:
    bf.tms.release_priority = SAVED_REL
    bf.tms.multi_track = SAVED_MULTI
    bf.tms.detail_many = SAVED_DETAIL
    bf.store.reload = SAVED_RELOAD

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
