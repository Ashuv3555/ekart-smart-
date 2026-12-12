"""ROUND 27 - regression test for the 6 bugs found in the website-wide hunt.

  1) relay failure log IST stamp (UTC nahi)
  2) /api/shipments?per_page=abc -> 200 (pehle 500)
  3) /api/shipments?per_page=0 -> bounded rows (pehle poora table dump)
  4) /api/shipments?per_page=99999 -> capped at 500
  5) /api/shipments?page=abc -> 200
  6) app.js me undefined function call nahi (renderRouteDps)
  7) bulkbags: worker offline par resume_if_needed naya job nahi banata
"""
import os
import re
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r27_")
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
print("ROUND 27 - WEBSITE BUG HUNT REGRESSION")
print("=" * 76)

# ── 1) relay failure log -> IST ───────────────────────────────────────
print("\n=== 1) relay failure log IST stamp ===")
from core import relay as R  # noqa: E402

R._DEAD.clear()
R._log_failure("https://humanrightswing.in/api/relay.php", "ping",
               "synthetic", "connect")
with open(R._FAIL_LOG, encoding="utf-8") as f:
    line = f.readlines()[-1]
import json  # noqa: E402
rec = json.loads(line)
from core import isttime  # noqa: E402
ok("failure log timestamp IST hai",
   rec.get("at", "")[:19] == isttime.stamp()[:19],
   "%s vs %s" % (rec.get("at"), isttime.stamp()))
# static check: core module me server-local full stamp nahi
import ast  # noqa: E402
CORE = os.path.join(APP, "core")
bad_stamp = []
for fn in sorted(os.listdir(CORE)):
    if not fn.endswith(".py") or fn == "isttime.py":
        continue
    p = os.path.join(CORE, fn)
    try:
        t = ast.parse(open(p, encoding="utf-8", errors="ignore").read())
    except SyntaxError:
        continue
    for node in ast.walk(t):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "time"
                and node.func.attr == "strftime"):
            for a in node.args:
                if (isinstance(a, ast.Constant)
                        and a.value == "%Y-%m-%d %H:%M:%S"):
                    bad_stamp.append("%s:%d" % (fn, node.lineno))
ok("core me server-local full-stamp nahi", not bad_stamp, bad_stamp)

# ── 2..5) /api/shipments query params ─────────────────────────────────
print("\n=== 2) /api/shipments bad query params ===")
import app as appmod  # noqa: E402

client = appmod.app.test_client()
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "r27"

r = client.get("/api/shipments?per_page=abc")
ok("per_page=abc -> 200 (pehle 500)", r.status_code == 200,
   "%s %s" % (r.status_code, (r.get_json() or {}).get("error")))
j = r.get_json() or {}
ok("per_page=abc -> rows bounded", len(j.get("rows") or []) <= 500,
   len(j.get("rows") or []))

r = client.get("/api/shipments?per_page=0")
j = r.get_json() or {}
ok("per_page=0 -> bounded rows (poora table nahi)",
   len(j.get("rows") or []) <= 500, len(j.get("rows") or []))
ok("per_page=0 -> per_page default (50)", int(j.get("per_page") or 0) == 50,
   j.get("per_page"))

r = client.get("/api/shipments?per_page=99999")
j = r.get_json() or {}
ok("per_page=99999 -> capped 500", int(j.get("per_page") or 0) == 500,
   j.get("per_page"))

r = client.get("/api/shipments?page=abc")
ok("page=abc -> 200", r.status_code == 200, r.status_code)
j = r.get_json() or {}
ok("page=abc -> page 1", int(j.get("page") or 0) == 1, j.get("page"))

r = client.get("/api/shipments?per_page=-5")
ok("per_page=-5 -> 200", r.status_code == 200, r.status_code)

# other endpoints that had raw int()
for path in ("/api/items?per_page=abc", "/api/items?page=xyz",
             "/api/team-changes?per_page=abc",
             "/api/advance/rows?limit=abc",
             "/api/app/crashes?limit=abc"):
    r = client.get(path)
    ok("%s -> 200" % path, r.status_code == 200, r.status_code)

# ── 6) app.js: undefined function call ────────────────────────────────
print("\n=== 3) app.js undefined function calls ===")
JS = os.path.join(APP, "static", "js", "app.js")
js = open(JS, encoding="utf-8", errors="replace").read()
ok("renderRouteDps call hat gaya",
   "renderRouteDps" not in js, "still present")
ok("loadAreas dead function hat gaya",
   "function loadAreas(" not in js, "still present")

# ── 7) bulkbags: worker offline -> no new job ─────────────────────────
print("\n=== 4) bulkbags resume churn ===")
from core import bulkbags  # noqa: E402
from core import tms  # noqa: E402

# fake state: paused
st = bulkbags._read_state()
saved_state = dict(st or {})
st = dict(saved_state)
st["status"] = "paused"
st["total"] = 10
bulkbags._write_state(st)

saved_ping = tms.relay
saved_worker = tms.worker_online
calls = {"resume": 0}
saved_resume = bulkbags.resume
tms.relay = lambda *a, **k: {"ok": True}
tms.worker_online = lambda *a, **k: {"ok": False, "reason": "offline"}
bulkbags.resume = lambda: calls.__setitem__("resume", calls["resume"] + 1) \
    or {"ok": True, "job_id": "should-not-happen"}
try:
    res = bulkbags.resume_if_needed()
    ok("worker offline par naya job NAHI banta", calls["resume"] == 0,
       "resume called %d time(s)" % calls["resume"])
    ok("worker offline par skipped=worker:offline",
       (res or {}).get("skipped") is True and (res or {}).get("worker") == "offline",
       res)
finally:
    tms.relay = saved_ping
    tms.worker_online = saved_worker
    bulkbags.resume = saved_resume
    bulkbags._write_state(saved_state)

# worker online -> resume chalta hai
calls["resume"] = 0
st = dict(saved_state)
st["status"] = "paused"
bulkbags._write_state(st)
tms.relay = lambda *a, **k: {"ok": True}
tms.worker_online = lambda *a, **k: {"ok": True}
bulkbags.resume = lambda: calls.__setitem__("resume", calls["resume"] + 1) \
    or {"ok": True}
try:
    bulkbags.resume_if_needed()
    ok("worker online par resume chalta hai", calls["resume"] == 1,
       calls["resume"])
finally:
    tms.relay = saved_ping
    tms.worker_online = saved_worker
    bulkbags.resume = saved_resume
    bulkbags._write_state(saved_state)

print("\n" + "=" * 76)
print("ROUND 27 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
sys.exit(1 if FAIL else 0)
