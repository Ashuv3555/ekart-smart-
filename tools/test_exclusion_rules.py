"""OFFLINE TEST - exclusion rules + "Delete excluded data" (08-Dec).

Ye test batata hai ki:
  1. `rules.legacy_where()` (VISIBLE) aur `rules.hidden_where()` (HIDDEN)
     exact complement hain.
  2. Row-level evaluation (`shipment_visible` / `item_visible`) SQL se
     EXACTLY match karta hai.
  3. Visible/HIDDEN side tables INGEST ke time INCREMENTALLY update
     hoti hain (koi O(N) rebuild nahi - data badalne par bhi).
  4. `hidden_ids()` sirf HIDDEN IDs deta hai (08-Dec ka bada bug yahan
     tha - ye VISIBLE IDs de raha tha).
  5. SAFETY GUARD - visible IDs delete karne ki koshish par delete
     BAND ho jaata hai.
  6. `purge_hidden()` sirf hidden data mita hai - visible data chhota
     rehta hai.

Run:  python tools/test_exclusion_rules.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="ekart_excl_")
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRIVATE_DIR"] = os.path.join(TMP, "private")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import paths, purge, rules, settings, sq, store  # noqa: E402

PASS = 0
FAIL = 0


def ok(msg):
    global PASS
    PASS += 1
    print("  [OK]   %s" % msg)


def bad(msg):
    global FAIL
    FAIL += 1
    print("  [FAIL] %s" % msg)


def check(cond, msg):
    (ok if cond else bad)(msg)


# ── test data ────────────────────────────────────────────────────────────
SHIPMENTS = [
    # (shipment_id, status, delivery_hub, current_hub)
    ("VIS0000001", "In_Transit", "HUB_A", "HUB_A"),        # visible
    ("VIS0000002", "In_Transit", "HUB_B", "HUB_B"),        # visible
    ("FMPC0000001", "In_Transit", "HUB_C", "HUB_C"),        # hidden: prefix
    ("FMPC0000002", "In_Transit", "HUB_D", "HUB_D"),        # hidden: prefix
    ("SDLC0000001", "In_Transit", "HUB_E", "HUB_E"),        # hidden: prefix
    ("SDLC0000002", "In_Transit", "HUB_F", "HUB_F"),        # hidden: prefix
    ("ABCPD00001", "In_Transit", "HUB_G", "HUB_G"),        # hidden: pos4=P
    ("ABCPD00002", "In_Transit", "HUB_H", "HUB_H"),        # hidden: pos4=P
    ("ABCRD00001", "In_Transit", "HUB_I", "HUB_I"),        # hidden: pos4=R
    ("DEL0000001", "Delivered", "HUB_J", "HUB_J"),         # hidden: status
    ("RTO0000001", "In_Transit", "UttamNagarMPHub_DEL",
     "UttamNagarMPHub_DEL"),                               # hidden: RTO
]

ITEMS = [
    # (shipment_id, item_id, status, delivery_hub)
    ("VIS0000001", "I1", "In_Transit", "HUB_A"),
    ("VIS0000002", "I1", "In_Transit", "HUB_B"),
    ("FMPC0000001", "I1", "In_Transit", "HUB_C"),
    ("ABCPD00001", "I1", "In_Transit", "HUB_G"),
    # visible shipment par ek hidden item (Delivered)
    ("VIS0000002", "I2", "Delivered", "HUB_B"),
]


def setup():
    settings._write({"exclude_prefixes": ["FMPC", "SDLC"],
                     "exclude_pos4": ["P", "R"],
                     "exclude_statuses": ["Delivered"],
                     "exclude_rto": True})
    sq.upsert_shipments([{"shipment_id": s, "status": st, "delivery_hub": dh,
                           "current_hub": ch, "q": s.lower()}
                          for s, st, dh, ch in SHIPMENTS])
    sq.upsert_items([{"shipment_id": s, "item_id": i, "status": st,
                      "delivery_hub": dh, "q": s.lower()}
                     for s, i, st, dh in ITEMS])
    # detail (PII)
    sq.upsert_details({s: {"customer_name": "Test Person",
                           "mobile": "NOT-A-REAL-NUMBER"}
                       for s, _, _, _ in SHIPMENTS})


def visible_ids_from_legacy():
    """Legacy SQL se VISIBLE shipment IDs (ground truth)."""
    where, params = rules.legacy_where("shipments")
    conn = sq.connect(sq.DB_FILE)
    sql = "SELECT shipment_id FROM shipments"
    if where:
        sql += " WHERE " + where
    return set(r[0] for r in conn.execute(sql, list(params)))


def hidden_ids_from_legacy():
    """Legacy SQL se HIDDEN shipment IDs (ground truth)."""
    where, params = rules.hidden_where("shipments")
    conn = sq.connect(sq.DB_FILE)
    sql = "SELECT shipment_id FROM shipments"
    if where:
        sql += " WHERE " + where
    return set(r[0] for r in conn.execute(sql, list(params)))


print("\n=== 1) rules.legacy_where vs rules.hidden_where (complement) ===")
setup()
vis_legacy = visible_ids_from_legacy()
hid_legacy = hidden_ids_from_legacy()
all_ids = set(s for s, _, _, _ in SHIPMENTS)
check(vis_legacy | hid_legacy == all_ids,
      "visible + hidden == total rows (%d + %d = %d)"
      % (len(vis_legacy), len(hid_legacy), len(all_ids)))
check(not (vis_legacy & hid_legacy),
      "visible aur hidden sets DISJOINT hain")
check(vis_legacy == set(["VIS0000001", "VIS0000002"]),
      "legacy SQL visible set sahi: %s" % sorted(vis_legacy))
check(hid_legacy == all_ids - set(["VIS0000001", "VIS0000002"]),
      "legacy SQL hidden set sahi (%d ids)" % len(hid_legacy))

print("\n=== 2) row-level evaluation == SQL ===")
mismatch = []
for s, st, dh, ch in SHIPMENTS:
    row = {"shipment_id": s, "status": st, "delivery_hub": dh,
           "current_hub": ch}
    py_vis = rules.shipment_visible(row)
    sql_vis = s in vis_legacy
    if py_vis != sql_vis:
        mismatch.append((s, py_vis, sql_vis))
check(not mismatch, "har shipment ka row-level result SQL se match karta hai"
      + (" (mismatch: %s)" % mismatch[:3] if mismatch else ""))

print("\n=== 3) side tables INCREMENTALLY update (no O(N) rebuild) ===")
check(sq.vis_count("shipments") == len(vis_legacy),
      "vis_ship me %d visible IDs hain" % sq.vis_count("shipments"))
check(sq.hid_count("shipments") == len(hid_legacy),
      "hid_ship me %d hidden IDs hain" % sq.hid_count("shipments"))
check(sq.vis_count("items") == 2,
      "vis_item me 2 visible items hain (got %d)" % sq.vis_count("items"))
check(sq.hid_count("items") == 3,
      "hid_item me 3 hidden items hain (got %d)" % sq.hid_count("items"))

# naya row add karo - side tables turant update hone chahiye (rebuild nahi)
sig_before = sq.vis_sig_get("shipments")
sq.upsert_shipments([{"shipment_id": "FMPCNEW0001", "status": "In_Transit",
                       "delivery_hub": "HUB_Z", "current_hub": "HUB_Z",
                       "q": "x"}])
check(sq.vis_sig_get("shipments") == sig_before,
      "naye row ke baad side-table signature SAME hai (rebuild nahi hua)")
check(sq.vis_count("shipments") == len(vis_legacy),
      "hidden naye row se visible count nahi badla")
check(sq.hid_count("shipments") == len(hid_legacy) + 1,
      "hidden naye row se hidden count +1 (%d)" % sq.hid_count("shipments"))
sq.upsert_shipments([{"shipment_id": "NEWVIS0001", "status": "In_Transit",
                       "delivery_hub": "HUB_Z", "current_hub": "HUB_Z",
                       "q": "x"}])
check(sq.vis_count("shipments") == len(vis_legacy) + 1,
      "visible naye row se visible count +1 (%d)" % sq.vis_count("shipments"))
check(sq.hid_count("shipments") == len(hid_legacy) + 1,
      "visible naye row se hidden count same")

print("\n=== 4) hidden_ids() - sirf HIDDEN IDs (08-Dec bug fix) ===")
hid = set(purge.hidden_ids())
expected_hidden = set(hid_legacy) | {"FMPCNEW0001"}
check(hid == expected_hidden,
      "hidden_ids() = %d hidden ids (visible ids isme nahi)"
      % len(hid))
check(not (hid & (vis_legacy | {"NEWVIS0001"})),
      "hidden_ids() me koi VISIBLE ID nahi hai")

print("\n=== 5) SAFETY GUARD - visible IDs delete nahi ho sakte ===")
r = purge.purge_ids(["VIS0000001", "NEWVIS0001"], confirm="DELETE",
                     guard_visible=True)
check(not r.get("ok"), "visible IDs delete karne ki koshish BLOCKED hui")
check(r.get("visible_overlap") == 2,
      "guard ne %s visible IDs bataye" % r.get("visible_overlap"))
conn = sq.connect(sq.DB_FILE)
still = conn.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id IN "
                     "('VIS0000001','NEWVIS0001')").fetchone()[0]
check(still == 2, "visible rows abhi bhi mojood hain (delete nahi hue)")

print("\n=== 6) purge_hidden() - sirf hidden data delete ===")
before_total = sq.shipment_count()
pv = purge.preview_hidden()
check(pv.get("ok"), "preview_hidden ok (requested=%s shipments=%s)"
      % (pv.get("requested"), pv.get("shipments")))
r = purge.purge_hidden(confirm="DELETE", background=False)
check(r.get("ok"), "purge_hidden chala: %s" % (r.get("deleted") or r))
after_total = sq.shipment_count()
check(after_total == before_total - len(expected_hidden),
      "shipments %d -> %d (hidden hat gaye, visible bache)"
      % (before_total, after_total))
conn = sq.connect(sq.DB_FILE)
left = set(r[0] for r in conn.execute("SELECT shipment_id FROM shipments"))
check(left == set(["VIS0000001", "VIS0000002", "NEWVIS0001"]),
      "sirf visible shipments bache: %s" % sorted(left))
n_items = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
check(n_items == 2, "hidden items bhi hat gaye (items=%d)" % n_items)
n_detail = sq.detail_count()
# PII sirf un shipments ki delete hoti hai jo hidden the
# (VIS0000001 + VIS0000002 - naye 2 rows ka koi PII nahi tha)
check(n_detail == 2, "PII sirf hidden shipments ki hata (detail=%d)"
      % n_detail)

print("\n=== 7) re-delete safety (ab kuch hidden nahi) ===")
r = purge.purge_hidden(confirm="DELETE", background=False)
check(not r.get("ok"), "ab hidden data nahi hai -> delete block")

# ── cleanup ──────────────────────────────────────────────────────────────
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass

print("\n  OFFLINE TEST (exclusion rules + delete): FAIL=%d PASS=%d"
      % (FAIL, PASS))
sys.exit(1 if FAIL else 0)
