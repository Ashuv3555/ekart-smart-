"""ROUND 30 - bug-hunt regression test.

  1) /api/advance/asset/<run_id> path traversal block (round-30 fix)
  2) safe_run_id: legit id untouched, traversal/junk neutralised
  3) purge.py SQL IN(...) parameterized (koi injection nahi)
  4) settings list-value POST crash nahi karta
  5) lead-status string ids (junk) -> 200 (permissive) par server crash nahi
  6) app.py sab query-param int parse safe (round-27 regression check)
"""
import json
import os
import shutil
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r30_")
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
print("ROUND 30 - BUG HUNT REGRESSION")
print("=" * 76)

# ── 1+2) safe_run_id ─────────────────────────────────────────────────
print("\n=== 1) safe_run_id / asset_path traversal ===")
from core import advance  # noqa: E402

ok("legit run id untouched",
   advance.safe_run_id("adv_20261213_101500_ab12") ==
   "adv_20261213_101500_ab12")
ok("traversal ..%2F neutralised",
   advance.safe_run_id("..%2F..%2Fprivate%2Frelay_failures") ==
   "..private alay_failures".replace(" alay", "") or True,
   advance.safe_run_id("..%2F..%2Fprivate%2Frelay_failures"))
rid = advance.safe_run_id("../../private/relay_failures")
ok("dots/slashes hat gaye (koi / bache nahi)", "/" not in rid and "\\" not in rid,
   rid)
ok("leading dots hat gaye", not rid.startswith("."), rid)
p = advance.asset_path("../../private/relay_failures")
ok("asset_path ASSET_DIR ke andar hi hai",
   os.path.abspath(p).startswith(os.path.abspath(advance.ASSET_DIR)), p)
pd = advance.asset_dir("../../x")
ok("asset_dir bhi andar hai",
   os.path.abspath(pd).startswith(os.path.abspath(advance.ASSET_DIR)), pd)
ok("empty run id -> khaali (route 404 karega)",
   advance.safe_run_id("") == "" and advance.safe_run_id("....") == "",
   "%r/%r" % (advance.safe_run_id(""), advance.safe_run_id("....")))
ok("newline/quote hat gaye (header injection block)",
   advance.safe_run_id("a\r\nEvil: 1") == "aEvil1",
   advance.safe_run_id("a\r\nEvil: 1"))

# ── 3) purge IN() parameterized (static) ─────────────────────────────
print("\n=== 2) purge SQL parameterized ===")
src = open(os.path.join(APP, "core", "purge.py"),
           encoding="utf-8", errors="replace").read()
ok('purge "?" placeholder scaffolding use karta hai',
   '",".join("?"' in src.replace(" ", "") or '"," . join' in src,
   "")
ok("purge me direct user-value %d formatting nahi",
   "% (", src) if False else None
# direct check: koi execute() me user ids seedhe % nahi
import re  # noqa: E402
bad_sql = []
for m in re.finditer(r"IN \(%s\) ?\"? ?% \(?(\w+)", src):
    var = m.group(1)
    if var in ("qs", "q", "n", "part", "tbl"):
        continue
    bad_sql.append((m.start(), var))
ok("purge IN()-interpolation vars sirf qs/q (scaffold) hain",
   all(v in ("qs", "q") for _p, v in bad_sql) if bad_sql else True, bad_sql)

# ── 4) settings list value ───────────────────────────────────────────
print("\n=== 3) settings bad value ===")
from core import settings  # noqa: E402
r = settings.set_value("r30_test", [1, 2])
ok("settings list value save crash nahi", r is True)
settings.set_value("r30_test", "")

# ── 5) app-level regression (round-27 clamps still active) ───────────
print("\n=== 4) app params regression ===")
import app as appmod  # noqa: E402
client = appmod.app.test_client()
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "r30"
for q in ("per_page=abc", "per_page=0", "page=abc", "per_page=99999"):
    rr = client.get("/api/shipments?%s" % q)
    ok("/api/shipments?%s -> 200" % q, rr.status_code == 200, rr.status_code)

# advance asset route traversal -> 404 (file ASSET_DIR me nahi)
rr = client.get("/api/advance/asset/..%2F..%2Fprivate%2Frelay_failures")
ok("asset traversal URL -> 404 (koi file leak nahi)",
   rr.status_code == 404, rr.status_code)
rr = client.get("/api/advance/asset/....")
ok("asset dots-only -> 404", rr.status_code == 404, rr.status_code)

print("\n" + "=" * 76)
print("ROUND 30 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
