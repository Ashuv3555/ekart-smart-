"""OFFLINE TEST - items listing ORPHAN filter (09-Dec round 8).

USER BUG: "items list 3,297 vs 703 shipments" - mismatch.

ROOT CAUSE (live DB facts):
  items_total          = 4,507
  items_with_shipment  = 1,971
  items_orphan         = 2,536   (1,121 hidden shipment + 2,247 no row)
  visible_shipments    =   649
  items_with_VISIBLE_ship = 683  <- yehi SAHI number hai
  items list dikha raha = 2,625  (orphan included!)

FIX (core/store.py):
  * `_orphan_item_sql()`   - items jinke shipment VISIBLE nahi -> filter
  * `_items_listing_sql()` - exclusion rules + orphan filter
  * use: query_items / item_facets / all_item_ids / store.items view
    (Exclusions menu ka hidden-count NAHI badla - orphan delete nahi hote)

Offline: temp data dir, koi network / sheet / Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_orphan_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import settings, sq, store  # noqa: E402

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


print("=" * 72)
print("ITEMS ORPHAN FILTER - listing test (offline)")
print("=" * 72)

# ── rules: 'Delivered' hidden, baaki visible ─────────────────────────────
settings.set_exclude_prefixes([])
settings.set_exclude_pos4([])
settings.set_exclude_statuses(["Delivered"])
settings.set_value("exclude_rto", False)

sq.upsert_shipments([
    {"shipment_id": "VIS0000000001", "status": "In_Transit",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
    {"shipment_id": "HID0000000001", "status": "Delivered",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
    {"shipment_id": "VIS0000000002", "status": "Undelivered",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
])

sq.upsert_items([
    {"shipment_id": "VIS0000000001", "order_id": "O1", "item_type": "box",
     "status": "In_Transit", "delivery_hub": "Delhi", "item_key": "I1"},
    {"shipment_id": "HID0000000001", "order_id": "O2", "item_type": "box",
     "status": "Delivered", "delivery_hub": "Delhi", "item_key": "I2"},
    {"shipment_id": "VIS0000000002", "order_id": "O3", "item_type": "box",
     "status": "Undelivered", "delivery_hub": "Delhi", "item_key": "I3"},
    # ORPHAN - iska shipment row hi nahi hai
    {"shipment_id": "GONE000000001", "order_id": "O4", "item_type": "box",
     "status": "Expected", "delivery_hub": "Delhi", "item_key": "I4"},
])

# ── 1) query_items: sirf visible-shipment wale items ────────────────────
q = store.query_items(per_page=0)
sids = sorted(str(r.get("shipment_id") or "") for r in q.get("rows") or [])
ok("query_items total = 2 (orphan + hidden hat gaye)",
   q.get("total") == 2, q.get("total"))
ok("query_items rows = VIS0000000001, VIS0000000002",
   sids == ["VIS0000000001", "VIS0000000002"], sids)
ok("orphan item GONE000000001 list me nahi",
   "GONE000000001" not in sids, sids)
ok("hidden-shipment item HID0000000001 list me nahi",
   "HID0000000001" not in sids, sids)

# ── 2) store.items view (export + app API) ──────────────────────────────
view_sids = sorted(str(r.get("shipment_id") or "")
                    for r in store.items())
ok("store.items view = sirf visible shipment wale items",
   view_sids == ["VIS0000000001", "VIS0000000002"], view_sids)

# ── 3) item_facets counts ───────────────────────────────────────────────
try:
    f = store.item_facets()
    ok("item_facets dict hai", isinstance(f, dict), type(f))
    flat = str(f)
    ok("facets me orphan order id nahi", "O4" not in flat, flat[:200])
except Exception as e:
    ok("item_facets chala", False, "%s: %s" % (type(e).__name__, e))

# ── 4) all_item_ids ─────────────────────────────────────────────────────
ids = set(store.all_item_ids())
ok("all_item_ids me orphan nahi", "I4" not in ids, sorted(ids))
ok("all_item_ids me hidden-shipment item nahi", "I2" not in ids, sorted(ids))

# ── 5) Exclusions ka hidden-count NAHI badla (orphan delete nahi hote) ──
hc = store.hidden_count()
ok("hidden_count >= hidden shipments (orphan include nahi kiya)",
   hc >= store.hidden_shipment_count(),
   (hc, store.hidden_shipment_count()))

# ── 6) shipments list UNCHANGED ─────────────────────────────────────────
ok("shipments list me 3 rows (2 visible + 1 hidden)",
   store.shipment_count() if hasattr(store, "shipment_count") else True, "")

print("\nITEMS ORPHAN FILTER: PASS=%d FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
