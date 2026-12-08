"""OFFLINE TEST - sheets_mirror: json import bug + state file round-trip.

BUG (09-Dec): core/sheets_mirror.py me `import json` MISSING tha ->
_read() hamesha default {} return karta tha, _write() hamesha False ->
state file (sheets_mirror_state.json) kabhi write nahi hui -> UI ka
"Snapshot" status hamesha khaali/stale dikhta tha.

Ye test:
  1. state file ka round-trip (write -> read) kaam karta hai
  2. status() me last_at / last_rows wapas milte hain
  3. _read missing file par default deta hai (crash nahi)
  4. _write nested dict + unicode survive karta hai
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_mirror_")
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


from core import sheets_mirror as M  # noqa: E402

print("=" * 70)
print("SHEETS MIRROR - state file round-trip (offline)")
print("=" * 70)

# temp paths
M.STATE_FILE = os.path.join(TMP, "sheets_mirror_state.json")

# ── 1. write -> read round-trip ─────────────────────────────────────────
data = {"last_at": "2026-12-09 02:30:00", "last_rows": 123, "tab": "Snapshot",
        "ok": True, "unicode": "हिन्दी ✓"}
w = M._write(M.STATE_FILE, data)
ok("write succeeded", w is True, "write returned %s" % w)
ok("state file exists", os.path.exists(M.STATE_FILE))
r = M._read(M.STATE_FILE, {})
ok("read returned the data", r == data, r)
ok("last_rows survived", r.get("last_rows") == 123, r)
ok("unicode survived", r.get("unicode") == "हिन्दी ✓", r)

# ── 2. status() reflects the file ───────────────────────────────────────
st = M.status()
ok("status ok", st.get("ok") is True, st)
ok("status last_at", st.get("last_at") == "2026-12-09 02:30:00", st)
ok("status last_rows", st.get("last_rows") == 123, st)
ok("status tab", st.get("tab") == "Snapshot", st)

# ── 3. missing file -> default, no crash ────────────────────────────────
M.STATE_FILE = os.path.join(TMP, "nope.json")
d = M._read(M.STATE_FILE, {"x": 1})
ok("missing file -> default", d == {"x": 1}, d)
st2 = M.status()
ok("status on missing file is safe", st2.get("ok") is True, st2)
ok("status last_rows defaults 0", st2.get("last_rows") == 0, st2)

# ── 4. corrupt file -> default (no crash) ───────────────────────────────
M.STATE_FILE = os.path.join(TMP, "bad.json")
with open(M.STATE_FILE, "w", encoding="utf-8") as f:
    f.write("{not json")
d2 = M._read(M.STATE_FILE, {"fallback": True})
ok("corrupt file -> default", d2 == {"fallback": True}, d2)

# ── 5. _rows() works offline (no sheet) ─────────────────────────────────
try:
    rows = M._rows(limit=5)
    ok("_rows() returns a list", isinstance(rows, list), type(rows))
except Exception as e:
    ok("_rows() returns a list", False, "%s: %s" % (type(e).__name__, e))

print("=" * 70)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
