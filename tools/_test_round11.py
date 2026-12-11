"""OFFLINE TEST - ROUND 11 (10-Dec) user requests.

1) WEB par delivery boy ke ASSIGNED orders ki list (count DP app se SAME).
   - /api/dp/orders (summary)  -> rows + active_count + active_total
   - /api/dp/orders?dp=<mob>    -> q search + active=1 filter + app_count
2) LABEL PRINT with MULTI-SELECT (checkbox se selected ids) -
   /api/labels/pdf?ids=... aur /api/labels/zip?ids=... (dp ke bina bhi).
3) "Create bridge numbers" - per DP (/api/bridge/bulk) + ONE CLICK for ALL
   delivery boys (/api/bridge/all-dps preview - koi network nahi).
4) "Remove call" - call history delete + optional unassign.
5) UI markers (dashboard card, ALL-bridge button, checkbox column).

Offline: temp data dir, koi network / sheet / Chrome / real bridge nahi.
"""
import io
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round11_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round11test"
os.environ["EKART_ADMIN_PASS"] = "round11test123"
os.environ["EKART_RELAY_SECRET"] = "round11-test-secret"

# fake mobiles (scan-safe - real PII nahi)
DP_MOB = "5000000011"
DP2_MOB = "5000000022"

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
print("ROUND 11 - web DP orders + bridge + labels multi-select (offline)")
print("=" * 76)

from core import leads, ops, sq, store  # noqa: E402

# ── roster (2 DPs) ────────────────────────────────────────────────────────
ops.create_app_user("Ashu Verma", DP_MOB, "pass1234", role="both")
ops.create_app_user("Second DP", DP2_MOB, "pass1234", role="dp")
# roster (private/team.json) - bridge numbers roster ke DPs ke liye ban'te hain
leads.save_team([
    {"mobile": DP_MOB, "name": "Ashu Verma", "role": "both", "active": True},
    {"mobile": DP2_MOB, "name": "Second DP", "role": "dp", "active": True},
])

# ── shipments ─────────────────────────────────────────────────────────────
sq.upsert_shipments([
    {"shipment_id": "R11_ORD_001", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110059", "total_price": 500,
     "item_names": "Widget A"},
    {"shipment_id": "R11_ORD_002", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110059", "total_price": 700,
     "item_names": "Widget B"},
    {"shipment_id": "R11_ORD_003", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110059", "total_price": 900,
     "item_names": "Widget C"},
    {"shipment_id": "R11_ORD_004", "status": "Undelivered",
     "delivery_hub": "H2", "current_hub": "H2", "row_json": "{}",
     "delivery_pincode": "110078", "total_price": 1100,
     "item_names": "Other widget"},
])
store.load()

leads.save_assignments({
    "R11_ORD_001": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
    "R11_ORD_002": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
    "R11_ORD_003": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
    "R11_ORD_004": {"dp": DP2_MOB, "tc": "", "at": "now", "by": "test"},
})

import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

r = client.post("/api/login", json={"uid": "round11test",
                                    "pwd": "round11test123"})
ok("admin login 200", r.status_code == 200, r.status_code)

# ═══════════════════════════════════════════ 1) DP orders list
print("\n=== 1) WEB: delivery boy ke assigned orders ===")

r = client.get("/api/dp/orders")
b = r.get_json() or {}
ok("/api/dp/orders (summary) 200", r.status_code == 200, r.status_code)
rows = b.get("rows") or []
by_mob = {x.get("mobile"): x for x in rows}
ok("summary me DP hai", DP_MOB in by_mob, sorted(by_mob))
d1 = by_mob.get(DP_MOB) or {}
ok("assigned count = 3", d1.get("assigned") == 3, d1.get("assigned"))
ok("active_count field hai", "active_count" in d1, sorted(d1))
ok("active_count = assigned (lead status delivered nahi hai)",
   d1.get("active_count") == 3, d1.get("active_count"))
ok("roster 'active' flag bool hai", isinstance(d1.get("active"), bool),
   d1.get("active"))
ok("active_total = sum(active_count)", b.get("active_total") == 4,
   b.get("active_total"))
ok("labels count field", "labels" in d1, sorted(d1))

# per-DP
r = client.get("/api/dp/orders?dp=" + DP_MOB)
b = r.get_json() or {}
st = b.get("stats") or {}
ok("/api/dp/orders?dp= 200", r.status_code == 200, r.status_code)
ok("per-DP total = 3", b.get("total") == 3, b.get("total"))
ok("stats.assigned_total = 3", st.get("assigned_total") == 3,
   st.get("assigned_total"))
