"""OFFLINE TEST - ROUND 17 (12-Dec) pending fixes.

Covers:
  1) MULTI-KEYWORD STOCK  - multiple keywords per product, unique demand
     counts, add/remove keyword later, baseline reset on keyword change.
  2) ITEMS COUNTERS        - dashboard "items" = distinct visible SHIPMENTS,
     line-item total alag ("item_rows").
  3) ASSIGNED COUNT PARITY - web (/api/dp/orders) aur app (/api/app/leads)
     ka count SAME (single contract - core/dpcount.py).
  4) ADMIN STATUS UNDO     - durable history se revert, audit retained,
     terminal / exclusion safeguards.
  5) BRIDGE EXPIRY         - current / stale / future / undated records,
     job-result read-time scrubbing.
  6) BAG EXCLUSION         - bag-derived queues me excluded IDs hatte hain,
     Bags Creator partial bag skip nahi hota.

Offline: temp data dir, koi network / sheet / TMS call nahi.
"""
import io
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round17_")
os.environ["EKART_PRIVATE_DIR"] = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round17test"
os.environ["EKART_ADMIN_PASS"] = "round17test123"
os.environ["EKART_RELAY_SECRET"] = "round17-test-secret"
os.makedirs(os.environ["EKART_PRIVATE_DIR"], exist_ok=True)
os.makedirs(os.environ["EKART_DATA_DIR"], exist_ok=True)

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


def fresh_demand_cache():
    try:
        from core import stock
        stock._DEMAND_CACHE.update({"key": None, "at": 0.0, "map": {}})
    except Exception:
        pass


# ═════════════════════════════════════════════════════ 1) MULTI-KEYWORD STOCK
section("1) STOCK - multiple keywords per product")

from core import ingest, sq, stock, store  # noqa: E402

# 3 shipments: ek dono keywords match karta hai (double count nahi hona chahiye)
sq.upsert_shipments([
    {"shipment_id": "STK_ORD_1", "status": "Undelivered",
     "delivery_hub": "H1", "row_json": "{}",
     "item_names": "Diabetic Patches Lower Blood Glucose Patches",
     "total_price": 249},
    {"shipment_id": "STK_ORD_2", "status": "Undelivered",
     "delivery_hub": "H1", "row_json": "{}",
     "item_names": "Blood Glucose Patches Support", "total_price": 249},
    {"shipment_id": "STK_ORD_3", "status": "Undelivered",
     "delivery_hub": "H1", "row_json": "{}",
     "item_names": "Completely Unrelated Product", "total_price": 100},
])
store.load()
fresh_demand_cache()

r = stock.save_row({"item_name": "Diabetic Patch",
                     "keywords": ["diabetic patches", "blood glucose patches"],
                     "quantity": 100, "price": 249})
ok("save_row: multi keyword accepted", bool(r.get("ok")), r)
row = r.get("row") or {}
ok("save_row: keywords list saved", list(row.get("keywords") or []) ==
   ["diabetic patches", "blood glucose patches"], row.get("keywords"))
ok("save_row: legacy keyword = primary", row.get("keyword") ==
   "diabetic patches", row.get("keyword"))

d = stock.demand_for_keywords(["diabetic patches", "blood glucose patches"])
ok("demand: 2 orders match (unique)", int(d.get("total") or 0) == 2,
   (d.get("total"), [o.get("shipment_id") for o in d.get("orders") or []]))
ok("demand: keywords list echoed", len(d.get("keywords") or []) == 2,
   d.get("keywords"))
_pk = d.get("per_keyword") or {}
ok("demand: per-keyword breakdown",
   int((_pk.get("diabetic patches") or {}).get("total") or 0) == 1 and
   int((_pk.get("blood glucose patches") or {}).get("total") or 0) == 2,
   {k: v.get("total") for k, v in _pk.items()})
_m = [o for o in d.get("orders") or [] if o.get("shipment_id") == "STK_ORD_1"]
ok("demand: matched_keywords list", _m and
   len(_m[0].get("matched_keywords") or []) == 2, _m)

