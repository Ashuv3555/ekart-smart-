"""OFFLINE TEST - smart-search BULK BAG fixes (09-Dec, round 2).

USER report: "SMART SEARCH MAI BULK BAG IDS SEARCH KARNE PR YE ERROR AA
RAHA HAI - The search ran out of time (35s). The TMS is slow right now..."

LIVE ROOT CAUSE (VPN ON, real TMS probes):
  * TMS `bag/multi-track` ALL-OR-NOTHING hai - ek kharab bag ID pure
    chunk ko HTTP 500 maar deta hai:
        "Error while getting tracking details of the bags 500
         {"message":null,"success":false}"
    Live proof: [good] -> 200, [good,good] -> 200, [good,good,POISON] -> 500,
    [POISON] -> 500 - lekin `GET /load-service/bag/{POISON}` -> DATA! (200)
  * 500 par `refresh_session(wait=150)` 56 s le raha tha -> 50 s deadline
    par call 74-93 s chala tha (LiteSpeed 60 s par HTML 504 page).
  * `_proxy` PUSH phase (60 s x 3 attempts = 180 s) deadline se bound nahi
    tha.
  * smart-search lane pakadta tha aur KABHI release nahi karta tha
    (private/relay_priority.json = "web-bag-bulk" 20 min tak).

Ye test in sab cover karta hai:
  1) poison-500 -> SPLIT + single-GET recovery (data kho na jaye)
  2) refresh_session deadline-aware (wait clamp)
  3) retry loop deadline enforcement
  4) PUSH phase deadline-bound
  5) lane release (smart-search finally)
  6) server_error -> clear message (not generic timeout)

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

TMP = tempfile.mkdtemp(prefix="ekart_bag_")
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


from core import tms  # noqa: E402

SAVED_API = tms._api
SAVED_API_MANY = tms._api_many
SAVED_SECRET = tms.secret
SAVED_GET = tms._bag_get_one
SAVED_REFRESH = tms.refresh_session
SAVED_LIVE = tms.live_config
SAVED_CSRF = tms.csrf_token
SAVED_PROXY = tms._proxy
SAVED_EXP = tms.session_expired
SAVED_POST_ALL = tms.relay_client.post_all
SAVED_LANE = tms.wait_for_lane

POISON = ('{"code":"INTERNAL_ERROR","message":"Error while getting '
          'tracking details of the bags 500 {\\"message\\":null,'
          '\\"success\\":false}\\n"}')


def _multi_resp(ids):
    data = [{"bag_tracking_id": i, "bag_status": "IN_TRANSIT",
             "shipment_ids": ["SH%s" % i]} for i in ids]
    return {"status_code": 200,
            "text": json.dumps({"status": "success",
                                "results": [{"data": data}]}),
            "error": "", "detail": ""}


# ═══════════════════════════════════════════════════════════════════
head("1) helpers: poison detection + deadline math")
# ═══════════════════════════════════════════════════════════════════
ok("poison text detect hota hai",
   tms._poison_text({"text": POISON}), "")
ok("normal text poison nahi hai",
   not tms._poison_text({"text": '{"status":"success"}'}), "")
ok("'bags not found' poison nahi (alag path)",
   not tms._poison_text({"text": "Bags not found!!"}), "")

ok("_left_sec: deadline future me",
   tms._left_sec(time.time() + 30) > 25, "")
ok("_left_sec: deadline past me",
   (tms._left_sec(time.time() - 5) or 0) < 0, "")
ok("_left_sec: None deadline -> None",
   tms._left_sec(None) is None, "")
ok("_refresh_ok: 60 s left -> True",
   tms._refresh_ok(time.time() + 60) is True, "")
ok("_refresh_ok: 5 s left -> False",
   tms._refresh_ok(time.time() + 5) is False, "")
ok("_refresh_ok: None deadline -> True",
   tms._refresh_ok(None) is True, "")

# ═══════════════════════════════════════════════════════════════════
head("2) poison-500 -> SPLIT + single-GET recovery")
# ═══════════════════════════════════════════════════════════════════
POISON_ID = "BAGPOISON-001"
GOOD_IDS = ["BAGGOOD-%03d" % i for i in range(6)]
GET_CALLS = {"n": 0}
MULTI_CALLS = {"n": 0}


def fake_api(method, path, body=None, **kw):
    """multi-track (single body)."""
    MULTI_CALLS["n"] += 1
    ids = []
    if isinstance(body, dict):
        ids = body.get("bag_tracking_ids") or []
    if POISON_ID in ids:
        return {"status_code": 500, "text": POISON, "error": "", "detail": ""}
    return _multi_resp(ids)


def fake_api_many(method, path, bodies, **kw):
    """multi-track (batched bodies)."""
    out = []
    for b in (bodies or []):
        ids = (b or {}).get("bag_tracking_ids") or []
        MULTI_CALLS["n"] += 1
        if POISON_ID in ids:
            out.append({"status_code": 500, "text": POISON, "error": "",
                        "detail": ""})
        else:
            out.append(_multi_resp(ids))
    return out


def fake_get(bag_id, deadline=None, timeout=60, owner=""):
    """single GET endpoint - poison ID ka bhi data deta hai."""
    GET_CALLS["n"] += 1
    if bag_id == POISON_ID:
        return ({"bag_tracking_id": POISON_ID, "bag_status": "IN_TRANSIT",
                 "shipments": ["SHPOISON"], "shipment_ids": ["SHPOISON"],
                 "shipment_count": 1}, 200)
    return ({}, 404)


tms._api = fake_api
tms._api_many = fake_api_many
tms._bag_get_one = fake_get
tms.secret = lambda: "TEST_SECRET"
try:
    stats = {}
    ids = GOOD_IDS[:3] + [POISON_ID] + GOOD_IDS[3:]
    out = tms.bag_multi_track(ids, chunk=25, deadline=time.time() + 120,
                              stats=stats, owner="test-poison")
    ok("poison batch me bhi GOOD ids mili",
       all(g in out for g in GOOD_IDS), sorted(out.keys()))
    ok("poison ID single-GET se recover hua",
       POISON_ID in out, sorted(out.keys()))
    ok("recovered stat set hua",
       int(stats.get("recovered") or 0) >= 1, stats)
    ok("poison_single stat set hua",
       int(stats.get("poison_single") or 0) >= 1, stats)
    ok("split hua (multi-call > 1)",
       MULTI_CALLS["n"] > 1, MULTI_CALLS)
    ok("GET fallback exactly 1 baar",
       GET_CALLS["n"] == 1, GET_CALLS)
finally:
    tms._api = SAVED_API
    tms._api_many = SAVED_API_MANY
    tms._bag_get_one = SAVED_GET
    tms.secret = SAVED_SECRET

# ═══════════════════════════════════════════════════════════════════
head("3) single GET 404 -> sach me missing (not unconfirmed)")
# ═══════════════════════════════════════════════════════════════════
GONE_ID = "BAGGONE-001"


def fake_api_404(method, path, body=None, **kw):
    ids = (body or {}).get("bag_tracking_ids") or []
    if GONE_ID in ids:
        return {"status_code": 500, "text": POISON, "error": "", "detail": ""}
    return _multi_resp(ids)


def fake_api_many_404(method, path, bodies, **kw):
    out = []
    for b in (bodies or []):
        ids = (b or {}).get("bag_tracking_ids") or []
        if GONE_ID in ids:
            out.append({"status_code": 500, "text": POISON, "error": "",
                        "detail": ""})
        else:
            out.append(_multi_resp(ids))
    return out


def fake_get_404(bag_id, deadline=None, timeout=60, owner=""):
    return ({}, 404)


MISS = set()
tms._api = fake_api_404
tms._api_many = fake_api_many_404
tms._bag_get_one = fake_get_404
tms.secret = lambda: "TEST_SECRET"
try:
    stats = {}
    tms.bag_multi_track(["BAGGOOD-001", GONE_ID], chunk=25,
                        deadline=time.time() + 120, stats=stats,
                        missing=MISS, owner="test-404")
    ok("404 GET -> missing set me gaya", GONE_ID in MISS, sorted(MISS))
    ok("404 GET -> unconfirmed nahi",
       int(stats.get("unconfirmed") or 0) == 0, stats)
finally:
    tms._api = SAVED_API
    tms._api_many = SAVED_API_MANY
    tms._bag_get_one = SAVED_GET
    tms.secret = SAVED_SECRET

# ═══════════════════════════════════════════════════════════════════
head("4) _api: refresh_session deadline-aware (wait clamp)")
# ═══════════════════════════════════════════════════════════════════
REFRESH_CALLS = []


def fake_refresh(wait=150):
    REFRESH_CALLS.append(wait)
    return {}


tms.refresh_session = fake_refresh
tms.live_config = lambda force=False: {"session": "s"}
tms.csrf_token = lambda cfg, owner="", for_post=False, **kw: "x" * 36
tms.session_expired = lambda cfg: False
tms._proxy = lambda *a, **kw: {"status_code": 401, "text": "", "error": ""}
try:
    tms._api("POST", "/x", body={}, timeout=10, retries=2,
             allow_refresh=True, deadline=time.time() + 60)
    ok("401 par refresh hua", len(REFRESH_CALLS) >= 1, REFRESH_CALLS)
    ok("refresh wait deadline se clamp hua (<= 52)",
       REFRESH_CALLS and all(w <= 52 for w in REFRESH_CALLS), REFRESH_CALLS)
    REFRESH_CALLS.clear()
    tms._api("POST", "/x", body={}, timeout=10, retries=2,
             allow_refresh=True, deadline=time.time() + 8)
    ok("budget khatam hone par refresh SKIP hua",
       len(REFRESH_CALLS) == 0, REFRESH_CALLS)
finally:
    tms.refresh_session = SAVED_REFRESH
    tms.live_config = SAVED_LIVE
    tms.csrf_token = SAVED_CSRF
    tms.session_expired = SAVED_EXP
    tms._proxy = SAVED_PROXY

# ═══════════════════════════════════════════════════════════════════
head("5) _api: 500 par retry BAND (refresh storm nahi)")
# ═══════════════════════════════════════════════════════════════════
PROXY_CALLS = {"n": 0}
REFRESH_CALLS.clear()
tms.refresh_session = fake_refresh
tms.live_config = lambda force=False: {"session": "s"}
tms.csrf_token = lambda cfg, owner="", for_post=False, **kw: "x" * 36
tms.session_expired = lambda cfg: False


def fake_proxy_500(*a, **kw):
    PROXY_CALLS["n"] += 1
    return {"status_code": 500, "text": POISON, "error": "", "detail": ""}


tms._proxy = fake_proxy_500
try:
    r = tms._api("POST", "/x", body={}, timeout=10, retries=3,
                 allow_refresh=True, deadline=time.time() + 60)
    ok("500 par 1 hi relay call (retry nahi)", PROXY_CALLS["n"] == 1,
       PROXY_CALLS)
    ok("500 par refresh nahi hua (storm nahi)", len(REFRESH_CALLS) == 0,
       REFRESH_CALLS)
    ok("500 return hua", int(r.get("status_code") or 0) == 500, r)
finally:
    tms.refresh_session = SAVED_REFRESH
    tms.live_config = SAVED_LIVE
    tms.csrf_token = SAVED_CSRF
    tms.session_expired = SAVED_EXP
    tms._proxy = SAVED_PROXY

# ═══════════════════════════════════════════════════════════════════
head("6) _api: retry loop deadline enforcement")
# ═══════════════════════════════════════════════════════════════════
LOOP_CALLS = {"n": 0}


def fake_proxy_slow(*a, **kw):
    LOOP_CALLS["n"] += 1
    time.sleep(0.25)
    return {"status_code": 500, "text": POISON, "error": "", "detail": ""}


tms.live_config = lambda force=False: {"session": "s"}
tms.csrf_token = lambda cfg, owner="", for_post=False, **kw: "x" * 36
tms.session_expired = lambda cfg: False
tms._proxy = fake_proxy_slow
try:
    t0 = time.time()
    r = tms._api("POST", "/x", body={}, timeout=10, retries=5,
                 allow_refresh=True, deadline=time.time() + 0.5)
    el = time.time() - t0
    ok("deadline ke baad call loop nahi chala", el < 3.0, round(el, 2))
    ok("deadline error return hua",
       (r.get("error") or "") in ("DEADLINE", "") or
       int(r.get("status_code") or 0) == 500, r)
finally:
    tms.live_config = SAVED_LIVE
    tms.csrf_token = SAVED_CSRF
    tms.session_expired = SAVED_EXP
    tms._proxy = SAVED_PROXY

# ═══════════════════════════════════════════════════════════════════
head("7) _proxy / _proxy_batch: PUSH phase deadline-bound")
# ═══════════════════════════════════════════════════════════════════
PUSH_CALLS = {"n": 0}


def fake_post_all(payload, timeout=120, retries=1, post_retries=1):
    PUSH_CALLS["n"] += 1
    PUSH_CALLS["timeout"] = timeout
    return [("https://relay", {"ok": False, "error": "DOWN"})]


tms.relay_client.post_all = fake_post_all
tms.wait_for_lane = lambda owner="", budget=0: True
try:
    PUSH_CALLS["n"] = 0
    r = tms._proxy("GET", "https://tms/x", timeout=180, deadline=None)
    ok("push 3 attempts (PUSH_ATTEMPTS)", PUSH_CALLS["n"] == 3, PUSH_CALLS)
    ok("push timeout 60 se zyada nahi",
       int(PUSH_CALLS.get("timeout") or 0) <= 60, PUSH_CALLS)

    PUSH_CALLS["n"] = 0
    r2 = tms._proxy("GET", "https://tms/x", timeout=180,
                    deadline=time.time() + 5)
    ok("deadline 5 s par push bounded (<= 2 attempts)",
       PUSH_CALLS["n"] <= 2, PUSH_CALLS)
    ok("deadline push par DEADLINE error",
       (r2.get("error") or "") == "DEADLINE", r2)
finally:
    tms.relay_client.post_all = SAVED_POST_ALL
    tms.wait_for_lane = SAVED_LANE

# ═══════════════════════════════════════════════════════════════════
head("8) smart-search lane release (finally)")
# ═══════════════════════════════════════════════════════════════════
a_src = src("app.py")
fn_start = a_src.find("def api_smart_search():")
fn_end = a_src.find("\ndef ", fn_start + 10)
fn = a_src[fn_start:fn_end if fn_end > 0 else fn_start + 30000]
ok("smart-search me lane_owner define hai",
   "lane_owner =" in fn, "")
ok("smart-search me finally + release_priority hai",
   "finally:" in fn and "tms.release_priority(lane_owner)" in fn, "")
ok("bag_bulk me server_error message hai",
   'stats.get("server_error")' in fn, "")
ok("DEADLINE par TMS_SERVER_ERROR reason hai",
   "TMS_SERVER_ERROR" in fn, "")

# ═══════════════════════════════════════════════════════════════════
head("9) source-level guarantees")
# ═══════════════════════════════════════════════════════════════════
t_src = src("core/tms.py")
ok("_proxy me deadline param hai",
   "owner=\"\", stop_check=None, deadline=None):" in t_src, "")
ok("_proxy_batch me deadline param hai",
   "stop_check=None, deadline=None):" in t_src, "")
ok("_api me _proxy ko deadline pass hota hai",
   "stop_check=stop_check, deadline=deadline)" in t_src, "")
ok("_api me 'null' keyword refresh trigger nahi hai",
   '"expired", "unauthor", "null"' not in t_src, "")
ok("_auth_text helper use ho raha hai",
   "_auth_text(last)" in t_src, "")
ok("_bag_get_one (rec, code) return karta hai",
   "return res, 200" in t_src and "return {}, code" in t_src, "")
ok("single_500 recovery list hai",
   "single_500 = []" in t_src, "")
ok("recovery me ThreadPoolExecutor use hua",
   "max_workers=min(6, len(single_500))" in t_src, "")
ok("bag_one me single-GET fallback hai",
   "rec, code = _bag_get_one(bid" in t_src, "")

# ═══════════════════════════════════════════════════════════════════
head("10) _api_many: deadline + no 'null' refresh")
# ═══════════════════════════════════════════════════════════════════
ok("_api_many me deadline check hai",
   "time budget over" in t_src and "_left_sec(deadline)" in t_src, "")
ok("_api_many 500 retry sirf auth pe",
   "elif code == 500 and _auth_text(r):" in t_src, "")

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
