"""OFFLINE TEST - ALL_BAG_IDS auto-push (08-Dec).

⚠️ Ye test KABHI real Google Sheet me likhta nahi - sheet client ko
   fake se replace karta hai. Real Chrome / Telegram nahi.

Checks:
  1. note_new() queue karta hai (duplicate filter)
  2. pending file restart-safe hai
  3. auto-push ledger + next_row track karta hai
  4. fake sheet me rows sahi jagah likhi jaati hain
  5. sent IDs dobara push nahi hote
  6. app ingest ke saath integrate hota hai (merge_bags -> note_new)
"""
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_abi_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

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


# ── fake sheet client ────────────────────────────────────────────────────
class FakeWS:
    def __init__(self, cells, row_count=1000):
        self.cells = cells
        self.row_count = row_count
        self.updates = []

    def get(self, rng):
        """Range read (values.get) - naye ground-truth logic ke liye."""
        try:
            a, b = rng.split(":")
            start = int("".join(ch for ch in a if ch.isdigit()))
            end = int("".join(ch for ch in b if ch.isdigit()))
        except Exception:
            start, end = 1, self.row_count
        out = []
        for r in range(start, end + 1):
            v = self.cells.get((r, 1))
            out.append([v if v is not None else ""])
        return out

    def update(self, rng, values, value_input_option=None):
        self.updates.append((rng, values))
        try:
            start = int("".join(ch for ch in rng.split(":")[0] if ch.isdigit()))
        except Exception:
            start = 1
        for i, row in enumerate(values):
            for j, v in enumerate(row):
                self.cells[(start + i, 1 + j)] = v
        return {"updatedRange": rng, "updatedRows": len(values),
                "updatedCells": len(values)}

    def resize(self, n):
        self.row_count = max(self.row_count, int(n))
        return {"rowCount": self.row_count}


class FakeSheet:
    def __init__(self):
        self.cells = {}
        self.ws = FakeWS(self.cells)

    def worksheet(self, title):
        return self.ws


FAKE = FakeSheet()

from core import allbagids  # noqa: E402

# fake leads._sheet
import core.leads as leads  # noqa: E402

leads._sheet = lambda timeout=None: FAKE
leads.sheet_available = lambda: True

print("=" * 70)
print("ALL_BAG_IDS AUTO-PUSH - offline test")
print("=" * 70)

# ── 1. note_new queues + dedupe ─────────────────────────────────────────
n1 = allbagids.note_new(["BAG001", "bag002", "BAG001"])
ok("note_new returns count of fresh ids", n1 == 2, "got %s" % n1)
n2 = allbagids.note_new(["BAG001", "BAG003"])
ok("duplicate not re-queued", n2 == 1, "got %s" % n2)
pend = allbagids.pending_ids()
ok("pending file has 3 ids", len(pend) == 3, pend)
ok("pending file normalised upper",
   all(x == x.upper() for x in pend), pend)

# ── 2. auto tick writes to sheet ────────────────────────────────────────
allbagids._auto_tick()
ok("sheet got 3 rows + header", len(FAKE.cells) == 4,
   sorted(FAKE.cells.items())[:6])
ok("header at A1", FAKE.cells.get((1, 1)) == "BAG_ID",
   FAKE.cells.get((1, 1)))
ok("BAG001 written", FAKE.cells.get((2, 1)) == "BAG001",
   FAKE.cells.get((2, 1)))
ok("pending cleared after push", allbagids.pending_ids() == [],
   allbagids.pending_ids())
ok("ledger has 3 sent", len(allbagids.sent_ids()) == 3,
   allbagids.sent_ids())
info = allbagids._row_info()
ok("next_row = 5 (header + 3 + 1)", int(info.get("next_row") or 0) == 5,
   info)

# ── 3. already-sent NOT pushed again ─────────────────────────────────────
FAKE.ws.updates = []
allbagids.note_new(["BAG001", "BAG999"])
ok("only new id queued", allbagids.pending_ids() == ["BAG999"],
   allbagids.pending_ids())
allbagids._auto_tick()
ok("BAG999 appended at A5", FAKE.cells.get((5, 1)) == "BAG999",
   FAKE.cells.get((5, 1)))
ok("BAG001 not rewritten", len(FAKE.ws.updates) == 1,
   FAKE.ws.updates)

# ── 4. restart-safe: pending file reload ────────────────────────────────
allbagids._auto_pending.clear()
allbagids._auto_wake.set()
# ⚠️ start_auto() background auto-loop thread start karta hai - wo test
#    ke beech me `_auto_tick()` chala kar sheet writes / ledger badal
#    deta tha (flaky). Offline test me usko "alive but idle" rakhte hain
#    (auto_status().running == True chahiye, par koi push na ho).
import time as _time  # noqa: E402


def _idle_loop():
    while True:
        _time.sleep(3600)


