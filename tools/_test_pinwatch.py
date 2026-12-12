"""OFFLINE TEST - PINCODE CHANGE WATCH (10-Dec, round 10).

User rule: "all shipments status change hota hai; cancel/update par pincode
bhi change ho sakta hai; naya pincode DP ke area me nahi hai to order us
delivery boy se hat jana chahiye (rules wise)."

Checks:
  1) pincode area me hai           -> assignment theek (retain)
  2) pincode area me NAHI hai      -> delivery boy HATA (TC chalti rahe)
  3) hub us DP ka hai              -> pincode mismatch par bhi DP HATA
                                     (12-Dec strict rule: assignment
                                      SIRF pincode se hoti hai)
  4) pincode change detect + audit (old -> new)
  5) delivered status par removal NAHI (history)
  6) area map khaali               -> check skip (koi order na nikle)
  7) on_status_changed: NON-delivered status (cancelled) par bhi check
  8) leads.auto_assign pincode baseline store karta hai
  9) pincode change ke baad auto-assign naye area ke DP ko jaata hai

Offline: temp data dir, koi network / sheet / Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_pinwatch_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ADMIN_ID"] = "pwtest"
os.environ["EKART_ADMIN_PASS"] = "pwtest123"

# fake mobiles (scan-safe - real PII nahi)
DP_MOB = "5000000011"          # "Ashu Verma" stand-in (delivery boy + TC)
OTHER_DP = "5000000022"        # doosra DP (area me pincode)
NO_AREA_DP = "5000000033"      # DP jiska area define hi nahi hai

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
print("PINCODE CHANGE WATCH (offline)")
print("=" * 76)

from core import advance, dpareas, leads, ops, pinwatch, sq  # noqa: E402

# products cache (stock list) - offline stub: "widget a" in stock.
# ⚠️ Strict stock rule: list empty ho to sab BLOCK (fail-closed).
import json as _json  # noqa: E402

_pc = {"updated": "2026-12-10 00:00:00", "at": 1799999999,
       "items": [{"keyword": "widget a", "key": "widget a",
                  "category": "widget", "available": True, "qty": 10,
                  "note": ""}]}
with open(os.path.join(TMP, "products_cache.json"), "w",
          encoding="utf-8") as _f:
    _json.dump(_pc, _f)

# ── setup: team + areas ───────────────────────────────────────────────────
leads.save_team([{"mobile": DP_MOB, "name": "Ashu Verma",
                   "role": "both", "active": True}])
dpareas.save_area(DP_MOB, name="Ashu Verma",
                  pincodes=["110078", "110059"], active=True)
dpareas.save_area(OTHER_DP, name="Other DP",
                  pincodes=["201301"], active=True)

# ── shipments ─────────────────────────────────────────────────────────────
sq.upsert_shipments([
    {"shipment_id": "PW_IN_AREA", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "110078", "item_names": "WIDGET A"},
    {"shipment_id": "PW_OUT_AREA", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "110999", "item_names": "WIDGET A"},
    {"shipment_id": "PW_HUB_OWNED", "status": "Undelivered",
     "delivery_hub": "H2", "current_hub": "H2",
     "delivery_pincode": "110999", "item_names": "WIDGET A"},
    {"shipment_id": "PW_CHANGED", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "110999", "item_names": "WIDGET A"},
    {"shipment_id": "PW_DELIVERED", "status": "Delivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "110999", "item_names": "WIDGET A"},
    {"shipment_id": "PW_NEW_AREA", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "201301", "item_names": "WIDGET A"},
    {"shipment_id": "PW_NO_AREA_DP", "status": "Undelivered",
     "delivery_hub": "H1", "current_hub": "H1",
     "delivery_pincode": "110999", "item_names": "WIDGET A"},
])
ops.set_hub("H2", dp=DP_MOB, dp_name="Ashu Verma")

leads.save_assignments({
    "PW_IN_AREA": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                   "pincode": "110078"},
    "PW_OUT_AREA": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                    "pincode": "110078"},
    "PW_HUB_OWNED": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                     "pincode": "110078"},
    "PW_CHANGED": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                   "pincode": "110078"},
    "PW_DELIVERED": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                     "pincode": "110078"},
    "PW_NEW_AREA": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                    "pincode": "110078"},
    "PW_NO_AREA_DP": {"dp": NO_AREA_DP, "tc": DP_MOB, "at": "now",
                      "by": "test", "pincode": "110078"},
})

# ═════════════════════════════════ 1) revalidate - area rule
print("\n=== 1) pincode area rule ===")
# pehle: delivered order (status = delivered) - history preserve
r_d = pinwatch.revalidate(["PW_DELIVERED"], by="test", status="delivered")
a = leads.assignments()
ok("delivered order par DP nahi hataya (history)",
   (a.get("PW_DELIVERED") or {}).get("dp") == DP_MOB, a.get("PW_DELIVERED"))
ok("delivered count alag se report hua",
   r_d.get("delivered_kept") == 1, r_d)

# ab: baaki orders cancel hue (pincode change / area mismatch)
r = pinwatch.revalidate(["PW_IN_AREA", "PW_OUT_AREA", "PW_HUB_OWNED",
                          "PW_CHANGED", "PW_NEW_AREA", "PW_NO_AREA_DP"],
                         by="test", status="cancelled")
a = leads.assignments()
ok("area me pincode -> assignment theek",
   (a.get("PW_IN_AREA") or {}).get("dp") == DP_MOB, a.get("PW_IN_AREA"))
ok("DP jiska area define nahi hai -> hataya NAHI (no churn)",
   (a.get("PW_NO_AREA_DP") or {}).get("dp") == NO_AREA_DP,
   a.get("PW_NO_AREA_DP"))
ok("area ke bahar -> delivery boy HATA",
   not (a.get("PW_OUT_AREA") or {}).get("dp"), a.get("PW_OUT_AREA"))
ok("hatne par telecaller assignment bachi",
   (a.get("PW_OUT_AREA") or {}).get("tc") == DP_MOB, a.get("PW_OUT_AREA"))
ok("hatne ki wajah record me hai",
   "not in the delivery boy's area"
   in str((a.get("PW_OUT_AREA") or {}).get("dp_removed_reason") or ""),
   a.get("PW_OUT_AREA"))
# ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF pincode
#    se hoti hai - hub-wise assignment ab "legit" nahi hai, isliye hub DP
#    ka assignment bhi pincode mismatch par HATA diya jaata hai.
ok("hub us DP ka hai -> phir bhi pincode mismatch = DP HATA (strict)",
   not (a.get("PW_HUB_OWNED") or {}).get("dp"), a.get("PW_HUB_OWNED"))
ok("pincode change detect hua (old -> new)",
   (a.get("PW_CHANGED") or {}).get("pincode") == "110999"
   and (a.get("PW_CHANGED") or {}).get("pincode_from") == "110078",
   a.get("PW_CHANGED"))
ok("pincode change + area mismatch -> DP hata",
   not (a.get("PW_CHANGED") or {}).get("dp"), a.get("PW_CHANGED"))
ok("doosre DP ka pincode -> hamare DP se hat gaya",
   not (a.get("PW_NEW_AREA") or {}).get("dp"), a.get("PW_NEW_AREA"))
ok("summary: removed count = 4 (hub-based bhi hat gaya - strict rule)",
   r.get("removed") == 4, r)
ok("summary: changed count = 5",
   r.get("changed") == 5, r)
ok("summary: no-area DP count = 1",
   r.get("no_area_kept") == 1, r)
ok("audit log me event aaya",
   any(ev.get("action") == "dp_removed_pincode"
       for ev in ((leads._read(leads.ASSIGN_LOG_FILE, {}) or {}).get("events")
                  or [])), "no audit event")

# ═════════════════════════════════ 2) area map khaali -> skip
print("\n=== 2) area map khaali -> check skip ===")
_areas_saved = dpareas.load()
dpareas.save({"areas": {}, "order": []})
r2 = pinwatch.revalidate(["PW_IN_AREA"], by="test", status="cancelled")
ok("area map khaali par koi removal nahi",
   r2.get("removed") == 0 and r2.get("skipped"), r2)
dpareas.save(_areas_saved)

# ═════════════════════════════════ 3) on_status_changed - non-delivered
print("\n=== 3) on_status_changed - cancel par bhi check ===")
leads.save_assignments({
    "PW_OUT_AREA": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                    "pincode": "110078"},
})
hook = advance.on_status_changed(["PW_OUT_AREA"], "cancelled", by="test")
ok("cancelled status par pincode_check aaya",
   isinstance((hook or {}).get("pincode_check"), dict), hook)
ok("cancelled status par DP hat gaya",
   not (leads.assignments().get("PW_OUT_AREA") or {}).get("dp"),
   leads.assignments().get("PW_OUT_AREA"))
ok("non-assignment status me 'skipped' bhi hai",
   (hook or {}).get("skipped") == "not an assignment status", hook)

# ═════════════════════════════════ 4) auto_assign - baseline store
print("\n=== 4) auto_assign - pincode baseline ===")
leads.save_assignments({})
rows = [{"shipment_id": "PW_IN_AREA", "delivery_pincode": "110078",
         "status": "Undelivered", "delivery_hub": "H1",
         "item_names": "Widget A"}]
leads.auto_assign(rows, by="test")
a = leads.assignments()
ok("auto_assign ne pincode baseline store kiya",
   (a.get("PW_IN_AREA") or {}).get("pincode") == "110078", a.get("PW_IN_AREA"))

# ═════════════════════════════════ 5) pincode change -> naye area ke DP ko
print("\n=== 5) pincode change ke baad auto-assign (naya area) ===")
leads.save_assignments({
    "PW_NEW_AREA": {"dp": DP_MOB, "tc": DP_MOB, "at": "now", "by": "test",
                    "pincode": "110078"},
})
pinwatch.revalidate(["PW_NEW_AREA"], by="test", status="confirmed")
a = leads.assignments()
ok("hatne ke baad DP khali",
   not (a.get("PW_NEW_AREA") or {}).get("dp"), a.get("PW_NEW_AREA"))
out = advance.auto_assign_dp(["PW_NEW_AREA"], by="test")
a = leads.assignments()
ok("auto-assign naye pincode ke DP ko gaya",
   (a.get("PW_NEW_AREA") or {}).get("dp") == OTHER_DP,
   (a.get("PW_NEW_AREA"), out))

print("\nPINCODE WATCH: PASS=%d FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
