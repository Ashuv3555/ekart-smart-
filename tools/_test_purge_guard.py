"""OFFLINE TEST - purge safety guard (fail-closed).

BUG (09-Dec): `purge.visible_overlap()` `vis_ship` SIDE TABLE par depend
karta tha. Table missing / query fail hone par `except: continue` se
count = 0 return hota tha -> safety guard FAIL-OPEN ho jata tha ->
VISIBLE data delete ho sakta tha (08-Dec ke bade data-loss ka exact
scenario).

FIX: guard ab ROW-LEVEL visibility se kaam karta hai
(`rules.shipment_visible` - ground truth, side table par depend nahi)
aur DB/query error par FAIL-CLOSED (delete abort).

Ye test:
  1. visible ID guard me pakdi jati hai
  2. hidden ID guard me nahi pakdi jati
  3. DB fail par guard FAIL-CLOSED hai (error return)
  4. purge_ids VISIBLE ID pe ABORT karta hai (kuch delete nahi hota)
  5. purge_ids HIDDEN ID pe delete karta hai, VISIBLE ID ko chhodta hai

Offline: temp data dir, koi network / sheet / Chrome nahi.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_purge_guard_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import purge, settings, sq  # noqa: E402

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
print("PURGE SAFETY GUARD - fail-closed test (offline)")
print("=" * 72)

# ── rules: status 'Delivered' hidden, baaki visible ──────────────────────
settings.set_exclude_prefixes([])
settings.set_exclude_pos4([])
settings.set_exclude_statuses(["Delivered"])
settings.set_value("exclude_rto", False)

sq.upsert_shipments([
    {"shipment_id": "VISIBLE000001", "status": "In_Transit",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
    {"shipment_id": "HIDDEN0000001", "status": "Delivered",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
    {"shipment_id": "VISIBLE000002", "status": "Undelivered",
     "delivery_hub": "Delhi", "current_hub": "Delhi", "row_json": "{}"},
])

# ── 1) guard: visible ID pakdi jani chahiye ──────────────────────────────
n, sample, err = purge.visible_overlap(["VISIBLE000001", "HIDDEN0000001"])
ok("guard found the visible id", n == 1, "n=%s sample=%s err=%s"
   % (n, sample, err))
ok("guard sample has VISIBLE000001", "VISIBLE000001" in sample, sample)
ok("guard no error", not err, err)

# ── 2) guard: sirf hidden ID -> 0 ───────────────────────────────────────
n2, s2, e2 = purge.visible_overlap(["HIDDEN0000001"])
ok("hidden id is NOT visible", n2 == 0, "n=%s" % n2)
ok("hidden id check no error", not e2, e2)

# ── 3) FAIL-CLOSED: DB error par guard error return kare ────────────────
_orig_connect = sq.connect


def _broken_connect(path=None, init=True):
    raise RuntimeError("simulated DB failure")


sq.connect = _broken_connect
try:
    n3, s3, e3 = purge.visible_overlap(["VISIBLE000001"])
    r_fail = purge.purge_ids(["VISIBLE000001"], confirm="DELETE",
                             backup=False, guard_visible=True)
finally:
    sq.connect = _orig_connect
ok("DB failure -> guard reports error", bool(e3), "err=%r" % e3)
ok("DB failure -> purge ABORTS (nothing deleted)", r_fail.get("ok") is False,
   r_fail)
ok("DB failure -> abort message safety stop",
   "Safety stop" in str(r_fail.get("error") or ""), r_fail.get("error"))

# ── 4) purge_ids VISIBLE pe ABORT kare ─────────────────────────────────
r = purge.purge_ids(["VISIBLE000001"], confirm="DELETE", backup=False,
                     guard_visible=True)
ok("purge ABORTS on a visible id", r.get("ok") is False, r)
ok("purge abort mentions safety stop",
   "Safety stop" in str(r.get("error") or ""), r.get("error"))
conn = sq.connect(sq.DB_FILE)
still = conn.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id = ?",
                     ("VISIBLE000001",)).fetchone()[0]
ok("visible shipment NOT deleted", int(still) == 1, still)

# ── 5) purge_ids HIDDEN pe delete kare, VISIBLE safe rahe ───────────────
r2 = purge.purge_ids(["HIDDEN0000001"], confirm="DELETE", backup=False,
                      guard_visible=True)
ok("purge deletes the hidden id", r2.get("ok") is True, r2)
conn = sq.connect(sq.DB_FILE)
gone = conn.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id = ?",
                     ("HIDDEN0000001",)).fetchone()[0]
ok("hidden shipment deleted", int(gone) == 0, gone)
alive = conn.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id IN "
                      "('VISIBLE000001','VISIBLE000002')").fetchone()[0]
ok("visible shipments untouched", int(alive) == 2, alive)

# ── 6) confirm ke bina delete nahi hota ────────────────────────────────
r3 = purge.purge_ids(["VISIBLE000002"], confirm="nope", backup=False,
                      guard_visible=True)
ok("wrong confirm -> no delete", r3.get("ok") is False, r3)
conn = sq.connect(sq.DB_FILE)
n_alive = conn.execute("SELECT COUNT(*) FROM shipments WHERE shipment_id = ?",
                       ("VISIBLE000002",)).fetchone()[0]
ok("shipment still there after failed confirm", int(n_alive) == 1, n_alive)

print("=" * 72)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 72)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