# ── match by SECONDARY keyword ────────────────────────────────────────────
mt = stock.match_stock("Blood Glucose Patches Support")
ok("match_stock: secondary keyword se match", bool(mt), mt)
ok("match_stock: matched_keyword reported",
   (mt or {}).get("matched_keyword") == "blood glucose patches",
   (mt or {}).get("matched_keyword"))

# ── add keyword later (admin edit) ────────────────────────────────────────
rid = row.get("id")
r2 = stock.add_keyword(rid, "glucose support")
ok("add_keyword: ok", bool(r2.get("ok")), r2)
ok("add_keyword: list me add hua",
   "glucose support" in ((r2.get("row") or {}).get("keywords") or []),
   (r2.get("row") or {}).get("keywords"))
r3 = stock.add_keyword(rid, "glucose support")
ok("add_keyword: duplicate add safe (added=[])",
   (r3.get("added") or []) == [], r3)

# ── remove keyword ────────────────────────────────────────────────────────
r4 = stock.remove_keyword(rid, "glucose support")
ok("remove_keyword: ok", bool(r4.get("ok")), r4)
ok("remove_keyword: hata diya",
   "glucose support" not in ((r4.get("row") or {}).get("keywords") or []),
   (r4.get("row") or {}).get("keywords"))
r5 = stock.remove_keyword(rid, "diabetic patches")
r6 = stock.remove_keyword(rid, "blood glucose patches")
ok("remove_keyword: last keyword protect hota hai", not r6.get("ok"), r6)

# ── baseline reset on keyword-set change ──────────────────────────────────
before = stock.rows()
_b = (before[0] if before else {})
_base_at_1 = _b.get("base_at") or ""
_base_pending_1 = _b.get("base_pending")
# naya keyword add karo -> baseline refresh (purane deliveries deduct na karein)
stock.add_keyword(rid, "unrelated product")
fresh_demand_cache()
_b2 = (stock.rows()[0] if stock.rows() else {})
ok("keyword change -> naya baseline bana",
   (_b2.get("base_at") or "") != _base_at_1 or
   _b2.get("base_pending") != _base_pending_1,
   (_base_at_1, _base_pending_1, _b2.get("base_at"), _b2.get("base_pending")))
ok("keyword change -> base_keywords update",
   "unrelated product" in (_b2.get("base_keywords") or []),
   _b2.get("base_keywords"))
# wapas hata do (test cleanup)
stock.remove_keyword(rid, "unrelated product")

# ═════════════════════════════════════════════════════ 2) ITEMS COUNTERS
section("2) ITEMS counter - shipment-wise unique")

sq.upsert_items([
    {"item_key": "ITM_1#1", "shipment_id": "STK_ORD_1", "item_name": "Line A",
     "row_json": "{}"},
    {"item_key": "ITM_1#2", "shipment_id": "STK_ORD_1", "item_name": "Line B",
     "row_json": "{}"},
    {"item_key": "ITM_2#1", "shipment_id": "STK_ORD_2", "item_name": "Line C",
     "row_json": "{}"},
])
store.clear_cache()
ov = store.overview()
ok("overview: items = distinct shipments", int(ov.get("items") or 0) >= 2,
   ov.get("items"))
ok("overview: item_rows alag count", int(ov.get("item_rows") or 0) >=
   int(ov.get("items") or 0), (ov.get("items"), ov.get("item_rows")))
qi = store.query_items(per_page=50)
ok("query_items: shipment_total field", "shipment_total" in qi,
   sorted(qi.keys()))
ok("query_items: shipment_total <= total lines",
   int(qi.get("shipment_total") or 0) <= int(qi.get("total") or 0),
   (qi.get("shipment_total"), qi.get("total")))

# ═════════════════════════════════════════════════════ 3) COUNT PARITY
section("3) ASSIGNED count parity - web == app")

from core import dpcount, leads, ops  # noqa: E402

