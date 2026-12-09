"""OFFLINE TEST - sheet-down circuit breaker + sheet ONE-TIME rule (10-Dec).

09-Dec: sheet read fail -> map = {} (falsy) -> cache bypass -> har request
        30 s ka ReadTimeout pay karti thi (/api/advance* = 31 s).
        Fix: negative caching + background refresh + circuit breaker.

10-Dec: USER RULE - "Google Sheet se sirf ONE-TIME reference lena".
        `pincode_map()` / `dp_name_map()` ab KABHI network nahi padhte.
        Sheet sirf explicit import path se padha jaata hai
        (`_read_pincode_map` / `import_pincode_map_from_sheet`).
        Is test me:
          * pincode_map() -> 0 network calls
          * dp_name_map() -> 0 network calls
          * explicit import read fail -> {} + circuit breaker ON
          * breaker ON par sheet_team() fast-fail (network 0)

Koi real Google Sheet call NAHI hota (fake _sheet).
"""
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_sheetdown_")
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


from core import leads  # noqa: E402

# original _sheet ka source PEHLE capture karo (monkeypatch se pehle)
import inspect  # noqa: E402
_ORIG_SHEET_SRC = inspect.getsource(leads._sheet)

print("=" * 70)
print("SHEET-DOWN BREAKER + sheet ONE-TIME rule (offline)")
print("=" * 70)

# ── fake sheet that ALWAYS times out ─────────────────────────────────────
calls = {"n": 0, "timeout": 30}


class FakeWS:
    title = "hubs"
    row_count = 10

    def get_all_values(self):
        calls["n"] += 1
        raise TimeoutError("simulated ReadTimeout")


class FakeSh:
    def worksheet(self, title):
        return FakeWS()


def fake_sheet(timeout=None):
    calls["timeout"] = timeout
    return FakeSh()


leads._sheet = fake_sheet

# ── 1. fresh state ───────────────────────────────────────────────────────
leads._pin_cache.update({"map": None, "at": 0, "loading": False})
leads._sheet_state.update({"down_until": 0.0, "last_err": "",
                            "failures": 0})
ok("initially sheet is UP", leads.sheet_down() is False)

# ── 2. pincode_map() = LOCAL ONLY (no network!) ──────────────────────────
n_before = calls["n"]
t0 = time.time()
m = leads.pincode_map(max_wait=5)
dt = time.time() - t0
ok("pincode_map() ne sheet NAHI padha (one-time rule)",
   calls["n"] == n_before, calls)
ok("pincode_map() fast hai (<0.5s)", dt < 0.5, "%.2fs" % dt)
ok("pincode_map() dict deta hai", isinstance(m, dict), m)
ok("local area nahi hai to map khali", m == {}, m)

# ── 2b. dp_name_map() = LOCAL ONLY (no network!) ─────────────────────────
n_before = calls["n"]
m2 = leads.dp_name_map()
ok("dp_name_map() ne sheet NAHI padha", calls["n"] == n_before, calls)
ok("dp_name_map() dict deta hai", isinstance(m2, dict), m2)

# ── 3. EXPLICIT import read fail -> {} + circuit breaker ON ───────────────
t0 = time.time()
m3 = leads._read_pincode_map(timeout=5)
dt3 = time.time() - t0
ok("explicit read fail -> empty map", m3 == {}, m3)
ok("read was attempted", calls["n"] >= 1, calls)
ok("short timeout used (<=6s, not 30)", calls["timeout"] <= 6, calls)
ok("circuit breaker ON after failure", leads.sheet_down() is True,
   leads.sheet_down_info())
ok("last error recorded", "TimeoutError" in leads.sheet_down_info()["last_err"],
   leads.sheet_down_info())

# ── 4. breaker ON par bhi pincode_map() network nahi chhoo raha ───────────
n_before = calls["n"]
t0 = time.time()
m4 = leads.pincode_map(max_wait=5)
dt4 = time.time() - t0
ok("breaker ON par bhi pincode_map() ne sheet NAHI padha",
   calls["n"] == n_before, calls)
ok("breaker ON par bhi pincode_map() instant", dt4 < 0.5, "%.2fs" % dt4)

# ── 5. sheet_team() fast-fails when the sheet is down ───────────────────
leads._sheet_state["down_until"] = time.time() + 300
n_before = calls["n"]
t0 = time.time()
dps, tcs = leads.sheet_team()
dt5 = time.time() - t0
ok("sheet_team fast-fails (<0.5s)", dt5 < 0.5, "%.2fs" % dt5)
ok("sheet_team returns no members", dps == [] and tcs == [],
   (dps, tcs))
ok("sheet_team did NOT hit the network", calls["n"] == n_before, calls)

# ── 6. import_team_from_sheet reports sheet_down ─────────────────────────
r = leads.import_team_from_sheet()
ok("import reports sheet_down", r.get("sheet_down") is True, r)
ok("import error message mentions cache", "cache" in (r.get("error") or ""),
   r.get("error"))

# ── 7. _sheet(timeout=12) -> EXACT timeout (not max(env,12)) ─────────────
ok("explicit timeout overrides env default",
   "_tmo = max(3, int(timeout))" in _ORIG_SHEET_SRC,
   _ORIG_SHEET_SRC[_ORIG_SHEET_SRC.find("_tmo ="):][:140])

print("=" * 70)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
