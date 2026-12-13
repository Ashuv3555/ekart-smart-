"""ROUND 28 - user-requested fixes regression test.

  1) bags-creator check TIME user-configurable (round budget + gap)
     - settings: bc_round_minutes / bc_gap_minutes
     - default: round 10 min, gap = auto ladder (2/5/10/15)
     - /api/bags-creator/config GET/POST + validation
  2) Refresh-all-statuses LIVE count (stale snapshot nahi)
     - status() me live_total / live_non_delivered
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r28_")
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


print("=" * 76)
print("ROUND 28 - USER-REQUESTED FIXES")
print("=" * 76)

# ── 1) bags-creator time config ───────────────────────────────────────
print("\n=== 1) bags-creator configurable time ===")
from core import bagscreator as BC  # noqa: E402
from core import settings  # noqa: E402

ok("default round time 10 min", BC._round_minutes() == 10, BC._round_minutes())
ok("default round budget 600 s", BC._round_budget_sec() == 600,
   BC._round_budget_sec())
ok("default gap = auto (0)", BC._gap_minutes() == 0, BC._gap_minutes())
ok("auto gap ladder round 1 = 120 s", BC._recheck_delay(1) == 120,
   BC._recheck_delay(1))
ok("auto gap ladder round 4 = 900 s", BC._recheck_delay(4) == 900,
   BC._recheck_delay(4))
ok("auto gap ladder round 9 = 900 s (last)", BC._recheck_delay(9) == 900,
   BC._recheck_delay(9))

settings.set_value("bc_round_minutes", 30)
ok("round time setting se 30 min", BC._round_minutes() == 30,
   BC._round_minutes())
ok("round budget ab 1800 s", BC._round_budget_sec() == 1800,
   BC._round_budget_sec())

settings.set_value("bc_gap_minutes", 7)
ok("gap setting se 7 min", BC._gap_minutes() == 7, BC._gap_minutes())
ok("gap override: delay round 1 = 420 s", BC._recheck_delay(1) == 420,
   BC._recheck_delay(1))
ok("gap override: delay round 9 = 420 s", BC._recheck_delay(9) == 420,
   BC._recheck_delay(9))

settings.set_value("bc_round_minutes", 999)
ok("round time clamp 240 max", BC._round_minutes() == 240, BC._round_minutes())
settings.set_value("bc_round_minutes", "abc")
ok("round time invalid -> default 10", BC._round_minutes() == 10,
   BC._round_minutes())
settings.set_value("bc_gap_minutes", -5)
ok("gap negative -> 0 (auto)", BC._gap_minutes() == 0, BC._gap_minutes())
settings.set_value("bc_gap_minutes", 99999)
ok("gap clamp 720 max", BC._gap_minutes() == 720, BC._gap_minutes())

# cleanup settings (test isolation)
settings.set_value("bc_round_minutes", "")
settings.set_value("bc_gap_minutes", "")

# status payload me config expose hota hai
st = BC.status()
ok("status me round_minutes", int(st.get("round_minutes") or 0) == 10,
   st.get("round_minutes"))
ok("status me gap_minutes", int(st.get("gap_minutes") or 0) == 0,
   st.get("gap_minutes"))

# ── 2) config API ─────────────────────────────────────────────────────
print("\n=== 2) /api/bags-creator/config API ===")
import app as appmod  # noqa: E402

client = appmod.app.test_client()
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "r28"

r = client.get("/api/bags-creator/config")
j = r.get_json() or {}
ok("GET config -> 200", r.status_code == 200, r.status_code)
ok("GET config round=10 gap=0", (j.get("round_minutes") == 10
                                 and j.get("gap_minutes") == 0), j)

r = client.post("/api/bags-creator/config",
                json={"round_minutes": 45, "gap_minutes": 12})
j = r.get_json() or {}
ok("POST config ok", r.status_code == 200 and j.get("ok") is True, j)
ok("POST config round=45 gap=12", (j.get("round_minutes") == 45
                                   and j.get("gap_minutes") == 12), j)
ok("settings me round 45",
   str(settings.get("bc_round_minutes", "")) == "45",
   settings.get("bc_round_minutes", ""))
ok("_round_budget_sec() 2700", BC._round_budget_sec() == 2700,
   BC._round_budget_sec())

r = client.post("/api/bags-creator/config", json={"round_minutes": 9999})
ok("POST config round 9999 -> 400", r.status_code == 400, r.status_code)
r = client.post("/api/bags-creator/config", json={"round_minutes": "abc"})
ok("POST config abc -> 400", r.status_code == 400, r.status_code)
r = client.post("/api/bags-creator/config", json={"gap_minutes": -3})
ok("POST config gap -3 -> 400", r.status_code == 400, r.status_code)
r = client.post("/api/bags-creator/config", json={})
ok("POST config empty -> 400", r.status_code == 400, r.status_code)

# ── 3) refresh-status live count ──────────────────────────────────────
print("\n=== 3) refresh-status LIVE count ===")
from core import refreshstatus as RS  # noqa: E402

st = RS.status()
ok("status me live_total hai", "live_total" in st, sorted(st.keys())[:12])
ok("live_total int >= 0",
   isinstance(st.get("live_total"), int) and st["live_total"] >= 0,
   st.get("live_total"))
ok("live_non_delivered int >= 0",
   isinstance(st.get("live_non_delivered"), int)
   and st["live_non_delivered"] >= 0, st.get("live_non_delivered"))
lt1, nd1 = RS._live_counts()
lt2, nd2 = RS._live_counts(max_age=0)
ok("_live_counts dobara call -> values consistent", (lt1, nd1) == (lt2, nd2),
   "%s vs %s" % ((lt1, nd1), (lt2, nd2)))
ok("_live_counts <= visible_ids total",
   lt2 <= len(RS.visible_ids()) + len(RS.visible_ids(True)),
   "%s vs %s" % (lt2, len(RS.visible_ids())))

r = client.get("/api/refresh-status")
j = (r.get_json() or {}).get("refresh") or {}
ok("API refresh-status me live_total",
   "live_total" in j and "live_non_delivered" in j,
   {k: j.get(k) for k in ("total", "live_total", "live_non_delivered")})

# ── 4) UI wiring (static checks) ──────────────────────────────────────
print("\n=== 4) UI wiring ===")
js = open(os.path.join(APP, "static", "js", "app.js"),
          encoding="utf-8", errors="replace").read()
html = open(os.path.join(APP, "templates", "index.html"),
            encoding="utf-8", errors="replace").read()
ok("app.js -> /api/bags-creator/config call hai",
   "/api/bags-creator/config" in js)
ok("app.js -> live_total use hota hai", "live_total" in js)
ok("app.js -> bcTimeSave wired", "bcTimeSave" in js)
ok("index.html -> bcRoundMin input", 'id="bcRoundMin"' in html)
ok("index.html -> bcGapMin input", 'id="bcGapMin"' in html)
ok("index.html -> bcTimeSave button", 'id="bcTimeSave"' in html)
ok("index.html -> 'har round max 10 minute' hard-code GAYA",
   "Har round max 10 minute" not in html)
ok("app.js -> 'har round max 10 min' hard-code GAYA",
   "'har round max 10 min'" not in js)

print("\n" + "=" * 76)
print("ROUND 28 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