DP_MOB = "5000000177"
leads.save_team([{"mobile": DP_MOB, "name": "Ashu Verma", "role": "both",
                  "active": True}])
ops.create_app_user("Ashu Verma", DP_MOB, "pass1234", role="both")
sq.upsert_shipments([
    {"shipment_id": "CNT_1", "status": "Undelivered", "delivery_hub": "H1",
     "row_json": "{}", "item_names": "Widget A"},
    {"shipment_id": "CNT_2", "status": "Undelivered", "delivery_hub": "H1",
     "row_json": "{}", "item_names": "Widget B"},
    {"shipment_id": "CNT_3", "status": "Undelivered", "delivery_hub": "H1",
     "row_json": "{}", "item_names": "Widget C"},
])
store.load()
leads.save_assignments({
    "CNT_1": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
    "CNT_2": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
    "CNT_3": {"dp": DP_MOB, "tc": "", "at": "now", "by": "test"},
})
# ek lead terminal (delivered) -> app se hat jani chahiye
ops.set_status("CNT_3", status="delivered", by="5000000999", name="TC")

cnt = dpcount.active_count(DP_MOB)
ok("dpcount: terminal lead count me nahi", cnt == 2, cnt)
ok("dpcount: raw count 3 hai", len(dpcount.assigned_ids(DP_MOB)) == 3,
   dpcount.assigned_ids(DP_MOB))

import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()
r = client.post("/api/login", json={"uid": "round17test",
                                    "pwd": "round17test123"})
ok("admin login", r.status_code == 200, r.status_code)

r = client.get("/api/dp/orders")
b = r.get_json() or {}
_by = {x.get("mobile"): x for x in (b.get("rows") or [])}
_web = int((_by.get(DP_MOB) or {}).get("assigned") or 0)
ok("web summary: assigned = canonical count", _web == 2, _web)
ok("web summary: assigned_raw = ledger count",
   int((_by.get(DP_MOB) or {}).get("assigned_raw") or 0) == 3,
   (_by.get(DP_MOB) or {}).get("assigned_raw"))
ok("web summary: active_count == assigned",
   int((_by.get(DP_MOB) or {}).get("active_count") or 0) == 2,
   (_by.get(DP_MOB) or {}).get("active_count"))

tok = ops.issue_token(DP_MOB)
r = client.get("/api/app/leads?limit=1000",
               headers={"Authorization": "Bearer " + tok})
ab = r.get_json() or {}
ok("app: total == web assigned", int(ab.get("total") or 0) == _web,
   (ab.get("total"), _web))
ok("app: assigned_total == web assigned",
   int(ab.get("assigned_total") or 0) == _web,
   (ab.get("assigned_total"), _web))

r = client.get("/api/dp/orders?dp=" + DP_MOB)
b = r.get_json() or {}
_st = b.get("stats") or {}
ok("web per-DP: app_count == app total",
   int(_st.get("app_count") or 0) == int(ab.get("total") or 0),
   (_st.get("app_count"), ab.get("total")))
ok("web per-DP: assigned_active == app total",
   int(_st.get("assigned_active") or 0) == int(ab.get("total") or 0),
   _st.get("assigned_active"))

# ═════════════════════════════════════════════════════ 4) ADMIN STATUS UNDO
section("4) ADMIN status UNDO (durable history + safeguards)")

ops.set_status("CNT_1", status="called", by="5000000999", name="Ashu TC")
h = ops.status_history("CNT_1")
ok("history: status change record hua", len(h) >= 1, len(h))
ok("history: actor role record hua", bool((h[-1] or {}).get("actor_role")),
   h[-1] if h else None)

ops.set_status("CNT_1", status="confirmed", by="adminid", name="Admin",
               admin=True, note="mistake")
ok("admin edit apply hua", (ops.get_status("CNT_1") or {}).get("status") ==
   "confirmed", ops.get_status("CNT_1"))