ok("stats.app_count field hai", "app_count" in st, sorted(st))
ok("3 rows mile", len(b.get("rows") or []) == 3, len(b.get("rows") or []))
ok("rows me shipment_id hai", "shipment_id" in (b.get("rows") or [{}])[0],
   sorted((b.get("rows") or [{}])[0]))

# ── app_count EXACTLY DP app ke count ke barabar ─────────────────────────
tok = ops.issue_token(DP_MOB)
r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
ab = r.get_json() or {}
app_total = ab.get("total")
r = client.get("/api/dp/orders?dp=" + DP_MOB)
b = r.get_json() or {}
st = b.get("stats") or {}
ok("WEB app_count == DP APP total",
   st.get("app_count") == app_total,
   (st.get("app_count"), app_total))

# ── lead-status delivered hua -> app se hat gaya, web count bhi same ─────
ops.set_status("R11_ORD_001", status="delivered", by="test")
r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
ab = r.get_json() or {}
r = client.get("/api/dp/orders?dp=" + DP_MOB)
b = r.get_json() or {}
st = b.get("stats") or {}
ok("delivered order app se hat gaya", ab.get("total") == 2, ab.get("total"))
ok("WEB app_count bhi 2 hua", st.get("app_count") == 2, st.get("app_count"))
ok("WEB assigned_total still 3 (assignment bachi hai)",
   st.get("assigned_total") == 3, st.get("assigned_total"))
ops.set_status("R11_ORD_001", status="pending", by="test")

# ── search + active filter ───────────────────────────────────────────────
r = client.get("/api/dp/orders?dp=%s&q=ORD_002" % DP_MOB)
b = r.get_json() or {}
ok("q search filter", len(b.get("rows") or []) == 1 and
   (b.get("rows") or [{}])[0].get("shipment_id") == "R11_ORD_002",
   [x.get("shipment_id") for x in (b.get("rows") or [])])
r = client.get("/api/dp/orders?dp=%s&q=widget" % DP_MOB)
b = r.get_json() or {}
ok("q item search works", len(b.get("rows") or []) == 3,
   len(b.get("rows") or []))

ops.set_status("R11_ORD_002", status="cancelled", by="test")
r = client.get("/api/dp/orders?dp=%s&active=1" % DP_MOB)
b = r.get_json() or {}
ids = [x.get("shipment_id") for x in (b.get("rows") or [])]
ok("active=1 cancelled hatata hai", "R11_ORD_002" not in ids, ids)
r = client.get("/api/dp/orders?dp=%s" % DP_MOB)
b = r.get_json() or {}
ids = [x.get("shipment_id") for x in (b.get("rows") or [])]
ok("without active filter cancelled dikhta hai", "R11_ORD_002" in ids, ids)
ops.set_status("R11_ORD_002", status="pending", by="test")

# ═══════════════════════════════════════════ 2) labels multi-select
print("\n=== 2) LABEL PRINT - checkbox multi-select ===")

r = client.get("/api/labels/pdf?ids=R11_ORD_001,R11_ORD_002")
ok("/api/labels/pdf?ids= 200 (dp ke bina)", r.status_code == 200,
   (r.status_code, (r.get_data() or b"")[:120]))
ok("PDF content-type", "application/pdf" in (r.headers.get("Content-Type")
                                             or ""),
   r.headers.get("Content-Type"))
ok("PDF non-empty", len(r.get_data() or b"") > 500, len(r.get_data() or b""))

r = client.get("/api/labels/zip?ids=R11_ORD_001,R11_ORD_002")
ok("/api/labels/zip?ids= 200 (dp ke bina)", r.status_code == 200,
   (r.status_code, (r.get_data() or b"")[:120]))
ok("ZIP magic bytes", (r.get_data() or b"")[:2] == b"PK",
   (r.get_data() or b"")[:8])

r = client.get("/api/labels/pdf?dp=" + DP_MOB)
ok("/api/labels/pdf?dp= phir bhi chalta hai", r.status_code == 200,
   r.status_code)

# ── sirf ek selected id -> PDF me sirf wahi ───────────────────────────────
r = client.get("/api/labels/pdf?ids=R11_ORD_004")
ok("single selected id -> PDF 200", r.status_code == 200, r.status_code)

# ═══════════════════════════════════════════ 3) bridge numbers
print("\n=== 3) BRIDGE NUMBERS (per DP + ALL one-click) ===")

r = client.get("/api/bridge/bulk?dp=%s&scope=assigned" % DP_MOB)
b = r.get_json() or {}
ok("/api/bridge/bulk preview 200", r.status_code == 200, r.status_code)
ok("preview matched = assigned orders", b.get("matched") == 3, b.get("matched"))
ok("preview me ids nahi (preview safe)", "ids" not in b, sorted(b))

