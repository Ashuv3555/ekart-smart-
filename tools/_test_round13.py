"""OFFLINE TEST - ROUND 13 (10-Dec).

1) core/ourareas - OUR AREAS (pincode + item keyword areas), EQUAL
   telecaller distribution, apply -> assignments.
2) /api/our-areas* routes (list / save / delete / apply / preview).
3) /api/calls/recent - live call log (kaun, kaunsa number, kab).
4) ITEM SEARCH - strict keyword + exact phrase + same-name AUTO COUNT
   + ascending / descending sort.
5) SHIPMENTS list - ITEM NAME column (backend row field + sort).
6) _lead_row bridge priority - per-ORDER bridge pehle (sirf EK
   number+PIN dikhe).
7) UI markers (OUR AREAS view REMOVED, call log card, item column).

Offline: temp data dir, fake sheet (no network), koi real sheet write nahi.
"""
import io
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round13_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round13test"
os.environ["EKART_ADMIN_PASS"] = "round13test123"
os.environ["EKART_RELAY_SECRET"] = "round13-test-secret"

TC1 = "5000000011"
TC2 = "5000000022"
DP1 = "5000000033"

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
print("ROUND 13 - OUR AREAS + call log + item search + item column")
print("=" * 76)

from core import (advance, ingest, itemfilter, leads, ops, ourareas,  # noqa: E402
                  sq, store)

# ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF pincode
#    map se + stock gate se hoti hai (round-robin fallback BAND). Is liye
#    test me pincode map + fake product list lagate hain.
from core import products as _prod13, stockgate as _sg13         # noqa: E402

_real_prod13 = _prod13.products
_prod13.products = lambda max_age=None: [
    {"keyword": "diabetic patches", "key": "diabetic patches",
     "category": "medical", "available": True, "qty": 5, "note": ""},
    {"keyword": "face wash", "key": "face wash", "category": "misc",
     "available": True, "qty": 5, "note": ""},
]
_sg13._IDX_CACHE["at"] = 0.0
_sg13._IDX_CACHE["items"] = None
_sg13._IDX_CACHE["idx"] = None
leads.pincode_map = lambda max_wait=0: {
    "110059": {"user": "DP One", "mobile": DP1}}

ops.create_app_user("TC One", TC1, "pass1234", role="tc")
ops.create_app_user("TC Two", TC2, "pass1234", role="tc")
ops.create_app_user("DP One", DP1, "pass1234", role="dp")
leads.save_team([
    {"mobile": TC1, "name": "TC One", "role": "tc", "active": True},
    {"mobile": TC2, "name": "TC Two", "role": "tc", "active": True},
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
])

sq.upsert_shipments_and_items(
    [
        {"shipment_id": "R13_001", "status": "Undelivered", "delivery_hub": "H1",
         "current_hub": "H1", "delivery_pincode": "110059", "total_price": 500,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R13_002", "status": "Undelivered", "delivery_hub": "H1",
         "current_hub": "H1", "delivery_pincode": "110059", "total_price": 600,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R13_003", "status": "Undelivered", "delivery_hub": "H1",
         "current_hub": "H1", "delivery_pincode": "110059", "total_price": 700,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R13_004", "status": "Undelivered", "delivery_hub": "H2",
         "current_hub": "H2", "delivery_pincode": "110078", "total_price": 800,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R13_005", "status": "Undelivered", "delivery_hub": "H2",
         "current_hub": "H2", "delivery_pincode": "110078", "total_price": 900,
         "status_group": "UNDELIVERED"},
    ],
    [
        {"shipment_id": "R13_001", "item_id": "i1", "order_id": "o1",
         "item_type": "General", "item_description": "Diabetic Patches",
         "total_price": 500, "delivery_hub": "H1"},
        {"shipment_id": "R13_002", "item_id": "i2", "order_id": "o2",
         "item_type": "General", "item_description": "Diabetic Patches 30 pcs",
         "total_price": 600, "delivery_hub": "H1"},
        {"shipment_id": "R13_003", "item_id": "i3", "order_id": "o3",
         "item_type": "General", "item_description": "Sugar Test Strips",
         "total_price": 700, "delivery_hub": "H1"},
        {"shipment_id": "R13_004", "item_id": "i4", "order_id": "o4",
         "item_type": "General", "item_description": "Diabetic Patches",
         "total_price": 800, "delivery_hub": "H2"},
        {"shipment_id": "R13_005", "item_id": "i5", "order_id": "o5",
         "item_type": "General", "item_description": "Face Wash",
         "total_price": 900, "delivery_hub": "H2"},
    ])
store.load(force=True)

# ═══════════════════════════════════════════════════ 1) ourareas core
print("\n=== 1) core/ourareas - areas + EQUAL distribution ===")