rv = ops.revert_status("CNT_1", by="adminid", note="undo", admin=True)
ok("revert: ok", bool(rv.get("ok")), rv)
ok("revert: purana status restore hua",
   (ops.get_status("CNT_1") or {}).get("status") == "called",
   ops.get_status("CNT_1"))
h2 = ops.status_history("CNT_1")
ok("revert: history me event add hua",
   h2 and h2[0].get("action") == "status_revert", h2[0] if h2 else None)
ok("revert: history retain hui (purani events bhi)",
   len(h2) >= 3, len(h2))
tc = ops.team_changes(limit=50)
ok("revert: team changes me audit entry",
   any(x.get("kind") == "status_revert" for x in tc),
   [x.get("kind") for x in tc][:8])

# undo again -> toggle (wapas "confirmed")
rv2 = ops.revert_status("CNT_1", by="adminid", note="undo2", admin=True)
ok("revert x2: toggle (wapas confirmed)",
   (ops.get_status("CNT_1") or {}).get("status") == "confirmed",
   ops.get_status("CNT_1"))

# ── terminal guard ────────────────────────────────────────────────────────
ops.set_status("CNT_2", status="delivered", by="adminid", admin=True)
rv3 = ops.revert_status("CNT_2", by="adminid", admin=True)
ok("terminal guard: delivered lead revert block",
   not rv3.get("ok"), rv3)
ok("terminal guard: error message me terminal",
   "terminal" in (rv3.get("error") or "").lower(), rv3.get("error"))

# ── exclusion guard ───────────────────────────────────────────────────────
from core import settings as settings_mod  # noqa: E402

ops.set_status("CNT_3", status="called", by="adminid", admin=True)
settings_mod.set_exclude_prefixes("CNT_")
store.clear_cache()
rv4 = ops.revert_status("CNT_3", by="adminid", admin=True)
ok("exclusion guard: excluded shipment revert block",
   not rv4.get("ok"), rv4)
settings_mod.set_exclude_prefixes("")
store.clear_cache()

# ── API route ─────────────────────────────────────────────────────────────
ops.set_status("CNT_1", status="busy", by="adminid", admin=True)
r = client.post("/api/lead-status/revert", json={"ids": ["CNT_1"]})
b = r.get_json() or {}
ok("API revert: 200", r.status_code == 200, (r.status_code, b))
ok("API revert: reverted count", int(b.get("reverted") or 0) == 1, b)
ok("API revert: status restore",
   (ops.get_status("CNT_1") or {}).get("status") == "confirmed",
   ops.get_status("CNT_1"))
r = client.post("/api/lead-status/revert", json={"ids": []})
ok("API revert: empty ids -> 400", r.status_code == 400, r.status_code)

# ═════════════════════════════════════════════════════ 5) BRIDGE EXPIRY
section("5) BRIDGE strict current-IST-day validity")

from core import bridgevalid, isttime  # noqa: E402

_today = isttime.today()
_ok = bridgevalid.active({"bridge": "18001230000", "pin": "4321",
                           "date": _today})
ok("bridge: aaj ka record valid", _ok.get("valid") and
   _ok.get("bridge") == "18001230000", _ok)
for label, rec in (
        ("stale", {"bridge": "18009999999", "pin": "1111",
                   "date": "2000-01-01"}),
        ("future", {"bridge": "18008888888", "pin": "2222",
                    "date": "2999-01-01"}),
        ("undated", {"bridge": "18007777777", "pin": "3333"}),
        ("malformed", {"bridge": "18006666666", "pin": "4444",
                       "date": "not-a-date"})):
    v = bridgevalid.active(rec)
    ok("bridge: %s record fail-closed" % label,
       (not v.get("valid")) and v.get("bridge") == "" and v.get("pin") == ""
       and v.get("expired"), v)

am = bridgevalid.active_map({
    "A": {"bridge": "1", "date": _today},
    "B": {"bridge": "2", "date": "2000-01-01"},
})
ok("bridge: active_map sirf valid rakhta", list(am.keys()) == ["A"],
   list(am.keys()))