r = client.get("/api/bridge/all-dps")
b = r.get_json() or {}
ok("/api/bridge/all-dps preview 200", r.status_code == 200, r.status_code)
ok("all-dps preview flag", b.get("preview") is True, b.get("preview"))
ok("all-dps me 2 DPs", b.get("dps") == 2, b.get("dps"))
arows = {x.get("mobile"): x for x in (b.get("rows") or [])}
ok("all-dps me DP1 row", DP_MOB in arows, sorted(arows))
ok("all-dps me DP2 row", DP2_MOB in arows, sorted(arows))
ok("all-dps total_need >= 0", (b.get("total_need") or 0) >= 0,
   b.get("total_need"))
ok("preview se koi bridge nahi bana (ids field nahi)",
   all("ids" not in x for x in (b.get("rows") or [])), b.get("rows"))

# ═══════════════════════════════════════════ 4) remove call
print("\n=== 4) REMOVE CALL (+ optional unassign) ===")

ops.log_call("R11_ORD_001", by=DP_MOB, name="Ashu Verma",
             feedback="not reachable")
ops.log_call("R11_ORD_001", by=DP_MOB, name="Ashu Verma", feedback="retry")
ok("2 call log entries", ops.call_count("R11_ORD_001") == 2,
   ops.call_count("R11_ORD_001"))

r = client.post("/api/dp/remove-call",
                json={"tracking_id": "R11_ORD_001", "clear_calls": True})
b = r.get_json() or {}
ok("remove-call 200", r.status_code == 200, r.status_code)
ok("calls_removed = 2", b.get("calls_removed") == 2, b.get("calls_removed"))
ok("call log khaali", ops.call_count("R11_ORD_001") == 0,
   ops.call_count("R11_ORD_001"))
ok("assignment BACHI hai (default)", "R11_ORD_001" in (leads.assignments()
   or {}), sorted(leads.assignments() or {}))
ok("unassigned flag false", b.get("unassigned") is False, b.get("unassigned"))

r = client.post("/api/dp/remove-call",
                json={"tracking_id": "R11_ORD_001", "clear_calls": False,
                      "clear_assignment": True})
b = r.get_json() or {}
ok("unassign hua", b.get("removed") == 1, b.get("removed"))
ok("assignment hat gayi", "R11_ORD_001" not in (leads.assignments() or {}),
   sorted(leads.assignments() or {}))
ok("unassigned flag true", b.get("unassigned") is True, b.get("unassigned"))

# ops.remove_calls direct
ops.log_call("R11_ORD_002", by=DP_MOB, name="Ashu Verma", feedback="x")
n = ops.remove_calls(["R11_ORD_002"])
ok("ops.remove_calls 1 delete", n == 1, n)
ok("ops.remove_calls idempotent", ops.remove_calls(["R11_ORD_002"]) == 0)
ok("ops.remove_calls empty list", ops.remove_calls([]) == 0)

# ═══════════════════════════════════════════ 5) UI markers
print("\n=== 5) UI markers ===")

html = io.open(os.path.join(APP, "templates", "index.html"),
               encoding="utf-8").read()
js = io.open(os.path.join(APP, "static", "js", "app.js"),
             encoding="utf-8").read()

for marker, name in (
        ('id="dashDpTbl"', "dashboard DP table"),
        ('id="dashAllBridgeBtn"', "dashboard ALL-bridge button"),
        ('id="lblAllBridgeBtn"', "labels ALL-bridge button"),
        ('Delivery boys & their assigned orders', "dashboard card title"),
        ('class="num">All assigned</th>', "labels 'All assigned' column")):
    ok("HTML: %s" % name, marker in html, marker[:40])

for marker, name in (
        ("async function loadDashDp()", "dashboard loader"),
        ("async function brRunAllDps(", "ALL bridge runner"),
        ("async function bridgeOneDp(", "per-DP bridge"),
        ("async function dpRemoveCall(", "remove call helper"),
        ("class=\"dpChk\"", "checkbox column"),
        ("id=\"dpOrdPrintSel\"", "print selected labels button"),
        ("id=\"dpOrdBridge\"", "create bridge button (popup)"),
        ("data-dpRemoveCall=", "per-row remove call"),
        ("data-dpUnassign=", "per-row unassign")):
    ok("JS: %s" % name, marker in js, marker[:40])

# ═══════════════════════════════════════════ summary
print("\n" + "=" * 76)
print("ROUND 11 RESULT : PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
