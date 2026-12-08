"""OFFLINE TEST - assignments lost-update race (09-Dec fix).

BUG: assignments.json me har writer pattern ye tha:
        a = assignments()      # READ  (koi lock nahi)
        a[sid] = ...           # MUTATE
        save_assignments(a)    # WRITE (lock sirf yahan)
Do writers beech me aaye to DONO wahi purana dict padhte the aur last
writer pehle wale ka change OVERWRITE kar deta tha -> assignment gayab.

Ye test race window ko JAAN-BOOJHAKAR khulta hai (assignments() me sleep)
aur dekhta hai ki dono writers ka change bacha ya nahi.

FIX: leads.assignment_lock() (RLock) - poora read-modify-write atomic.

Offline: koi network / sheet / Chrome nahi.
"""
import os
import shutil
import sys
import tempfile
import threading
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_assign_race_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import leads  # noqa: E402

# ⚠️ test mobiles 5 se start hote hain - repo ka PII scan 10-digit
#    numbers (6-9 se start) ko fail karta hai.
DP_A = "5000000001"
DP_B = "5000000002"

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
print("ASSIGNMENTS - lost-update race test (offline)")
print("=" * 72)

# ── 1) read ko slow karo - race window 0.5 s ─────────────────────────────
_orig_assignments = leads.assignments
_reads = {"n": 0}
_read_lock = threading.Lock()


def slow_assignments():
    with _read_lock:
        _reads["n"] += 1
    d = _orig_assignments()
    time.sleep(0.5)            # <- race window
    return d


leads.assignments = slow_assignments

results = {}


def worker(tag, sid):
    try:
        leads.assign([sid], dp=DP_A, by=tag, source="test")
        results[tag] = "ok"
    except Exception as e:
        results[tag] = "ERR %s" % e


# ── 2) do writers SAME time pe (read-read-write-write pattern) ──────────
leads.save_assignments({})
t1 = threading.Thread(target=worker, args=("A", "SIDA"))
t2 = threading.Thread(target=worker, args=("B", "SIDB"))
t1.start()
t2.start()
t1.join(30)
t2.join(30)

final = _orig_assignments()
print("  final assignments: %s" % sorted(final.keys()))
ok("writer A ka assignment bacha", "SIDA" in final, sorted(final.keys()))
ok("writer B ka assignment bacha", "SIDB" in final, sorted(final.keys()))
ok("dono writers ne read kiya (race window khula)",
   _reads["n"] >= 2, _reads)

# ── 3) assign + unassign ek saath - delete bhi nahi jani chahiye ────────
leads.save_assignments({"KEEP": {"dp": "1", "tc": ""},
                        "DROP": {"dp": "2", "tc": ""}})
leads.assignments = slow_assignments
res2 = {}


def w_unassign():
    try:
        leads.unassign(["DROP"], by="X", source="test")
        res2["u"] = "ok"
    except Exception as e:
        res2["u"] = "ERR %s" % e


def w_assign():
    try:
        leads.assign(["NEWONE"], dp=DP_B, by="Y", source="test")
        res2["a"] = "ok"
    except Exception as e:
        res2["a"] = "ERR %s" % e


ta = threading.Thread(target=w_unassign)
tb = threading.Thread(target=w_assign)
ta.start()
tb.start()
ta.join(30)
tb.join(30)

final2 = _orig_assignments()
print("  final assignments: %s" % sorted(final2.keys()))
ok("unassign ke baad DROP gayab hua", "DROP" not in final2,
   sorted(final2.keys()))
ok("concurrent assign bacha (delete wipe nahi hua)",
   "NEWONE" in final2, sorted(final2.keys()))
ok("KEEP chala nahi", "KEEP" in final2, sorted(final2.keys()))

# ── 4) lock RLock hai - nested call safe ────────────────────────────────
leads.assignments = _orig_assignments
nested = {"ok": False}
try:
    with leads.assignment_lock():
        with leads.assignment_lock():
            leads.assign(["NESTED"], dp=DP_A, by="Z", source="test")
            nested["ok"] = True
except Exception as e:
    nested["ok"] = False
    print("   nested err: %s" % e)
ok("nested assignment_lock safe (RLock)", nested["ok"])
ok("nested assignment saved", "NESTED" in leads.assignments(),
   sorted(leads.assignments().keys()))

print("=" * 72)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 72)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
