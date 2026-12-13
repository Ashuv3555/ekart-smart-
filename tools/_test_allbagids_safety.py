"""OFFLINE TEST - ALL_BAG_IDS data-loss fix (09-Dec, round 8).

REAL BUG (live server par pakda gaya - 37,871 bag IDs DELETE):

  Manual "Push to sheet" button -> `allbagids.push()` -> `_push(ids)`:
    * `ids` = sirf APP ke ~16,248 bag IDs (bags.json + shipments)
    * `_push` A1 se POORA sheet REWRITE karta tha (16,248 rows)
    * phir stale pointer (push-status "written" / ROW_FILE max_row =
      54,120) se "extra" rows BLANK karta tha:
          A16250 .. A54120  ->  37,871 bag IDs PERMANENTLY GAYAB
    * ledger bhi reset ho gaya (sirf 16,248 IDs)

  Sheet ka ground truth tab se sirf 16,624 rows tha.

FIX (core/allbagids.py):
  1) `_read_sheet()` ab COMPLETENESS check karta hai (tail probe) -
     partial/truncated read ko ground truth nahi maana jata.
  2) `_push()` ab APPEND-ONLY hai - kabhi rewrite, kabhi blank nahi.
  3) `_rebuild_run()` partial read par ABORT (data safety).
  4) `reconcile()` partial read par pointer FREEZE (overwrite safety).
  5) `_run()` ledger = sheet truth ∪ pushed IDs (kuch delete nahi).
  6) `restore_missing()` - missing IDs wapas append (recovery).
  7) Har push se pehle local safety-backup (SHEET_BACKUP_FILE).

Offline: koi real Google Sheet / network nahi - fake sheet client.
"""
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_abi3_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ALL_BAG_IDS_AUTO"] = "0"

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


def head(t):
    print("\n=== %s ===" % t)


def src(rel):
    with open(os.path.join(APP, rel), encoding="utf-8") as f:
        return f.read()


# ── fake sheet client ────────────────────────────────────────────────────
class FakeWS:
    def __init__(self, cells=None, row_count=1000):
        self.cells = dict(cells or {})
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
                if v == "":
                    self.cells.pop((start + i, 1 + j), None)
                else:
                    self.cells[(start + i, 1 + j)] = v
        return {"updatedRange": rng, "updatedRows": len(values),
                "updatedCells": len(values)}

    def get(self, rng):
        try:
            lo = int("".join(ch for ch in rng.split(":")[0] if ch.isdigit()))
            hi = int("".join(ch for ch in rng.split(":")[-1] if ch.isdigit()))
        except Exception:
            return []
        out = []
        for r in range(lo, hi + 1):
            v = self.cells.get((r, 1))
            out.append([v] if v else [])
        while out and not out[-1]:
            out.pop()
        return out

    def resize(self, n):
        self.row_count = max(self.row_count, int(n))
        return {"rowCount": self.row_count}


class TruncWS(FakeWS):
    """Poora column ka read TRUNCATE karta hai (Google ka partial read)."""

    def get(self, rng):
        out = FakeWS.get(self, rng)
        try:
            lo = int("".join(ch for ch in rng.split(":")[0] if ch.isdigit()))
            hi = int("".join(ch for ch in rng.split(":")[-1] if ch.isdigit()))
        except Exception:
            return out
        if lo == 1 and hi > 100:
            return out[:5]          # sirf pehle 5 rows
        return out


class FakeSheet:
    def __init__(self, ws):
        self.ws = ws

    def worksheet(self, title):
        return self.ws


from core import allbagids  # noqa: E402
import core.leads as leads  # noqa: E402

cells = {(1, 1): "BAG_ID"}
for i in range(1, 6):
    cells[(i + 1, 1)] = "BAG%03d" % i
FAKE = FakeSheet(FakeWS(cells))
leads._sheet = lambda timeout=None: FAKE
leads.sheet_available = lambda: True

SRC = src("core/allbagids.py")

