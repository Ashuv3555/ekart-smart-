"""OFFLINE TEST - web 504 / "Unexpected token '<'" fix + ALL_BAG_IDS guarantee.

BUG (user-reported, 09-Dec): "SMART SEARCH MAI BULK BAGS SEARCH KARNE PR YE
ERROR FIR SE AA RAHA HAI - Unexpected token '<', "<html> <h"... is not valid
JSON"

ROOT CAUSE (measured live on the server):
  * LiteSpeed har request ko ~60 s par kaat kar APNA HTML 504 page bhejta
    hai (live probe: sleep 55 s -> HTTP 200, sleep 70 s -> 504 HTML).
  * Smart Search us request ko minutes tak rokta tha:
      - shipment_bulk ne `tms.multi_track()` ko deadline ke BINA call kiya,
      - bag_bulk ne deadline diya, lekin har TMS call phir bhi
        BULK_PROXY_WAIT (300 s) tak wait kar sakti thi (deadline sirf
        WAVES ke beech check hota tha),
      - front.php app socket par 180 s wait karta tha.
  * Is liye browser ko JSON ke bajaye LiteSpeed ka HTML 504 mila aur
    `r.json()` par "Unexpected token '<'" aaya.

FIXES (is test me covered):
  1. tms._api / _api_many   - deadline har call ka wait cap karta hai.
  2. tms.multi_track / bag_multi_track / bag_one / track_one /
     track_many / _detail_raw / bridge_one - deadline forward hota hai.
  3. app.py                 - smart-search har mode me deadline deta hai,
     search budget 40 s (60 s web cutoff se pehle).
  4. front.php              - cURL timeout 52 s + timeout par TURANT JSON
     504 (restart/retry nahi) - HTML kabhi nahi jayega.
  5. static/js/app.js       - `apiLong()` helper (text-first JSON + browser
     timeout + clear message) - raw `fetch()` + `r.json()` hata diya.
  6. ALL_BAG_IDS            - har nayi/updated bag ID ALL_BAG_IDS tab ke
     column A me auto-push (ingest hook + 120 s sweep + full scan).

Offline: temp data dir, koi network / sheet / Chrome / Telegram nahi.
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

TMP = tempfile.mkdtemp(prefix="ekart_web504_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_AUTOPULL"] = "0"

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
head("1) tms._api - deadline caps the proxy wait")
# ═══════════════════════════════════════════════════════════════════
from core import tms  # noqa: E402

SAVED = {}


def _stub_tms():
    SAVED["proxy"] = tms._proxy
    SAVED["live_config"] = tms.live_config
    SAVED["csrf_token"] = tms.csrf_token
    SAVED["headers"] = tms._headers
    SAVED["session_expired"] = tms.session_expired
    SAVED["secret"] = tms.secret
    tms.live_config = lambda force=False: {}
    tms.csrf_token = lambda cfg, owner="", for_post=False, **kw: "x" * 36
    tms._headers = lambda cfg, csrf: {}
    tms.session_expired = lambda cfg: False
    tms.secret = lambda: "test-secret"


def _restore_tms():
    tms._proxy = SAVED["proxy"]
    tms.live_config = SAVED["live_config"]
    tms.csrf_token = SAVED["csrf_token"]
    tms._headers = SAVED["headers"]
    tms.session_expired = SAVED["session_expired"]
    tms.secret = SAVED["secret"]


_stub_tms()
calls = []
tms._proxy = (lambda method, url, headers=None, body=None, timeout=None,
              poll_sleep=None, owner="", stop_check=None, deadline=None:
              calls.append(timeout) or {"status_code": 200, "text": "{}"})
try:
    calls.clear()
    r = tms._api("GET", "/x", timeout=300, deadline=time.time() - 1)
    ok("_api expired deadline -> DEADLINE", r.get("error") == "DEADLINE", r)
    ok("_api expired deadline -> proxy call nahi hua", calls == [], calls)

    calls.clear()
    r = tms._api("GET", "/x", timeout=300, deadline=time.time() + 7)
    ok("_api remaining deadline se wait cap hota hai",
       bool(calls) and calls[0] <= 7, calls)
    ok("_api deadline ke andar -> 200", r.get("status_code") == 200, r)
finally:
    _restore_tms()

# ═══════════════════════════════════════════════════════════════════
head("2) tms._api_many - wave bhi deadline cap karti hai")
# ═══════════════════════════════════════════════════════════════════
bcalls = []
SAVED["pbatch"] = tms._proxy_batch
tms._proxy_batch = (lambda reqs, timeout=None, poll_sleep=None, owner="",
                    stop_check=None, deadline=None:
                    bcalls.append(timeout) or
                    [{"status_code": 200, "text": "{}"} for _ in reqs])
try:
    bcalls.clear()
    r = tms._api_many("GET", "/x", [{"a": 1}, {"b": 2}], timeout=300,
                      deadline=time.time() - 1)
    ok("_api_many expired deadline -> DEADLINE har body par",
       len(r) == 2 and all(x.get("error") == "DEADLINE" for x in r), r)
    ok("_api_many expired deadline -> proxy_batch call nahi hua",
       bcalls == [], bcalls)

    bcalls.clear()
    r = tms._api_many("GET", "/x", [{"a": 1}, {"b": 2}], timeout=300,
                      deadline=time.time() + 9)
    ok("_api_many wave wait capped",
       bool(bcalls) and bcalls[0] <= 9, bcalls)
    ok("_api_many deadline ke andar -> 2 responses", len(r) == 2, r)
finally:
    tms._proxy_batch = SAVED["pbatch"]

# ═══════════════════════════════════════════════════════════════════
head("3) deadline har TMS entry-point me forward hota hai")
# ═══════════════════════════════════════════════════════════════════
for fn in ("_api", "_api_many", "multi_track", "bag_multi_track", "bag_one",
           "track_one", "track_many", "_detail_raw", "bridge_one",
           "bridge_many"):
    sig = inspect.signature(getattr(tms, fn))
    ok("%s() me 'deadline' parameter hai" % fn, "deadline" in sig.parameters,
       str(sig))

# multi_track -> _api ko deadline jaata hai
seen = {}
SAVED["api"] = tms._api
SAVED["secret2"] = tms.secret
tms.secret = lambda: "test-secret"


def _fake_api(method, path, body=None, **kw):
    seen.update(kw)
    if "bag_tracking_ids" in str(body):
        txt = json.dumps({"results": [{"data": [
            {"bag_tracking_id": body["bag_tracking_ids"][0]}]}]})
    else:
        txt = json.dumps({"shipments": [{"shipment_id": "SHPTEST1"}]})
    return {"status_code": 200, "text": txt}


tms._api = _fake_api
SAVED["api_many"] = tms._api_many
tms._api_many = (lambda method, path, bodies, **kw:
                 seen.update(kw) or
                 [{"status_code": 200,
                   "text": json.dumps({"results": [{"data": [
                       {"bag_tracking_id": b.get("bag_tracking_ids", [""])[0]}]}]})}
                  for b in bodies])
try:
    dl = time.time() + 30
    tms.multi_track(["SHPTEST1"], deadline=dl)
    ok("multi_track -> _api ko deadline gaya", seen.get("deadline") == dl,
       seen.get("deadline"))

    seen.clear()
    tms.bag_multi_track(["BAGTEST1"], deadline=dl)
    ok("bag_multi_track -> deadline gaya", seen.get("deadline") == dl,
       seen.get("deadline"))
finally:
    tms._api = SAVED["api"]
    tms._api_many = SAVED["api_many"]
    tms.secret = SAVED["secret2"]

# ═══════════════════════════════════════════════════════════════════
head("4) app.py - smart-search deadline + budget")
# ═══════════════════════════════════════════════════════════════════
a = src("app.py")
ok("SEARCH_BUDGET_SEC <= 45 (60 s web cutoff se pehle)",
   any('EKART_SEARCH_BUDGET_SEC", "%s"' % v in a
       for v in ("40", "45", "35", "38")), "budget line nahi mili")
ok("shipment_bulk me deadline gaya",
   'tms.multi_track(ids, deadline=deadline' in a, "")
ok("bag_single me deadline gaya",
   'tms.bag_one(bid, deadline=deadline)' in a, "")
ok("shipment_single me deadline gaya",
   'tms.track_one, sid, deadline=deadline' in a, "")
ok("deadline_hit par user ko note milta hai",
   a.count('stats.get("deadline_hit")') >= 2, "")
ok("smart-search ka response JSON hai (errorhandler)",
   "@app.errorhandler(Exception)" in a and 'jsonify({"ok": False' in a, "")

# ═══════════════════════════════════════════════════════════════════
head("5) front.php - HTML kabhi nahi jayega")
# ═══════════════════════════════════════════════════════════════════
f = src("front.php")
ok("CURLOPT_TIMEOUT <= 55 (LiteSpeed 60 s cutoff se pehle)",
   "CURLOPT_TIMEOUT          => 52" in f or
   ("CURLOPT_TIMEOUT" in f and "180" not in
    f[f.find("CURLOPT_TIMEOUT"):f.find("CURLOPT_TIMEOUT") + 60]), "")
ok("curl errno capture hota hai (timeout vs dead)",
   "ekart_curl_errno" in f and "curl_errno($ch)" in f, "")
ok("timeout (28) par TURANT JSON 504",
   "=== 28" in f and "TIMEOUT" in f and "json_encode" in f, "")
ok("timeout par app restart/retry nahi hota",
   f.find("ekart_curl_errno') === 28") < f.find("ekart_app_process_alive"),
   "")
ok("set_time_limit(0) hai (PHP CPU limit nahi)", "@set_time_limit(0)" in f, "")

# ═══════════════════════════════════════════════════════════════════
head("6) app.js - smart-search raw r.json() nahi")
# ═══════════════════════════════════════════════════════════════════
j = src("static/js/app.js")
ok("apiLong() helper exist karta hai", "async function apiLong(" in j, "")
ok("apiLong HTML 504 par clear message deta hai",
   "Server ne request 60 second se zyada chalne diya" in j, "")
i = j.find("async function runSmartSearch()")
seg = j[i:i + 2600]
ok("runSmartSearch apiLong use karta hai",
   "apiLong('/api/smart-search'" in seg, "")
ok("runSmartSearch me raw r.json() nahi hai",
   "await r.json()" not in seg, "")
ok("runSmartSearch me raw fetch('/api/smart-search') nahi hai",
   "fetch('/api/smart-search'" not in seg, "")
ok("user ko 40 s ka expectation dikhta hai",
   "up to 40 seconds" in seg, "")

# ═══════════════════════════════════════════════════════════════════
head("7) ALL_BAG_IDS - har nayi/updated bag ID push hoti hai")
# ═══════════════════════════════════════════════════════════════════
from core import allbagids, ingest  # noqa: E402
from core import sq  # noqa: E402

pushed = []
SAVED["note_new"] = allbagids.note_new
allbagids.note_new = lambda ids: (pushed.extend(list(ids or [])), 0)[1]
try:
    rec = {"shipment_id": "SHPTESTA", "status": "In_Transit",
           "total_price": 100.0}
    ingest.merge_shipments({"SHPTESTA": dict(rec)},
                           os.path.join(TMP, "data"))
    ok("pehla ingest: bag_id nahi hai to kuch push nahi",
       pushed == [], pushed)

    pushed.clear()
    rec2 = dict(rec)
    rec2["bag_id"] = "BAGNEWONE"
    ingest.merge_shipments({"SHPTESTA": rec2},
                           os.path.join(TMP, "data"))
    ok("UPDATED row ka bag_id bhi push hota hai",
       "BAGNEWONE" in pushed, pushed)
finally:
    allbagids.note_new = SAVED["note_new"]

# sweep: har 10th run par FULL distinct bag_id scan
ok("sweep me full-scan flag hai",
   "_sweep_state[\"full_scan\"]" in src("core/allbagids.py"), "")
ok("FULL_SCAN_EVERY constant hai",
   "FULL_SCAN_EVERY" in src("core/allbagids.py"), "")
ok("ingest hook updated records bhi dekhta hai",
   "for _rec in (records or {}).values():" in src("core/ingest.py"), "")
ok("note_new pending queue file me likhta hai (restart-safe)",
   "PENDING_FILE" in src("core/allbagids.py"), "")
ok("auto-push column A me likhta hai",
   'ws.update("A%d" % start, rows' in src("core/allbagids.py"), "")
ok("auto thread app startup par start hota hai",
   "allbagids.start_auto()" in src("app.py"), "")

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
