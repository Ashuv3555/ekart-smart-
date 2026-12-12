"""ROUND 23 - STRICT delivery-boy assignment + PER-ITEM stock gate.

USER RULE (12-Dec):
  "delivery boy ko jo pincode assign huye hai vo shipment aayegi pr isme
   se bhi vo shipment aayegi usko jo stock humare pass available hai or
   dono match hoty jab vo shipment delivery boy ko assign hoti hai
   automatic" + "item name match hua toh vo product aayega hume product
   match keyword se khelna hai"

=> DP assignment tabhi hoti hai jab:
   (1) shipment ka pincode us DP ke area me ho, AND
   (2) shipment ka har product stock me AVAILABLE ho.
   Dono me se ek bhi na mile -> koi delivery boy assign NAHI
   (calls / telecaller assignment chalti rahegi).

Checks:
  1) stockgate.check_items - per-item keyword matching (multi-item)
  2) stockgate.gate_rows / gate_ids - items-table line items use
  3) leads.auto_assign - pincode match + stock = DP; warna koi DP nahi
  4) advance.assign_rows - pincode-only (round-robin fallback BAND)
  5) advance.auto_assign_dp - hub fallback BAND, no_pincode_dp count
  6) capacity.enforce - doosre DP par shift BAND (strict pincode rule)
  7) pinwatch - hub-based assignment bhi pincode mismatch par hatta hai

Offline: temp data/private dirs, fake products list, koi network nahi.
"""
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="ekart_round23_")
DATA = os.path.join(TMP, "data")
PRIVATE = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = DATA
os.environ["EKART_PRIVATE_DIR"] = PRIVATE
os.environ["EKART_AUTOPULL"] = "0"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_CSRF_FILE_CACHE"] = "0"
os.makedirs(DATA, exist_ok=True)
os.makedirs(PRIVATE, exist_ok=True)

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


def section(name):
    print("\n=== %s ===" % name)


from core import advance, capacity, dpareas, leads, pinwatch  # noqa: E402
from core import ingest, products, sq, stockgate, store            # noqa: E402

# Test-only mobiles start with 5 so the repository PII scanner does not
# treat them as real 10-digit Indian staff numbers.
DP1 = "5000000001"
DP2 = "5000000002"
TC1 = "5000000003"

PIN_DP1 = "700001"
PIN_DP2 = "700002"
PIN_NONE = "700099"

leads.save_team([
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
    {"mobile": DP2, "name": "DP Two", "role": "dp", "active": True},
    {"mobile": TC1, "name": "TC One", "role": "tc", "active": True},
])
dpareas.save_area(DP1, name="DP One", pincodes=[PIN_DP1], active=True)
dpareas.save_area(DP2, name="DP Two", pincodes=[PIN_DP2], active=True)

# ── fake product list (stock gate) ─────────────────────────────────────────
FAKE_PRODUCTS = [
    {"keyword": "polo tshirt", "key": "polo tshirt", "category": "clothes",
     "available": True, "qty": 5, "note": ""},
    {"keyword": "water bottle", "key": "water bottle", "category": "kitchen",
     "available": True, "qty": 5, "note": ""},
    {"keyword": "out of stock item", "key": "out of stock item",
     "category": "misc", "available": False, "qty": 0, "note": ""},
    {"keyword": "unknown stock item", "key": "unknown stock item",
     "category": "misc", "available": None, "qty": None, "note": ""},
]
_real_products = products.products
products.products = lambda max_age=None: [dict(p) for p in FAKE_PRODUCTS]
stockgate._IDX_CACHE["at"] = 0.0
stockgate._IDX_CACHE["items"] = None
stockgate._IDX_CACHE["idx"] = None


def reset_stock_cache():
    stockgate._IDX_CACHE["at"] = 0.0
    stockgate._IDX_CACHE["items"] = None
    stockgate._IDX_CACHE["idx"] = None