# read-time filtering (ingest)
_bridge_file = os.path.join(os.environ["EKART_PRIVATE_DIR"], "bridge.json")
with io.open(_bridge_file, "w", encoding="utf-8") as f:
    json.dump({"bridge": {
        "GOOD_1": {"bridge": "18001230000", "pin": "4321", "date": _today},
        "STALE_1": {"bridge": "18009999999", "pin": "1111",
                    "date": "2000-01-01"},
        "FUTURE_1": {"bridge": "18008888888", "pin": "2222",
                     "date": "2999-01-01"},
        "UNDATED_1": {"bridge": "18007777777", "pin": "3333"},
    }}, f)
bm = ingest.read_bridge(os.environ["EKART_DATA_DIR"])
ok("ingest.read_bridge: stale/future/undated filter",
   list(bm.keys()) == ["GOOD_1"], list(bm.keys()))

# job-result scrubbing (read-time authoritative)
scrubbed = bridgevalid.scrub_payload({"result": {
    "bridge": "18001230000", "bridge_display": "18001230000,4321",
    "bridge_pin": "4321", "bridge_date": "2000-01-01",
    "sample": [{"shipment_id": "X", "bridge": "18009999999", "pin": "9999",
                "date": "2000-01-01"}]}})
ok("scrub: stale job result blank",
   scrubbed["result"]["bridge"] == "" and
   scrubbed["result"]["bridge_pin"] == "" and
   scrubbed["result"]["sample"][0]["bridge"] == "", scrubbed)
scrubbed2 = bridgevalid.scrub_payload({"result": {
    "bridge": "18001230000", "bridge_display": "18001230000,4321",
    "bridge_pin": "4321", "bridge_date": _today}})
ok("scrub: aaj ka job result intact",
   scrubbed2["result"]["bridge"] == "18001230000" and
   scrubbed2["result"]["bridge_pin"] == "4321", scrubbed2)

# side bridge (advance) - stale side record blank
from core import advance  # noqa: E402

advance.BRIDGE_FILE = os.path.join(os.environ["EKART_PRIVATE_DIR"],
                                    "bridge_sides.json")
advance.set_bridge("dp", "5000000177", {"bridge": "18001230000",
                                         "pin": "4321", "date": _today})
br = advance.bridge_record("dp", "5000000177")
ok("advance side: aaj ka bridge dikhta", br.get("bridge") == "18001230000",
   br)
with io.open(advance.BRIDGE_FILE, "w", encoding="utf-8") as f:
    json.dump({"dp": {"5000000177": {"bridge": "18009999999", "pin": "1111",
                                     "date": "2000-01-01"}},
               "tc": {}}, f)
br2 = advance.bridge_record("dp", "5000000177")
ok("advance side: stale bridge blank + expired",
   br2.get("bridge") == "" and br2.get("expired"), br2)
ok("advance side: bridge_for stale -> empty",
   advance.bridge_for("dp", "5000000177") == "", advance.bridge_for("dp",
                                                                    "5000000177"))
ok("advance: EKART_BRIDGE_VALID_DAYS extension disabled",
   int(getattr(advance, "BRIDGE_VALID_DAYS", -1)) == 0,
   getattr(advance, "BRIDGE_VALID_DAYS", None))

# hub bridge
ops.set_hub("H1", dp=DP_MOB, bridge="18004560000", pin="1111", by="admin")
hb = ops.bridge_for_hub("H1")
ok("hub: aaj ka bridge", hb.get("bridge") == "18004560000", hb)
_hub_rec = ops.get_hub("H1")
_hub_rec["date"] = "2000-01-01"
_hub_rec["bridge_date"] = "2000-01-01"
ops._write(ops.HUBS_FILE, {"hubs": {"H1": _hub_rec}})
hb2 = ops.bridge_for_hub("H1")
ok("hub: stale bridge blank", not hb2.get("bridge"), hb2)

# ═════════════════════════════════════════════════════ 6) BAG EXCLUSION
section("6) BAG-derived queues - exclusion first")

