"""OFFLINE TEST - ROUND 25 (12-Dec).

CHANGE TO FRESH - delivery boy ne galti se 'delivered' mark kar diya.

User: "ye delivered status kiska dia hua hai tms ka ya fir humare delivery
boy ka - agar humara status toh isko change to fresh ka option daalo, or
agar tms se toh ye exclude hona chaiye tha (tms agar kisi product ko
delivered mark de raha hai to vo exclude ke option mai aana chaiye na)."

Live probe (12-Dec) ka answer:
  * 3 orders (DAWC2612070875 / HISC0041094488 / HISC0041402888) ka
    'delivered' HAMARA hai (lead_status.json -> by DP ka mobile) - TMS ne
    unhe 'Undelivered_*' bola tha,
  * TMS-delivered shipments pehle se EXCLUDE hote hain (22/22 excluded).

Is test me kya check hota hai:
  1) ops.reopen_fresh - delivered lead -> fresh (status blank)
  2) POD record 'reopened' - COD settlement se hat jata hai, photos/history
     bache rehte hain (audit)
  3) durable history + team_changes audit me entry
  4) non-terminal lead reopen BLOCKED
  5) force blank (admin) par bhi POD reopen hota hai
  6) ROUTE /api/app/reopen - apna order khol sakta hai, doosre ka nahi
  7) EXCLUDED (TMS delivered) shipment reopen BLOCKED
  8) count contract - reopen ke baad active count +1 (web == app)
  9) ROUTE /api/app/leads?scope=delivered - DP ko apne closed orders dikhte
     hain (warna app me wo order dikhta hi nahi tha)

Offline: temp data dir, fake sheet (no network), koi real sheet write nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round25_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round25test"
os.environ["EKART_ADMIN_PASS"] = "round25test123"
os.environ["EKART_RELAY_SECRET"] = "round25-test-secret"

DP1 = "5000000077"
DP2 = "5000000088"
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


def section(t):
    print("\n=== %s ===" % t)


print("=" * 76)
print("ROUND 25 - CHANGE TO FRESH (galti se delivered -> fresh wapas)")
print("=" * 76)

from core import (dpcount, delivery, leads, ops, sq, store)  # noqa: E402

ops.create_app_user("DP One", DP1, "pass1234", role="dp")
ops.create_app_user("DP Two", DP2, "pass1234", role="dp")
leads.save_team([
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
    {"mobile": DP2, "name": "DP Two", "role": "dp", "active": True},
])

sq.upsert_shipments_and_items(
    [
        {"shipment_id": "R25_001", "status": "Undelivered_Not_Attended",
         "delivery_hub": "H1", "current_hub": "H1",
         "delivery_pincode": "110059", "total_price": 599,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R25_002", "status": "Undelivered_No_Response",
         "delivery_hub": "H1", "current_hub": "H1",
         "delivery_pincode": "110059", "total_price": 555,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R25_003", "status": "Out_For_Delivery",
         "delivery_hub": "H2", "current_hub": "H2",
         "delivery_pincode": "110078", "total_price": 799,
         "status_group": "OUT_FOR_DELIVERY"},
        {"shipment_id": "R25_TMSDEL", "status": "Delivered",
         "delivery_hub": "H2", "current_hub": "H2",
         "delivery_pincode": "110078", "total_price": 999,
         "status_group": "DELIVERED"},
    ],
    [
        {"shipment_id": "R25_001", "item_id": "i1", "order_id": "o1",
         "item_type": "General", "item_description": "Gel",
         "total_price": 599, "delivery_hub": "H1"},
        {"shipment_id": "R25_002", "item_id": "i2", "order_id": "o2",
         "item_type": "General", "item_description": "Gel",
         "total_price": 555, "delivery_hub": "H1"},
        {"shipment_id": "R25_003", "item_id": "i3", "order_id": "o3",
         "item_type": "General", "item_description": "Cream",
         "total_price": 799, "delivery_hub": "H2"},
        {"shipment_id": "R25_TMSDEL", "item_id": "i4", "order_id": "o4",
         "item_type": "General", "item_description": "Cream",
         "total_price": 999, "delivery_hub": "H2"},
    ],
)
store.load(force=True)

leads.save_assignments({
    "R25_001": {"dp": DP1, "tc": "", "at": "", "by": "test"},
    "R25_002": {"dp": DP1, "tc": "", "at": "", "by": "test"},
    "R25_003": {"dp": DP1, "tc": "", "at": "", "by": "test"},
    "R25_TMSDEL": {"dp": DP1, "tc": "", "at": "", "by": "test"},
})

import app as APPMOD  # noqa: E402

# ── DP ne 'delivered' mark kiya (POD + COD, koi photo nahi) ───────────────
delivery.set_expected_cod("R25_001", 599)
delivery.record_delivery("R25_001", by=DP1, customer_name="Cust One",
                          cod_amount=599, photos_list=[], note="DP marked")
ops.set_status("R25_001", status="delivered", outcome="delivered", by=DP1,
               name="DP One")

ops.set_status("R25_002", status="called", by=DP1, name="DP One")

section("1) ops.reopen_fresh - delivered lead -> fresh")
sm0 = ops.status_map()
ok("setup: R25_001 delivered hai",
   (sm0.get("R25_001") or {}).get("status") == "delivered",
   sm0.get("R25_001"))
ok("setup: R25_001 POD record delivered hai",
   (delivery.get("R25_001") or {}).get("status") == "delivered",
   delivery.get("R25_001"))

r = ops.reopen_fresh("R25_001", by=DP1, name="DP One",
                     note="change to fresh - galti se delivered")
ok("reopen_fresh ok", bool(r.get("ok")), r)
ok("reopen_fresh: lead status blank (fresh)",
   "R25_001" not in ops.status_map(), ops.status_map().get("R25_001"))
ok("reopen_fresh: POD reopened",
   (delivery.get("R25_001") or {}).get("status") == "reopened",
   delivery.get("R25_001"))
ok("reopen_fresh: COD settlement se hata",
   (delivery.get("R25_001") or {}).get("cod_amount") is None,
   (delivery.get("R25_001") or {}).get("cod_amount"))
ok("reopen_fresh: COD amount audit me bacha",
   (delivery.get("R25_001") or {}).get("cod_amount_before_reopen") == 599,
   (delivery.get("R25_001") or {}).get("cod_amount_before_reopen"))
ok("reopen_fresh: photos/history delete nahi hue",
   isinstance((delivery.get("R25_001") or {}).get("history"), list)
   and len((delivery.get("R25_001") or {}).get("history") or []) >= 2,
   (delivery.get("R25_001") or {}).get("history"))

section("2) history + audit trail")
h = ops.status_history("R25_001")
ok("history me reopen event", bool(h) and h[0].get("action") == "status_reopen",
   h[0] if h else None)
ok("history: from_status = delivered",
   bool(h) and h[0].get("from_status") == "delivered",
   h[0] if h else None)
tc = ops.team_changes(limit=100)
_ok = [x for x in tc if x.get("kind") == "status_reopen"
       and x.get("tracking_id") == "R25_001"]
ok("team changes me reopen entry", bool(_ok), [x.get("kind") for x in tc][:8])
ok("team changes: role dp (admin nahi)", bool(_ok) and _ok[0].get("role") == "dp",
   _ok[0] if _ok else None)

section("3) non-terminal lead reopen BLOCKED")
r2 = ops.reopen_fresh("R25_002", by=DP1, name="DP One")
ok("non-terminal reopen blocked", not r2.get("ok"), r2)
ok("non-terminal: status nahi badla",
   (ops.status_map().get("R25_002") or {}).get("status") == "called",
   ops.status_map().get("R25_002"))

section("4) COD settlement me se hat gaya")
st = delivery.settlement(dp=DP1)
_row = [x for x in (st.get("rows") or []) if x.get("tracking_id") == "R25_001"]
ok("settlement: R25_001 record hai (audit)", bool(_row), st.get("total"))
ok("settlement: collected COD 0 (599 nahi)",
   float(st.get("cod_collected") or 0) == 0.0, st.get("cod_collected"))
ok("settlement: expected COD abhi bhi hai (short bana)",
   float(st.get("cod_expected") or 0) == 599.0, st.get("cod_expected"))
su = delivery.summary()
ok("summary: delivered count me nahi hai", int(su.get("delivered") or 0) == 0,
   su.get("delivered"))

section("5) admin force-blank par bhi POD reopen")
delivery.record_delivery("R25_003", by=DP1, customer_name="Cust Three",
                          cod_amount=799)
ops.set_status("R25_003", status="delivered", outcome="delivered", by=DP1)
rb = ops.clear_status_bulk(["R25_003"], by="admin1", note="force blank",
                            admin=True, force=True)
ok("force blank: updated", int(rb.get("updated") or 0) == 1, rb.get("updated"))
ok("force blank: POD reopened",
   (delivery.get("R25_003") or {}).get("status") == "reopened",
   delivery.get("R25_003"))
ok("force blank: status hat gaya", "R25_003" not in ops.status_map(),
   ops.status_map().get("R25_003"))

section("6) ROUTE /api/app/reopen (DP)")
client = APPMOD.app.test_client()
tok = ops.issue_token(DP1)
tok2 = ops.issue_token(DP2)

# dobara delivered mark karte hain (app flow)
delivery.record_delivery("R25_002", by=DP1, customer_name="Cust Two",
                          cod_amount=555)
ops.set_status("R25_002", status="delivered", outcome="delivered", by=DP1)

r = client.post("/api/app/reopen", json={"tracking_id": "R25_002",
                                         "note": "galti se delivered"},
                headers={"Authorization": "Bearer " + tok})
j = r.get_json() or {}
ok("route: reopen ok", bool(j.get("ok")), j)
ok("route: status blank", j.get("status") == "blank", j.get("status"))
ok("route: POD reopened flag", bool(j.get("pod_reopened")), j)
ok("route: lead ab fresh",
   "R25_002" not in ops.status_map(), ops.status_map().get("R25_002"))

# doosre DP ka order reopen nahi kar sakta
r = client.post("/api/app/reopen", json={"tracking_id": "R25_002"},
                headers={"Authorization": "Bearer " + tok2})
ok("route: doosre DP ko 403",
   r.status_code == 403, r.status_code)
ok("route: doosre DP ka attempt fail (status intact)",
   (ops.status_map().get("R25_002") or {}).get("status") in (None, "", "delivered"),
   ops.status_map().get("R25_002"))

# auth ke bina
r = client.post("/api/app/reopen", json={"tracking_id": "R25_002"})
ok("route: bina token 401/403", r.status_code in (401, 403), r.status_code)

section("7) EXCLUDED (TMS delivered) shipment reopen BLOCKED")
ok("setup: TMS delivered shipment excluded hai",
   store.is_shipment_excluded("R25_TMSDEL"), "not excluded")
ops.set_status("R25_TMSDEL", status="delivered", outcome="delivered", by=DP1)
r = client.post("/api/app/reopen", json={"tracking_id": "R25_TMSDEL"},
                headers={"Authorization": "Bearer " + tok})
ok("route: excluded shipment reopen blocked",
   r.status_code in (403, 409), (r.status_code, (r.get_json() or {}).get("error")))
ok("route: blocked error me 'exclud' word",
   "exclud" in str((r.get_json() or {}).get("error") or "").lower(),
   (r.get_json() or {}).get("error"))
ok("route: excluded ka status nahi badla",
   (ops.status_map().get("R25_TMSDEL") or {}).get("status") == "delivered",
   ops.status_map().get("R25_TMSDEL"))

section("8) count contract (web == app) reopen ke baad")
a = leads.assignments()
sm = ops.status_map()
active = dpcount.active_count(DP1, assignments=a, status_map=sm)
ok("active count = 3 (R25_001/002/003 fresh, TMS-del excluded)",
   active == 3, active)
r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
ab = r.get_json() or {}
ok("app: total == canonical active count",
   int(ab.get("total") or 0) == active, (ab.get("total"), active))
ok("app: assigned_total == canonical active count",
   int(ab.get("assigned_total") or 0) == active,
   (ab.get("assigned_total"), active))
r = client.get("/api/dp/orders?dp=" + DP1)
b = r.get_json() or {}
ok("web popup: bina admin login 401 (fail closed)", r.status_code == 401,
   r.status_code)
# admin login ke baad wahi popup (web)
_r = client.post("/api/login", json={"uid": "round25test",
                                     "pwd": "round25test123"})
ok("admin login ok", _r.status_code in (200, 302), _r.status_code)
r = client.get("/api/dp/orders?dp=" + DP1)
b = r.get_json() or {}
_st = b.get("stats") or {}
ok("web popup (admin): assigned_active == app total",
   int(_st.get("assigned_active") or 0) == int(ab.get("total") or 0),
   (_st.get("assigned_active"), ab.get("total"), r.status_code))

section("9) ROUTE /api/app/leads?scope=delivered (closed orders list)")
ops.set_status("R25_TMSDEL", status="delivered", outcome="delivered", by=DP1)
r = client.get("/api/app/leads?scope=delivered&limit=100",
               headers={"Authorization": "Bearer " + tok})
cb = r.get_json() or {}
_ids = [x.get("tracking_id") for x in (cb.get("rows") or [])]
ok("closed list: TMS-delivered excluded nahi hai",
   "R25_TMSDEL" not in _ids, _ids)
ok("closed list: empty hai (sab fresh ho gaye)", len(_ids) == 0, _ids)
# ab ek delivered order banate hain
ops.set_status("R25_001", status="delivered", outcome="delivered", by=DP1)
r = client.get("/api/app/leads?scope=delivered&limit=100",
               headers={"Authorization": "Bearer " + tok})
cb = r.get_json() or {}
_ids = [x.get("tracking_id") for x in (cb.get("rows") or [])]
ok("closed list: delivered order dikha", "R25_001" in _ids, _ids)
_row = [x for x in (cb.get("rows") or []) if x.get("tracking_id") == "R25_001"]
ok("closed list: lead_status delivered",
   bool(_row) and (_row[0].get("lead_status") == "delivered"),
   _row[0].get("lead_status") if _row else None)
r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
ab = r.get_json() or {}
ok("active list: delivered order active list me NAHI hai",
   "R25_001" not in [x.get("tracking_id") for x in (ab.get("rows") or [])],
   [x.get("tracking_id") for x in (ab.get("rows") or [])][:8])

section("10) cleanup")
shutil.rmtree(TMP, ignore_errors=True)

print("\n" + "=" * 76)
print("ROUND 25 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
sys.exit(1 if FAIL else 0)