# ═══════════════════════════════════════════════════════════════════
head("1) code me safety guards hain")
# ═══════════════════════════════════════════════════════════════════
ok("_read_sheet me tail-probe completeness check",
   "TAIL_PROBE" in SRC and "_read_complete" in SRC, "")
ok("_push me blanking hat gayi (data-loss fix)",
   "clear rows" not in SRC, "")
ok("_push append-only hai (A%d start)",
   "append @ A%d" in SRC, "")
ok("rebuild partial read par abort karta hai",
   "rebuild aborted (data safety)" in SRC, "")
ok("reconcile incomplete read par pointer freeze karta hai",
   "pointer NOT moved" in SRC, "")
ok("restore_missing function hai", "def restore_missing(" in SRC, "")
ok("app.py me restore route hai",
   "/api/bags/all-bag-ids/restore" in src("app.py"), "")
ok("safety backup file use ho raha hai",
   "SHEET_BACKUP_FILE" in SRC, "")

# ═══════════════════════════════════════════════════════════════════
head("2) _push APPEND-ONLY hai (kuch delete nahi hota)")
# ═══════════════════════════════════════════════════════════════════
FAKE.ws.updates = []
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
written = allbagids._push(["BAG006", "BAG007"])
ok("_push ne 2 naye IDs likhe", written == 2, written)
ok("naya ID tail pe (A7) likha gaya",
   FAKE.ws.cells.get((7, 1)) == "BAG006", FAKE.ws.cells.get((7, 1)))
ok("doosra naya ID A8 pe", FAKE.ws.cells.get((8, 1)) == "BAG007",
   FAKE.ws.cells.get((8, 1)))
ok("purane IDs intact hain (BAG001..BAG005)",
   all(FAKE.ws.cells.get((i + 1, 1)) == "BAG%03d" % i
       for i in range(1, 6)), "")
no_blank = True
for _rng, vals in FAKE.ws.updates:
    for row in vals:
        # ⚠️ (13-Dec round-29) sirf COLUMN A check hota hai - B/C/D me
        #    khaali HUB_NAME/HUB_ADDRESS/BAG_DATE ALLOWED hai (bag ka
        #    data na mile to khali string jata hai; wo "delete" nahi
        #    hai). Column A (BAG_ID) = sheet ki truth - wahi kabhi
        #    khaali nahi jana chahiye.
        if row and str(row[0] or "").strip() == "":
            no_blank = False
ok("column A me blank value nahi (ID delete nahi hota)", no_blank,
   FAKE.ws.updates)
# ⚠️ (13-Dec round-29) header ab 4-column hota hai (A1:D1) - A1 ki
#    VALUE preserve honi chahiye (BAG_ID hi rahe).
_a1_writes = [(rng, v) for rng, v in FAKE.ws.updates
              if str(rng).upper().startswith("A1")]
ok("A1 header write sirf A1:D1 completion ke roop me",
   all(":" in str(rng) or rng == "A1" for rng, _v in _a1_writes),
   FAKE.ws.updates)
ok("A1 ki value BAG_ID hi bachi hai",
   all(not v or not v[0] or str(v[0][0] or "") == "BAG_ID"
       for _rng, v in _a1_writes), FAKE.ws.updates)

# ── 2b) sheet me maujood ID dobara push nahi hoti ────────────────────
FAKE.ws.updates = []
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
w2 = allbagids._push(["BAG003", "BAG009"])
ok("maujood ID skip + naya ID append (written=1)", w2 == 1, w2)
ok("duplicate row nahi bani", FAKE.ws.cells.get((7, 1)) == "BAG006",
   FAKE.ws.cells.get((7, 1)))
ok("BAG009 tail pe gaya", FAKE.ws.cells.get((9, 1)) == "BAG009",
   FAKE.ws.cells.get((9, 1)))

# ═══════════════════════════════════════════════════════════════════
head("3) TRUNCATED read detect hoti hai (partial = incomplete)")
# ═══════════════════════════════════════════════════════════════════
t_cells = {(1, 1): "BAG_ID"}
for i in range(1, 101):
    t_cells[(i + 1, 1)] = "BAG%03d" % i
