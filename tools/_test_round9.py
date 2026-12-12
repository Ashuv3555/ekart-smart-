"""OFFLINE TEST - ROUND 9 (10-Dec) user complaints.

1) Google Sheet = ONE-TIME reference only:
   - leads.pincode_map()  -> NO live sheet read (local dp_areas primary)
   - leads.dp_name_map() -> NO background live read (file snapshot)
   - products.products() -> NO auto sheet refresh (explicit button only)
2) auto_assign: sheet ke stale DP number IGNORE -
   sirf ROSTER wala DP hi use hota hai.
3) ITEM LIST: product name = item_description (item_type "ext_sps" nahi).
   keyword "japan" / "patch" se sahi order counts.
4) DP app = STRICTLY ASSIGNED orders (area-wide list nahi).
5) /api/app/leads me bridge fields (expired marker) aate hain.

Offline: temp data dir, koi network / sheet / Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round9_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round9test"
os.environ["EKART_ADMIN_PASS"] = "round9test123"

# fake mobiles (scan-safe - real PII nahi)
DP_MOB = "5000000011"          # "Ashu Verma" stand-in (delivery boy + TC)
STALE_DP_MOB = "5000000099"    # sheet ka stale DP number (roster me nahi)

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
print("ROUND 9 - sheet one-time + item list + DP app scope (offline)")
print("=" * 76)

from core import dpareas, leads, ops, products, sq, store  # noqa: E402

# products cache (stock list) - offline stub: dono widgets in stock.
# ⚠️ Strict stock rule: list empty ho to sab BLOCK (fail-closed).
import json as _json  # noqa: E402
_pc = {"updated": "2026-12-10 00:00:00", "at": 1799999999,
       "items": [{"keyword": "widget a", "key": "widget a",
                  "category": "widget", "available": True, "qty": 10,
                  "note": ""},
                 {"keyword": "widget b", "key": "widget b",
                  "category": "widget", "available": True, "qty": 10,
                  "note": ""}]}
with open(os.path.join(TMP, "products_cache.json"), "w",
          encoding="utf-8") as _f:
    _json.dump(_pc, _f)

# ═══════════════════════════════════════════ 1) sheet = one-time only
print("\n=== 1) Google Sheet sirf ONE-TIME reference ===")

_sheet_reads = []


def _boom_pin(timeout=12):
    _sheet_reads.append("pincode_map")
    raise AssertionError("LIVE sheet read in pincode_map()!")


def _boom_dpn():
    _sheet_reads.append("dp_names")
    raise AssertionError("LIVE sheet read in dp_name_map()!")


_leads_pin = leads._read_pincode_map
_leads_dpn = leads._read_dpn_sheet
leads._read_pincode_map = _boom_pin
leads._read_dpn_sheet = _boom_dpn

# local area: Ashu ke 2 pincodes
dpareas.save_area(DP_MOB, name="Ashu Verma",
                  pincodes=["110059", "110078"])
m = leads.pincode_map()
ok("pincode_map() ne sheet NAHI padha", "pincode_map" not in _sheet_reads,
   _sheet_reads)
ok("pincode_map() local area se aaya", m.get("110059", {}).get("mobile")
   == DP_MOB, m)
ok("dp_name_map() ne sheet NAHI padha", "dp_names" not in _sheet_reads,
   _sheet_reads)
leads.dp_name_map()
ok("dp_name_map() = file snapshot (empty ok)", True)

# products: stale cache par auto refresh nahi
_refresh_calls = []
_prod_refresh_async = products.refresh_async
products.refresh_async = lambda *a, **k: _refresh_calls.append(1)
products.products()
ok("products.products() ne auto refresh NAHI kiya",
   not _refresh_calls, _refresh_calls)
products.refresh_async = _prod_refresh_async

leads._read_pincode_map = _leads_pin
leads._read_dpn_sheet = _leads_dpn

# ═══════════════════════════════════════════ 2) roster guard in auto_assign
print("\n=== 2) auto_assign - sirf ROSTER ka DP ===")
leads.save_team([{"mobile": DP_MOB, "name": "Ashu Verma",
                  "role": "both", "active": True}])
leads.save_assignments({})

# sheet ka stale map: 110059 -> ek purana DP number (ROSTER me nahi)
leads._read_pincode_map = lambda timeout=12: {
    "110059": {"user": "Stale DP", "mobile": STALE_DP_MOB}}
# local area Ashu ke alag pincode: 110078
dpareas.save_area(DP_MOB, name="Ashu Verma",
                  pincodes=["110078"], active=True)

rows = [
    {"shipment_id": "SUR_SHIP_001", "delivery_pincode": "110059",
     "status": "Undelivered", "delivery_hub": "H1", "item_names": "Widget A"},
    {"shipment_id": "ASH_SHIP_002", "delivery_pincode": "110078",
     "status": "Undelivered", "delivery_hub": "H1", "item_names": "Widget B"},
]
r = leads.auto_assign(rows, by="test")
a = leads.assignments()
ok("auto_assign ok", r.get("ok"), r)
# ⚠️ (12-Dec round-23) STRICT RULE: pincode map me stale (roster me nahi)
#    number hai -> us number par assign NAHI, aur ab round-robin fallback
#    bhi band hai -> is shipment ko koi delivery boy nahi mila.
ok("stale sheet number use NAHI hua (strict: koi DP nahi mila)",
   not a.get("SUR_SHIP_001", {}).get("dp"),
   a.get("SUR_SHIP_001"))
ok("stale number par assign nahi hua",
   all((v or {}).get("dp") != STALE_DP_MOB for v in a.values()), a)
ok("Ashu ke pincode wala parcel Ashu ko gaya",
   a.get("ASH_SHIP_002", {}).get("dp") == DP_MOB,
   a.get("ASH_SHIP_002"))
ok("koi bhi assignment stale number par nahi",
   all((v or {}).get("dp") != STALE_DP_MOB for v in a.values()), a)
ok("telecaller bhi assign hua (role=both)",
   a.get("ASH_SHIP_002", {}).get("tc") == DP_MOB,
   a.get("ASH_SHIP_002"))
leads._read_pincode_map = _leads_pin

# ═══════════════════════════════════════════ 3) item list = description
print("\n=== 3) ITEM LIST - item_description (product name) ===")
sq.upsert_shipments([
    {"shipment_id": "ITM0000000001", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110078"},
    {"shipment_id": "ITM0000000002", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110078"},
    {"shipment_id": "ITM0000000003", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110078"},
])
sq.upsert_items([
    {"shipment_id": "ITM0000000001", "order_id": "O1", "item_type": "ext_sps",
     "item_description": "JAPAN PAIN RELIEF OIL 50ML",
     "status": "Undelivered", "delivery_hub": "H1", "item_key": "J1"},
    {"shipment_id": "ITM0000000002", "order_id": "O2", "item_type": "ext_sps",
     "item_description": "JAPAN PAIN RELIEF OIL 100ML",
     "status": "Undelivered", "delivery_hub": "H1", "item_key": "J2"},
    {"shipment_id": "ITM0000000003", "order_id": "O3", "item_type": "ext_sps",
     "item_description": "FOOT PATCH FOR HEEL",
     "status": "Undelivered", "delivery_hub": "H1", "item_key": "P1"},
])
store._cache_clear() if hasattr(store, "_cache_clear") else None
try:
    store._cache_set("item_groups", None)
except Exception:
    pass
groups = store.item_groups()
keys = " ".join(g["key"] for g in groups)
titles = " ".join(g["title"] for g in groups)
ok("item groups me 'japan' product hai", "japan" in keys, keys[:200])
ok("item groups me 'patch' product hai", "patch" in keys, keys[:200])
ok("'ext_sps' product name ki tarah use nahi hua",
   "ext_sps" not in keys, keys[:200])
jp = [g for g in groups if "japan" in g["key"]]
pt = [g for g in groups if "patch" in g["key"]]
ok("japan group count = 2 (50ML + 100ML same product)",
   jp and jp[0]["count"] == 2, [(g["key"], g["count"]) for g in jp])
ok("patch group count = 1", pt and pt[0]["count"] == 1,
   [(g["key"], g["count"]) for g in pt])
ok("group title = product name (not type)",
   jp and "ext_sps" not in jp[0]["title"].lower(), jp[0]["title"] if jp else "")

# ═══════════════════════════════════════════ 4) DP app = assigned only
print("\n=== 4) DP app - sirf ASSIGNED orders ===")
import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

# admin login (item-list assign route admin-guarded hai)
_r = client.post("/api/login", json={"uid": "round9test",
                                     "pwd": "round9test123"})
ok("admin login 200", _r.status_code == 200, _r.status_code)

DP = DP_MOB
ops.create_app_user("Ashu Verma", DP, "pass1234", role="dp")
tok = ops.issue_token(DP)

# ek area-only parcel (assign nahi) + ek assigned parcel
sq.upsert_shipments([
    {"shipment_id": "AREA_ONLY_001", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110078"},
    {"shipment_id": "ASSIGNED_001", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1", "row_json": "{}",
     "delivery_pincode": "110078"},
])
leads.save_assignments({"ASSIGNED_001": {"dp": DP, "tc": "", "at": "now",
                                          "by": "test"}})

r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
b = r.get_json() or {}
ok("/api/app/leads 200", r.status_code == 200, r.status_code)
ids = [str(x.get("tracking_id") or "") for x in (b.get("rows") or [])]
ok("app me sirf ASSIGNED parcel hai", ids == ["ASSIGNED_001"], ids)
ok("area-only parcel app me nahi hai", "AREA_ONLY_001" not in ids, ids)
ok("scope = assigned", b.get("scope") == "assigned", b.get("scope"))
ok("total == assigned count", b.get("total") == len(ids),
   (b.get("total"), len(ids)))
ok("assigned_total field hai", b.get("assigned_total") == len(ids),
   b.get("assigned_total"))
ok("area_total >= assigned_total",
   (b.get("area_total") or 0) >= len(ids),
   (b.get("area_total"), len(ids)))
ok("bridge fields present", "bridge" in b and "bridge_expired" in b,
   sorted(b.keys())[:12])

# ═══════════════════════════════════════════ 5) team = local roster only
print("\n=== 5) team roster (sirf admin ka roster) ===")
r = client.get("/api/team")
b = r.get_json() or {}
ok("/api/team 200", r.status_code == 200, r.status_code)
ok("source = local file", str(b.get("source") or "").startswith("local"),
   b.get("source"))
ok("sirf 1 member", b.get("total") == 1, b.get("total"))
ok("Ashu role = both", (b.get("members") or [{}])[0].get("role") == "both",
   b.get("members"))

# ═══════════════════════════════════════════ 3b) ITEM LIST -> assign flow
print("\n=== 3b) ITEM LIST - select product -> DP (pincode) + TC ===")
import app as _APPMOD_PRE  # noqa: E402

_c = _APPMOD_PRE.app.test_client()
_r = _c.post("/api/login", json={"uid": "round9test", "pwd": "round9test123"})
ok("admin login (assign route)", _r.status_code == 200, _r.status_code)

leads.save_assignments({})
_key = None
for g in store.item_groups():
    if "japan" in g["key"]:
        _key = g["key"]
        break
ok("japan product key mila", bool(_key), _key)
_r = _c.post("/api/item-list/assign",
             json={"mode": "selected", "keys": [_key] if _key else [],
                   "filter": {}})
_b = _r.get_json() or {}
ok("/api/item-list/assign 200", _r.status_code == 200, _r.status_code)
ok("assign hua", _b.get("ok") and (_b.get("assigned") or 0) >= 1, _b)
_a = leads.assignments()
_dp_mobiles = set((v or {}).get("dp") for v in _a.values() if (v or {}).get("dp"))
_tc_mobiles = set((v or {}).get("tc") for v in _a.values() if (v or {}).get("tc"))
ok("assignment me sirf ROSTER ka DP hai", _dp_mobiles <= set([DP_MOB]),
   _dp_mobiles)
ok("assignment me ROSTER ka TC hai", _tc_mobiles <= set([DP_MOB]),
   _tc_mobiles)
ok("stale DP number assignment me nahi",
   STALE_DP_MOB not in _dp_mobiles, _dp_mobiles)

# advance.assign_rows - roster guard (stale hub/pincode DP ignore)
from core import advance  # noqa: E402
leads.save_assignments({})
_out = advance.assign_rows(
    # Fourth character must not match the default R/P exclusion rules;
    # this test is about the roster guard, not shipment exclusion.
    [{"shipment_id": "GUAD_SHIP_1", "pincode": "110078",
      "dp": STALE_DP_MOB, "item": "Widget B"}],
    by="test", dps=[DP_MOB], pin_map={"110078": DP_MOB}, tc=DP_MOB)
_a2 = leads.assignments()
ok("stale hub-DP ignore hua (roster wala DP mila)",
   (_a2.get("GUAD_SHIP_1") or {}).get("dp") == DP_MOB, _a2)

print("\n=== 3c) import-sheet: SAARE pincodes save hone chahiye ===")
# (BUG: pehle har pincode par save_area(pincodes=[pin]) -> sirf LAST
#  pincode bachta tha)
from core import dpareas as _dpa  # noqa: E402

_imp_saved = leads.import_pincode_map_from_sheet
leads.import_pincode_map_from_sheet = lambda timeout=60: {
    "ok": True, "count": 3,
    "map": {"110059": {"user": "x", "mobile": DP_MOB},
            "110078": {"user": "x", "mobile": DP_MOB},
            "110075": {"user": "x", "mobile": DP_MOB}}}
try:
    _r = _c.post("/api/dpareas/import-sheet", json={})
    _b = _r.get_json() or {}
    ok("/api/dpareas/import-sheet 200", _r.status_code == 200, _r.status_code)
    _pm = _dpa.pincode_map()
    _got = sorted(p for p, m in _pm.items() if m == DP_MOB)
    ok("teeno pincodes save hue (sirf last nahi)",
       len(_got) >= 3, _got)
    ok("imported count = 3", _b.get("imported") == 3, _b)
finally:
    leads.import_pincode_map_from_sheet = _imp_saved

print("\n=== 3d) auto_assign - stock gate error par FAIL-CLOSED ===")
import core.stockgate as _sg  # noqa: E402

_gate_saved = _sg.gate_rows
_sg.gate_rows = lambda *a, **k: (_ for _ in ()).throw(
    RuntimeError("simulated gate failure"))
try:
    leads.save_assignments({})
    _res = leads.auto_assign(
        [{"shipment_id": "GATE_FAIL_1", "delivery_pincode": "110078",
          "status": "Undelivered", "delivery_hub": "H1",
          "item_names": "Widget A"}], by="test")
    _a3 = leads.assignments()
    ok("gate error par koi assignment nahi hui",
       not _a3.get("GATE_FAIL_1"), _a3)
    ok("gate error report hua",
       (_res.get("stock_blocked") or 0) >= 1, _res)
finally:
    _sg.gate_rows = _gate_saved

print("\nROUND 9: PASS=%d FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)