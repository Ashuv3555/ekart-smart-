"""OFFLINE TEST - app API ownership/scope check (09-Dec security fix).

BUG: `/api/app/submit` aur `/api/app/status` me koi ownership check
nahi tha. App token milne ke liye sirf PUBLIC signup chahiye
(`/api/app/signup` - koi bhi mobile se account ban sakta hai). Is liye
koi bhi random tracking ID par:
  * status set kar sakta tha (delivered / cancelled)
  * call log likh sakta tha (fake customer mobile / landmark)
  * `advance.on_status_changed` trigger hota tha -> auto-assign + bridge
Is se COD settlement, delivery report aur assignment sab corrupt ho
sakte the.

FIX: `_app_can_act(user, sid)` - rule EXACTLY wahi jo app UI dikhata
hai:
  * telecaller -> sirf assigned leads
  * delivery boy -> assigned parcels + apne hub + apne pincode
  * both       -> dono

Is test me:
  1. apna lead -> 200 (allowed)
  2. doosre ka lead -> 403 + status NAHI likha gaya
  3. signup me role self-promotion ("dp") block -> hamesha "tc"
  4. team list wale ka role team se aata hai

Offline: temp data dir, Flask test client, koi network/Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_appscope_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "scopetest"
os.environ["EKART_ADMIN_PASS"] = "scopetest123"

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
print("APP API - ownership / scope check (offline)")
print("=" * 76)

import app as APPMOD  # noqa: E402
from core import leads, ops  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

# ── setup: 2 app users + 1 assignment ───────────────────────────────────
TC_A = "5000000011"
TC_B = "5000000012"
DP_A = "5000000013"
BOTH = "5000000014"
ops.create_app_user("TC A", TC_A, "pass1234", role="tc")
ops.create_app_user("TC B", TC_B, "pass1234", role="tc")
ops.create_app_user("DP A", DP_A, "pass1234", role="dp")
ops.create_app_user("Both A", BOTH, "pass1234", role="both")
tok_a = ops.issue_token(TC_A)
tok_b = ops.issue_token(TC_B)
tok_dp = ops.issue_token(DP_A)
tok_both = ops.issue_token(BOTH)

leads.save_assignments({})
leads.assign(["SID_OWN"], dp=DP_A, tc=TC_A, by="test", source="manual")
leads.assign(["SID_BOTH"], dp=BOTH, tc=BOTH, by="test", source="manual")

print("\n=== 1) apna lead -> allowed ===")
r = client.post("/api/app/submit",
                json={"tracking_id": "SID_OWN", "outcome": "called"},
                headers={"Authorization": "Bearer " + tok_a})
body = r.get_json() or {}
ok("own lead -> 200", r.status_code == 200, "%s %s" % (r.status_code, body))
sm = ops.status_map()
ok("own lead ka status likha gaya", "SID_OWN" in sm, list(sm.keys()))

print("\n=== 2) doosre ka lead -> BLOCKED ===")
r = client.post("/api/app/submit",
                json={"tracking_id": "SID_OTHER", "outcome": "delivered"},
                headers={"Authorization": "Bearer " + tok_a})
body = r.get_json() or {}
ok("other lead -> 403", r.status_code == 403, "%s %s" % (r.status_code, body))
ok("403 message ownership batata hai",
   "not assigned to you" in str(body.get("error") or ""), body.get("error"))
sm = ops.status_map()
ok("other lead ka status NAHI likha gaya", "SID_OTHER" not in sm,
   list(sm.keys()))
cm = ops.calls_map()
ok("other lead ka call log NAHI bana", "SID_OTHER" not in cm, list(cm.keys()))

print("\n=== 3) /api/app/status bhi guarded hai ===")
r = client.post("/api/app/status",
                json={"tracking_id": "SID_OTHER2", "status": "delivered"},
                headers={"Authorization": "Bearer " + tok_dp})
ok("other lead status -> 403", r.status_code == 403,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))
sm = ops.status_map()
ok("SID_OTHER2 ka status NAHI likha gaya", "SID_OTHER2" not in sm,
   list(sm.keys()))

print("\n=== 4) doosra TC bhi nahi kar sakta (sirf apna lead) ===")
r = client.post("/api/app/submit",
                json={"tracking_id": "SID_OWN", "outcome": "called"},
                headers={"Authorization": "Bearer " + tok_b})
ok("TC B -> SID_OWN (TC A ka) -> 403", r.status_code == 403,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))

print("\n=== 5) signup: role self-promotion block ===")
r = client.post("/api/app/signup",
                json={"mobile": "5000000099", "name": "Random",
                      "password": "pass1234", "role": "dp"})
b = r.get_json() or {}
ok("signup ok", b.get("ok") is True, b)
ok("non-team signup ka role 'tc' hai (self-promotion block)",
   (b.get("user") or {}).get("role") == "tc", (b.get("user") or {}).get("role"))

print("\n=== 6) team list wale ka role team se aata hai ===")
leads.add_member("Real DP", "5000000077", role="dp")
r = client.post("/api/app/signup",
                json={"mobile": "5000000077", "password": "pass1234",
                      "role": "tc"})
b = r.get_json() or {}
ok("team member signup -> role dp", (b.get("user") or {}).get("role") == "dp",
   (b.get("user") or {}).get("role"))

print("\n=== 7) binary/garbage input se 500 nahi ===")
r = client.post("/api/app/signup", json={"mobile": 12345, "password": None})
ok("signup garbage input -> 400/200 (no 500)", r.status_code < 500,
   r.status_code)
r = client.post("/api/app/submit",
                json={"tracking_id": {"x": 1}},
                headers={"Authorization": "Bearer " + tok_a})
ok("submit garbage tracking_id -> no 500", r.status_code < 500, r.status_code)

print("\n=== 8) route-specific roles enforced hain ===")
r = client.post("/api/app/status",
                json={"tracking_id": "SID_OWN", "status": "busy"},
                headers={"Authorization": "Bearer " + tok_a})
ok("TC account app/status use nahi kar sakta -> 403",
   r.status_code == 403, "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/delivery",
                json={"tracking_id": "SID_OWN", "status": "failed"},
                headers={"Authorization": "Bearer " + tok_a})
ok("TC account app/delivery use nahi kar sakta -> 403",
   r.status_code == 403, "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/submit",
                json={"tracking_id": "SID_OWN", "outcome": "called"},
                headers={"Authorization": "Bearer " + tok_dp})
ok("DP account app/submit use nahi kar sakta -> 403",
   r.status_code == 403, "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/submit",
                json={"tracking_id": "SID_BOTH", "outcome": "called"},
                headers={"Authorization": "Bearer " + tok_both})
ok("both account app/submit use kar sakta -> 200",
   r.status_code == 200, "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/status",
                json={"tracking_id": "SID_BOTH", "status": "busy"},
                headers={"Authorization": "Bearer " + tok_both})
ok("both account app/status use kar sakta -> 200",
   r.status_code == 200, "%s %s" % (r.status_code, r.get_json()))
r = client.post("/api/app/delivery",
                json={"tracking_id": "SID_BOTH", "status": "failed"},
                headers={"Authorization": "Bearer " + tok_both})
ok("both account app/delivery use kar sakta -> 200",
   r.status_code == 200, "%s %s" % (r.status_code, r.get_json()))

print("\n=== 9) POD / COD endpoints bhi guarded ===")
# doosre ka parcel -> POD record nahi ban sakta
r = client.post("/api/app/delivery",
                json={"tracking_id": "SID_OTHER", "status": "delivered",
                      "cod_amount": 9999},
                headers={"Authorization": "Bearer " + tok_dp})
ok("app/delivery on other parcel -> 403", r.status_code == 403,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))
from core import delivery as _dl  # noqa: E402
ok("other parcel ki COD/POD record NAHI bani",
   not _dl.get("SID_OTHER").get("cod_amount"),
   _dl.get("SID_OTHER"))

# COD padhna bhi blocked
r = client.get("/api/app/delivery/SID_OTHER",
               headers={"Authorization": "Bearer " + tok_dp})
ok("app/delivery/<sid> (COD leak) -> 403", r.status_code == 403,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))

# POD photo download bhi blocked (app user -> sirf apne parcel ki photo)
r = client.get("/api/delivery/pod/SID_OTHER/SID_OTHER_pod_1_dp.jpg",
               headers={"Authorization": "Bearer " + tok_a})
ok("POD photo of other parcel -> denied", r.status_code in (401, 403, 404),
   r.status_code)
r = client.get("/api/delivery/pod/SID_OWN/SID_OWN_pod_1_dp.jpg",
               headers={"Authorization": "Bearer " + tok_a})
ok("POD photo apne parcel ke liye -> file-not-found (404) matlab auth ok",
   r.status_code == 404, r.status_code)
# admin session se POD route reachable hai (404 = file missing, 401 nahi)
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "scopetest"
r = client.get("/api/delivery/pod/SID_OWN/SID_OWN_pod_1_dp.jpg")
ok("admin POD route reachable (404 file missing, not 401)", r.status_code == 404,
   r.status_code)

print("\n=== 10) apna parcel -> POD allowed ===")
r = client.post("/api/app/delivery",
                json={"tracking_id": "SID_OWN", "status": "failed",
                      "reason": "customer not available"},
                headers={"Authorization": "Bearer " + tok_dp})
ok("app/delivery on own parcel -> 200", r.status_code == 200,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))
b = r.get_json() or {}
ok("failed delivery ka status 'not_delivered' (delivered hook nahi)",
   b.get("status") == "not_delivered", b.get("status"))

print("=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