r = ourareas.save_area("Dwarka", pincodes="110059, 110045\n110046",
                        keywords="Diabetic Patches")
ok("area save ok", r.get("ok") is True, r)
a = (r.get("area") or {})
ok("pincodes normalized (6-digit, unique)", a.get("pincode_count") == 3, a)
ok("keyword normalized (lowercase)", a.get("keywords") == ["diabetic patches"], a)
ok("area active by default", a.get("active") is True, a)

r = ourareas.save_area("Empty Area", pincodes="999999")
ok("2nd area save", r.get("ok") is True, r)
ok("areas list = 2", len(ourareas.areas()) == 2, ourareas.areas())
ok("pincode_set", ourareas.pincode_set() == {"110059", "110045", "110046",
                                             "999999"},
   ourareas.pincode_set())

m = ourareas.matching_shipments(area_names=["Dwarka"])
ids = sorted(x["shipment_id"] for x in m)
ok("match = pincode + item keyword", ids == ["R13_001", "R13_002"], ids)
ok("match row me item name", any(x.get("item") == "Diabetic Patches"
                                 for x in m), m)

# preview (dry run) - assignment change nahi hona chahiye
before = leads.assignments()
r = ourareas.apply(area_names=["Dwarka"], dry_run=True)
ok("dry-run ok", r.get("ok") is True, r)
ok("dry-run assigned count", r.get("assigned") == 2, r)
ok("dry-run ne assignment nahi badli", leads.assignments() == before, "changed")

# real apply - 2 TC me EQUAL
r = ourareas.apply(area_names=["Dwarka"], assign_dp=True)
ok("apply ok", r.get("ok") is True, r)
ok("apply assigned = 2", r.get("assigned") == 2, r)
a = leads.assignments()
tcs = sorted(a[x]["tc"] for x in ("R13_001", "R13_002") if x in a)
ok("2 different telecallers (equal)", tcs == sorted([TC1, TC2]), tcs)
ok("DP assign hua (pincode match + stock available)",
   all(a[x].get("dp") for x in ("R13_001", "R13_002")),
   a)
ok("area tag assignment me", a["R13_001"].get("area") == "Dwarka",
   a.get("R13_001"))

# DEFAULT = DP assign OFF (TC confirm par DP jata hai - user rule)
leads.save_assignments({})
r = ourareas.apply(area_names=["Dwarka"])
a = leads.assignments()
ok("default apply: DP assign NAHI hua",
   all(not a[x].get("dp") for x in ("R13_001", "R13_002")), a)
ok("default apply: TC assign hua",
   all(a[x].get("tc") for x in ("R13_001", "R13_002")), a)
r = ourareas.apply(area_names=["Dwarka"], assign_dp=True)
a = leads.assignments()
ok("assign_dp=True se DP assign hua (pincode + stock)",
   all(a[x].get("dp") for x in ("R13_001", "R13_002")), a)

# ⚠️ (12-Dec round-23) STRICT: pincode map me DP nahi -> KOI DP nahi
#    (round-robin fallback BAND). + stock nahi -> KOI DP nahi.
leads.pincode_map = lambda max_wait=0: {}
leads.save_assignments({})
r = ourareas.apply(area_names=["Dwarka"], assign_dp=True)
a = leads.assignments()
ok("strict: pincode map me DP nahi -> koi DP assign nahi",
   all(not a[x].get("dp") for x in ("R13_001", "R13_002")), a)
ok("strict: telecaller assignment phir bhi hui",
   all(a[x].get("tc") for x in ("R13_001", "R13_002")), a)
leads.pincode_map = lambda max_wait=0: {
    "110059": {"user": "DP One", "mobile": DP1}}
_prod13.products = lambda max_age=None: [
    {"keyword": "diabetic patches", "key": "diabetic patches",
     "category": "medical", "available": False, "qty": 0, "note": ""},
]
_sg13._IDX_CACHE["at"] = 0.0
_sg13._IDX_CACHE["items"] = None
_sg13._IDX_CACHE["idx"] = None
leads.save_assignments({})
r = ourareas.apply(area_names=["Dwarka"], assign_dp=True)
a = leads.assignments()
ok("strict: product stock me nahi -> koi DP assign nahi",
   all(not a[x].get("dp") for x in ("R13_001", "R13_002")), a)
_prod13.products = _real_prod13
_sg13._IDX_CACHE["at"] = 0.0
_sg13._IDX_CACHE["items"] = None
_sg13._IDX_CACHE["idx"] = None

# 3rd order (item match nahi) assign nahi hona chahiye
ok("non-matching order assign nahi hua", "R13_003" not in a, a.get("R13_003"))