TRUNC = FakeSheet(TruncWS(t_cells))
leads._sheet = lambda timeout=None: TRUNC
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
ids, last = allbagids._read_sheet(force=True)
ok("truncated read me sirf 4 IDs mile (5 rows - header)", len(ids) == 4,
   len(ids))
ok("_read_complete() == False (truncated)", allbagids._read_complete() is False,
   allbagids._read_complete())

# ── 3a) _push partial read par ABORT (data safety) ───────────────────
TRUNC.ws.updates = []
aborted = False
try:
    allbagids._push(["BAG999"])
except Exception as e:
    aborted = True
    err = "%s: %s" % (type(e).__name__, e)
ok("truncated read par _push ABORT hua", aborted, err if aborted else "")
ok("abort me koi write nahi hua",
   all(not str(v).strip() for rng, vals in TRUNC.ws.updates
       for row in vals for v in row) or len(TRUNC.ws.updates) == 0,
   TRUNC.ws.updates[:3])

# ── 3b) rebuild partial read par ABORT ───────────────────────────────
allbagids._job.update({"running": False, "state": "idle"})
r = allbagids.rebuild(background=False)
ok("rebuild truncated read par fail hua",
   (not r.get("ok")) or "incomplete" in str(r.get("job", {}).get("error", "")),
   r)
ok("rebuild ke baad sheet me 101 rows intact hain",
   TRUNC.ws.cells.get((101, 1)) == "BAG100", TRUNC.ws.cells.get((101, 1)))

# ── 3c) reconcile partial read par pointer FREEZE ────────────────────
allbagids._save_row_info(next_row=500, max_row=499)
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
rec = allbagids.reconcile(force=True)
info = allbagids._row_info()
ok("reconcile ne pointer PEECHE nahi kheecha",
   int(info.get("next_row") or 0) == 500, info)
ok("reconcile ne incomplete read ka error report kiya",
   "incomplete" in str(rec.get("error") or ""), rec)

# ═══════════════════════════════════════════════════════════════════
head("4) _run ledger me sheet ke IDs DELETE nahi karta")
# ═══════════════════════════════════════════════════════════════════
leads._sheet = lambda timeout=None: FAKE
FAKE.ws.updates = []
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
allbagids._write_lines(allbagids.SENT_FILE, [])
allbagids._sent_invalidate()
allbagids._run(["BAG050"])          # sirf 1 ID "push"
led = allbagids.sent_ids()
ok("ledger me sheet ke saare IDs bache",
   all(("BAG%03d" % i) in led for i in list(range(1, 8)) + [9]),
   sorted(led)[:12])
ok("ledger me pushed ID bhi hai", "BAG050" in led, "")
ok("ledger reset nahi hua (sheet IDs intact)",
   len([x for x in led if x.startswith("BAG")]) >= 9, len(led))

# ═══════════════════════════════════════════════════════════════════
head("5) restore_missing - missing IDs wapas append")
# ═══════════════════════════════════════════════════════════════════
FAKE.ws.updates = []
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
allbagids._job.update({"running": False, "state": "idle"})
rr = allbagids.restore_missing(["BAG010", "BAG011"], background=False)
ok("restore ok", rr.get("ok"), rr)
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
final_ids, final_last = allbagids._read_sheet(force=True)
ok("restored IDs sheet me hain",
   "BAG010" in final_ids and "BAG011" in final_ids, sorted(final_ids))
ok("purane IDs bhi hain (delete nahi hue)",
   all(("BAG%03d" % i) in final_ids for i in range(1, 6)), "")

# ── 5b) safety backup file bani ──────────────────────────────────────
bp = getattr(allbagids, "SHEET_BACKUP_FILE", "")
ok("safety backup file bani", bool(bp) and os.path.exists(bp), bp)
if bp and os.path.exists(bp):
    with open(bp, encoding="utf-8") as f:
        bl = {x.strip() for x in f if x.strip()}
    ok("safety backup me sheet IDs hain",
       "BAG010" in bl and "BAG001" in bl, len(bl))

print("\nALL_BAG_IDS SAFETY: PASS=%d FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