def shipment(sid, pin="", item="", hub=""):
    return {"shipment_id": sid, "status": "In_Transit",
            "delivery_pincode": pin, "delivery_hub": hub,
            "item_names": item, "total_price": 100}


try:
    # ══════════════════════════════════════════════════════════════════
    section("1) stockgate.check_items - per-item keyword matching")
    c1 = stockgate.check_items(["Blue Polo TShirt Half Sleeve Men"])
    ok("single in-stock item -> allowed", c1.get("ok") is True, c1)
    c2 = stockgate.check_items(["Blue Polo TShirt Half Sleeve Men",
                                 "Stainless Steel Out Of Stock Item"])
    ok("multi-item: ek item out-of-stock -> BLOCKED",
       c2.get("ok") is False and c2.get("reason") == stockgate.REASON["out_of_stock"],
       c2)
    ok("multi-item: blocked item ka naam report hua",
       any("Out Of Stock" in (b.get("item") or "")
           for b in (c2.get("blocked_items") or [])), c2)
    c3 = stockgate.check_items(["Polo TShirt", "Water Bottle"])
    ok("multi-item: dono in stock -> allowed", c3.get("ok") is True, c3)
    c4 = stockgate.check_items([])
    ok("item name hi nahi -> strict BLOCK (no_item)",
       c4.get("ok") is False and c4.get("reason") == stockgate.REASON["no_item"],
       c4)
    c5 = stockgate.check_items(["Totally Unknown Gadget Xyz"])
    ok("product list me nahi -> BLOCK (not_in_list)",
       c5.get("ok") is False and c5.get("reason") == stockgate.REASON["not_in_list"],
       c5)
    c6 = stockgate.check_items(["Unknown Stock Item"])
    ok("stock status unknown -> BLOCK (unknown_stock)",
       c6.get("ok") is False
       and c6.get("reason") == stockgate.REASON["unknown_stock"], c6)
    ok("split_item_text - ' | ' se split (comma nahi)",
       stockgate.split_item_text("Glue + Brush Roof, Bat | Safety Gloves")
       == ["Glue + Brush Roof, Bat", "Safety Gloves"],
       stockgate.split_item_text("Glue + Brush Roof, Bat | Safety Gloves"))

    # ══════════════════════════════════════════════════════════════════
    section("2) gate_rows / gate_ids - ASLI items-table line items")
    # shipment + 2 item rows (ek out-of-stock) -> BLOCKED
    sq.upsert_shipments([{"shipment_id": "R23MULTI", "total_price": 100,
                           "item_names": "Blue Polo TShirt | Out Of Stock Item",
                           "status": "In_Transit"}])
    sq.upsert_items([{"item_key": "R23MULTI-1", "shipment_id": "R23MULTI",
                       "item_description": "Blue Polo TShirt"},
                      {"item_key": "R23MULTI-2", "shipment_id": "R23MULTI",
                       "item_description": "Out Of Stock Item"}])
    store.clear_cache()
    _rows = [{"shipment_id": "R23MULTI", "item": "Blue Polo TShirt | Out Of Stock Item"}]
    _ok, _blocked = stockgate.gate_rows(_rows, item_key="item")
    ok("gate_rows: items-table line items se out-of-stock item pakda",
       len(_ok) == 0 and len(_blocked) == 1, (_ok, _blocked))
    ok("gate_rows: blocked reason out_of_stock",
       (_blocked[0].get("_stock_reason") == stockgate.REASON["out_of_stock"]),
       _blocked[0])
    _ok2, _blocked2 = stockgate.gate_rows(
        [{"shipment_id": "R23MULTI", "item": "Blue Polo TShirt"}], item_key="item")
    ok("gate_rows: items-table se dono line items check hote hain "
       "(joined string se nahi)", len(_ok2) == 0, (_ok2, _blocked2))

    # ══════════════════════════════════════════════════════════════════
    section("3) leads.auto_assign - STRICT (pincode + stock)")
    leads.save_assignments({})
    _res = leads.auto_assign([
        shipment("R23_OK", PIN_DP1, "Blue Polo TShirt Half Sleeve"),
        shipment("R23_NOPIN", PIN_NONE, "Blue Polo TShirt Half Sleeve"),
        shipment("R23_OOS", PIN_DP1, "Out Of Stock Item"),
        shipment("R23_MULTI2", PIN_DP2, "Blue Polo TShirt | Out Of Stock Item"),
    ], by="test")
    a = leads.assignments()
    ok("auto_assign: pincode match + stock OK -> DP mila",
       (a.get("R23_OK") or {}).get("dp") == DP1, (a.get("R23_OK"), _res))
    ok("auto_assign: pincode map me DP nahi -> KOI DP nahi (strict)",
       not (a.get("R23_NOPIN") or {}).get("dp"), (a.get("R23_NOPIN"), _res))
    ok("auto_assign: out-of-stock -> KOI DP nahi",
       not (a.get("R23_OOS") or {}).get("dp"), (a.get("R23_OOS"), _res))
    ok("auto_assign: multi-item me ek item out-of-stock -> KOI DP nahi",
       not (a.get("R23_MULTI2") or {}).get("dp"), (a.get("R23_MULTI2"), _res))
    ok("auto_assign: no_pincode_dp count report hua",
       (_res.get("no_pincode_dp") or 0) >= 1, _res)
    ok("auto_assign: telecaller assignment chalti rahi (calls flow)",
       bool((a.get("R23_NOPIN") or {}).get("tc")),
       (a.get("R23_NOPIN"), _res))
    ok("auto_assign: stock_blocked count 2 (OOS + multi)",
       (_res.get("stock_blocked") or 0) >= 2, _res)

    # ══════════════════════════════════════════════════════════════════
    section("4) advance.assign_rows - pincode-only (no round-robin)")
    leads.save_assignments({})
    _out = advance.assign_rows([
        {"shipment_id": "R23_A1", "pincode": PIN_DP1,
         "item": "Blue Polo TShirt"},
        {"shipment_id": "R23_A2", "pincode": PIN_NONE,
         "item": "Blue Polo TShirt"},
        {"shipment_id": "R23_A3", "pincode": PIN_DP2,
         "item": "Out Of Stock Item"},
    ], by="test")
    a = leads.assignments()
    ok("assign_rows: pincode match -> DP mila",
       (a.get("R23_A1") or {}).get("dp") == DP1, (a.get("R23_A1"), _out))
    ok("assign_rows: pincode map me DP nahi -> KOI DP nahi (RR fallback band)",
       not (a.get("R23_A2") or {}).get("dp"), (a.get("R23_A2"), _out))
    ok("assign_rows: out-of-stock -> KOI DP nahi",
       not (a.get("R23_A3") or {}).get("dp"), (a.get("R23_A3"), _out))
    ok("assign_rows: missing_pincode count 1",
       (_out.get("missing_pincode") or 0) == 1, _out)
    ok("assign_rows: stock_blocked count 1",
       (_out.get("stock_blocked") or 0) == 1, _out)

    # ══════════════════════════════════════════════════════════════════
    section("5) advance.auto_assign_dp - hub fallback BAND")
    leads.save_assignments({})
    _out2 = advance.auto_assign_dp(["R23_A2"], by="test")
    a = leads.assignments()
    ok("auto_assign_dp: pincode miss -> koi DP assign nahi",
       not (a.get("R23_A2") or {}).get("dp"), (a.get("R23_A2"), _out2))
    ok("auto_assign_dp: no_pincode_dp count report hua",
       (_out2.get("no_pincode_dp") or 0) == 1, _out2)
    ok("auto_assign_dp: hub_hits 0 (hub fallback band)",
       (_out2.get("hub_hits") or 0) == 0, _out2)

    # ══════════════════════════════════════════════════════════════════
    section("6) capacity.enforce - doosre DP par shift BAND")
    capacity.set_limit(DP1, 1)
    _rows3 = [{"shipment_id": "R23_CAP", "dp": DP1}]
    _cap = capacity.enforce(_rows3, by="test")
    ok("capacity.enforce: limit cross par doosre DP par shift NAHI",
       (_cap.get("moved") or 0) == 0 and _rows3[0]["dp"] == DP1,
       (_cap, _rows3))
    capacity.set_limit(DP1, 0)

    # ══════════════════════════════════════════════════════════════════
    section("7) pinwatch - hub-based assignment bhi strict")
    leads.save_assignments({"R23_PW": {"dp": DP1, "tc": TC1,
                                        "at": "now", "by": "test",
                                        "pincode": PIN_DP1}})
    _r = pinwatch.revalidate(["R23_PW"], by="test", status="cancelled")
    a = leads.assignments()
    ok("pinwatch: pincode area me hai -> assignment theek",
       (a.get("R23_PW") or {}).get("dp") == DP1, (a.get("R23_PW"), _r))

    # ══════════════════════════════════════════════════════════════════
    section("8) STOCK RECOVERY - stock ab available hai to parcel wapas DP")
    ingest.merge_shipments({
        "ST23OK001": {"shipment_id": "ST23OK001", "status": "In_Transit",
                      "delivery_pincode": PIN_DP1, "total_price": 100,
                      "shipment_items": [{"item_description":
                                          "Blue Polo TShirt Half Sleeve Men",
                                          "item_id": "i1"}]},
        "ST23OOS002": {"shipment_id": "ST23OOS002", "status": "In_Transit",
                       "delivery_pincode": PIN_DP1, "total_price": 100,
                       "shipment_items": [{"item_description": "Out Of Stock Item",
                                           "item_id": "i2"}]},
        "ST23NOP003": {"shipment_id": "ST23NOP003", "status": "In_Transit",
                       "delivery_pincode": PIN_NONE, "total_price": 100,
                       "shipment_items": [{"item_description":
                                          "Blue Polo TShirt Half Sleeve Men",
                                          "item_id": "i3"}]},
    }, DATA)
    store.clear_cache()
    leads.save_assignments({
        "ST23OK001": {"tc": TC1, "stock_blocked": "out of stock",
                      "stock_blocked_at": "2026-12-12 10:00:00"},
        "ST23OOS002": {"tc": TC1, "stock_blocked": "out of stock",
                       "stock_blocked_at": "2026-12-12 10:00:00"},
        "ST23NOP003": {"tc": TC1, "stock_blocked": "out of stock",
                       "stock_blocked_at": "2026-12-12 10:00:00"},
    })
    _rec = advance.recover_stock_blocked(by="test")
    a = leads.assignments()
    ok("recovery: stock ab available + pincode match -> DP mila",
       (a.get("ST23OK001") or {}).get("dp") == DP1, (a.get("ST23OK001"), _rec))
    ok("recovery: purana stock_blocked flag hata",
       not (a.get("ST23OK001") or {}).get("stock_blocked"), a.get("ST23OK001"))
    ok("recovery: telecaller (calls) assignment bachi",
       (a.get("ST23OK001") or {}).get("tc") == TC1, a.get("ST23OK001"))
    ok("recovery: out-of-stock parcel ko DP nahi mila",
       not (a.get("ST23OOS002") or {}).get("dp"), (a.get("ST23OOS002"), _rec))
    ok("recovery: pincode map me DP nahi -> KOI DP nahi (strict)",
       not (a.get("ST23NOP003") or {}).get("dp"), (a.get("ST23NOP003"), _rec))
    ok("recovery: report me assigned count",
       (_rec.get("assigned") or 0) == 1, _rec)

finally:
    products.products = _real_products
    reset_stock_cache()
    shutil.rmtree(TMP, ignore_errors=True)

print("\n" + "=" * 58)
print("ROUND 23: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 58)
sys.exit(1 if FAIL else 0)
