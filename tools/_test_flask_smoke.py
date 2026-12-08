"""OFFLINE FLASK SMOKE TEST - har route bina crash ke.

Ye test:
  1) app import karta hai (Flask test client - REAL server nahi, REAL
     network nahi, REAL Chrome nahi)
  2) saare GET routes ko ADMIN session ke saath call karta hai
  3) check karta hai: koi route 500 (unhandled crash) na de
  4) har route ko BINA login ke bhi call karta hai -> 401/redirect hona
     chahiye (public routes ka alag se allow-list)

Env: EKART_PRODUCTS_OFFLINE=1 (sheet calls fast-fail), temp data dirs.
"""
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_smoke_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SHEET_DOWN_SEC"] = "1"
os.environ["EKART_SHEET_READ_TRIES"] = "1"
os.environ["EKART_ALL_BAG_IDS_AUTO"] = "0"
os.environ["EKART_SCHEDULERS"] = "0"          # background jobs BAND (side effects nahi)
os.environ["EKART_ADMIN_ID"] = "smoketest"
os.environ["EKART_ADMIN_PASS"] = "smoketest123"

PASS = 0
FAIL = 0
FAILS = []

# Public (login ke bina chalne wale) routes
PUBLIC = ("/api/login", "/api/setup", "/health", "/favicon.ico",
          "/portal", "/portal/login", "/login")
# App API - apna token auth karta hai (test me token nahi hai -> 401
# expected hai, 500 nahi)
APP_API_PREFIX = "/api/app/"
# Inhe skip karte hain (heavy / destructive / real TMS wale)
SKIP_EXACT = {
    "/api/bulk-bags",            # single-slot job - data wipe karta hai
    "/api/advance/run",          # heavy job
    "/api/advance/rows",
    "/api/daily/run",
    "/api/smart-search",         # TMS call
    "/api/advance/pincodes",     # sheet
    "/api/sheet-pairs",          # sheet
    "/api/sheet-read",
    "/api/products/refresh",     # sheet write
    "/api/team/import-cache",
    "/api/team/import-sheet",
    "/api/exclusions/purge",     # DELETE
    "/api/exclusions/purge-run",
    "/api/bags/all-bag-ids/push",
    "/api/bridge/bulk",
    "/api/bridge/run",
}
SKIP_PREFIX = ("/api/app/update/download",)


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILS.append("%s | %s" % (name, extra))
        print("  FAIL  %s  %s" % (name, extra))


print("=" * 76)
print("FLASK SMOKE TEST - all routes (offline, no network)")
print("=" * 76)

import app as APPMOD  # noqa: E402

flask_app = APPMOD.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

# ── collect routes ────────────────────────────────────────────────────────
routes = []
seen = set()
for rule in flask_app.url_map.iter_rules():
    methods = sorted(rule.methods or [])
    if "GET" not in methods and "HEAD" not in methods:
        continue
    path = str(rule.rule)
    if path in SKIP_EXACT or any(path.startswith(p) for p in SKIP_PREFIX):
        continue
    # path params ko placeholder se replace karo
    p = path
    for arg in rule.arguments:
        p = p.replace("<%s>" % arg, "TEST")
        p = p.replace("<path:%s>" % arg, "TEST")
        p = p.replace("<int:%s>" % arg, "1")
        p = p.replace("<%s>" % arg, "TEST")
    if p in seen:
        continue
    seen.add(p)
    routes.append((path, p, rule.endpoint))

print("  GET routes to test: %d" % len(routes))

# ── 1) ADMIN session ke saath - koi 500 nahi ────────────────────────────
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "smoketest"

crashes = []
for orig, path, ep in routes:
    try:
        r = client.get(path, follow_redirects=False)
    except Exception as e:
        crashes.append((orig, "EXC %s: %s" % (type(e).__name__, e)))
        continue
    if r.status_code >= 500:
        body = r.get_data(as_text=True)[:160].replace("\n", " ")
        crashes.append((orig, "HTTP %s %s" % (r.status_code, body)))
ok("no route crashed (admin session)", not crashes,
   "%d crash: %s" % (len(crashes), crashes[:4]))

# ── 2) BINA login - protected routes 401 / redirect ──────────────────────
client2 = flask_app.test_client()
leaks = []
for orig, path, ep in routes:
    if orig in PUBLIC or orig.startswith(APP_API_PREFIX):
        continue
    try:
        r = client2.get(path, follow_redirects=False)
    except Exception as e:
        leaks.append((orig, "EXC %s" % e))
        continue
    if r.status_code == 200:
        leaks.append((orig, "200 WITHOUT LOGIN"))
ok("no admin route open without login", not leaks,
   "%d leak: %s" % (len(leaks), leaks[:6]))

# ── 3) POST routes bhi - body ke bina 500 nahi ──────────────────────────
post_routes = []
seenp = set()
for rule in flask_app.url_map.iter_rules():
    if "POST" not in (rule.methods or []):
        continue
    path = str(rule.rule)
    if path in SKIP_EXACT or any(path.startswith(p) for p in SKIP_PREFIX):
        continue
    p = path
    for arg in rule.arguments:
        p = p.replace("<path:%s>" % arg, "TEST")
        p = p.replace("<int:%s>" % arg, "1")
        p = p.replace("<%s>" % arg, "TEST")
    if p in seenp:
        continue
    seenp.add(p)
    post_routes.append((path, p))

pc = []
for orig, path in post_routes:
    try:
        r = client.post(path, json={}, follow_redirects=False)
    except Exception as e:
        pc.append((orig, "EXC %s: %s" % (type(e).__name__, e)))
        continue
    if r.status_code >= 500:
        body = r.get_data(as_text=True)[:160].replace("\n", " ")
        pc.append((orig, "HTTP %s %s" % (r.status_code, body)))
ok("no POST route crashed (admin session, empty body)", not pc,
   "%d crash: %s" % (len(pc), pc[:4]))

print()
print("  routes tested: GET=%d POST=%d" % (len(routes), len(post_routes)))
print("=" * 76)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
if FAILS:
    print("\nFAILURES:")
    for f in FAILS[:30]:
        print("  -", f)
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
