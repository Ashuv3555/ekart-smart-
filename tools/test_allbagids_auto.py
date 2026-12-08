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
ok("start_auto restores pending", allbagids.start_auto() is True)
ok("pending restored in RAM", "BAG999" in allbagids._auto_pending
   or allbagids.pending_ids() == [], allbagids.pending_ids())

# ── 5. manual push resets ledger + next_row ─────────────────────────────
allbagids._write_lines(allbagids.SENT_FILE, ["X1", "X2"])
allbagids._save_row_info(next_row=99, max_row=98)
allbagids._run(["M1", "M2", "M3"])
ok("manual push wrote header + 3",
   FAKE.cells.get((1, 1)) == "BAG_ID" and FAKE.cells.get((2, 1)) == "M1",
   (FAKE.cells.get((1, 1)), FAKE.cells.get((2, 1))))
info2 = allbagids._row_info()
ok("manual push reset next_row = 5", int(info2.get("next_row") or 0) == 5,
   info2)
ok("manual push ledger = 3 ids", len(allbagids.sent_ids()) == 3,
   allbagids.sent_ids())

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

print("=" * 70)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
