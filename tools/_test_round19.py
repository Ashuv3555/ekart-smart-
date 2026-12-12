"""OFFLINE TEST - ROUND 19 (12-Dec) "Delete all" one-click buttons.

User rule: "Exclusions page par ek button chaiye - one click all bags
delete ho jaye, aur alag ek button se one click all shipments delete ho
jaye."

Covers:
  1) preview_all('bags' / 'shipments') - counts, kuch delete nahi hota
  2) confirm guard - "DELETE" ke bina kuch nahi hota
  3) purge_all('bags')      - saare bag IDs gone, shipments SAFE
  4) purge_all('shipments') - shipments + items + PII + assignments +
                              status + calls + bridge gone, bag records
                              bache (links khaali)
  5) backup files likhi jaati hain
  6) app routes + UI buttons (markers)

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

TMP = tempfile.mkdtemp(prefix="ekart_round19_")
PRIV = os.path.join(TMP, "private")
DATA = os.path.join(TMP, "data")
os.environ["EKART_PRIVATE_DIR"] = PRIV
os.environ["EKART_DATA_DIR"] = DATA
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.makedirs(PRIV, exist_ok=True)
os.makedirs(DATA, exist_ok=True)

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


from core import purge, sq, store  # noqa: E402

BAGS_FILE = os.path.join(DATA, "bags.json")


def seed_bags():
    bags = [{"bag_tracking_id": "BAGAAA-000001",
             "shipment_ids": ["DELALL0000001", "DELALL0000002"],
             "shipment_count": 2},
            {"bag_tracking_id": "BAGAAA-000002",
             "shipment_ids": ["DELALL0000003"],
             "shipment_count": 1}]
    index = {}
    for b in bags:
        for s in b["shipment_ids"]:
            index.setdefault(s, []).append(b["bag_tracking_id"])
    with io.open(BAGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"bags": bags, "index": index, "count": len(bags),
                   "unique_shipments": len(index)}, f)
    store.load(force=True)


def seed_data():
    sq.upsert_shipments([
        {"shipment_id": "DELALL0000001", "status": "In_Transit",
         "delivery_hub": "H1", "row_json": "{}",
         "item_names": "Item One"},
        {"shipment_id": "DELALL0000002", "status": "Undelivered",
         "delivery_hub": "H1", "row_json": "{}"},
        {"shipment_id": "DELALL0000003", "status": "In_Transit",
         "delivery_hub": "H1", "row_json": "{}"},
    ])
    sq.upsert_items([{"shipment_id": "DELALL0000001", "item_key": "k1",
                       "item_name": "Item One", "qty": 1}])
    try:
        sq.upsert_details({"DELALL0000001": {"name": "Test",
                                              "address": "Delhi"}})
    except Exception:
        pass
    for name, key, doc in (
            ("bridge.json", "bridge", {"bridge": {
                "DELALL0000001": {"bridge": "1800000000",
                                  "date": "2026-12-12"}}}),
            ("lead_status.json", "status", {"status": {
                "DELALL0000001": {"status": "called"}}}),
            ("assignments.json", "assignments", {"assignments": {
                "DELALL0000001": {"dp": "999999999"}}}),
            ("calls.json", "calls", {"calls": {
                "DELALL0000001": [{"at": "2026-12-12", "status": "ok"}]}}),
            ("detail_pii.json", "detail", {"detail": {
                "DELALL0000001": {"name": "Test"}}})):
        with io.open(os.path.join(PRIV, name), "w", encoding="utf-8") as f:
            json.dump(doc, f)
    seed_bags()


seed_data()

# ═════════════════════════════════════════════════════ 1) PREVIEW
section("1) PREVIEW - counts (delete nahi hota)")
pv_b = purge.preview_all("bags")
ok("preview bags ok", pv_b.get("ok") is True, pv_b)
ok("preview bags: bag count", int(pv_b.get("bags") or 0) == 2, pv_b)
ok("preview bags: links count", int(pv_b.get("bag_links") or 0) == 3, pv_b)
ok("preview bags: shipment count", int(pv_b.get("shipments") or 0) == 3, pv_b)

pv_s = purge.preview_all("shipments")
ok("preview shipments ok", pv_s.get("ok") is True, pv_s)
ok("preview shipments: shipment count", int(pv_s.get("shipments") or 0) == 3,
   pv_s)
ok("preview bad kind rejected",
   purge.preview_all("xyz").get("ok") is False, purge.preview_all("xyz"))

ok("preview se kuch delete nahi hua", sq.shipment_count() == 3,
   sq.shipment_count())

# ═════════════════════════════════════════════════════ 2) CONFIRM GUARD
section("2) CONFIRM GUARD - 'DELETE' ke bina kuch nahi hota")
r_bad = purge.purge_all("bags", confirm="", background=False)
ok("bags: confirm ke bina reject", r_bad.get("ok") is False, r_bad)
ok("bags: confirm ke baad bhi bags safe", sq.shipment_count() == 3 and
   int(purge._bag_stats()[0]) == 2, purge._bag_stats())
r_bad2 = purge.purge_all("shipments", confirm="yes", background=False)
ok("shipments: confirm ke bina reject", r_bad2.get("ok") is False, r_bad2)
ok("shipments: confirm ke baad bhi data safe", sq.shipment_count() == 3,
   sq.shipment_count())

# ═════════════════════════════════════════════════════ 3) DELETE ALL BAGS
section("3) DELETE ALL BAG IDs (shipments safe)")
r = purge.purge_all("bags", confirm="DELETE", background=False)
ok("bags delete ok", r.get("ok") is True, r)
ok("bags: deleted count", int((r.get("deleted") or {}).get("bags") or 0) == 2,
   r.get("deleted"))
ok("bags: list khaali", purge._bag_stats()[0] == 0, purge._bag_stats())
ok("bags: shipment data SAFE", sq.shipment_count() == 3, sq.shipment_count())
ok("bags: items SAFE", sq.item_count() == 1, sq.item_count())
ok("bags: backup file likhi gayi",
   bool(r.get("backup")) and os.path.exists(r.get("backup") or ""),
   r.get("backup"))
with io.open(BAGS_FILE, encoding="utf-8") as f:
    doc = json.load(f)
ok("bags.json khaali", not doc.get("bags") and not doc.get("index"), doc)

# ═════════════════════════════════════════════════════ 4) DELETE ALL SHIP
section("4) DELETE ALL SHIPMENTS")
seed_data()                      # wapas data bhar do
r2 = purge.purge_all("shipments", confirm="DELETE", background=False)
ok("shipments delete ok", r2.get("ok") is True, r2)
d2 = r2.get("deleted") or {}
ok("shipments: deleted count", int(d2.get("shipments") or 0) == 3, d2)
ok("shipments: items deleted", int(d2.get("items") or 0) >= 1, d2)
ok("shipments: table khaali", sq.shipment_count() == 0, sq.shipment_count())
ok("shipments: item rows khaali", sq.item_count() == 0, sq.item_count())
try:
    ok("shipments: PII khaali", sq.detail_count() == 0, sq.detail_count())
except Exception as e:
    ok("shipments: PII khaali", False, str(e))
for name, key in (("bridge.json", "bridge"),
                  ("lead_status.json", "status"),
                  ("assignments.json", "assignments"),
                  ("calls.json", "calls")):
    path = os.path.join(PRIV, name)
    try:
        with io.open(path, encoding="utf-8") as f:
            doc = json.load(f)
        n = len(doc.get(key) or {})
    except Exception:
        n = 0
    ok("shipments: %s khaali" % name, n == 0, "%s=%s" % (name, n))
bags_left, links_left = purge._bag_stats()
ok("shipments: bag records bache", bags_left == 2, bags_left)
ok("shipments: bag links khaali", links_left == 0, links_left)
ok("shipments: backup file likhi gayi",
   bool(r2.get("backup")) and os.path.exists(r2.get("backup") or ""),
   r2.get("backup"))

# ═════════════════════════════════════════════════════ 5) JOB STATUS
section("5) JOB STATUS")
js = purge.all_job_status()
ok("job status me kind hai", js.get("kind") == "shipments", js)
ok("job status state done", js.get("state") == "done", js)

# ═════════════════════════════════════════════════════ 6) UI + ROUTES
section("6) UI + API routes")
app_py = open(os.path.join(APP, "app.py"), encoding="utf-8").read()
tpl = open(os.path.join(APP, "templates", "index.html"),
           encoding="utf-8").read()
jsf = open(os.path.join(APP, "static", "js", "app.js"),
           encoding="utf-8").read()
ok("route: purge-all-preview", "/api/data/purge-all-preview" in app_py)
ok("route: purge-all", '"/api/data/purge-all"' in app_py)
ok("route: purge-all/status", "/api/data/purge-all/status" in app_py)
ok("UI: delete all bag ids button", "delAllBagsBtn" in tpl)
ok("UI: delete all shipments button", "delAllShipmentsBtn" in tpl)
ok("UI: buttons exclusions view me", 'id="view-exclusions"' in tpl and
   tpl.index("delAllBagsBtn") > tpl.index('id="view-exclusions"'))
ok("JS: delAllRun wired", "delAllRun" in jsf and "delAllBagsBtn" in jsf)
ok("JS: confirm dialog hai", "confirm(what" in jsf or "confirm(" in jsf)

shutil.rmtree(TMP, ignore_errors=True)
print("\nROUND 19 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