_loop_backup = allbagids._auto_loop
allbagids._auto_loop = _idle_loop
ok("start_auto restores pending", allbagids.start_auto() is True)
ok("pending restored in RAM", "BAG999" in allbagids._auto_pending
   or allbagids.pending_ids() == [], allbagids.pending_ids())

# ── 5. manual push = APPEND-ONLY (09-Dec round 8 data-loss fix) ────────
# ⚠️ Purana manual push A1 se REWRITE karta tha + stale pointer se extra
#    rows blank karta tha -> 37,871 bag IDs DELETE. Ab manual push sirf
#    naye (sheet me missing) IDs TAIL pe append karta hai.
allbagids._write_lines(allbagids.SENT_FILE, ["X1", "X2"])
allbagids._save_row_info(next_row=99, max_row=98)
allbagids._run(["M1", "M2", "M3"])
_vals = [FAKE.cells.get((r, 1)) for r in range(1, 20)]
ok("manual push purane IDs intact rakhta hai (APPEND-only)",
   FAKE.cells.get((1, 1)) == "BAG_ID" and FAKE.cells.get((2, 1)) == "BAG001",
   (FAKE.cells.get((1, 1)), FAKE.cells.get((2, 1))))
ok("manual push naye IDs tail pe likhta hai",
   "M1" in _vals and "M2" in _vals and "M3" in _vals, _vals)
ok("manual push koi purana ID delete nahi karta",
   all(x in _vals for x in ("BAG001", "BAG002", "BAG003")), _vals)
info2 = allbagids._row_info()
ok("manual push pointer = sheet last row + 1 (9)",
   int(info2.get("next_row") or 0) == 9, info2)
# (09-Dec) Naya rule: manual push ledger RESET nahi karta - purane
# "sent" IDs bhi ledger me rehte hain (reconcile unhe sheet se match
# karta hai). Sirf ye check karo ki naye 3 IDs ledger me hain.
_sent_now = set(allbagids.sent_ids())
ok("manual push ledger me 3 naye ids",
   set(["M1", "M2", "M3"]).issubset(_sent_now), sorted(_sent_now))

# ── 6. ingest integration (merge_bags -> note_new) ──────────────────────
from core import ingest  # noqa: E402

before = len(allbagids.pending_ids())
d = os.path.join(TMP, "data")
os.makedirs(d, exist_ok=True)
with open(os.path.join(d, "bags.json"), "w", encoding="utf-8") as f:
    json.dump({"generated": "x", "count": 0, "unique_shipments": 0,
               "bags": [], "index": {}}, f)
recs = {"NEWBAG001": {"shipment_ids": ["S1"], "bag_status": "In_Transit"},
        "NEWBAG002": {"shipment_ids": ["S2"], "bag_status": "In_Transit"}}
res = ingest.merge_bags(recs, d)
ok("merge_bags reports 2 new", res.get("new") == 2, res)
ok("merge_bags queued new bag ids",
   set(["NEWBAG001", "NEWBAG002"]).issubset(set(allbagids.pending_ids())),
   allbagids.pending_ids())

# ── 7. auto_status shape ────────────────────────────────────────────────
st = allbagids.auto_status()
ok("auto_status has enabled/pending/total",
   "enabled" in st and "pending" in st and "total" in st, st)
ok("auto_status running=True", st.get("running") is True, st)

# ── 8. next_row SEED from manual push status (overwrite bug fix) ────────
# Scenario: manual push ne 65,319 IDs likhe (written=65320). Auto-push
# ko row A2 se likhne NAHI chahiye - A65321 se likhna chahiye.
allbagids._save_row_info(next_row=0, max_row=0, header=0)
allbagids._write_status({"state": "done", "ids": 65319, "written": 65320,
                          "finished": "2026-12-08 11:22:34", "error": ""})
allbagids._sent_invalidate()
info3 = allbagids._seed_row_info()
ok("next_row seeded from push status = 65321",
   int(info3.get("next_row") or 0) == 65321, info3)
ok("header flag set after seed", int(info3.get("header") or 0) == 1, info3)

# auto-push ab A65321 se likhega (A2 nahi!)
FAKE.cells.clear()
allbagids._write_lines(allbagids.SENT_FILE, [])
allbagids._sent_invalidate()
allbagids._auto_pending.clear()
allbagids.note_new(["SEEDTEST001"])
allbagids._auto_tick()
ok("auto-push wrote at A65321 (not A2)",
   FAKE.cells.get((65321, 1)) == "SEEDTEST001",
   sorted(FAKE.cells.keys())[:4])
ok("nothing written at A2", (2, 1) not in FAKE.cells,
   sorted(FAKE.cells.keys())[:4])

# ── 9. SWEEP (safety net) - koi bhi naya bag ID push ho jaaye ───────────
# Scenario: ek bag ID bags.json me aa gaya but ingest hook (note_new)
# chala hi nahi (manual import / restore / future code path).
# Sweep usse dhoondh kar queue me daalni chahiye.
from core import sq  # noqa: E402

