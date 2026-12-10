"""OFFLINE TEST - ROUND 12 (10-Dec).

1) /api/dp/orders - FILTERS (status/pincode/hub/bridge/date) + SORT
   (asc/desc) + per-order BRIDGE number/PIN + facets.
2) core/bagscreator - sheet tab "bags_creator" range B2:CX1000 parse
   (B2 + C2..CX2 + column B same rule), hub grouping, status counts.
3) /api/bags-creator routes (sheet unavailable -> clean error, no crash).
4) UI markers.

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

TMP = tempfile.mkdtemp(prefix="ekart_round12_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round12test"
os.environ["EKART_ADMIN_PASS"] = "round12test123"
os.environ["EKART_RELAY_SECRET"] = "round12-test-secret"

DP_MOB = "5000000011"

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
print("ROUND 12 - DP orders filters/sort/bridge + bags_creator tab (offline)")
print("=" * 76)

from core import bagscreator, bulkbags, ingest, leads, ops, sq, store  # noqa: E402

ops.create_app_user("Ashu Verma", DP_MOB, "pass1234", role="both")
leads.save_team([{"mobile": DP_MOB, "name": "Ashu Verma", "role": "both",
                  "active": True}])

sq.upsert_shipments([
    {"shipment_id": "R12_001", "status": "Undelivered", "delivery_hub": "H1",
     "current_hub": "H1", "row_json": "{}", "delivery_pincode": "110059",
     "total_price": 500, "item_names": "Widget A"},
    {"shipment_id": "R12_002", "status": "Undelivered", "delivery_hub": "H1",
     "current_hub": "H1", "row_json": "{}", "delivery_pincode": "110059",
     "total_price": 900, "item_names": "Widget B"},
    {"shipment_id": "R12_003", "status": "Undelivered", "delivery_hub": "H2",
     "current_hub": "H2", "row_json": "{}", "delivery_pincode": "110078",
     "total_price": 700, "item_names": "Widget C"},
    {"shipment_id": "R12_004", "status": "Delivered", "delivery_hub": "H2",
     "current_hub": "H2", "row_json": "{}", "delivery_pincode": "110078",
     "total_price": 100, "item_names": "Widget D"},
])
store.load()

leads.save_assignments({
    "R12_001": {"dp": DP_MOB, "tc": "", "at": "2026-12-09 10:00:00",
                "by": "test"},
    "R12_002": {"dp": DP_MOB, "tc": "", "at": "2026-12-10 10:00:00",
                "by": "test"},
    "R12_003": {"dp": DP_MOB, "tc": "", "at": "2026-12-10 11:00:00",
                "by": "test"},
    "R12_004": {"dp": DP_MOB, "tc": "", "at": "2026-12-10 12:00:00",
                "by": "test"},
})
# per-shipment bridge numbers (har tracking ID ka apna bridge + PIN)
ingest.merge_bridge({
    "R12_001": {"bridge": "08069617777", "pin": "101"},
    "R12_003": {"bridge": "01144737777", "pin": "103"},
}, store.DATA_DIR)

import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()
r = client.post("/api/login", json={"uid": "round12test",
                                    "pwd": "round12test123"})
ok("admin login 200", r.status_code == 200, r.status_code)

# ═══════════════════════════════════════════ 1) filters + sort + bridge
print("\n=== 1) /api/dp/orders - filters + sort + bridge ===")

r = client.get("/api/dp/orders?dp=" + DP_MOB)
b = r.get_json() or {}
ok("200", r.status_code == 200, r.status_code)
rows = b.get("rows") or []
ok("4 rows", len(rows) == 4, len(rows))
fl = b.get("filters") or {}
ok("facets: pincodes", sorted(fl.get("pincodes") or []) == ["110059", "110078"],
   fl.get("pincodes"))
ok("facets: hubs", sorted(fl.get("hubs") or []) == ["H1", "H2"],
   fl.get("hubs"))
ok("facets: statuses present", bool(fl.get("statuses")), fl.get("statuses"))
r1 = [x for x in rows if x["shipment_id"] == "R12_001"][0]
ok("per-order bridge number", r1.get("bridge") == "08069617777", r1.get("bridge"))
ok("per-order bridge PIN", r1.get("bridge_pin") == "101", r1.get("bridge_pin"))
ok("bridge_display = number,pin",
   r1.get("bridge_display") == "08069617777,101", r1.get("bridge_display"))
r3 = [x for x in rows if x["shipment_id"] == "R12_003"][0]
ok("doosre order ka alag bridge", r3.get("bridge") == "01144737777",
   r3.get("bridge"))

# filters
r = client.get("/api/dp/orders?dp=%s&pincode=110078" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("pincode filter", sorted(ids) == ["R12_003", "R12_004"], ids)

r = client.get("/api/dp/orders?dp=%s&hub=H1" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("hub filter", sorted(ids) == ["R12_001", "R12_002"], ids)

r = client.get("/api/dp/orders?dp=%s&bridge=1" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("bridge=1 filter", sorted(ids) == ["R12_001", "R12_003"], ids)

r = client.get("/api/dp/orders?dp=%s&bridge=0" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("bridge=0 filter", sorted(ids) == ["R12_002", "R12_004"], ids)

r = client.get("/api/dp/orders?dp=%s&status=delivered" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("status=delivered filter", ids == ["R12_004"], ids)

r = client.get("/api/dp/orders?dp=%s&date_from=2026-12-10" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("date_from filter", sorted(ids) == ["R12_002", "R12_003", "R12_004"], ids)

r = client.get("/api/dp/orders?dp=%s&date_to=2026-12-09" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("date_to filter", ids == ["R12_001"], ids)

# sort
r = client.get("/api/dp/orders?dp=%s&sort=cod&dir=asc" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("sort cod asc", ids == ["R12_004", "R12_001", "R12_003", "R12_002"], ids)
r = client.get("/api/dp/orders?dp=%s&sort=cod&dir=desc" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("sort cod desc", ids == ["R12_002", "R12_003", "R12_001", "R12_004"], ids)
r = client.get("/api/dp/orders?dp=%s&sort=shipment_id&dir=desc" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("sort id desc", ids == ["R12_004", "R12_003", "R12_002", "R12_001"], ids)
r = client.get("/api/dp/orders?dp=%s&sort=bridge&dir=asc" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("sort bridge asc (with-bridge first, empty last)",
   ids == ["R12_003", "R12_001", "R12_002", "R12_004"], ids)
r = client.get("/api/dp/orders?dp=%s&sort=bridge&dir=desc" % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("sort bridge desc (empty still last)",
   ids == ["R12_001", "R12_003", "R12_002", "R12_004"], ids)

# combined filter + sort
r = client.get("/api/dp/orders?dp=%s&pincode=110059&sort=cod&dir=desc"
               % DP_MOB)
ids = [x["shipment_id"] for x in (r.get_json() or {}).get("rows") or []]
ok("filter + sort combo", ids == ["R12_002", "R12_001"], ids)

# ═══════════════════════════════════════════ 2) bags_creator parse
print("\n=== 2) bags_creator - range B2:CX1000 parse ===")


class _FakeWS(object):
    def __init__(self, vals):
        self.vals = vals

    def get_all_values(self):
        return [list(r) for r in self.vals]


class _FakeSheet(object):
    def __init__(self, ws):
        self.ws = ws

    def worksheet(self, title):
        assert title == "bags_creator", title
        return self.ws


# row1 = header, row2 = 3 IDs (B,C,D), row3 = 2 IDs (B,C) + hub name in A
fake_rows = [
    ["HUB NAMES", "BAG IDS", "", ""],
    ["HUB-A", "EDELDBR-2180105", "EDELDBR-2180106", "EDELDBR-2180107"],
    ["", "EDELKKL-2147963", "EDELKKL-2147964", ""],
]
_leads_sheet = leads._sheet
leads._sheet = lambda timeout=None: _FakeSheet(_FakeWS(fake_rows))
try:
    res = bagscreator.read_sheet(timeout=5)
finally:
    leads._sheet = _leads_sheet

ok("sheet read ok", res.get("ok") is True, res.get("error"))
ok("2 rows (header skip)", len(res.get("rows") or []) == 2, res.get("rows"))
ok("row2 me 3 IDs (B2 + C2..D2)", len((res.get("rows") or [{}])[0]["ids"]) == 3,
   (res.get("rows") or [{}])[0])
ok("row3 me 2 IDs (B + C)", len((res.get("rows") or [{}])[1]["ids"]) == 2,
   (res.get("rows") or [{}])[1])

# range limit - CX tak hi (index 101), uske baad ignore; row 1000 tak
wide = [["HUB NAMES", "BAG IDS"]]
row = [""] * 105
for i in range(1, 105):
    row[i] = "EDELXXX-%06d" % i
wide.append(row)
# 1000 tak ki rows + 2 bahar wali (index 1000, 1001) - range se bahar
for k in range(998):
    wide.append(["", "EDELR-%06d" % k])
wide.append(["", "EDELOUT-999998"])
wide.append(["", "EDELOUT-999999"])
_leads_sheet = leads._sheet
leads._sheet = lambda timeout=None: _FakeSheet(_FakeWS(wide))
try:
    res2 = bagscreator.read_sheet(timeout=5)
finally:
    leads._sheet = _leads_sheet
ids = (res2.get("rows") or [{}])[0]["ids"]
ok("CX tak hi IDs (101)", len(ids) == 101, len(ids))
ok("row 2..1000 tak (999 rows)", len(res2.get("rows") or []) == 999,
   len(res2.get("rows") or []))
all_ids = [x for r in (res2.get("rows") or []) for x in r["ids"]]
ok("range ke bahar rows ignore", "EDELOUT-999998" not in all_ids and
   "EDELOUT-999999" not in all_ids, all_ids[-3:])

# refresh + status
_leads_sheet = leads._sheet
leads._sheet = lambda timeout=None: _FakeSheet(_FakeWS(fake_rows))
try:
    rf = bagscreator._refresh_now(timeout=5)
finally:
    leads._sheet = _leads_sheet
ok("_refresh_now ok", rf.get("ok") is True, rf)
ok("total = 5 bag IDs", rf.get("total") == 5, rf.get("total"))
ok("cells = 5 (raw)", rf.get("cells") == 5, rf.get("cells"))
st = bagscreator.status(refresh=False)
ok("status sheet_total = 5", st.get("sheet_total") == 5, st.get("sheet_total"))
ok("status sheet_cells = 5", st.get("sheet_cells") == 5, st.get("sheet_cells"))
ok("status me 2 hubs", st.get("hub_count") == 2, st.get("hub_count"))
hub_names = [h.get("hub") for h in (st.get("hubs") or [])]
ok("hub A (column A se)", "HUB-A" in hub_names, hub_names)
ok("hub prefix fallback (column A khaali)",
   "EDELKKL" in hub_names, hub_names)
ok("hub-wise total 3 + 2",
   sorted([h.get("total") for h in (st.get("hubs") or [])]) == [2, 3],
   [(h.get("hub"), h.get("total")) for h in (st.get("hubs") or [])])
ok("status me checked/checking fields",
   "checked" in st and "checking" in st, sorted(st))

# ── counts SCOPED: doosre bulk job ke numbers mix nahi hone chahiye ──────
_ids_file = bulkbags.IDS_FILE
_bulk_status = bulkbags.status
try:
    # doosra job chal raha hai (daily 5000 wala) - uske numbers ignore hone
    bulkbags.IDS_FILE = os.path.join(TMP, "other_ids.txt")
    with open(bulkbags.IDS_FILE, "w", encoding="utf-8") as f:
        f.write("OTHER-1\nOTHER-2\n")
    bulkbags.status = lambda: {"total": 5000, "done": 5000, "found": 4998,
                                "missing": 2, "running": True, "status": "done"}
    st2 = bagscreator.status(refresh=False)
    ok("doosre job ke counts mix nahi hue",
       st2.get("checked") == 0 and st2.get("found") == 0 and
       st2.get("missing") == 0 and st2.get("checking") == 0,
       {k: st2.get(k) for k in ("checked", "checking", "found", "missing")})
    ok("other_job_running flag", st2.get("other_job_running") is True, st2.get("other_job_running"))
    ok("running False (doosra job hai)", st2.get("running") is False, st2.get("running"))

    # ab apna job chal raha hai (current list = sheet IDs)
    bulkbags.IDS_FILE = os.path.join(TMP, "our_ids.txt")
    _our_ids = bagscreator.state().get("ids") or []
    with open(bulkbags.IDS_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(_our_ids) + "\n")
    bulkbags.status = lambda: {"total": 5, "done": 2, "found": 1, "missing": 1,
                                "running": True, "status": "running",
                                "phase": "multi", "ship_found": 0,
                                "ship_total": 0, "ship_done": 0, "errors": 0}
    st3 = bagscreator.status(refresh=False)
    ok("apna job: checked = done", st3.get("checked") == 2, st3.get("checked"))
    ok("apna job: checking = total - done", st3.get("checking") == 3,
       st3.get("checking"))
    ok("apna job: running True", st3.get("running") is True, st3.get("running"))
    ok("apna job: found/missing job ke", st3.get("found") == 1 and
       st3.get("missing") == 1, (st3.get("found"), st3.get("missing")))
finally:
    bulkbags.IDS_FILE = _ids_file
    bulkbags.status = _bulk_status

# sheet unavailable -> clean error (no crash)
_leads_sheet = leads._sheet
leads._sheet = lambda timeout=None: (_ for _ in ()).throw(
    RuntimeError("sheet down"))
try:
    bad = bagscreator.read_sheet(timeout=5)
finally:
    leads._sheet = _leads_sheet
ok("sheet down -> ok=False + error", bad.get("ok") is False and bad.get("error"),
   bad)

# ═══════════════════════════════════════════ 3) API routes
print("\n=== 3) /api/bags-creator routes ===")

r = client.get("/api/bags-creator")
b = r.get_json() or {}
ok("GET 200", r.status_code == 200, r.status_code)
ok("creator object", isinstance(b.get("creator"), dict), b)
c = b.get("creator") or {}
ok("creator: sheet_total", "sheet_total" in c, sorted(c))
ok("creator: checked/checking", "checked" in c and "checking" in c, sorted(c))
ok("creator: hubs list", isinstance(c.get("hubs"), list), type(c.get("hubs")))

r = client.post("/api/bags-creator/refresh")
ok("POST refresh 200", r.status_code == 200, r.status_code)

# start -> sheet unavailable -> 400 + clean error (no crash)
_leads_sheet = leads._sheet
leads._sheet = lambda timeout=None: (_ for _ in ()).throw(
    RuntimeError("sheet down"))
try:
    r = client.post("/api/bags-creator/start", json={})
finally:
    leads._sheet = _leads_sheet
ok("POST start (sheet down) 400", r.status_code == 400, r.status_code)
ok("start error message", (r.get_json() or {}).get("error"), r.get_json())

# ═══════════════════════════════════════════ 4) UI markers
print("\n=== 4) UI markers ===")

html = io.open(os.path.join(APP, "templates", "index.html"),
               encoding="utf-8").read()
js = io.open(os.path.join(APP, "static", "js", "app.js"),
             encoding="utf-8").read()
css = io.open(os.path.join(APP, "static", "css", "app.css"),
              encoding="utf-8").read()

for marker, name in (
        ('id="bcKpis"', "bags_creator KPI row"),
        ('id="bcHubTbl"', "bags_creator hub table"),
        ('id="bcStartBtn"', "start checking button"),
        ('id="bcRefreshBtn"', "sheet refresh button"),
        ('bags_creator — Google Sheet bag IDs', "card title"),
        ('class="modal-box wide"', "wide modal")):
    ok("HTML: %s" % name, marker in html, marker[:40])

for marker, name in (
        ("async function loadBagsCreator()", "bags_creator loader"),
        ("function bcPoll(", "bags_creator auto-poll"),
        ("data-sort=\"cod\"", "sortable column header"),
        ("id=\"dpOrdStatus\"", "status filter"),
        ("id=\"dpOrdPin\"", "pincode filter"),
        ("id=\"dpOrdHub\"", "hub filter"),
        ("id=\"dpOrdBridgeF\"", "bridge filter"),
        ("id=\"dpOrdFrom\"", "date from filter"),
        ("id=\"dpOrdTo\"", "date to filter"),
        ("id=\"dpOrdDir\"", "asc/desc toggle"),
        ("id=\"dpOrdRemoveSel\"", "remove call (selected)"),
        ("id=\"dpOrdUnassignSel\"", "unassign (selected)"),
        ("id=\"dpOrdZipSel\"", "zip selected"),
        ("async function dpRemoveSelected(", "bulk remove helper"),
        ("o.bridge_display", "per-order bridge column")):
    ok("JS: %s" % name, marker in js, marker[:40])

ok("CSS: .modal-box.wide", ".modal-box.wide" in css)
ok("CSS: .dp-toolbar", ".dp-toolbar" in css)
ok("CSS: .dp-actions", ".dp-actions" in css)
ok("CSS: th.sortable", "th.sortable" in css)

print("\n" + "=" * 76)
print("ROUND 12 RESULT : PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
