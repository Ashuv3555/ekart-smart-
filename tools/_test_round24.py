"""OFFLINE TEST - ROUND 24 (12-Dec).

BRIDGE NUMBER - per-order bridge STRICT.

User complaint: "delivery boy app me DAWC2612070446 par bridge number
dikha rahi hai, iska product abhi add hua hai, is tracking ID ka bridge
number to bana hi nahi hai - fir bhi dikha rahi hai. Web par nahi dikhta."

Root cause: app.py::_lead_row per-order bridge ke fallback me
  (a) HUB ka bridge  (ops.bridge_for_hub)
  (b) DP/TC ka "side" bridge (advance.bridge_record)
use kar raha tha. Dono KISI AUR shipment ke bridge hote hain - delivery
boy us number se dial karke GALAT customer ko call kar sakta tha.

Checks:
  1) order ka APNA aaj-ka bridge  -> app row me wahi (number + PIN)
  2) order ka apna bridge NAHI   -> app row me KHAALI (no hub / no side)
  3) fallback info BACHI RAHE    -> side_bridge_display / hub_bridge_display
  4) stale (kal ka) bridge        -> expose nahi hota
  5) WEB path (sirf order ka apna) -> app se SAME
  6) side bridge ka source shipment track hota hai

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

TMP = tempfile.mkdtemp(prefix="ekart_round24_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "round24test"
os.environ["EKART_ADMIN_PASS"] = "round24test123"
os.environ["EKART_RELAY_SECRET"] = "round24-test-secret"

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
print("ROUND 24 - per-order bridge STRICT (galat shipment ka number BAND)")
print("=" * 76)

from core import (advance, bridgevalid, ingest, leads, ops, sq,  # noqa: E402
                  store)

ops.create_app_user("DP One", DP1, "pass1234", role="dp")
leads.save_team([
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
])

sq.upsert_shipments_and_items(
    [
        {"shipment_id": "R24_001", "status": "Undelivered", "delivery_hub": "H1",
         "current_hub": "H1", "delivery_pincode": "110059", "total_price": 500,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R24_002", "status": "Undelivered", "delivery_hub": "H1",
         "current_hub": "H1", "delivery_pincode": "110059", "total_price": 600,
         "status_group": "UNDELIVERED"},
        {"shipment_id": "R24_003", "status": "Undelivered", "delivery_hub": "H2",
         "current_hub": "H2", "delivery_pincode": "110078", "total_price": 700,
         "status_group": "UNDELIVERED"},
    ],
    [
        {"shipment_id": "R24_001", "item_id": "i1", "order_id": "o1",
         "item_type": "General", "item_description": "Massage Gel",
         "total_price": 500, "delivery_hub": "H1"},
        {"shipment_id": "R24_002", "item_id": "i2", "order_id": "o2",
         "item_type": "General", "item_description": "Massage Gel",
         "total_price": 600, "delivery_hub": "H1"},
        {"shipment_id": "R24_003", "item_id": "i3", "order_id": "o3",
         "item_type": "General", "item_description": "Vacuum Cleaner",
         "total_price": 700, "delivery_hub": "H2"},
    ],
)
store.load(force=True)

# ── setup: order ka bridge + DP ka side bridge + hub ka bridge ───────────
ingest.merge_bridge({"R24_001": {"bridge": "08069617777", "pin": "101",
                                 "source": "get-bridge-details"}},
                    store.DATA_DIR)
advance.set_bridges("dp", DP1, {"R24_001": {"bridge": "09999999999",
                                            "pin": "999"}})
ops.set_hub("H1", dp=DP1, dp_name="DP One", bridge="18001234567", pin="1234",
            by="admin")

leads.save_assignments({
    "R24_001": {"dp": DP1, "tc": "", "at": "", "by": "test"},
    "R24_002": {"dp": DP1, "tc": "", "at": "", "by": "test"},
    "R24_003": {"dp": DP1, "tc": "", "at": "", "by": "test"},
})

import app as APPMOD  # noqa: E402

bm = ingest.read_bridge(store.DATA_DIR) or {}

print("\n=== 1) order ka APNA bridge -> app me wahi dikhe ===")
r1 = APPMOD._lead_row("R24_001")
ok("per-order bridge number", r1.get("bridge") == "08069617777",
   r1.get("bridge"))
ok("per-order bridge PIN", r1.get("bridge_pin") == "101", r1.get("bridge_pin"))
ok("bridge_display single (number,pin)",
   r1.get("bridge_display") == "08069617777,101", r1.get("bridge_display"))
ok("bridge_source = order ka apna",
   r1.get("bridge_source") == "get-bridge-details", r1.get("bridge_source"))

print("\n=== 2) order ka apna bridge NAHI -> app me KHAALI (no fallback) ===")
r2 = APPMOD._lead_row("R24_002")
ok("R24_002 bridge blank (side bridge leak nahi hona chahiye)",
   r2.get("bridge") == "", r2.get("bridge"))
ok("R24_002 bridge_pin blank", r2.get("bridge_pin") == "",
   r2.get("bridge_pin"))
ok("R24_002 bridge_display blank", r2.get("bridge_display") == "",
   r2.get("bridge_display"))
ok("R24_002 bridge_source blank", r2.get("bridge_source") == "",
   r2.get("bridge_source"))

print("\n=== 3) fallback info ALAG fields me bachi rahe ===")
ok("side_bridge_display available",
   r2.get("side_bridge_display") == "09999999999,999",
   r2.get("side_bridge_display"))
ok("hub_bridge_display available",
   r2.get("hub_bridge_display") == "18001234567,1234",
   r2.get("hub_bridge_display"))
ok("hub ka bridge bhi order ke against nahi lagta",
   r2.get("bridge") != "18001234567", r2.get("bridge"))
ok("R24_003 (other hub, no bridge) bhi blank",
   APPMOD._lead_row("R24_003").get("bridge") == "",
   APPMOD._lead_row("R24_003").get("bridge"))

print("\n=== 4) stale bridge (kal ka) expose nahi hota ===")
# ⚠️ merge_bridge date ko aaj ka stamp kar deta hai (by design) - stale
#    record simulate karne ke liye bridge.json file direct likhte hain.
import json  # noqa: E402
from core import paths  # noqa: E402
_bp = os.path.join(paths.PRIVATE_DIR, "bridge.json")
with io.open(_bp, encoding="utf-8") as f:
    _raw = json.load(f)
_raw.setdefault("bridge", {})["R24_003"] = {
    "bridge": "08000000000", "pin": "000", "source": "get-bridge-details",
    "date": "2000-01-01"}
with io.open(_bp, "w", encoding="utf-8") as f:
    json.dump(_raw, f)
r3 = APPMOD._lead_row("R24_003")
ok("stale bridge -> blank", r3.get("bridge") == "", r3.get("bridge"))
ok("stale bridge -> display blank", r3.get("bridge_display") == "",
   r3.get("bridge_display"))
_bm2 = ingest.read_bridge(store.DATA_DIR) or {}
ok("stale record read_bridge se hat gaya", "R24_003" not in _bm2,
   list(_bm2.keys())[:8])

print("\n=== 5) WEB path app se SAME (sirf order ka apna bridge) ===")
_bm = ingest.read_bridge(store.DATA_DIR) or {}


def _web_bridge(sid):
    view = bridgevalid.active((_bm or {}).get(sid) or {})
    return {"bridge": view.get("bridge") or "",
            "pin": view.get("pin") or "",
            "display": view.get("display") or ""}


w1 = _web_bridge("R24_001")
w2 = _web_bridge("R24_002")
ok("web R24_001 == app R24_001",
   w1["display"] == r1.get("bridge_display"), (w1, r1.get("bridge_display")))
ok("web R24_002 blank == app R24_002 blank",
   w2["display"] == "" and r2.get("bridge_display") == "",
   (w2, r2.get("bridge_display")))

print("\n=== 6) side bridge ka source shipment track hota hai ===")
rec = advance.bridge_record("dp", DP1)
ok("side bridge shipment_id recorded", rec.get("shipment_id") == "R24_001",
   rec.get("shipment_id"))
ok("side bridge aaj ka (valid)",
   rec.get("bridge") == "09999999999" and not rec.get("expired"), rec)

print("\n=== 7) app response payload me naye fields ===")
ok("row me hub_bridge field hai", "hub_bridge" in r2, list(r2.keys())[:5])
ok("row me side_bridge field hai", "side_bridge" in r2, list(r2.keys())[:5])

print("\n" + "=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