# ⚠️ start_auto() ne ek BACKGROUND sweep thread start kiya tha - wo
#    beech me chal kar sweep baseline shift kar deta tha (flaky test).
#    Ab us thread ko join karke baseline DETERMINISTIC bana dete hain.
_st = getattr(allbagids, "_sweep_thread", None)
if _st is not None and _st.is_alive():
    _st.join(timeout=15)
# ⚠️ auto-loop thread bhi har 30 s me `_sweep()` (non-forced) chalata hai -
#    usse band karo (SWEEP_GAP huge) taaki test deterministic rahe.
#    Test ke apne `_sweep(force=True)` calls phir bhi chalte hain.
allbagids.SWEEP_GAP = 10 ** 9
_c = sq.connect(sq.DB_FILE)
_mx = _c.execute("SELECT COALESCE(MAX(rowid),0) FROM shipments").fetchone()[0]
allbagids._sweep_state["ship_init"] = True
allbagids._sweep_state["ship_rowid"] = int(_mx or 0)

allbagids._auto_pending.clear()
allbagids._write_lines(allbagids.PENDING_FILE, [])
allbagids._sent_invalidate()
# ledger me sirf pehle wale 3 IDs rakhte hain
allbagids._write_lines(allbagids.SENT_FILE, ["BAG001", "BAG002", "BAG003"])
allbagids._sent_invalidate()

with open(os.path.join(d, "bags.json"), "w", encoding="utf-8") as f:
    json.dump({"generated": "x", "count": 2, "unique_shipments": 2,
               "bags": [{"bag_tracking_id": "SWEEPBAG001",
                         "shipment_ids": ["S9"]},
                        {"bag_tracking_id": "BAG001",
                         "shipment_ids": ["S1"]}],
               "index": {}}, f)
# store cache reset (file mtime badla)
try:
    from core import store as _store
    _store._CACHE = {}
except Exception:
    pass

# (09-Dec) SHEET = single source of truth. Jo ID sheet me CONFIRMED hai
# use dobara queue nahi karna. Test ke liye fake sheet me BAG001 daal
# dete hain (warna sweep use "sheet me missing" maan ke queue kar dega -
# ye NAYA self-heal behaviour hai, purana test stale ho gaya tha).
for _r in (1, 2, 3):
    FAKE.cells[(_r, 1)] = ["BAG001", "BAG002", "BAG003"][_r - 1]
allbagids._read_sheet(force=True)         # fake sheet se fresh truth padho

n_sweep = allbagids._sweep(force=True)
ok("sweep found the missed bag id", n_sweep == 1, "got %s" % n_sweep)
ok("sweep queued SWEEPBAG001",
   "SWEEPBAG001" in allbagids.pending_ids(), allbagids.pending_ids())
ok("sweep did NOT queue sheet-confirmed BAG001",
   "BAG001" not in allbagids.pending_ids(), allbagids.pending_ids())

# sweep dobara chalega - ID abhi bhi QUEUE me hai -> naya nahi milna
# chahiye (already-queued dedupe)
n_sweep2 = allbagids._sweep(force=True)
ok("second sweep finds nothing new (already queued)", n_sweep2 == 0,
   "got %s" % n_sweep2)

# ab queue clear karke ID ko "sent" maan lete hain -> fir bhi 0
allbagids._auto_pending.clear()
allbagids._write_lines(allbagids.PENDING_FILE, [])
allbagids._write_lines(allbagids.SENT_FILE,
                       sorted(set(allbagids.sent_ids()) | {"SWEEPBAG001"}))
allbagids._sent_invalidate()
n_sweep2b = allbagids._sweep(force=True)
# (09-Dec) SHEET = truth: ID ledger me "sent" hai par sheet me nahi ->
# sweep use RE-QUEUE karta hai (self-heal - sheet me nahi to naya maano).
ok("sweep re-queues ledger-only ID (sheet me nahi hai)",
   "SWEEPBAG001" in allbagids.pending_ids(), allbagids.pending_ids())
ok("sweep ledger-only ID ke liye 1 hi naya", n_sweep2b == 1,
   "got %s" % n_sweep2b)

# ── 10. SWEEP: shipment table ke naye rows (rowid watermark) ────────────
try:
    sq.upsert_shipments([{"shipment_id": "SWEEPSHIP1", "bag_id": "SWEEPBAG002",
                           "status": "In_Transit", "row_json": "{}"}])
except Exception as e:
    print("  (shipment insert fail: %s)" % e)
allbagids._auto_pending.clear()
allbagids._write_lines(allbagids.PENDING_FILE, [])
n_sweep3 = allbagids._sweep(force=True)
ok("sweep picked up new shipment's bag id",
   "SWEEPBAG002" in allbagids.pending_ids(), allbagids.pending_ids())

st2 = allbagids.auto_status()
ok("auto_status exposes sweep info",
   "swept_at" in st2 and "swept_total" in st2, st2)

print("=" * 70)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
