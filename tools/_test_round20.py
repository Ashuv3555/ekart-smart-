"""OFFLINE TEST - ROUND 20 (12-Dec) "Delete all" DURABILITY (restart-safe).

BUG (12-Dec): "Delete all shipments" SQLite rows delete karti thi, lekin
legacy `data/shipments.json` / `data/items.json` files bachte the.
`store._ensure_migrated()` -> `sq.migrate_from_json()` tab SQLite khaali
ho aur legacy JSON me rows mile to WAPAS unhe import kar deta tha ->
server restart ke baad purana data ZINDA ho jaata tha (RESURRECTION).

Ye test:
  1) legacy JSON rows -> wipe -> legacy JSON khaali + private backup
  2) `sq.migrate_from_json()` -> kuch re-import NAHI hota
  3) "restart" simulate (naya store load) -> data wapas nahi aata
  4) bags wipe -> store.reload() ke baad bhi bags khaali rehte hain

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

TMP = tempfile.mkdtemp(prefix="ekart_round20_")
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

SHIP_JSON = os.path.join(DATA, "shipments.json")
ITEM_JSON = os.path.join(DATA, "items.json")
BAGS_FILE = os.path.join(DATA, "bags.json")


def seed_legacy():
    """Legacy JSON + SQLite + bags - sab ek saath."""
    legacy_ship = {"shipments": [
        {"shipment_id": "LEGACY000001", "status": "In_Transit"},
        {"shipment_id": "LEGACY000002", "status": "Delivered"}],
        "count": 2}
    legacy_item = {"items": [
        {"shipment_id": "LEGACY000001", "item_key": "li1",
         "item_name": "Legacy Item", "qty": 1}], "count": 1}
    with io.open(SHIP_JSON, "w", encoding="utf-8") as f:
        json.dump(legacy_ship, f)
    with io.open(ITEM_JSON, "w", encoding="utf-8") as f:
        json.dump(legacy_item, f)
    sq.upsert_shipments([
        {"shipment_id": "LEGACY000001", "status": "In_Transit",
         "row_json": "{}"},
        {"shipment_id": "LEGACY000002", "status": "Delivered",
         "row_json": "{}"}])
    sq.upsert_items([{"shipment_id": "LEGACY000001", "item_key": "li1",
                       "item_name": "Legacy Item", "qty": 1}])
    bags = [{"bag_tracking_id": "BAGDUR-000001",
             "shipment_ids": ["LEGACY000001"], "shipment_count": 1}]
    with io.open(BAGS_FILE, "w", encoding="utf-8") as f:
        json.dump({"bags": bags,
                   "index": {"LEGACY000001": ["BAGDUR-000001"]},
                   "count": 1, "unique_shipments": 1}, f)
    store.load(force=True)


# ═════════════════════════════════════════════ 1) SEED
section("1) SEED - legacy JSON + SQLite + bags")
seed_legacy()
ok("SQLite me 2 shipments", sq.shipment_count() == 2, sq.shipment_count())
ok("legacy shipments.json me 2 rows",
   len(json.load(io.open(SHIP_JSON, encoding="utf-8"))["shipments"]) == 2)
ok("bags me 1 record", purge._bag_stats()[0] == 1, purge._bag_stats())

# ═════════════════════════════════════════════ 2) WIPE
section("2) DELETE ALL SHIPMENTS - legacy JSON bhi clear")
r = purge.purge_all("shipments", confirm="DELETE", background=False)
ok("wipe ok", r.get("ok") is True, r)
ok("SQLite shipments 0", sq.shipment_count() == 0, sq.shipment_count())
ok("SQLite items 0", sq.item_count() == 0, sq.item_count())

with io.open(SHIP_JSON, encoding="utf-8") as f:
    doc = json.load(f)
ok("legacy shipments.json khaali", not doc.get("shipments"), doc)
with io.open(ITEM_JSON, encoding="utf-8") as f:
    doc = json.load(f)
ok("legacy items.json khaali", not doc.get("items"), doc)

lj = r.get("legacy_json_cleared") or {}
ok("legacy clear flag true", lj.get("shipments") is True and
   lj.get("items") is True, lj)
ok("legacy private backup bana",
   bool(lj.get("shipments_backup")) and
   os.path.exists(lj.get("shipments_backup") or ""), lj)

# ═════════════════════════════════════════════ 3) NO RESURRECTION
section("3) RESTART-SIMULATION - data wapas nahi aana chahiye")
mig = sq.migrate_from_json(DATA)
ok("migrate_from_json kuch nahi laaya",
   int((mig or {}).get("shipments") or 0) == 0, mig)
ok("shipment_count ab bhi 0", sq.shipment_count() == 0, sq.shipment_count())
ok("item_count ab bhi 0", sq.item_count() == 0, sq.item_count())

# "restart" = naya process jaisa: cache clear + fresh load
store.clear_cache()
st = store.load(force=True)
ok("store reload ke baad 0 shipments",
   sq.shipment_count() == 0, sq.shipment_count())

# ═════════════════════════════════════════════ 4) BAGS DURABILITY
section("4) DELETE ALL BAGS - store reload ke baad bhi khaali")
r2 = purge.purge_all("bags", confirm="DELETE", background=False)
ok("bags wipe ok", r2.get("ok") is True, r2)
store.clear_cache()
st = store.load(force=True)
ok("bags list khaali", not (st.get("bags") or []), len(st.get("bags") or []))
ok("bags index khaali", not (st.get("bag_index") or {}),
   st.get("bag_index"))
ok("shipment data SAFE (bags wipe)", sq.shipment_count() == 0,
   sq.shipment_count())

# ═════════════════════════════════════════════ 5) EMPTY / NO-OP
section("5) EMPTY DATA - no-op safe")
r3 = purge.purge_all("shipments", confirm="DELETE", background=False)
ok("empty wipe ok", r3.get("ok") is True, r3)
ok("empty wipe me 0 deleted", int((r3.get("deleted") or {}).get(
    "shipments") or 0) == 0, r3.get("deleted"))
r4 = purge.purge_all("bags", confirm="DELETE", background=False)
ok("empty bags wipe ok", r4.get("ok") is True, r4)
ok("empty bags wipe me 0 deleted", int((r4.get("deleted") or {}).get(
    "bags") or 0) == 0, r4.get("deleted"))

shutil.rmtree(TMP, ignore_errors=True)
print("\nROUND 20 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