from core import bagfollow, bagscreator, bulkbags  # noqa: E402

try:
    settings_mod.set_exclude_prefixes("EXCL")
except Exception:
    pass
store.clear_cache()
ids = ["VIS_1", "EXCL_2", "VIS_3"]
vis, hid = store.split_visible_ids(ids)
ok("store.split_visible_ids: excluded hataya", vis == ["VIS_1", "VIS_3"], vis)
ok("store.split_visible_ids: excluded list", hid == ["EXCL_2"], hid)
ok("store.filter_visible_ids: same",
   store.filter_visible_ids(ids) == ["VIS_1", "VIS_3"],
   store.filter_visible_ids(ids))

# bagfollow - bag se aane wale IDs filter hote hain
_bags = {"bags": [{"bag_tracking_id": "BAGX-1",
                    "shipment_ids": ["VIS_1", "EXCL_2"]}],
         "index": {}}
with io.open(os.path.join(os.environ["EKART_DATA_DIR"], "bags.json"),
             "w", encoding="utf-8") as f:
    json.dump(_bags, f)
store.clear_cache()
_bf = bagfollow.bag_shipment_ids(["BAGX-1"])
ok("bagfollow: excluded shipment queue se hat gaya",
   "EXCL_2" not in _bf, _bf)

# bulkbags - bag se shipment IDs
_bb = bulkbags._shipment_ids_of(["BAGX-1"])
ok("bulkbags: excluded shipment queue se hat gaya",
   "EXCL_2" not in _bb, _bb)

# Bags Creator - PARTIAL bag (ek linked shipment missing) skip NAHI hona chahiye
sq.upsert_shipments([
    {"shipment_id": "VIS_1", "status": "Undelivered", "row_json": "{}"},
])
store.clear_cache()
_bags2 = {"bags": [
    {"bag_tracking_id": "BAGFULL-1", "shipment_ids": ["VIS_1"]},
    {"bag_tracking_id": "BAGPART-1", "shipment_ids": ["VIS_1", "MISSING_9"]},
    {"bag_tracking_id": "BAGEXCL-1", "shipment_ids": ["EXCL_2"]},
], "index": {}}
with io.open(os.path.join(os.environ["EKART_DATA_DIR"], "bags.json"),
             "w", encoding="utf-8") as f:
    json.dump(_bags2, f)
store.clear_cache()
_ship = bagscreator.shipped_bag_ids(force=True)
ok("bagscreator: sab linked present -> skip",
   "BAGFULL-1" in _ship, sorted(_ship))
ok("bagscreator: ek linked missing -> skip NAHI",
   "BAGPART-1" not in _ship, sorted(_ship))
ok("bagscreator: sirf excluded link -> skip safe",
   "BAGEXCL-1" in _ship, sorted(_ship))
try:
    settings_mod.set_exclude_prefixes("")
except Exception:
    pass
store.clear_cache()

# ═════════════════════════════════════════════════════ 7) UI MARKERS
section("7) UI markers (count parity + undo + OUR AREAS removed)")

_html = ""
with io.open(os.path.join(APP, "templates", "index.html"), "r",
             encoding="utf-8") as f:
    _html = f.read()
_js = ""
with io.open(os.path.join(APP, "static", "js", "app.js"), "r",
             encoding="utf-8") as f:
    _js = f.read()

ok("UI: OUR AREAS nav hat gaya", 'data-view="ourareas"' not in _html)
ok("UI: OUR AREAS view hat gaya", 'id="view-ourareas"' not in _html)
ok("UI: OUR AREAS js hat gaya", "loadOurAreas" not in _js)
ok("UI: undo button hai", 'id="repStatusUndo"' in _html)
ok("UI: undo api call hai", "/api/lead-status/revert" in _js)
ok("UI: dashboard me 'All assigned' column", "All assigned" in _html)

print("\n" + "=" * 76)
print("ROUND 17 RESULT: %d PASS / %d FAIL" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