# delete
r = ourareas.delete_area("Empty Area")
ok("delete ok", r.get("ok") is True and r.get("existed") is True, r)
ok("delete ke baad 1 area", len(ourareas.areas()) == 1, ourareas.areas())

# no telecaller -> clean error
leads.save_team([{"mobile": DP1, "name": "DP One", "role": "dp",
                  "active": True}])
r = ourareas.apply()
ok("no TC -> clean error", r.get("ok") is False and "telecaller" in
   (r.get("error") or "").lower(), r)
leads.save_team([
    {"mobile": TC1, "name": "TC One", "role": "tc", "active": True},
    {"mobile": TC2, "name": "TC Two", "role": "tc", "active": True},
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
])

# ═══════════════════════════════════════════════════ 2) routes
print("\n=== 2) /api/our-areas routes ===")

import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()
r = client.post("/api/login", json={"uid": "round13test",
                                    "pwd": "round13test123"})
ok("admin login 200", r.status_code == 200, r.status_code)

r = client.get("/api/our-areas")
b = r.get_json() or {}
ok("GET /api/our-areas 200", r.status_code == 200, r.status_code)
areas = b.get("areas") or {}
ok("areas payload", (areas.get("count") or 0) >= 1, areas.get("count"))
ok("telecaller roster", len(areas.get("telecallers") or []) == 2,
   areas.get("telecallers"))
ok("matched orders count", (areas.get("matched_orders") or 0) == 2,
   areas.get("matched_orders"))

r = client.post("/api/our-areas/save",
                json={"name": "Test Area", "pincodes": "110078",
                      "keywords": "Diabetic Patches"})
ok("POST save 200", r.status_code == 200, r.status_code)
ok("save returned area", (r.get_json() or {}).get("ok") is True, r.get_json())
r = client.post("/api/our-areas/save", json={"name": ""})
ok("save without name -> 400", r.status_code == 400, r.status_code)
r = client.post("/api/our-areas/apply", json={"areas": ["Test Area"],
                                              "dry_run": True})
b = r.get_json() or {}
ok("POST apply 200", r.status_code == 200, r.status_code)
ok("apply dry-run matched", b.get("matched") == 1, b)
r = client.post("/api/our-areas/delete", json={"name": "Test Area"})
ok("POST delete 200", r.status_code == 200, r.status_code)

# ═══════════════════════════════════════════════════ 3) call log
print("\n=== 3) /api/calls/recent - live call log ===")
ops.log_call("R13_001", by=TC1, name="TC One",
             customer_mobile="5000000099", landmark="Near Temple",
             feedback="will call back", outcome="confirmed")
r = client.get("/api/calls/recent?limit=10")
b = r.get_json() or {}
ok("200", r.status_code == 200, r.status_code)
rows = b.get("rows") or []
ok("1 call row", len(rows) == 1, len(rows))
c = rows[0] if rows else {}
ok("tracking id", c.get("tracking_id") == "R13_001", c)
ok("who (name + mobile)", c.get("name") == "TC One" and c.get("by") == TC1, c)
ok("number called", c.get("customer_mobile") == "5000000099", c)
ok("landmark", c.get("landmark") == "Near Temple", c)
ok("when", bool(c.get("at")), c)
ok("feedback", c.get("feedback") == "will call back", c)
ok("per_user summary list", isinstance(b.get("per_user"), list),
   type(b.get("per_user")))

# ═══════════════════════════════════════════════════ 4) item search
print("\n=== 4) ITEM SEARCH - strict keyword + phrase + count + sort ===")

rows = APPMOD._item_rows({"kw": "", "q": ""})
keys = [x["title"] for x in rows]
ok("item groups mili", len(rows) >= 2, len(rows))
patch = [x for x in rows if x["title"].lower().startswith("diabetic")]
ok("diabetic group exist", len(patch) == 1, keys)

# strict keyword - "Diabetic Patches"
r = client.get("/api/item-list?kw=Diabetic%20Patches&per_page=50")
b = r.get_json() or {}
items = b.get("items") or b.get("rows") or []
ok("kw='Diabetic Patches' -> 1 group", len(items) == 1, len(items))
ok("same-name auto count", (items[0].get("same_name_count") or 0) == 2,
   items[0].get("same_name_count"))
ok("same name value", items[0].get("same_name") == "Diabetic Patches",
   items[0].get("same_name"))

# non-matching keyword -> 0
r = client.get("/api/item-list?kw=zzzznotthere")
b = r.get_json() or {}
ok("non-matching kw -> 0", len(b.get("items") or b.get("rows") or []) == 0,
   b.get("items"))

# multi-keyword AND
r = client.get("/api/item-list?kw=diabetic,strips")
b = r.get_json() or {}
ok("kw AND ('diabetic,strips') -> 0 (same item nahi)", len(
    b.get("items") or b.get("rows") or []) == 0,
    b.get("items"))

