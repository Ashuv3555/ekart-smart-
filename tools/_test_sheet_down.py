"""OFFLINE TEST - sheet-down circuit breaker + pincode_map fast path (09-Dec).

BEFORE: sheet read fail -> map = {} (falsy) -> cache bypass -> har request
        30 s ka ReadTimeout pay karti thi (/api/advance* = 31 s).
AFTER : negative caching + background refresh + circuit breaker ->
        request 0 s.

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
print("SHEET-DOWN BREAKER + pincode_map FAST PATH (offline)")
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

# ── 2. failing read -> {} + circuit breaker ON ───────────────────────────
t0 = time.time()
m = leads.pincode_map(max_wait=5)
dt = time.time() - t0
ok("failed read -> empty map", m == {}, m)
ok("read was attempted", calls["n"] >= 1, calls)
ok("short timeout used (<=6s, not 30)", calls["timeout"] <= 6, calls)
ok("circuit breaker ON after failure", leads.sheet_down() is True,
   leads.sheet_down_info())
ok("last error recorded", "TimeoutError" in leads.sheet_down_info()["last_err"],
   leads.sheet_down_info())

# ── 3. NEGATIVE CACHE: 2nd call must NOT hit the network ────────────────
n_before = calls["n"]
t0 = time.time()
m2 = leads.pincode_map(max_wait=5)
dt2 = time.time() - t0
ok("2nd call did NOT re-read the sheet", calls["n"] == n_before,
   "%s -> %s" % (n_before, calls["n"]))
ok("2nd call returned instantly (<0.5s)", dt2 < 0.5, "%.2fs" % dt2)
ok("2nd call returned same map", m2 == m, m2)

# ── 4. NON-BLOCKING path (max_wait=0) returns immediately ───────────────
leads._pin_cache.update({"map": None, "at": 0, "loading": False})
leads._sheet_state.update({"down_until": 0.0, "last_err": "",
                            "failures": 0})
n_before = calls["n"]
t0 = time.time()
m3 = leads.pincode_map()          # no max_wait -> background refresh
dt3 = time.time() - t0
ok("non-blocking call returned fast (<0.5s)", dt3 < 0.5, "%.2fs" % dt3)
ok("non-blocking call returns a dict", isinstance(m3, dict), m3)
time.sleep(0.4)                   # background thread gets a chance
ok("background refresh ran the read", calls["n"] > n_before, calls)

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
