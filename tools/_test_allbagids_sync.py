"""OFFLINE TEST - ALL_BAG_IDS ground-truth fix (09-Dec).

USER report: "MAINE NEW BAGS SEARCH KREN HAI PR VO GOOGLE SHEET MAI
APNE AAP NAHI GYE HAI JO KI 'ALL_BAG_IDS' IS TAB MAI A COLUMN MAI UPDATE
HONA CHAIYE THE".

ROOT CAUSE (live server par pakda gaya):
  * Sheet me 65,320 rows thi (purane manual push se)
  * App ka LOCAL pointer (all_bag_ids_row.json) sirf row 24,368 par tha
  * Auto-push us pointer se likhta tha -> PURANI rows OVERWRITE ho
    jati thi (12,206 duplicate rows + 393 bag IDs permanently gayab)
  * Ledger "sent" bol deta tha -> missing IDs dobara push hi nahi hote
  * Natija: user ke naye search kiye bags sheet me dikhe hi nahi

FIX (core/allbagids.py):
  1) _read_sheet()  - sheet ka column A = GROUND TRUTH (real last row)
  2) reconcile()    - ledger <-> sheet match + missing IDs re-queue
  3) rebuild()      - tab ko sorted+unique list se saaf karta hai
  4) _auto_append() - write position sheet ki ASLI position se

Offline: koi real Google Sheet / network nahi - fake sheet client.
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_abi2_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
# ⚠️ AUTO ON rakha hai - _auto_tick() test karna hai (auto thread
#    kabhi start nahi hota - start_auto() call nahi kiya).
os.environ["EKART_ALL_BAG_IDS_AUTO"] = "1"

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


# ── fake sheet client (values.get + update + resize) ────────────────────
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
            if v:
                out.append([v])
            else:
                out.append([])
        while out and not out[-1]:
            out.pop()
        return out

    def resize(self, n):
        self.row_count = max(self.row_count, int(n))
        return {"rowCount": self.row_count}


class FakeSheet:
    def __init__(self, cells=None):
        self.ws = FakeWS(cells)

    def worksheet(self, title):
        return self.ws


from core import allbagids  # noqa: E402
import core.leads as leads  # noqa: E402

FAKE = FakeSheet()
leads._sheet = lambda timeout=None: FAKE
leads.sheet_available = lambda: True

SRC = src("core/allbagids.py")

# ═══════════════════════════════════════════════════════════════════
head("1) code me ground-truth functions hain")
# ═══════════════════════════════════════════════════════════════════
for fn in ("def _read_sheet(", "def reconcile(", "def rebuild(",
           "def _app_bag_ids(", "def _rebuild_run("):
    ok("allbagids me %s" % fn, fn in SRC, "")
ok("auto-push sheet ki asli position use karta hai",
   "_read_sheet()" in SRC and "_sheet_last + 1" in SRC, "")
ok("startup par reconcile chalta hai",
   "allbagids-reconcile" in SRC, "")
ok("auto_loop me reconcile hai", "reconcile()" in SRC, "")
ok("app.py me reconcile route",
   "/api/bags/all-bag-ids/reconcile" in src("app.py"), "")
ok("app.py me rebuild route",
   "/api/bags/all-bag-ids/rebuild" in src("app.py"), "")

# ═══════════════════════════════════════════════════════════════════
head("2) _read_sheet - column A truth + last row")
# ═══════════════════════════════════════════════════════════════════
cells = {(1, 1): "BAG_ID"}
for i in range(1, 6):
    cells[(i + 1, 1)] = "BAG%03d" % i
FAKE = FakeSheet(cells)
leads._sheet = lambda timeout=None: FAKE

ids, last = allbagids._read_sheet(force=True)
ok("sheet se 5 IDs padhe", len(ids) == 5, ids)
ok("header IDs me nahi", "BAG_ID" not in ids, ids)
ok("last row = 6 (header + 5)", last == 6, last)
ok("values normalized", all(x == x.upper() for x in ids), ids)

# ═══════════════════════════════════════════════════════════════════
head("3) reconcile - ledger <-> sheet match + missing re-queue")
# ═══════════════════════════════════════════════════════════════════
# sheet me BAG001..BAG005 hai; ledger me BAG001..BAG009 (BAG006-009
# "sent" bol rahe the par sheet me the hi nahi -> overwrite ho gaye)
allbagids._write_lines(allbagids.SENT_FILE,
                       ["BAG%03d" % i for i in range(1, 10)])
allbagids._sent_invalidate()
# app ke paas BAG003, BAG010 hai (BAG010 sheet me missing)
allbagids._app_bag_ids = lambda: {"BAG003", "BAG010"}
allbagids._auto_pending.clear()

# pointer DRIFT set karo - sheet me 6 rows, pointer 20 bol raha hai
allbagids._save_row_info(next_row=20, max_row=19)

r = allbagids.reconcile(force=True)
# (09-Dec round 8) ledger me "sent" par sheet me NAHI wale IDs (BAG006-
# 009) bhi re-queue hote hain - self-heal (wahi 37,871 delete ka fix).
ok("reconcile missing count = 5 (BAG006-010)", r.get("missing") == 5, r)
ok("missing IDs queue me gaye",
   all(x in allbagids._auto_pending
       for x in ("BAG006", "BAG007", "BAG008", "BAG009", "BAG010")),
   sorted(allbagids._auto_pending))
ok("reconcile ne force-queue kiya (queued=5)", r.get("queued") == 5, r)
info = allbagids._row_info()
ok("pointer sheet ke last row se match (6+1=7)",
   int(info.get("next_row") or 0) == 7, info)
ok("ledger me sheet ke saare IDs",
   all(("BAG%03d" % i) in allbagids.sent_ids() for i in range(1, 6)), "")
ok("ledger me purane 'sent' IDs bhi bache (delete nahi hue)",
   all(("BAG%03d" % i) in allbagids.sent_ids() for i in range(6, 10)), "")

# ── 3b) ledger me "sent" hone wale IDs bhi force-queue hote hain ────
# ⚠️ Ye USER ka original bug tha: ID ledger me "sent" tha (par sheet
#    me nahi) -> note_new() usko SKIP kar deta tha -> kabhi push nahi.
allbagids._auto_pending.clear()
allbagids._write_lines(allbagids.SENT_FILE, ["BAG006"])  # "sent" but
allbagids._sent_invalidate()                             # sheet me nahi
nq = allbagids.note_new(["BAG006"], force=True)
ok("note_new(force=True) ledger me 'sent' ID ko bhi queue karta hai",
   nq == 1 and "BAG006" in allbagids._auto_pending, (nq,))
allbagids._auto_pending.clear()
nq2 = allbagids.note_new(["BAG006"], force=False)
ok("note_new(force=False) ledger me 'sent' ID ko skip karta hai",
   nq2 == 0, nq2)

# ── 3c) _auto_tick - sheet me missing ID push hona CHAHIYE ─────────
# ledger me "sent" hai par sheet me nahi -> tick use push karega
allbagids._auto_pending.clear()
allbagids._write_lines(allbagids.SENT_FILE, ["BAG001", "BAG002", "BAG003",
                                             "BAG004", "BAG005", "BAG006"])
allbagids._sent_invalidate()
allbagids._auto_pending.add("BAG006")   # ledger me sent, sheet me nahi
allbagids._truth["ids"] = {"BAG001", "BAG002", "BAG003", "BAG004", "BAG005"}
allbagids._truth["last_row"] = 6
allbagids._truth["at"] = time.time()
allbagids._auto_tick()
ok("_auto_tick ne sheet-missing ID push kiya (ledger me 'sent' hone par bhi)",
   "BAG006" in allbagids.sent_ids() and
   FAKE.ws.cells.get((7, 1)) == "BAG006",
   (FAKE.ws.cells.get((7, 1)), sorted(allbagids.sent_ids())))
# wapas normal state
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
allbagids._auto_pending.clear()

# ═══════════════════════════════════════════════════════════════════
head("4) _auto_append - purani rows OVERWRITE nahi hoti")
# ═══════════════════════════════════════════════════════════════════
# sheet: A1..A6 (header + 5). pointer jaan-boojh kar 3 set karo
# (drift) - append A7 par hona chahiye, A3 overwrite NAHI.
# ⚠️ Fake sheet reset - pichle test (3c) ne BAG006 add kiya tha.
FAKE.ws.cells = {(1, 1): "BAG_ID"}
for _i in range(1, 6):
    FAKE.ws.cells[(_i + 1, 1)] = "BAG%03d" % _i
allbagids._save_row_info(next_row=3, max_row=2)
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
FAKE.ws.updates = []
n = allbagids._auto_append(["NEWA", "NEWB"])
ok("2 IDs append hue", n == 2, n)
ok("A3 overwrite nahi hua (BAG002 intact)",
   FAKE.ws.cells.get((3, 1)) == "BAG002", FAKE.ws.cells.get((3, 1)))
ok("A6 purana row intact", FAKE.ws.cells.get((6, 1)) == "BAG005",
   FAKE.ws.cells.get((6, 1)))
ok("naye IDs A7/A8 par lage",
   FAKE.ws.cells.get((7, 1)) == "NEWA" and
   FAKE.ws.cells.get((8, 1)) == "NEWB",
   (FAKE.ws.cells.get((7, 1)), FAKE.ws.cells.get((8, 1))))
info2 = allbagids._row_info()
ok("pointer 9 (8+1)", int(info2.get("next_row") or 0) == 9, info2)

# ═══════════════════════════════════════════════════════════════════
head("5) rebuild - sorted + unique + missing add")
# ═══════════════════════════════════════════════════════════════════
allbagids._app_bag_ids = lambda: {"BAG003", "BAG010"}
FAKE.ws.cells = {(1, 1): "BAG_ID"}
for i in range(1, 6):
    FAKE.ws.cells[(i + 1, 1)] = "BAG%03d" % i
FAKE.ws.cells[(7, 1)] = "NEWA"
FAKE.ws.cells[(8, 1)] = "NEWB"
allbagids._write_lines(allbagids.SENT_FILE, [])
allbagids._sent_invalidate()
allbagids._save_row_info(next_row=99, max_row=98)

r2 = allbagids.rebuild(background=False)
ok("rebuild ok", r2.get("ok") is True, r2)
vals = [v for (rr, cc), v in sorted(FAKE.ws.cells.items()) if cc == 1]
ok("header A1", vals[0] == "BAG_ID", vals[:3])
body = vals[1:]
ok("unique hai (duplicate nahi)", len(body) == len(set(body)), body)
ok("sorted hai", body == sorted(body), body)
ok("BAG010 add hua", "BAG010" in body, body)
ok("NEWA/NEWB bache", "NEWA" in body and "NEWB" in body, body)
ok("purane IDs bache (delete nahi)", "BAG001" in body and "BAG005" in body,
   body)
ok("ledger rebuild ke baad = sheet",
   allbagids.sent_ids() == set(body), (len(allbagids.sent_ids()), len(body)))
info3 = allbagids._row_info()
ok("pointer = len+2", int(info3.get("next_row") or 0) == len(body) + 2,
   (info3, len(body)))

# ═══════════════════════════════════════════════════════════════════
head("6) auto_status me sync info")
# ═══════════════════════════════════════════════════════════════════
st = allbagids.auto_status()
ok("auto_status me sync block", isinstance(st.get("sync"), dict), st)
ok("sync me sheet rows", "sheet_rows" in (st.get("sync") or {}),
   st.get("sync"))

# ═══════════════════════════════════════════════════════════════════
head("7) _auto_tick - pending IDs push + ledger update")
# ═══════════════════════════════════════════════════════════════════
FAKE.ws.cells = {(1, 1): "BAG_ID"}
allbagids._write_lines(allbagids.SENT_FILE, [])
allbagids._sent_invalidate()
allbagids._save_row_info(next_row=2, max_row=1)
# truth cache stale hai (rebuild ke baad) -> force refresh
allbagids._truth["ids"] = None
allbagids._truth["at"] = 0.0
allbagids._auto_pending.clear()
allbagids.note_new(["TICKA", "TICKB"])
allbagids._auto_tick()
ok("TICKA sheet me", FAKE.ws.cells.get((2, 1)) == "TICKA",
   FAKE.ws.cells.get((2, 1)))
ok("TICKB sheet me", FAKE.ws.cells.get((3, 1)) == "TICKB",
   FAKE.ws.cells.get((3, 1)))
ok("ledger me dono", {"TICKA", "TICKB"} <= allbagids.sent_ids(),
   sorted(allbagids.sent_ids()))
pf = allbagids.pending_ids()
ok("pushed IDs pending file se hat gaye",
   "TICKA" not in pf and "TICKB" not in pf, pf)

# ═══════════════════════════════════════════════════════════════════
head("8) _true_last_row - stale cache par bhi asli tail mila")
# ═══════════════════════════════════════════════════════════════════
# sheet me 8 rows (header + 7 IDs). cached truth jaan-boojh kar
# 3 bol raha hai (stale) - probe ko 8 batana chahiye.
FAKE.ws.cells = {(1, 1): "BAG_ID"}
for i in range(1, 8):
    FAKE.ws.cells[(i + 1, 1)] = "BAG%03d" % i
last = allbagids._true_last_row(FAKE.ws, 3)
ok("stale hint (3) par bhi asli last row (8) mila", last == 8, last)
last2 = allbagids._true_last_row(FAKE.ws, 8)
ok("sahi hint (8) par last row = 8", last2 == 8, last2)

# ═══════════════════════════════════════════════════════════════════
head("9) stale cache ke saath _auto_append overwrite NAHI karta")
# ═══════════════════════════════════════════════════════════════════
# cached truth stale (last_row=3) par bhi write A9 par hona chahiye
allbagids._save_row_info(next_row=3, max_row=2)
allbagids._truth["ids"] = {"BAG001"}
allbagids._truth["last_row"] = 3
allbagids._truth["at"] = time.time()
FAKE.ws.updates = []
n = allbagids._auto_append(["STALEX"])
ok("stale cache par bhi 1 ID likha", n == 1, n)
ok("purani row (A4) intact - overwrite nahi",
   FAKE.ws.cells.get((4, 1)) == "BAG003", FAKE.ws.cells.get((4, 1)))
ok("naya ID A9 par likha (asli tail ke baad)",
   FAKE.ws.cells.get((9, 1)) == "STALEX",
   (FAKE.ws.cells.get((8, 1)), FAKE.ws.cells.get((9, 1))))

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