# exact phrase
r = client.get("/api/item-list?phrase=Diabetic%20Patches")
b = r.get_json() or {}
ph = b.get("items") or b.get("rows") or []
ok("phrase match -> 1 group", len(ph) == 1, len(ph))
r = client.get("/api/item-list?phrase=Diabetic")
b = r.get_json() or {}
ok("phrase partial -> same group", len(b.get("items") or b.get("rows") or []) == 1,
   b.get("items"))
r = client.get("/api/item-list?phrase=NoSuchItemXyz")
b = r.get_json() or {}
ok("phrase no match -> 0", len(b.get("items") or b.get("rows") or []) == 0,
   b.get("items"))

# sort asc / desc (count)
r = client.get("/api/item-list?sort=count_asc")
b = r.get_json() or {}
asc = [x.get("count") for x in (b.get("items") or b.get("rows") or [])]
ok("sort count_asc", asc == sorted(asc), asc)
r = client.get("/api/item-list?sort=count_desc")
b = r.get_json() or {}
desc = [x.get("count") for x in (b.get("items") or b.get("rows") or [])]
ok("sort count_desc", desc == sorted(desc, reverse=True), desc)
r = client.get("/api/item-list?sort=title_asc")
b = r.get_json() or {}
tt = [str(x.get("title") or "").lower()
      for x in (b.get("items") or b.get("rows") or [])]
ok("sort title_asc", tt == sorted(tt), tt)
r = client.get("/api/item-list?sort=title_desc")
b = r.get_json() or {}
tt = [str(x.get("title") or "").lower()
      for x in (b.get("items") or b.get("rows") or [])]
ok("sort title_desc", tt == sorted(tt, reverse=True), tt)

# ═══════════════════════════════════════════════════ 5) ITEM NAME column
print("\n=== 5) SHIPMENTS list - ITEM NAME column ===")

r = client.get("/api/shipments?per_page=50")
b = r.get_json() or {}
srows = b.get("rows") or []
ok("shipments rows", len(srows) >= 5, len(srows))
s1 = [x for x in srows if x["shipment_id"] == "R13_001"]
ok("R13_001 present", len(s1) == 1, [x["shipment_id"] for x in srows])
ok("item_names field", (s1[0].get("item_names") == "Diabetic Patches")
   if s1 else False, s1[0].get("item_names") if s1 else None)
r = client.get("/api/shipments?sort=item_names&order=asc&per_page=50")
b = r.get_json() or {}
nm = [(x.get("item_names") or "") for x in (b.get("rows") or [])]
ok("sort by item name asc", nm == sorted(nm), nm)

# ═══════════════════════════════════════════════════ 6) bridge priority
print("\n=== 6) _lead_row - single number+PIN (per-order bridge first) ===")

ingest.merge_bridge({"R13_001": {"bridge": "08069617777", "pin": "101"}},
                    store.DATA_DIR)
advance.set_bridges("dp", DP1, {"R13_001": {"bridge": "09999999999",
                                             "pin": "999"}})
row = APPMOD._lead_row("R13_001")
ok("per-order bridge number", row.get("bridge") == "08069617777", row.get("bridge"))
ok("per-order bridge PIN", row.get("bridge_pin") == "101", row.get("bridge_pin"))
ok("bridge_display single (number,pin)",
   row.get("bridge_display") == "08069617777,101", row.get("bridge_display"))

# ═══════════════════════════════════════════════════ 7) UI markers
print("\n=== 7) UI markers ===")

html = io.open(os.path.join(APP, "templates", "index.html"),
               encoding="utf-8").read()
js = io.open(os.path.join(APP, "static", "js", "app.js"),
             encoding="utf-8").read()
# ⚠️ OUR AREAS admin UI REMOVED hai (12-Dec) - backend API bacha hai,
#    sirf nav / view / form / JS wiring hataya gaya hai.
ok("nav OUR AREAS removed", 'data-view="ourareas"' not in html)
ok("OUR AREAS view removed", 'id="view-ourareas"' not in html)
ok("OUR AREAS pincodes field removed", 'id="oaPins"' not in html)
ok("OUR AREAS keywords field removed", 'id="oaKw"' not in html)
ok("OUR AREAS apply button removed", 'id="oaApplyAllBtn"' not in html)
ok("call log card", 'id="clTbl"' in html)
ok("call log API call", "/api/calls/recent" in js)
ok("our areas API call removed from UI", "/api/our-areas" not in js)
ok("ship item_names column", "['item_names', 'Item name'" in js)
ok("item phrase box", 'id="ilPhrase"' in html)
ok("same name count render", "same_name_count" in js)

print("\n" + "=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
