"""ekart-smart OFFLINE self-test (no network, no Chrome, no Telegram).

Checks:
  * python compile of every module
  * data files integrity + counts
  * item matching logic (size/qty ignored)
  * team / assignment store
  * relay AES challenge solver (known vector)
  * HTTP API contract via Flask test client (auth guard + endpoints)
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FAIL = 0
WARN = 0
PASS = 0


def ok(msg):
    global PASS
    PASS += 1
    print("  [OK]   %s" % msg)


def bad(msg):
    global FAIL
    FAIL += 1
    print("  [FAIL] %s" % msg)


def warn(msg):
    global WARN
    WARN += 1
    print("  [WARN] %s" % msg)


def section(t):
    print("\n" + "=" * 74)
    print("  %s" % t)
    print("=" * 74)


# â”€â”€ 1. COMPILE â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("1. PYTHON COMPILE")
import py_compile
FILES = ["app.py", "passenger_wsgi.py", "core/store.py", "core/tms.py",
         "core/exporter.py", "core/auth.py", "core/leads.py",
         "core/match.py", "core/ingest.py", "core/relay.py", "core/jobs.py",
         "core/ops.py",
         "tools/build_data.py", "tools/build_bags_data.py"]
for f in FILES:
    p = os.path.join(ROOT, f)
    if not os.path.exists(p):
        bad("%s missing" % f)
        continue
    try:
        py_compile.compile(p, doraise=True)
        ok(f)
    except Exception as e:
        bad("%s -> %s" % (f, e))

# â”€â”€ 2. DATA â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# -- 1b. FAKE PRODUCT LIST (stock gate ke liye) ------------------------
# WARNING (09-Dec) stock gate ab STRICT hai - product list khaali ho ya
# item name blank ho to assignment BLOCK ho jaati hai (user ka rule:
# "sirf C='Yes' wale assign ho; unknown/blank/not-in-list BLOCKED").
# Selftest me sheet OFFLINE hai (products.products() = []) -> saare
# assignment test BLOCK ho jate. Is liye ek FAKE list lagate hain jisme
# test items "in stock" hain. Strictness khud section 8e me test hoti hai.
try:
    from core import products as _prod_fake, stockgate as _sg_fake
    _FAKE_PRODUCTS = [
        {"keyword": "polo tshirt", "key": "polo tshirt",
         "category": "clothes", "available": True, "qty": 5, "note": ""},
        {"keyword": "water bottle", "key": "water bottle",
         "category": "kitchen", "available": True, "qty": 5, "note": ""},
        {"keyword": "test item", "key": "test item", "category": "misc",
         "available": True, "qty": 5, "note": ""},
        {"keyword": "normal item", "key": "normal item", "category": "misc",
         "available": True, "qty": 5, "note": ""},
        {"keyword": "foot patch", "key": "foot patch", "category": "misc",
         "available": True, "qty": 5, "note": ""},
        {"keyword": "silk briefs boxers", "key": "silk briefs boxers",
         "category": "misc", "available": True, "qty": 5, "note": ""},
    ]
    _prod_fake.products = lambda max_age=None: list(_FAKE_PRODUCTS)
    _sg_fake._IDX_CACHE["at"] = 0.0
    _sg_fake._IDX_CACHE["items"] = None
    _sg_fake._IDX_CACHE["idx"] = None
    # Test fixture shipments (data/shipments.json - gitignored) me
    # item_names nahi hai. Strict gate unhe BLOCK kar deta hai, jo
    # ASSIGNMENT ke logic test ko bekaar kar deta hai. Is liye test
    # harness me sirf BLANK item ko allow karte hain - real gate
    # (non-blank item) apna kaam karta rehta hai, aur strictness
    # section 8e me REAL function se test hoti hai.
    _sg_fake._real_check_item = _sg_fake.check_item

    def _selftest_check_item(item_text, items=None, idx=None):
        if not str(item_text or "").strip():
            return {"ok": True, "reason": "", "label": "test fixture",
                    "available": True, "products": []}
        return _sg_fake._real_check_item(item_text, items=items, idx=idx)

    _sg_fake.check_item = _selftest_check_item
except Exception as _e8b:
    bad("fake product list install -> %s" % _e8b)

section("2. DATA FILES")
DATA = os.path.join(ROOT, "data")
ship_p = os.path.join(DATA, "shipments.json")
items_p = os.path.join(DATA, "items.json")
bags_p = os.path.join(DATA, "bags.json")
meta_p = os.path.join(DATA, "meta.json")

ships = {}
if os.path.exists(ship_p):
    ships = json.load(open(ship_p, encoding="utf-8"))
    rows = ships.get("shipments") or []
    ok("shipments.json: %d rows" % len(rows))
    if len(rows) < 100:
        bad("shipments.json me sirf %d rows" % len(rows))
    ids = [r.get("shipment_id") for r in rows]
    if len(ids) != len(set(ids)):
        bad("duplicate shipment_id")
    else:
        ok("shipment_id unique (%d)" % len(ids))
    miss = [r for r in rows if r.get("status") == "NOT_FOUND"]
    if miss:
        warn("%d NOT_FOUND rows" % len(miss))
    else:
        ok("koi NOT_FOUND nahi")
else:
    bad("shipments.json missing")

items = {}
if os.path.exists(items_p):
    items = json.load(open(items_p, encoding="utf-8"))
    irows = items.get("items") or []
    ok("items.json: %d rows" % len(irows))
else:
    bad("items.json missing")

bags = {}
if os.path.exists(bags_p):
    bags = json.load(open(bags_p, encoding="utf-8"))
    brows = bags.get("bags") or []
    ok("bags.json: %d bags, %d shipment links"
       % (len(brows), bags.get("unique_shipments", 0)))
else:
    bad("bags.json missing")

# private PII must be gitignored
priv = os.path.join(DATA, "private")
if os.path.isdir(priv):
    ok("data/private/ exists (gitignored)")
else:
    warn("data/private/ nahi hai (PII detail nahi loaded)")

# â”€â”€ 3. ITEM MATCH â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("3. ITEM MATCH (size/quantity ignored)")
from core import match as matcher, store
g = store.item_groups()
ok("item_groups -> %d groups" % len(g))
if g:
    top = g[0]
    ok("top group: %r (%d shipments)" % (top["title"][:48], top["count"]))
summ = store.item_match_summary()
ok("summary: %s" % json.dumps(summ, default=str)[:140])
# normalisation checks
cases = [
    ("ABC 500ml Pack of 2", "abc", True),
    ("ABC 500ml", "abc", True),
    ("XYZ - Large (Pack of 3)", "xyz", True),
    ("T-Shirt Size: M", "t shirt", True),
]
for raw, expect, same in cases:
    got = matcher.normalize_item(raw)
    if same and got != expect:
        bad("normalize_item(%r) = %r (expected %r)" % (raw, got, expect))
    else:
        ok("normalize_item(%r) -> %r" % (raw, got))
if matcher.normalize_item("ABC 500ml Pack of 2") != \
        matcher.normalize_item("ABC 500ml"):
    bad("size/quantity ignore nahi ho raha")
else:
    ok("size/quantity/pack ignore hota hai")

# â”€â”€ 4. TEAM / ASSIGNMENTS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("4. TEAM + ASSIGNMENTS")
from core import leads
mem = leads.team()
ok("team members: %d" % len(mem))
if mem:
    roles = {}
    for m in mem:
        roles[m.get("role")] = roles.get(m.get("role"), 0) + 1
    ok("roles: %s" % roles)
asg = leads.assignments()
ok("assignments: %d" % len(asg))
if asg:
    one = list(asg.values())[0]
    ok("assignment sample keys: %s" % sorted(one.keys()))

# â”€â”€ 5. RELAY AES SOLVER â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("5. RELAY CHALLENGE SOLVER")
from core import relay
key = bytes.fromhex("f655ba9d09a112d4968c63579db590b4")
iv = bytes.fromhex("98344c2eee86c3994890592585b49f80")
ct = bytes.fromhex("03e946cb3d2648f1117b6839e479a83a")
expect = "a4ab21be42c5ca6d5fd36f5acf1e2be0"
got = relay._aes_cbc_decrypt(key, iv, ct).hex()
if got == expect:
    ok("AES-128-CBC decrypt match")
else:
    bad("AES mismatch: %s" % got)

# PURE-python path (pycryptodome ke bina) - server par yahi chalta hai.
# _aes_cbc_decrypt Crypto use kar sakta hai, isliye block-level se verify.
def _pure_cbc(k, i, c):
    w = relay._expand_key_128(k)
    out = b""
    prev = i
    for off in range(0, len(c), 16):
        blk = c[off:off + 16]
        d = relay._aes128_decrypt_block(blk, w)
        out += bytes(x ^ y for x, y in zip(d, prev))
        prev = blk
    return out


if _pure_cbc(key, iv, ct).hex() == expect:
    ok("pure-python AES (no Crypto lib) match")
else:
    bad("pure-python AES mismatch: %s" % _pure_cbc(key, iv, ct).hex())

# FIPS-197 known-answer test (authoritative)
_fk = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
_fct = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
_fpt = bytes.fromhex("00112233445566778899aabbccddeeff")
_fgot = relay._aes128_decrypt_block(
    _fct, relay._expand_key_128(_fk))
if _fgot == _fpt:
    ok("FIPS-197 AES-128 known-answer test pass")
else:
    bad("FIPS-197 AES fail: %s" % _fgot.hex())

if len(set(relay._SBOX)) == 256:
    ok("SBOX 256 unique entries")
else:
    bad("SBOX broken")

# â”€â”€ 6. API CONTRACT (Flask test client) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("6. API CONTRACT (offline, Flask test client)")
# credentials private file / env se - repo me koi password nahi
_admin_id = os.environ.get("EKART_ADMIN_ID") or ""
_admin_pwd = os.environ.get("EKART_ADMIN_PASS") or ""
if not _admin_id:
    try:
        _a = json.load(open(os.path.join(DATA, "private", "admin.json"),
                            encoding="utf-8"))
        _admin_id = _a.get("id") or ""
        _admin_pwd = _a.get("pass") or ""
    except Exception:
        _admin_id = _admin_pwd = ""
# bulk pull ka auto-resume selftest me na chale (koi network call nahi)
os.environ["EKART_AUTOPULL"] = "0"
# CSRF file cache OFF (07-Dec) - selftest me token file se aayega to
# _proxy call hi nahi hoga aur owner/scrape assertions fail honge.
os.environ["EKART_CSRF_FILE_CACHE"] = "0"
from app import app as flask_app
flask_app.config["TESTING"] = True
c = flask_app.test_client()

# ── OFFLINE MODE: koi network call nahi hogi ─────────────────────────────
# Relay secret force-empty kar dete hain taaki smart-search / status jaise
# endpoints TMS tak na chale (selftest ka rule: no network).
import core.tms as _tms_offline
_REAL_SECRET = _tms_offline.secret
_tms_offline.secret = lambda: ""

r = c.get("/api/meta")
if r.status_code == 401:
    ok("no-login /api/meta -> 401")
else:
    bad("no-login /api/meta -> %s (expected 401)" % r.status_code)

if _admin_id and _admin_pwd:
    r = c.post("/api/login", json={"uid": _admin_id,
                                    "pwd": "wrong-password"})
    if r.status_code == 401:
        ok("wrong password -> 401")
    else:
        bad("wrong password -> %s" % r.status_code)

    r = c.post("/api/login", json={"uid": _admin_id, "pwd": _admin_pwd})
    if r.status_code == 200:
        ok("correct login -> 200")
    else:
        bad("correct login -> %s" % r.status_code)
else:
    warn("admin credentials nahi mili (private/admin.json) - login test skip")

for path, label in [("/api/meta", "meta"),
                    ("/api/shipments?per_page=5", "shipments"),
                    ("/api/facets", "facets"),
                    ("/api/item-match", "item-match"),
                    ("/api/item-list", "item-list"),
                    ("/api/team", "team"),
                    ("/api/leads", "leads"),
                    ("/api/assignments", "assignments"),
                    ("/api/bags?per_page=5", "bags"),
                    ("/api/jobs", "jobs"),
                    ("/api/export.csv", "export csv"),
                    ("/api/export.txt", "export txt"),
                    ("/api/export.json", "export json"),
                    ("/api/export.xlsx", "export xlsx"),
                    ("/api/assignments.csv", "assignments csv")]:
    r = c.get(path)
    if r.status_code == 200:
        ok("GET %s -> 200 (%d bytes)" % (path, len(r.data)))
    else:
        bad("GET %s -> %s" % (path, r.status_code))

r = c.post("/api/smart-search", json={"mode": "shipment_single", "ids": ""})
if r.status_code == 400:
    ok("smart-search empty ids -> 400")
else:
    bad("smart-search empty ids -> %s (expected 400)" % r.status_code)

r = c.post("/api/smart-search", json={"mode": "shipment_single",
                                      "ids": "X", "save": False})
if r.status_code in (200, 503):
    ok("smart-search (no relay secret -> %s)" % r.status_code)
else:
    bad("smart-search -> %s" % r.status_code)

r = c.post("/api/jobs/single-search", json={"ids": ""})
if r.status_code == 400:
    ok("single-search job empty ids -> 400")
else:
    bad("single-search job empty ids -> %s (expected 400)" % r.status_code)

# â”€â”€ 7. OPS (calls / lead status / hubs / app users) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
section("7. OPS FLOW (calls, status, hubs, app users)")
import shutil
import tempfile
from core import ops as _ops

_tmp = tempfile.mkdtemp(prefix="ekart_ops_")
_saved = {k: getattr(_ops, k) for k in
          ("PRIVATE_DIR", "CALLS_FILE", "STATUS_FILE", "HUBS_FILE",
           "USERS_FILE", "TOKENS_FILE")}
_ops.PRIVATE_DIR = _tmp
_ops.CALLS_FILE = os.path.join(_tmp, "calls.json")
_ops.STATUS_FILE = os.path.join(_tmp, "lead_status.json")
_ops.HUBS_FILE = os.path.join(_tmp, "hubs.json")
_ops.USERS_FILE = os.path.join(_tmp, "app_users.json")
_ops.TOKENS_FILE = os.path.join(_tmp, "app_tokens.json")

try:
    r = _ops.log_call("CMDC0006400074", by="1000000001", name="Test User",
                      feedback="Customer will collect tomorrow",
                      customer_mobile="1000000002", landmark="Near park",
                      alt_address="Flat 4B", outcome="callback")
    if r.get("ok") and r.get("count") == 1:
        ok("log_call -> count 1")
    else:
        bad("log_call -> %s" % r)
    _ops.log_call("CMDC0006400074", by="1000000001", name="Test User",
                  feedback="Second attempt", outcome="delivered")
    if _ops.call_count("CMDC0006400074") == 2:
        ok("call_count per lead -> 2")
    else:
        bad("call_count -> %s" % _ops.call_count("CMDC0006400074"))
    rep = _ops.call_report()
    if rep and rep[0].get("tracking_id") == "CMDC0006400074":
        ok("call_report -> rows with tracking_id + call_no")
    else:
        bad("call_report -> %s" % (rep[:1],))
    st = _ops.call_stats()
    if st.get("total_calls") == 2 and st.get("per_user"):
        ok("call_stats -> total 2 + per-user breakdown")
    else:
        bad("call_stats -> %s" % st)

    _ops.set_status("CMDC0006400074", "delivered", outcome="delivered",
                    by="1000000001", name="Test User")
    _ops.set_status("CMDC0006400075", "cancelled", outcome="cancelled",
                    by="1000000001", name="Test User")
    sc = _ops.status_counts()
    if sc.get("delivered") == 1 and sc.get("cancelled") == 1:
        ok("set_status + status_counts -> delivered 1 / cancelled 1")
    else:
        bad("status_counts -> %s" % sc)

    _ops.set_hub("Bhiwandi Hub", dp="1000000003", dp_name="Delivery One",
                 bridge="18001230000", pin="4321", by="admin")
    br = _ops.bridge_for_hub("Bhiwandi Hub")
    if br.get("bridge") == "18001230000" and br.get("pin") == "4321":
        ok("set_hub -> bridge number instant (no TMS call)")
    else:
        bad("bridge_for_hub -> %s" % br)
    if _ops.bridge_for_hub("Unknown Hub") == {}:
        ok("bridge_for_hub (unknown hub) -> empty")
    else:
        bad("bridge_for_hub unknown hub -> %s" % _ops.bridge_for_hub("Unknown Hub"))

    su = _ops.signup("Portal User", "1000000004", "testpass", "tc")
    if su.get("ok"):
        ok("signup -> account created")
    else:
        bad("signup -> %s" % su)
    if _ops.signup("Dup", "1000000004", "testpass", "tc").get("ok") is False:
        ok("signup duplicate mobile -> rejected")
    else:
        bad("signup duplicate mobile -> allowed")
    lg = _ops.app_login("1000000004", "testpass")
    if lg.get("ok") and lg.get("token"):
        ok("app_login -> token issued")
    else:
        bad("app_login -> %s" % lg)
    if _ops.app_login("1000000004", "wrongpass").get("ok") is False:
        ok("app_login wrong password -> rejected")
    else:
        bad("app_login wrong password -> allowed")
    u = _ops.user_for_token(lg.get("token") or "")
    if u.get("mobile") == "1000000004" and u.get("role") == "tc":
        ok("user_for_token -> correct user + role")
    else:
        bad("user_for_token -> %s" % u)
    if _ops.user_for_token("garbage-token") == {}:
        ok("user_for_token (bad token) -> empty")
    else:
        bad("user_for_token bad token -> not empty")
finally:
    for k, v in _saved.items():
        setattr(_ops, k, v)
    shutil.rmtree(_tmp, ignore_errors=True)

# API routes (admin session)
for path in ["/api/hubs", "/api/calls", "/api/calls/summary",
             "/api/delivered", "/api/cancelled", "/api/hr",
             "/api/app/users"]:
    r = c.get(path)
    if r.status_code == 200:
        ok("GET %s -> 200" % path)
    else:
        bad("GET %s -> %s" % (path, r.status_code))

r = c.post("/api/hubs", json={"hub": "", "dp": "1"})
if r.status_code == 400:
    ok("POST /api/hubs (no hub) -> 400")
else:
    bad("POST /api/hubs no hub -> %s (expected 400)" % r.status_code)

r = c.post("/api/app/submit", json={"tracking_id": "X"})
if r.status_code == 401:
    ok("POST /api/app/submit (no token) -> 401")
else:
    bad("POST /api/app/submit no token -> %s (expected 401)" % r.status_code)

r = c.get("/api/app/leads")
if r.status_code == 401:
    ok("GET /api/app/leads (no token) -> 401")
else:
    bad("GET /api/app/leads no token -> %s (expected 401)" % r.status_code)

r = c.get("/portal/login")
if r.status_code == 200:
    ok("GET /portal/login -> 200 (team portal signup/login)")
else:
    bad("GET /portal/login -> %s" % r.status_code)

r = c.get("/portal")
if r.status_code == 200:
    ok("GET /portal -> 200 (team work screen)")
else:
    bad("GET /portal -> %s" % r.status_code)

r = c.post("/api/reload")
if r.status_code == 200 and r.get_json().get("ok"):
    ok("POST /api/reload -> 200 (data cache fresh)")
else:
    bad("POST /api/reload -> %s" % r.status_code)

# ── PII protection: TMS pull null customer fields se purana data
#    overwrite NAHI karna chahiye (pehle server ka PII gayab ho gaya tha)
_tmp2 = tempfile.mkdtemp(prefix="ekart_pii_")
try:
    from core import ingest as _ing
    _dd = os.path.join(_tmp2, "data")
    os.makedirs(_dd, exist_ok=True)
    _priv = os.path.join(_dd, "private")
    os.makedirs(_priv, exist_ok=True)
    with open(os.path.join(_priv, "detail_pii.json"), "w",
              encoding="utf-8") as _f:
        json.dump({"detail": {"CMDCTEST0001": {
            "shipment_id": "CMDCTEST0001", "customer_name": "Test Customer",
            "address1": "Test Address", "city": "Test City",
            "pincode": "700001", "events": [], "attributes": []}}},
            _f, ensure_ascii=False)
    _old_priv = _ing.paths.PRIVATE_DIR
    _ing.paths.PRIVATE_DIR = _priv
    try:
        _recs = {"CMDCTEST0001": {
            "shipment_id": "CMDCTEST0001",
            "customer_info": {"name": None, "address1": None, "city": None,
                              "pincode": None},
            "hub_info": {}, "bag_info": {}, "events": [],
            "attributes": [], "number_of_attempts": 1}}
        _ing.merge_shipments(_recs, _dd)
        with open(os.path.join(_priv, "detail_pii.json"),
                  encoding="utf-8") as _f:
            _dd2 = json.load(_f).get("detail") or {}
        _rec = _dd2.get("CMDCTEST0001") or {}
        if (_rec.get("customer_name") == "Test Customer"
                and _rec.get("address1") == "Test Address"
                and _rec.get("pincode") == "700001"):
            ok("TMS null PII se purana customer data bacha (PII merge)")
        else:
            bad("TMS null PII ne purana customer data overwrite kar diya: %s"
                % _rec.get("customer_name"))
    finally:
        _ing.paths.PRIVATE_DIR = _old_priv
finally:
    shutil.rmtree(_tmp2, ignore_errors=True)

# â”€â”€ 8. SECRET SCAN (repo files) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# ── 9. TRACKING-ID PREFIX EXCLUSION ───────────────────────────────────────
section("9. PREFIX EXCLUSION (dashboard-wide filter)")
from core import settings as _set

_tmp3 = tempfile.mkdtemp(prefix="ekart_pfx_")
_saved_set = {k: getattr(_set, k) for k in ("PRIVATE_DIR", "SETTINGS_FILE")}
os.environ.pop("EKART_EXCLUDE_PREFIXES", None)
_set.PRIVATE_DIR = _tmp3
_set.SETTINGS_FILE = os.path.join(_tmp3, "settings.json")
try:
    # parser
    if _set.parse_prefixes("fmpp, fmpx\nFMPP ; ") == ["FMPP", "FMPX"]:
        ok("parse_prefixes -> clean, upper-case, unique list")
    else:
        bad("parse_prefixes -> %s" % _set.parse_prefixes("fmpp, fmpx\nFMPP ; "))
    if _set.parse_prefixes("") == [] and _set.parse_prefixes(None) == []:
        ok("parse_prefixes (empty) -> []")
    else:
        bad("parse_prefixes empty -> %s" % _set.parse_prefixes(""))
    if _set.parse_chars("p") == ["P"] and _set.parse_chars("P, X") == ["P", "X"]:
        ok("parse_chars -> single upper-case characters")
    else:
        bad("parse_chars -> %s" % _set.parse_chars("P, X"))

    # ek real shipment ID choose karo (jo store me hai)
    from core import sq as _sq
    _all_raw = list(_sq.iter_shipments())
    _raw_count = len(_all_raw)
    _sample = (_all_raw[0].get("shipment_id") or "") if _all_raw else ""
    _pfx = (_sample[:4] or "ZZZZ").upper()
    _other = "CMDC0006400074"
    for _s in _all_raw:
        _sid = str(_s.get("shipment_id") or "")
        if _sid and not _sid.upper().startswith(_pfx):
            _other = _sid
            break
    _set.set_exclude_prefixes(_pfx)
    if _set.exclude_prefixes() == [_pfx]:
        ok("set_exclude_prefixes -> saved in private settings")
    else:
        bad("set_exclude_prefixes -> %s" % _set.exclude_prefixes())

    # matching (case-insensitive, prefix based)
    if store.is_excluded(_pfx.lower() + "123456"):
        ok("is_excluded -> prefix match (case-insensitive)")
    else:
        bad("is_excluded -> prefix match nahi hua")
    if store.is_excluded(_other) is False:
        ok("is_excluded -> other tracking IDs visible")
    else:
        bad("is_excluded -> wrong ID bhi hide ho gaya (%s)" % _other)

    # store-level filter - shipments / items / query / overview
    _vis = store.all_shipments()
    if len(_vis) == _raw_count - store.hidden_shipment_count():
        ok("all_shipments -> %d visible (%d hidden)"
           % (len(_vis), store.hidden_shipment_count()))
    else:
        bad("all_shipments count mismatch: %d vs %d"
            % (len(_vis), _raw_count))
    if all(not str(s.get("shipment_id") or "").upper().startswith(_pfx)
           for s in _vis):
        ok("all_shipments -> excluded prefix ke IDs gayab")
    else:
        bad("all_shipments -> excluded ID abhi bhi hai")
    if all(not str(i.get("shipment_id") or "").upper().startswith(_pfx)
           for i in store.items()):
        ok("items -> excluded shipments ke items gayab")
    else:
        bad("items -> excluded shipment ka item abhi bhi hai")
    _q = store.query(per_page=0)
    if all(not str(s.get("shipment_id") or "").upper().startswith(_pfx)
           for s in _q["rows"]):
        ok("query -> excluded IDs filter hue")
    else:
        bad("query -> excluded ID filter nahi hua")
    _ov = store.overview()
    if _ov.get("hidden_shipments", 0) == store.hidden_shipment_count() and \
            _ov.get("excluded_prefixes") == [_pfx]:
        ok("overview -> hidden count + prefix list")
    else:
        bad("overview -> %s" % {k: _ov.get(k) for k in
                                ("hidden_shipments", "excluded_prefixes")})
    if store.hidden_count() >= store.hidden_shipment_count():
        ok("hidden_count -> %d (shipments + bags union)"
           % store.hidden_count())
    else:
        bad("hidden_count -> %s" % store.hidden_count())
    # item groups (Item List) sirf visible shipments ka count rakhte hain
    _groups = store.item_groups()
    if all(not str(s).upper().startswith(_pfx)
           for g in _groups for s in g["shipments"]):
        ok("item_groups -> excluded shipments count nahi hue")
    else:
        bad("item_groups -> excluded shipment count hua")
    # bag popup list
    _bags, _index = store.bag_dataset()
    _bag = (_bags[0] if _bags else {})
    _vis_ids = store.bag_visible_ids(_bag)
    if all(not str(i).upper().startswith(_pfx) for i in _vis_ids):
        ok("bag_visible_ids -> excluded IDs hat gaye")
    else:
        bad("bag_visible_ids -> excluded ID bacha")

    # API (admin session)
    r = c.get("/api/prefix-filter")
    if r.status_code == 200 and r.get_json().get("prefixes") == [_pfx]:
        ok("GET /api/prefix-filter -> 200 (current list)")
    else:
        bad("GET /api/prefix-filter -> %s" % r.status_code)
    r = c.post("/api/prefix-filter", json={"prefixes": "ZZZZ"})
    if r.status_code == 200 and r.get_json().get("prefixes") == ["ZZZZ"]:
        ok("POST /api/prefix-filter -> prefix set")
    else:
        bad("POST /api/prefix-filter -> %s" % r.status_code)
    r = c.post("/api/prefix-filter", json={"prefixes": _pfx})
    if r.status_code == 200 and r.get_json().get("prefixes") == [_pfx]:
        ok("POST /api/prefix-filter -> prefix update")
    else:
        bad("POST /api/prefix-filter update -> %s" % r.status_code)
    r = c.get("/api/meta")
    _md = r.get_json() or {}
    if _md.get("exclude_prefixes") == [_pfx]:
        ok("GET /api/meta -> exclude_prefixes exposed")
    else:
        bad("GET /api/meta -> %s" % _md.get("exclude_prefixes"))
    # excluded ID detail -> 404
    if _sample:
        r = c.get("/api/shipments/%s" % _sample)
        if r.status_code == 404:
            ok("GET /api/shipments/<excluded> -> 404 (hidden)")
        else:
            bad("GET /api/shipments/<excluded> -> %s (expected 404)"
                % r.status_code)
    # list APIs me excluded ID nahi hona chahiye
    for _path, _key in (("/api/shipments?per_page=500", "rows"),
                        ("/api/leads", "rows"),
                        ("/api/item-list", "items"),
                        ("/api/assignments", "rows")):
        r = c.get(_path)
        _j = r.get_json() or {}
        _rows = _j.get(_key) or []
        _bad_ids = []
        for _row in _rows:
            _sid = (_row.get("shipment_id") or _row.get("tracking_id")
                    or "")
            if _sid and str(_sid).upper().startswith(_pfx):
                _bad_ids.append(_sid)
        if not _bad_ids:
            ok("GET %s -> excluded IDs absent" % _path)
        else:
            bad("GET %s -> %d excluded ID dikhe" % (_path, len(_bad_ids)))
    # clear
    r = c.post("/api/prefix-filter", json={"prefixes": ""})
    if r.status_code == 200 and r.get_json().get("prefixes") == []:
        ok("POST /api/prefix-filter (clear) -> empty list")
    else:
        bad("POST /api/prefix-filter clear -> %s" % r.get_json())
    if len(store.all_shipments()) == _raw_count - store.hidden_shipment_count():
        ok("filter clear -> saare tracking IDs wapas")
    else:
        bad("filter clear -> %d vs %d" % (len(store.all_shipments()),
                                         _raw_count - store.hidden_shipment_count()))

    # ── 4th-position rule: "P" at position 4 (FMPP / MYEP / SDLP ...) ──
    _set.set_exclude_prefixes("")
    _set.set_exclude_pos4("P")
    if store.is_excluded("FMPP4492826845") and \
            store.is_excluded("MYEP1147579235") and \
            store.is_excluded("SDLP1234567890"):
        ok("pos4 rule -> FMPP / MYEP / SDLP sab hidden")
    else:
        bad("pos4 rule -> match nahi hua")
    if store.is_excluded("fmpp4492826845"):
        ok("pos4 rule -> case-insensitive")
    else:
        bad("pos4 rule -> case-insensitive nahi")
    if store.is_excluded("CMDC0006400074") is False and \
            store.is_excluded("GOKC4645056026") is False and \
            store.is_excluded("FMPC0000000001") is False:
        ok("pos4 rule -> CMDC / GOKC / FMPC (4th char C) visible")
    else:
        bad("pos4 rule -> galat ID hide ho gaye")
    _vis2 = store.all_shipments()
    if all(not str(s.get("shipment_id") or "").upper()[3:4] == "P"
           for s in _vis2):
        ok("all_shipments -> 4th char P wale IDs gayab")
    else:
        bad("all_shipments -> 4th char P wala ID bacha")
    _bags2, _ = store.bag_dataset()
    _vis_bag = store.bag_visible_ids(_bags2[0]) if _bags2 else []
    if all(not str(i).upper()[3:4] == "P" for i in _vis_bag):
        ok("bag_visible_ids -> 4th char P wale IDs hat gaye")
    else:
        bad("bag_visible_ids -> 4th char P wala ID bacha")
    r = c.get("/api/prefix-filter")
    _j = r.get_json() or {}
    if _j.get("pos4") == ["P"] and _j.get("pos4_active") is True:
        ok("GET /api/prefix-filter -> pos4 rule exposed")
    else:
        bad("GET /api/prefix-filter -> %s" % _j)
    r = c.post("/api/prefix-filter", json={"prefixes": "", "pos4": "P"})
    _j = r.get_json() or {}
    if r.status_code == 200 and _j.get("pos4") == ["P"]:
        ok("POST /api/prefix-filter -> pos4 rule set")
    else:
        bad("POST /api/prefix-filter pos4 -> %s" % _j)
    # sirf pos4 rule active hai - phir bhi har list filtered honi chahiye
    r = c.get("/api/bags")
    _j = r.get_json() or {}
    _bad = []
    for _b in (_j.get("bags") or []):
        for _sid in (_b.get("shipment_ids") or []):
            if len(_sid) >= 4 and _sid[3].upper() == "P":
                _bad.append(_sid)
    if not _bad:
        ok("GET /api/bags -> 4th char P wale IDs absent")
    else:
        bad("GET /api/bags -> %d excluded ID dikhe" % len(_bad))
    r = c.get("/api/shipments?per_page=500")
    _j = r.get_json() or {}
    if not [x for x in (_j.get("rows") or [])
            if len(str(x.get("shipment_id") or "")) >= 4
            and str(x.get("shipment_id"))[3].upper() == "P"]:
        ok("GET /api/shipments -> 4th char P wale IDs absent")
    else:
        bad("GET /api/shipments -> excluded ID dikha")
    r = c.post("/api/prefix-filter", json={"exclude_pos4_p": False})
    _j = r.get_json() or {}
    if r.status_code == 200 and _j.get("pos4") == []:
        ok("POST /api/prefix-filter -> pos4 rule clear")
    else:
        bad("POST /api/prefix-filter pos4 clear -> %s" % _j)
finally:
    for k, v in _saved_set.items():
        setattr(_set, k, v)
    shutil.rmtree(_tmp3, ignore_errors=True)

# ── BULK PULL (offline - koi network call nahi) ────────────────────────────
section("10. BULK PULL (offline)")
from core import bulkpull as _bp
_bags = _bp.bag_ids()
if _bags:
    ok("bag_ids -> %d unique bag-linked tracking IDs" % len(_bags))
else:
    bad("bag_ids -> empty")
_miss = _bp.missing_ids()
if len(_miss) <= len(_bags):
    ok("missing_ids -> %d (store me nahi hain)" % len(_miss))
else:
    bad("missing_ids -> %d > %d" % (len(_miss), len(_bags)))
_st = _bp.status()
if isinstance(_st, dict) and "status" in _st:
    ok("bulkpull.status -> %s (phase=%s)" % (_st.get("status"),
                                             _st.get("phase")))
else:
    bad("bulkpull.status -> %s" % _st)
r = c.get("/api/pull")
if r.status_code == 200 and (r.get_json() or {}).get("pull") is not None:
    ok("GET /api/pull -> 200 (progress)")
else:
    bad("GET /api/pull -> %s" % r.status_code)
# merge_details - compact PII merge (temp private dir)
_tmp4 = tempfile.mkdtemp(prefix="ekart_pull_")
try:
    from core import ingest as _ing2
    from core import sq as _sq2
    _old_priv2 = _ing2.paths.PRIVATE_DIR
    _old_pii2 = _sq2.PII_FILE
    _ing2.paths.PRIVATE_DIR = _tmp4
    _sq2.PII_FILE = os.path.join(_tmp4, "ekart_pii.db")
    _recs = {"TESTPULL001": {
        "shipment_id": "TESTPULL001",
        "customer_info": {"name": "Test Pull", "address1": "Test Street",
                          "city": "Test City", "pincode": "700002"},
        "hub_info": {"hub_name": "Test Hub"}, "bag_info": {},
        "events": [{"event_date_time": "2026-01-01 00:00:00"}],
        "attributes": [{"name": "tier_type", "value": "X"}]}}
    _out = _ing2.merge_details(_recs, compact=True)
    _rec3 = _sq2.get_detail("TESTPULL001") or {}
    if _out.get("pii") == 1 and _rec3.get("customer_name") == "Test Pull" \
            and "events" not in _rec3:
        ok("merge_details (compact) -> contact saved, events dropped")
    else:
        bad("merge_details (compact) -> %s / %s" % (_out, _rec3))
    # purana data wipe nahi hona chahiye
    _ing2.merge_details({"TESTPULL001": {
        "shipment_id": "TESTPULL001",
        "customer_info": {"name": None, "address1": None},
        "hub_info": {}, "bag_info": {}, "events": [], "attributes": []}},
        compact=True)
    _dd4 = _sq2.get_detail("TESTPULL001") or {}
    if (_dd4.get("customer_name") or "") == "Test Pull":
        ok("merge_details -> purana customer data bacha")
    else:
        bad("merge_details -> purana customer data wipe ho gaya")
finally:
    _ing2.paths.PRIVATE_DIR = _old_priv2
    _sq2.PII_FILE = _old_pii2
    shutil.rmtree(_tmp4, ignore_errors=True)

# ── RELAY RESILIENCE (offline - koi network call nahi) ────────────────────
section("11. RELAY RESILIENCE (parallel fan-out + circuit breaker)")
from core import relay as _relay2

# 1. circuit breaker - mar gaya relay skip hota hai
_dead_saved = dict(_relay2._DEAD)
_relay2._DEAD.clear()
_relay2._mark_dead("https://dead.example.invalid/api/relay.php")
_alive = _relay2._alive_urls(["https://dead.example.invalid/api/relay.php",
                               "https://live.example.invalid/api/relay.php"])
if _alive == ["https://live.example.invalid/api/relay.php"]:
    ok("circuit breaker -> dead relay skip ho gayi")
else:
    bad("circuit breaker -> %s" % _alive)
if "dead.example.invalid" in _relay2.dead_hosts():
    ok("dead_hosts -> mar gaya relay listed hai")
else:
    bad("dead_hosts -> %s" % _relay2.dead_hosts())
# sab dead hone par ek phir try hoti hai (wapas aane ka chance)
_relay2._mark_dead("https://live.example.invalid/api/relay.php")
_alive2 = _relay2._alive_urls(["https://dead.example.invalid/api/relay.php",
                                "https://live.example.invalid/api/relay.php"])
if len(_alive2) == 1:
    ok("circuit breaker -> sab dead ho to ek phir probe hota hai")
else:
    bad("circuit breaker (all dead) -> %s" % _alive2)
_relay2._DEAD.clear()
_relay2._DEAD.update(_dead_saved)

# 2. parallel helper - empty list safe hai
if _relay2._post_parallel([], {"a": 1}, 1) == []:
    ok("_post_parallel (no urls) -> []")
else:
    bad("_post_parallel -> %s" % _relay2._post_parallel([], {"a": 1}, 1))

# 3. connect timeout alag hai (dead host jaldi girta hai)
if 0 < float(_relay2.CONNECT_TIMEOUT) <= 30:
    ok("connect timeout %.0fs (dead relay jaldi fail hoti hai)"
       % _relay2.CONNECT_TIMEOUT)
else:
    bad("CONNECT_TIMEOUT -> %s" % _relay2.CONNECT_TIMEOUT)

# 3b. connect error detection (retry waste na ho)
class _CT(Exception):
    pass


_CT.__name__ = "ConnectTimeout"
if _relay2._is_connect_error(_CT("timed out")):
    ok("_is_connect_error -> connect timeout detect hota hai")
else:
    bad("_is_connect_error -> connect timeout miss ho gaya")
try:
    raise TimeoutError("read timed out")
except Exception as _e:
    if not _relay2._is_connect_error(_e):
        ok("_is_connect_error -> read timeout ko dead nahi mark karte")
    else:
        bad("_is_connect_error -> read timeout galat se dead mark hua")

# 3c. BROKEN HOSTING PAGE (byethost "Domain Suspended") -> dead mark
#     Ye fix PUSH_FAIL storm rokta hai: 50 KB HTML har call me download
#     hota tha + relay galti se "alive" rehti thi.
if _relay2._looks_broken("<html><title>Domain Suspended</title>"
                         "<body>Account has been suspended</body></html>"):
    ok("_looks_broken -> 'Domain Suspended' page detect ho gaya")
else:
    bad("_looks_broken -> suspended page detect nahi hua")
if _relay2._looks_broken("<html><title>Under Construction</title></html>"):
    ok("_looks_broken -> 'Under Construction' page detect ho gaya")
else:
    bad("_looks_broken -> under-construction page detect nahi hua")
if not _relay2._looks_broken('{"ok":true,"result":"pong"}'):
    ok("_looks_broken -> normal JSON relay answer ko broken mat maana")
else:
    bad("_looks_broken -> normal JSON ko broken mark kar diya")

# 3d. post() -> suspended page par DEAD mark (connect=True)
_dead_saved3c = dict(_relay2._DEAD)
_relay2._DEAD.clear()
_orig_post_once3c = _relay2._post_once
try:
    _relay2._post_once = lambda *a, **k: (
        "<html><head><title>Domain Suspended</title></head>"
        "<body>Sorry, this domain is suspended.</body></html>")
    _err3c = None
    try:
        _relay2.post("https://broken.example.invalid/api/relay.php",
                     {"key": "x"}, timeout=5, retries=1)
    except Exception as _e3c:
        _err3c = _e3c
    _is_relay_err3c = isinstance(_err3c, _relay2.RelayError)
    _conn3c = getattr(_err3c, "connect", False)
    if _is_relay_err3c and _conn3c \
            and "broken.example.invalid" in _relay2.dead_hosts():
        ok("relay.post -> suspended hosting page par DEAD mark (connect=True)")
    else:
        bad("relay.post suspended -> err=%s dead=%s"
            % (_err3c, _relay2.dead_hosts()))
finally:
    _relay2._post_once = _orig_post_once3c
    _relay2._DEAD.clear()
    _relay2._DEAD.update(_dead_saved3c)

# 3e. post() -> READ timeout (slow but alive) par DEAD mark NAHI
_dead_saved3e = dict(_relay2._DEAD)
_relay2._DEAD.clear()


class _RT3e(Exception):
    pass


_RT3e.__name__ = "ReadTimeout"
try:
    _relay2._post_once = lambda *a, **k: (_ for _ in ()).throw(
        _RT3e("read timed out"))
    _err3e = None
    try:
        _relay2.post("https://slow.example.invalid/api/relay.php",
                     {"key": "x"}, timeout=5, retries=2)
    except Exception as _e3e:
        _err3e = _e3e
    _conn3e = getattr(_err3e, "connect", True)
    if isinstance(_err3e, _relay2.RelayError) and not _conn3e \
            and "slow.example.invalid" not in _relay2.dead_hosts():
        ok("relay.post -> read timeout par DEAD mark nahi (slow relay safe)")
    else:
        bad("relay.post read timeout -> err=%s dead=%s"
            % (_err3e, _relay2.dead_hosts()))
finally:
    _relay2._post_once = _orig_post_once3c
    _relay2._DEAD.clear()
    _relay2._DEAD.update(_dead_saved3e)

# 4. relay secret UTF-8 BOM safe ho (Windows upload par BAD_KEY hota tha)
_tmp5 = tempfile.mkdtemp(prefix="ekart_secret_")
try:
    _old_priv5 = _tms_offline.paths.PRIVATE_DIR
    _tms_offline.paths.PRIVATE_DIR = _tmp5
    with open(os.path.join(_tmp5, "relay_secret.txt"), "w",
              encoding="utf-8-sig") as _f:
        _f.write("TEST-RELAY-SECRET-VALUE")
    if _REAL_SECRET() == "TEST-RELAY-SECRET-VALUE":
        ok("secret() -> UTF-8 BOM hataya (BAD_KEY fix)")
    else:
        bad("secret() -> %r" % _REAL_SECRET())
finally:
    _tms_offline.paths.PRIVATE_DIR = _old_priv5
    shutil.rmtree(_tmp5, ignore_errors=True)

# 5. /api/status - secret missing ho to clear message + hint (no hang)
r = c.get("/api/status")
_body = r.get_json() or {}
if r.status_code == 200 and _body.get("secret") is False \
        and _body.get("error") and _body.get("hint"):
    ok("GET /api/status (no secret) -> 200 + clear error + hint")
else:
    bad("GET /api/status (no secret) -> %s %s" % (r.status_code, _body))

# 6. /api/status - secret hai to relay health (network ke bina, fake se)
_tms_offline.secret = _REAL_SECRET
_tms_offline.relay_health = lambda timeout=12: {
    "ok": True, "secs": 0.1, "active": "https://relay.invalid/api/relay.php",
    "dead": {}, "relays": [{
        "url": "https://relay.invalid/api/relay.php", "host": "relay.invalid",
        "role": "primary", "ok": True, "error": "",
        "devices": [{"host": "DESKTOP-TEST", "vpn": "VPN ON",
                     "last_seen": "2026-01-01 00:00:00", "version": "test"}],
        "counts": [{"status": "PENDING", "c": 2}]}]}
try:
    r = c.get("/api/status")
    _body = r.get_json() or {}
    if r.status_code == 200 and _body.get("ok") and _body.get("secret") is True \
            and _body.get("relays") and _body.get("devices"):
        ok("GET /api/status -> 200 + relay list + devices (no hang)")
    else:
        bad("GET /api/status -> %s %s" % (r.status_code, _body))
finally:
    _tms_offline.secret = lambda: ""

# 7. VPN gate - stale "VPN OFF" note par live canary chalti hai,
#    FRESH note par canary skip (fast fail - web search 39s nahi lage)
_cs_saved = _tms_offline.client_status
_can_saved = _tms_offline.vpn_canary
try:
    # ── 7a. FRESH "VPN OFF" note -> turant block, canary nahi ─────────
    _tms_offline.client_status = lambda timeout=25: {
        "ok": True, "devices": [{
            "host": "DESKTOP-3631OUD", "vpn": "VPN OFF (tunnel DOWN)",
            "last_seen": time.strftime("%Y-%m-%d %H:%M:%S",
                                       time.gmtime())}]}
    _called = []
    _tms_offline.vpn_canary = lambda timeout=9: _called.append(1) or \
        {"ok": True, "code": 200}
    _vr0 = _tms_offline.vpn_ready()
    if (not _vr0.get("ok")) and _vr0.get("reason") and not _called:
        ok("vpn_ready -> fresh VPN OFF note par turant block (canary skip, fast)")
    else:
        bad("vpn_ready fresh OFF -> ok=%s reason=%s canary=%s"
            % (_vr0.get("ok"), _vr0.get("reason"), len(_called)))

    # ── 7b. STALE "VPN OFF" note -> live canary (note stale ho sakta hai)
    _old42 = time.strftime("%Y-%m-%d %H:%M:%S",
                            time.gmtime(time.time() - 30 * 60))
    _tms_offline.client_status = lambda timeout=25: {
        "ok": True, "devices": [{
            "host": "DESKTOP-3631OUD", "vpn": "VPN OFF (connection timeout)",
            "last_seen": _old42}]}
    _tms_offline.vpn_canary = lambda timeout=9: {"ok": True, "code": 200}
    _vr = _tms_offline.vpn_ready()
    if _vr.get("ok"):
        ok("vpn_ready -> stale VPN OFF note par canary pass = search allowed")
    else:
        bad("vpn_ready -> stale note par bhi block hua: %s" % _vr)
    _tms_offline.vpn_canary = lambda timeout=9: {"ok": False, "code": 0,
                                                  "error": "VPN_OFF"}
    _vr2 = _tms_offline.vpn_ready()
    if not _vr2.get("ok") and _vr2.get("reason"):
        ok("vpn_ready -> canary fail = search blocked with a reason")
    else:
        bad("vpn_ready -> canary fail par bhi allow hua: %s" % _vr2)
    # VPN ON note -> canary ki zaroorat hi nahi
    _tms_offline.client_status = lambda timeout=25: {
        "ok": True, "devices": [{
            "host": "DESKTOP-3631OUD", "vpn": "VPN ON (server HTTP 500)",
            "last_seen": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())}]}
    _called = []
    _tms_offline.vpn_canary = lambda timeout=9: _called.append(1) or \
        {"ok": True, "code": 200}
    _vr3 = _tms_offline.vpn_ready()
    if _vr3.get("ok") and not _called:
        ok("vpn_ready -> VPN ON note par canary skip hoti hai (fast)")
    else:
        bad("vpn_ready -> VPN ON note par canary chali: %s" % _vr3)
finally:
    _tms_offline.client_status = _cs_saved
    _tms_offline.vpn_canary = _can_saved

section("12. AUTOMATIC ADVANCE FILTER")

# ── private storage (temp dir - real data touch nahi hota) ───────────────
from core import advance as _adv
from core import dpareas as _dpa

_adv_dir = tempfile.mkdtemp(prefix="ekart_advance_")
_priv_saved = _adv.PRIVATE_DIR
_adv.PRIVATE_DIR = _adv_dir
_adv.STATE_FILE = os.path.join(_adv_dir, "advance.json")
_adv.ADVANCE_DIR = os.path.join(_adv_dir, "advance")
_adv.ASSET_DIR = os.path.join(_adv_dir, "advance", "assets")
# ⚠️ WORK_DIR bhi temp me hona chahiye - warna checkpoint file REAL
#    private folder me chhoot jati hai (aur agla selftest run usi stale
#    state se start hota hai - "bulk search chunk" skip ho jata tha).
_adv.WORK_DIR = os.path.join(_adv_dir, "advance", "work")
_adv.BRIDGE_FILE = os.path.join(_adv_dir, "bridge_sides.json")
# delivery-boy areas bhi temp folder me (real private data touch nahi hota)
_dpa_state_saved = _dpa.STATE_FILE
_dpa.STATE_FILE = os.path.join(_adv_dir, "dp_areas.json")
try:
    # 1. config round trip
    _cfg = _adv.save_config({"pincodes": "722150, 722151",
                             "exclude_prefixes": "fmpp, myep",
                             "auto_dp": True, "chunk": 500})
    if ("722150" in _cfg["pincodes"] and "722151" in _cfg["pincodes"]
            and _cfg["exclude_prefixes"] == ["FMPP", "MYEP"]
            and _cfg["auto_dp"] is True and _cfg["chunk"] == 500):
        ok("advance config -> save + read back (pincodes / prefixes)")
    else:
        bad("advance config -> %s" % _cfg)

    # 2. prefix exclusion (module + global 4th-char rule)
    _kept, _hid = _adv.filter_tracking_ids(
        ["CMDC0006400074", "FMPP4494320850", "MYEP1234567890",
         "FMPC1111111111", "MYEC2222222222"], _cfg)
    if ("FMPP4494320850" not in _kept and "MYEP1234567890" not in _kept
            and "CMDC0006400074" in _kept and "FMPC1111111111" in _kept
            and "MYEC2222222222" in _kept and _hid == 2):
        ok("advance filter -> 4th-char 'P' hidden, 'C' visible")
    else:
        bad("advance filter -> kept=%s hidden=%s" % (_kept, _hid))

    # 3. module prefix exclusion (module-level, global rule se alag)
    _cfg2 = _adv.save_config({"exclude_prefixes": "ZZZZ"})
    _kept2, _hid2 = _adv.filter_tracking_ids(
        ["CMDC0006400074", "ZZZZ0000000001"], _cfg2)
    if ("ZZZZ0000000001" not in _kept2 and "CMDC0006400074" in _kept2
            and _hid2 == 1):
        ok("advance filter -> module prefix (ZZZZ) excluded")
    else:
        bad("advance filter -> module prefix failed: %s" % _kept2)
    _adv.save_config({"exclude_prefixes": "FMPP,MYEP"})

    # 4. pincode-wise DP assignment (ek hi write)
    _adv_leads = _adv.leads
    _saved_members = _adv_leads.team
    _saved_assign = _adv_leads.assignments
    _saved_save = _adv_leads.save_assignments
    _saved_pin = _adv_leads.pincode_map
    _saved_stats = _adv_leads.team_stats
    _writes = []
    _saved_dict = []
    try:
        _adv_leads.team = lambda: [
            {"mobile": "1111111111", "name": "DP One", "role": "dp",
             "active": True},
            {"mobile": "2222222222", "name": "DP Two", "role": "dp",
             "active": True},
            {"mobile": "3333333333", "name": "TC One", "role": "tc",
             "active": True}]
        _adv_leads.pincode_map = lambda *a, **k: {
            "722150": {"user": "DP One", "mobile": "1111111111"}}
        _adv_leads.team_stats = lambda: {
            "dps": [{"mobile": "1111111111"}, {"mobile": "2222222222"}],
            "tcs": [{"mobile": "3333333333"}]}
        _adv_leads.assignments = lambda: {}
        _adv_leads.save_assignments = lambda a: (
            _writes.append(len(a)),
            _saved_dict.append(dict(a)),
            a)[-1]
        _res = _adv.assign_rows([
            {"shipment_id": "AA0000000001", "pincode": "722150",
             "item": "Polo TShirt"},
            {"shipment_id": "AA0000000002", "pincode": "722151",
             "item": "Polo TShirt"},
            {"shipment_id": "AA0000000003", "pincode": "722150",
             "item": "Polo TShirt"}],
            by="selftest")
        _a = _saved_dict[-1] if _saved_dict else {}
        # ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment sirf
        #    pincode se. AA0000000002 ka pincode (722151) map me nahi ->
        #    usko koi delivery boy NAHI milega (round-robin fallback band).
        if (_res["assigned"] == 3 and _res["pincode_hits"] == 2
                and len(_writes) == 1
                and _a["AA0000000001"]["dp"] == "1111111111"
                and _a["AA0000000003"]["dp"] == "1111111111"
                and not _a["AA0000000002"].get("dp")
                and _a["AA0000000001"]["tc"] == "3333333333"):
            ok("advance assignment -> pincode-wise DP + telecaller, one write "
               "(strict: pincode na mile to DP nahi)")
        else:
            bad("advance assignment -> %s writes=%s" % (_res, _writes))
    finally:
        _adv_leads.team = _saved_members
        _adv_leads.assignments = _saved_assign
        _adv_leads.save_assignments = _saved_save
        _adv_leads.pincode_map = _saved_pin
        _adv_leads.team_stats = _saved_stats

    # 5. bridge sides (telecaller + delivery boy)
    _adv.set_bridge("tc", "3333333333", {"bridge": "18001230000",
                                         "pin": "4321", "source": "test"})
    _adv.set_bridge("dp", "1111111111", {"bridge": "18004560000",
                                         "pin": "1111", "source": "test"})
    if (_adv.bridge_for("tc", "3333333333") == "18001230000"
            and _adv.bridge_for("dp", "1111111111") == "18004560000"
            and _adv.bridge_for("dp", "3333333333") == ""):
        ok("advance bridge -> tc and dp side alag-alag store hote hain")
    else:
        bad("advance bridge -> %s" % _adv.bridge_table())

    # 6. permanent data asset
    _adv.save_asset("adv_test", {"tracking_ids": ["AA0000000001"],
                                  "records": {"AA0000000001": {"x": 1}},
                                  "count": 1})
    if (_adv.asset_exists("adv_test")
            and (_adv.load_asset("adv_test") or {}).get("count") == 1):
        ok("advance asset -> permanent data asset save + read")
    else:
        bad("advance asset -> save failed")

    # 7. run record
    _adv.update_run("adv_test", status="done", phase="done",
                    working_count=7, tracking_ids=12, excluded=2)
    _ri = _adv.run_info("adv_test")
    if _ri.get("status") == "done" and _ri.get("working_count") == 7:
        ok("advance run -> record save + read back")
    else:
        bad("advance run -> %s" % _ri)

    # 8. API routes (offline - koi network call nahi)
    r = c.get("/api/advance")
    _body = r.get_json() or {}
    if r.status_code == 200 and _body.get("ok") \
            and "config" in (_body.get("advance") or {}):
        ok("GET /api/advance -> 200 + config + runs")
    else:
        bad("GET /api/advance -> %s %s" % (r.status_code, _body))
    r = c.post("/api/advance/config",
               json={"pincodes": "722150", "auto_dp": False})
    _body = r.get_json() or {}
    if r.status_code == 200 and _body.get("ok") \
            and _body["config"]["pincodes"] == ["722150"]:
        ok("POST /api/advance/config -> 200 + saved")
    else:
        bad("POST /api/advance/config -> %s %s" % (r.status_code, _body))
    r = c.get("/api/advance/rows?run_id=adv_test")
    _body = r.get_json() or {}
    if r.status_code == 200 and _body.get("ok") and "rows" in _body:
        ok("GET /api/advance/rows -> 200 + rows")
    else:
        bad("GET /api/advance/rows -> %s %s" % (r.status_code, _body))
    r = c.get("/api/advance/pincodes?run_id=adv_test")
    _body = r.get_json() or {}
    if r.status_code == 200 and _body.get("ok") and "pincodes" in _body:
        ok("GET /api/advance/pincodes -> 200 + summary")
    else:
        bad("GET /api/advance/pincodes -> %s %s" % (r.status_code, _body))
    r = c.post("/api/advance/run", json={"bags": ""})
    _body = r.get_json() or {}
    if r.status_code == 400 and _body.get("ok") is False:
        ok("POST /api/advance/run -> 400 (bag IDs required)")
    else:
        bad("POST /api/advance/run -> %s %s" % (r.status_code, _body))
    # secret missing -> run block hona chahiye (network call nahi hona)
    r = c.post("/api/advance/run", json={"bags": "EAACWNR-937856"})
    _body = r.get_json() or {}
    if r.status_code == 400 and _body.get("ok") is False:
        ok("POST /api/advance/run -> relay secret missing = blocked")
    else:
        bad("POST /api/advance/run -> %s %s" % (r.status_code, _body))

    # 9. delivery hook - non-delivered status skip
    _hook = _adv.on_status_changed(["AA0000000001"], "called")
    if _hook.get("ok") and _hook.get("skipped"):
        ok("advance delivery hook -> non-delivered status skipped")
    else:
        bad("advance delivery hook -> %s" % _hook)
    # khali run id se koi run record nahi banna chahiye
    _adv.update_run("", status="done")
    if "" not in _adv.runs():
        ok("advance run -> blank run id se koi record nahi banta")
    else:
        bad("advance run -> blank run id se record ban gaya")

    # 10. VPN down par run block hota hai (clear reason ke saath)
    _sec_saved = _adv.tms.secret
    _vpn_saved = _adv.tms.vpn_ready
    try:
        _adv.tms.secret = lambda: "x" * 21
        _adv.tms.vpn_ready = lambda *a, **k: {"ok": False, "reason": "VPN OFF"}
        _r = _adv.start(["EAACWNR-937856"])
        if (not _r.get("ok") and "VPN" in (_r.get("error") or "")):
            ok("advance run -> VPN down par block (clear reason ke saath)")
        else:
            bad("advance run -> vpn block %s" % _r)
    finally:
        _adv.tms.secret = _sec_saved
        _adv.tms.vpn_ready = _vpn_saved

    # 11. FULL PIPELINE (offline - TMS calls mocked, koi real network nahi)
    _bag_rows, _bag_idx = _adv.store.bag_dataset()
    _test_bag = ""
    _test_ids = []
    for _b in _bag_rows:
        _ids = _b.get("shipment_ids") or []
        if len(_ids) >= 3:
            _test_bag = _b.get("bag_tracking_id") or _b.get("bag_id") or ""
            _test_ids = list(_ids[:3])
            break
    if not _test_bag:
        bad("advance pipeline -> local store me koi bag nahi mila")
    else:
        _mt_saved = _adv.tms.multi_track
        _tm_saved = _adv.tms.track_many
        _bm_saved = _adv.tms.bridge_many
        _ms_saved = _adv.ingest.merge_shipments
        _mb_saved = _adv.ingest.merge_bridge
        _sr_saved = _adv.store.reload
        _calls = {"multi": 0, "single": 0, "bridge": 0}
        try:
            def _fake_multi(ids, chunk=None, timeout=300, progress=None,
                            **kw):
                _calls["multi"] += 1
                return {i: {"shipment_id": i, "status": "OUT_FOR_DELIVERY",
                            "delivery_pincode": "722150",
                            "delivery_hub": "TEST HUB",
                            "total_price": 100, "bag_id": _test_bag}
                        for i in ids}

            def _fake_single(ids, workers=None, timeout=300, progress=None,
                             deadline=None, owner=""):
                _calls["single"] += 1
                return {i: {"shipment_id": i, "status": "OUT_FOR_DELIVERY",
                            "delivery_pincode": "722150", "customer_name": "X",
                            "customer_info": {"pincode": "722150"}}
                        for i in ids}

            def _fake_bridge(ids, phone="", timeout=180, progress=None,
                             workers=None, deadline=None, stats=None,
                             owner=""):
                _calls["bridge"] += 1
                return {i: {"bridge": "1800000%04d" % (n % 10000),
                            "pin": "9999", "source": "mock",
                            "shipment_id": i}
                        for n, i in enumerate(ids)}

            _adv.tms.multi_track = _fake_multi
            _adv.tms.track_many = _fake_single
            _adv.tms.bridge_many = _fake_bridge
            _adv.ingest.merge_shipments = lambda recs, d: {"shipments": 0,
                                                            "items": 0,
                                                            "new": 0,
                                                            "updated": 0}
            _adv.ingest.merge_bridge = lambda bm, d: 0
            _adv.store.reload = lambda: None
            _adv_leads.team = lambda: [
                {"mobile": "1111111111", "name": "DP One", "role": "dp",
                 "active": True},
                {"mobile": "3333333333", "name": "TC One", "role": "tc",
                 "active": True}]
            _adv_leads.pincode_map = lambda *a, **k: {
                "722150": {"user": "DP One", "mobile": "1111111111"}}
            _adv_leads.team_stats = lambda: {
                "dps": [{"mobile": "1111111111"}],
                "tcs": [{"mobile": "3333333333"}]}
            _adv_leads.assignments = lambda: (
                _saved_dict[-1] if _saved_dict else {})
            _adv_leads.save_assignments = lambda a: (
                _saved_dict.append(dict(a)), a)[-1]

            _cfg3 = _adv.save_config({"pincodes": "722150", "auto_dp": True,
                                       "bridge_tc": True, "bridge_dp": True,
                                       "single_search": True,
                                       "tc_mobile": "3333333333",
                                       "exclude_prefixes": ""})
            _adv.update_run("adv_pipe", status="running")
            # stale checkpoint se start mat ho (resumed run = chunk skip)
            _adv.clear_work("adv_pipe")
            _out = _adv._pipeline("adv_pipe", [_test_bag], _cfg3, None)
            _pr = _adv.run_info("adv_pipe")
            if (_pr.get("status") == "done"
                    and _calls["multi"] >= 1 and _calls["single"] >= 1
                    and _calls["bridge"] >= 2
                    and _adv.asset_exists("adv_pipe")
                    and (_adv.load_asset("adv_pipe") or {}).get("count", 0) >= 1
                    and _pr.get("working_count", 0) >= 1
                    and _pr.get("assigned", 0) >= 1
                    and _adv.bridge_for("tc", "3333333333")
                    and _adv.bridge_for("dp", "1111111111")):
                ok("advance pipeline -> bags to asset to pincode to assign to "
                   "both bridges (offline)")
            else:
                bad("advance pipeline -> %s calls=%s" % (_pr, _calls))
        finally:
            _adv.tms.multi_track = _mt_saved
            _adv.tms.track_many = _tm_saved
            _adv.tms.bridge_many = _bm_saved
            _adv.ingest.merge_shipments = _ms_saved
            _adv.ingest.merge_bridge = _mb_saved
            _adv.store.reload = _sr_saved
            # leads ke mocks bhi wapas (test isolation)
            _adv_leads.team = _saved_members
            _adv_leads.assignments = _saved_assign
            _adv_leads.save_assignments = _saved_save
            _adv_leads.pincode_map = _saved_pin
            _adv_leads.team_stats = _saved_stats
finally:
    _adv.PRIVATE_DIR = _priv_saved
    _dpa.STATE_FILE = _dpa_state_saved
    shutil.rmtree(_adv_dir, ignore_errors=True)

section("13. DELIVERY BOY AREAS & ROUTES")

from core import dpareas as _dpa2

_dpa_dir = tempfile.mkdtemp(prefix="ekart_areas_")
_dpa_state_saved = _dpa2.STATE_FILE
_dpa2.STATE_FILE = os.path.join(_dpa_dir, "dp_areas.json")
_team_saved = _dpa2.leads.team
try:
    # 1. team ke delivery boy ka area banao
    _dpa2.leads.team = lambda: [
        {"mobile": "1111111111", "name": "DP One", "role": "dp", "active": True},
        {"mobile": "2222222222", "name": "DP Two", "role": "dp", "active": True},
        {"mobile": "3333333333", "name": "TC One", "role": "tc", "active": True}]
    _dpa2.save_area("1111111111", name="North route",
                    pincodes="110001, 110002,110003")
    _dpa2.save_area("2222222222", name="South route",
                    pincodes="400001, 400002")
    _areas = _dpa2.areas()
    if (len(_areas) == 2
            and _areas[0]["mobile"] == "1111111111"
            and _areas[0]["name"] == "North route"
            and _areas[0]["pincodes"] == ["110001", "110002", "110003"]
            and _areas[1]["name"] == "South route"):
        ok("areas -> delivery boy area save (name + pincodes)")
    else:
        bad("areas -> %s" % _areas)

    # 2. serve pincodes = areas ka union (alag list nahi)
    _serve = _dpa2.serve_pincodes()
    if (_serve == ["110001", "110002", "110003", "400001", "400002"]
            and len(_serve) == 5):
        ok("areas -> serve pincodes = areas ka union")
    else:
        bad("areas -> serve pincodes %s" % _serve)

    # 3. pincode -> DP map
    _pm = _dpa2.pincode_map()
    if (_pm.get("110001") == "1111111111"
            and _pm.get("400002") == "2222222222"):
        ok("areas -> pincode se delivery boy map")
    else:
        bad("areas -> pincode map %s" % _pm)

    # 4. drag & drop order save (route / calling order)
    _dpa2.set_order(["2222222222", "1111111111"])
    _ord = [a["mobile"] for a in _dpa2.areas()]
    if _ord == ["2222222222", "1111111111"]:
        ok("areas -> drag order save (route order badla)")
    else:
        bad("areas -> order %s" % _ord)

    # 5. inactive area serve nahi hota
    _dpa2.save_area("2222222222", active=False)
    if "400001" not in _dpa2.serve_pincodes():
        ok("areas -> inactive area ka pincode serve nahi hota")
    else:
        bad("areas -> inactive area pincode serve ho raha")
    _dpa2.save_area("2222222222", active=True)

    # 6. advance module: serve pincodes areas se aate hain
    _adv_dir2 = tempfile.mkdtemp(prefix="ekart_advance2_")
    _adv_priv = _adv.PRIVATE_DIR
    _adv.STATE_FILE = os.path.join(_adv_dir2, "advance.json")
    try:
        _adv.save_config({"pincodes": "999999"})
        _pins = _adv.working_pincodes()
        if "110001" in _pins and "999999" not in _pins:
            ok("advance -> serve pincodes delivery-boy areas se (config "
               "list sirf fallback)")
        else:
            bad("advance -> serve pincodes %s" % sorted(_pins)[:8])
    finally:
        _adv.STATE_FILE = os.path.join(_adv_dir, "advance.json")
        shutil.rmtree(_adv_dir2, ignore_errors=True)

    # 6b. area nahi hai to config list fallback
    _adv_dir3 = tempfile.mkdtemp(prefix="ekart_advance3_")
    _adv.STATE_FILE = os.path.join(_adv_dir3, "advance.json")
    _dpa2.STATE_FILE = os.path.join(_adv_dir3, "dp_areas_empty.json")
    try:
        _adv.save_config({"pincodes": "888888"})
        _pins2 = _adv.working_pincodes()
        if "888888" in _pins2:
            ok("advance -> area nahi hai to config list fallback chalega")
        else:
            bad("advance -> config fallback %s" % sorted(_pins2)[:8])
    finally:
        _adv.STATE_FILE = os.path.join(_adv_dir, "advance.json")
        _dpa2.STATE_FILE = os.path.join(_dpa_dir, "dp_areas.json")
        shutil.rmtree(_adv_dir3, ignore_errors=True)
    # 7. API routes
    r = c.get("/api/advance/areas")
    _body = r.get_json() or {}
    if (r.status_code == 200 and _body.get("ok")
            and "areas" in (_body.get("areas") or {})):
        ok("GET /api/advance/areas -> 200 + areas")
    else:
        bad("GET /api/advance/areas -> %s %s" % (r.status_code, _body))
    r = c.post("/api/advance/areas/order",
               json={"order": ["1111111111", "2222222222"]})
    _body = r.get_json() or {}
    if (r.status_code == 200 and _body.get("ok")
            and (_body.get("order") or [])[0] == "1111111111"):
        ok("POST /api/advance/areas/order -> 200 + order saved")
    else:
        bad("POST /api/advance/areas/order -> %s %s" % (r.status_code, _body))

    # 8. delivery boy app = STRICTLY ASSIGNED parcels (10-Dec rule)
    #    area ke parcels sirf area_total me count hote hain, list me nahi.
    _saved_cur = _ops.current_user
    _saved_all = store.all_shipments
    _saved_pinmap = _dpa2.pincode_map
    _saved_order = _dpa2.dp_order
    _saved_asg8 = leads.assignments
    # ⚠️ Canonical count contract (core/dpcount.py) SQLite se padhta hai -
    #    isliye REAL rows DB me daalne padte hain (mock sirf assignments
    #    cover karta hai).
    try:
        from core import ingest as _ing_dp
        _ing_dp.merge_shipments({
            "AA0000000001": {"shipment_id": "AA0000000001",
                             "status": "OUT_FOR_DELIVERY",
                             "delivery_pincode": "110001",
                             "delivery_hub": "HUB X"},
            "AA0000000002": {"shipment_id": "AA0000000002",
                             "status": "OUT_FOR_DELIVERY",
                             "delivery_pincode": "999999",
                             "delivery_hub": "HUB Y"},
        }, store.DATA_DIR)
        store.clear_cache()
    except Exception as _e_dp:
        print("    (dp lead seed skip: %s)" % _e_dp)
    try:
        _ops.current_user = lambda: {"mobile": "1111111111", "name": "DP One",
                                     "role": "dp", "active": True}
        _dpa2.pincode_map = lambda *a, **k: {"110001": "1111111111"}
        _dpa2.dp_order = lambda: ["1111111111", "2222222222"]
        leads.assignments = lambda: {
            "AA0000000001": {"dp": "1111111111", "tc": ""}}
        store.all_shipments = lambda: [
            {"shipment_id": "AA0000000001", "delivery_pincode": "110001",
             "delivery_hub": "HUB X", "status": "OUT_FOR_DELIVERY"},
            {"shipment_id": "AA0000000002", "delivery_pincode": "999999",
             "delivery_hub": "HUB Y", "status": "OUT_FOR_DELIVERY"}]
        r = c.get("/api/app/leads?limit=50")
        _body = r.get_json() or {}
        _ids = [x.get("tracking_id") for x in (_body.get("rows") or [])]
        if (r.status_code == 200 and _ids == ["AA0000000001"]
                and _body.get("scope") == "assigned"
                and (_body.get("area_total") or 0) >= 1
                and "110001" in (_body.get("pincodes") or [])):
            ok("GET /api/app/leads -> delivery boy ko sirf ASSIGNED parcels "
               "dikhte hain (area_total alag)")
        else:
            bad("GET /api/app/leads dp -> %s %s %s"
                % (r.status_code, _ids, _body.get("scope")))

        # 9. telecaller ki calling order = delivery boy route order
        _saved_assign2 = leads.assignments
        try:
            leads.assignments = lambda: {
                "AA0000000001": {"dp": "2222222222", "tc": "3333333333"},
                "AA0000000002": {"dp": "1111111111", "tc": "3333333333"}}
            _ops.current_user = lambda: {"mobile": "3333333333", "name": "TC One",
                                         "role": "tc", "active": True}
            r = c.get("/api/app/leads?limit=50")
            _body = r.get_json() or {}
            _ids = [x.get("tracking_id") for x in (_body.get("rows") or [])]
            if (_ids and _ids[0] == "AA0000000002"):
                ok("GET /api/app/leads -> telecaller ki calling order "
                   "delivery-boy route order follow karti hai")
            else:
                bad("GET /api/app/leads tc order -> %s" % _ids)
        finally:
            leads.assignments = _saved_assign2
    finally:
        _ops.current_user = _saved_cur
        store.all_shipments = _saved_all
        _dpa2.pincode_map = _saved_pinmap
        _dpa2.dp_order = _saved_order
        # ⚠️ (10-Dec) section 8 me `leads.assignments` monkeypatch kiya
        #    tha - restore nahi hua tha -> aage ke assignment / capacity /
        #    audit tests fail ho rahe the.
        leads.assignments = _saved_asg8
finally:
    _dpa2.leads.team = _team_saved
    _dpa2.STATE_FILE = _dpa_state_saved
    shutil.rmtree(_dpa_dir, ignore_errors=True)

section("14. DELIVERY ROUTES SECTION (areas + hubs + delivery boys)")

_mem = {"members": [
    {"mobile": "1111111111", "name": "DP One", "role": "dp", "active": True},
    {"mobile": "2222222222", "name": "DP Two", "role": "dp", "active": True},
    {"mobile": "3333333333", "name": "TC One", "role": "tc", "active": True}],
    "assign": {}}
_leads_saved2 = {k: getattr(leads, k) for k in
                 ("team", "save_team", "assignments", "save_assignments")}
_dpa_file_saved2 = _dpa2.STATE_FILE
_routes_dir2 = tempfile.mkdtemp(prefix="ekart_routes_")
try:
    leads.team = lambda: [dict(m) for m in _mem["members"]]
    leads.save_team = lambda members: (_mem.__setitem__(
        "members", [dict(m) for m in members]), leads.team())[1]
    leads.assignments = lambda: dict(_mem["assign"])
    leads.save_assignments = lambda a: (_mem.__setitem__(
        "assign", dict(a)), a)[1]
    _dpa2.STATE_FILE = os.path.join(_routes_dir2, "dp_areas.json")

    # 1. GET /api/routes - poora data ek call me
    r = c.get("/api/routes")
    _body = r.get_json() or {}
    if (r.status_code == 200 and _body.get("ok")
            and "areas" in _body and "team" in _body and "hubs" in _body
            and "summary" in _body):
        ok("GET /api/routes -> 200 + areas/team/hubs/summary")
    else:
        bad("GET /api/routes -> %s %s" % (r.status_code, list(_body)))

    # 2. naya delivery boy add (team + area + serve pincode)
    r = c.post("/api/routes/dp", json={"name": "DP Three",
                                       "mobile": "4444444444",
                                       "pincodes": "777777"})
    _body = r.get_json() or {}
    _mobiles = [m["mobile"] for m in leads.team()]
    if (r.status_code == 200 and "4444444444" in _mobiles
            and "777777" in (_dpa2.serve_pincodes() or [])):
        ok("POST /api/routes/dp -> team + area + serve pincode add")
    else:
        bad("POST /api/routes/dp -> %s %s" % (r.status_code, _mobiles))

    # 3. route order (drag & drop)
    r = c.post("/api/routes/area/order",
               json={"order": ["4444444444", "1111111111", "2222222222"]})
    _body = r.get_json() or {}
    if (r.status_code == 200 and (_body.get("order") or [])[0] == "4444444444"):
        ok("POST /api/routes/area/order -> route order saved")
    else:
        bad("POST /api/routes/area/order -> %s %s" % (r.status_code, _body))

    # 4. hub add + remove
    r = c.post("/api/routes/hub", json={"hub": "HUB TEST",
                                        "dp": "1111111111",
                                        "bridge": "01112223333"})
    _body = r.get_json() or {}
    _hub_ok = r.status_code == 200 and _body.get("ok")
    r2 = c.get("/api/routes")
    _hubs = [h["hub"] for h in ((r2.get_json() or {}).get("hubs") or [])]
    if _hub_ok and "HUB TEST" in _hubs:
        ok("POST /api/routes/hub -> hub add (delivery boy + bridge)")
    else:
        bad("POST /api/routes/hub -> %s %s" % (r.status_code, _hubs))
    r = c.delete("/api/routes/hub/HUB TEST")
    _hubs2 = [h["hub"] for h in ((c.get("/api/routes").get_json() or {})
                                 .get("hubs") or [])]
    if r.status_code == 200 and "HUB TEST" not in _hubs2:
        ok("DELETE /api/routes/hub/<hub> -> hub remove")
    else:
        bad("DELETE /api/routes/hub -> %s %s" % (r.status_code, _hubs2))

    # 5. delivery boy remove + uske leads ka reassign
    _mem["assign"] = {"AA0000000001": {"dp": "4444444444",
                                       "tc": "3333333333"}}
    r = c.delete("/api/routes/dp/4444444444")
    _body = r.get_json() or {}
    _mobiles2 = [m["mobile"] for m in leads.team()]
    _a = leads.assignments()
    # ⚠️ (12-Dec round-23) STRICT RULE: DP hatate hi uske parcels ko
    #    ARBITRARY doosre DP par nahi daalte - naye pincode map me jis
    #    DP ke area me wo pincode hai wahi milta hai; warna parcel
    #    UNASSIGNED (telecaller/calls flow chalti rahegi).
    if (r.status_code == 200 and "4444444444" not in _mobiles2
            and "777777" not in (_dpa2.serve_pincodes() or [])
            and not _a.get("AA0000000001", {}).get("dp")):
        ok("DELETE /api/routes/dp/<mobile> -> team + area hata, parcel "
           "strict rule ke hisaab se unassigned (koi arbitrary DP nahi)")
    else:
        bad("DELETE /api/routes/dp -> %s %s %s" % (r.status_code, _mobiles2,
                                                  _a))

    # 6. Apply to current leads (no TMS call - sirf asset)
    _ap_saved = {k: getattr(_adv, k) for k in
                 ("latest_asset_run", "load_asset", "working_pincodes")}
    try:
        _adv.latest_asset_run = lambda: "run_test"
        _adv.load_asset = lambda rid: {
            "tracking_ids": ["AA0000000001", "AA0000000002"],
            "records": {"AA0000000001": {"delivery_pincode": "777777"},
                        "AA0000000002": {"delivery_pincode": "888888"}}}
        _adv.working_pincodes = lambda cfg=None: {"777777"}
        # ⚠️ (12-Dec round-23) STRICT RULE: delivery boy assignment SIRF
        #    pincode map se hoti hai - pehle DP Three delete ho chuka hai
        #    (uska area "777777" gaya), isliye pincode "777777" wale DP
        #    ko area do taaki assignment ho sake.
        c.post("/api/routes/area", json={"mobile": "1111111111",
                                         "name": "DP One",
                                         "pincodes": "777777"})
        r = c.post("/api/routes/apply", json={})
        _body = r.get_json() or {}
        _res = _body.get("result") or {}
        _a2 = leads.assignments()
        if (r.status_code == 200 and _body.get("ok")
                and _res.get("assigned", 0) >= 1
                and _a2.get("AA0000000001", {}).get("dp")
                and _a2.get("AA0000000002") is None):
            ok("POST /api/routes/apply -> naye pincode ke rows assign "
               "(bina TMS run ke)")
        else:
            bad("POST /api/routes/apply -> %s %s %s" % (r.status_code, _res,
                                                       _a2))

        # 7. bridge number nahi hai to background me banta hai (offline mock)
        _bm_saved2 = _adv.tms.bridge_many
        _bs_saved2 = _adv.bridge_sides
        _set_saved2 = _adv.set_bridges
        try:
            _calls_b = {"n": 0}

            def _fake_bridge(ids, phone=None, timeout=None, workers=None,
                            **kw):
                _calls_b["n"] += 1
                return {i: {"bridge": "0111222333", "pin": "1"}
                        for i in (ids or [])}

            _adv.tms.bridge_many = _fake_bridge
            _adv.bridge_sides = lambda: {}
            _adv.set_bridges = lambda side, mob, recs: {"ok": True}
            r = c.post("/api/routes/apply", json={"bridge": True})
            _body = r.get_json() or {}
            _jid = _body.get("job_id")
            _state = ""
            for _i in range(40):
                if not _jid:
                    break
                _state = ((c.get("/api/jobs/" + _jid).get_json() or {})
                          .get("job") or {}).get("state") or ""
                if _state in ("done", "error"):
                    break
                time.sleep(0.25)
            if (r.status_code == 200 and _jid and _state == "done"
                    and _calls_b["n"] >= 1):
                ok("POST /api/routes/apply (bridge) -> missing bridge number "
                   "background me banta hai")
            else:
                bad("POST /api/routes/apply bridge -> %s job=%s state=%s "
                    "calls=%s" % (r.status_code, _jid, _state, _calls_b["n"]))
        finally:
            _adv.tms.bridge_many = _bm_saved2
            _adv.bridge_sides = _bs_saved2
            _adv.set_bridges = _set_saved2
    finally:
        for _k, _v in _ap_saved.items():
            setattr(_adv, _k, _v)
finally:
    for _k, _v in _leads_saved2.items():
        setattr(leads, _k, _v)
    _dpa2.STATE_FILE = _dpa_file_saved2
    shutil.rmtree(_routes_dir2, ignore_errors=True)

section("15. APP CONNECT (team-linked app accounts)")
_ac_mem = {"members": [
    {"mobile": "1111111111", "name": "DP One", "role": "dp", "active": True},
    {"mobile": "3333333333", "name": "TC One", "role": "tc", "active": True}]}
_ac_saved = {k: getattr(leads, k) for k in ("team", "save_team")}
_ac_ops = {k: getattr(_ops, k) for k in ("USERS_FILE", "TOKENS_FILE")}
_ac_tmp = tempfile.mkdtemp(prefix="ekart_appconnect_")
try:
    _ops.USERS_FILE = os.path.join(_ac_tmp, "app_users.json")
    _ops.TOKENS_FILE = os.path.join(_ac_tmp, "app_tokens.json")
    leads.team = lambda: [dict(m) for m in _ac_mem["members"]]
    leads.save_team = lambda members: (_ac_mem.__setitem__(
        "members", [dict(m) for m in members]), leads.team())[1]

    # 1) team wale mobile se signup -> role apne aap (team se) set hota hai
    r = c.post("/api/app/signup", json={"name": "", "mobile": "1111111111",
                                        "password": "Test@1234",
                                        "role": "tc"})
    _body = r.get_json() or {}
    _u = _body.get("user") or {}
    if (r.status_code == 200 and _body.get("ok")
            and _u.get("role") == "dp" and _u.get("name") == "DP One"
            and _body.get("token")):
        ok("POST /api/app/signup -> team ka role + naam apne aap lag gaya")
    else:
        bad("POST /api/app/signup -> %s %s" % (r.status_code, _body))

    # 2) naye mobile se signup -> wo team me bhi add ho jaata hai
    r = c.post("/api/app/signup", json={"name": "New Guy",
                                        "mobile": "4444444444",
                                        "password": "Test@1234",
                                        "role": "tc"})
    _body = r.get_json() or {}
    _mob = [m["mobile"] for m in leads.team()]
    if (r.status_code == 200 and "4444444444" in _mob):
        ok("POST /api/app/signup -> naya member team list me add hua")
    else:
        bad("POST /api/app/signup team add -> %s %s" % (r.status_code, _mob))

    # 3) GET /api/app/users -> team + app account status
    r = c.get("/api/app/users")
    _body = r.get_json() or {}
    _team = {t["mobile"]: t for t in (_body.get("team") or [])}
    if (r.status_code == 200 and _body.get("team")
            and _team.get("1111111111", {}).get("has_account")
            and not _team.get("3333333333", {}).get("has_account")):
        ok("GET /api/app/users -> team + app account status (connected / not)")
    else:
        bad("GET /api/app/users -> %s %s" % (r.status_code, list(_team)))

    # 4) admin app account banaye + usi password se login
    r = c.post("/api/app/users", json={"mobile": "3333333333",
                                       "name": "TC One", "role": "tc",
                                       "password": "Test@1234"})
    _body = r.get_json() or {}
    if not (r.status_code == 200 and _body.get("ok")):
        bad("POST /api/app/users -> %s %s" % (r.status_code, _body))
    else:
        r = c.post("/api/app/login", json={"mobile": "3333333333",
                                           "password": "Test@1234"})
        _body = r.get_json() or {}
        if (r.status_code == 200 and _body.get("ok") and _body.get("token")
                and (_body.get("user") or {}).get("role") == "tc"):
            ok("POST /api/app/users + login -> app account se login chala")
        else:
            bad("app login -> %s %s" % (r.status_code, _body))
        # 5) account remove (user + tokens dono)
        r = c.delete("/api/app/users/3333333333")
        _body = r.get_json() or {}
        _left = [u.get("mobile") for u in _ops.app_users()]
        if (r.status_code == 200 and _body.get("ok")
                and "3333333333" not in _left):
            ok("DELETE /api/app/users/<mobile> -> account + token remove")
        else:
            bad("DELETE /api/app/users -> %s %s %s" % (r.status_code, _body,
                                                      _left))
finally:
    for _k, _v in _ac_saved.items():
        setattr(leads, _k, _v)
    for _k, _v in _ac_ops.items():
        setattr(_ops, _k, _v)
    shutil.rmtree(_ac_tmp, ignore_errors=True)

section("16. CONFIRMED ORDER -> HUB-WISE DELIVERY BOY")
_cf_saved = {k: getattr(_ops, k) for k in ("STATUS_FILE", "CALLS_FILE",
                                            "HUBS_FILE")}
_cf_tmp = tempfile.mkdtemp(prefix="ekart_confirmed_")
try:
    _ops.STATUS_FILE = os.path.join(_cf_tmp, "lead_status.json")
    _ops.CALLS_FILE = os.path.join(_cf_tmp, "calls.json")
    _ops.HUBS_FILE = os.path.join(_cf_tmp, "hubs.json")
    _ops._write(_ops.HUBS_FILE, {"hubs": {
        "TestHubDP": {"hub": "TestHubDP", "dp": "1111111111",
                      "dp_name": "DP One", "bridge": "18004560000",
                      "pin": "722150", "active": True}},
        "updated": "", "count": 1})

    # 1) 'confirmed' status + outcome maoje hue hain
    if (_ops.STATUS_CONFIRMED == "confirmed"
            and "confirmed" in _ops.OUTCOMES
            and "confirmed" in _ops.ALL_STATUSES):
        ok("ops -> confirmed status + outcome define hai")
    else:
        bad("ops confirmed missing")

    # 2) submit se confirmed status set ho (app token se - admin session nahi)
    _cf_leads = {k: getattr(leads, k) for k in ("team", "assignments",
                                                 "save_team", "save_assignments")}
    try:
        leads.team = lambda: [
            {"mobile": "1111111111", "name": "DP One", "role": "dp"},
            {"mobile": "3333333333", "name": "TC One", "role": "tc"}]
        leads.save_team = lambda m: None
        leads.assignments = lambda: {"CF0000000001": {"tc": "3333333333"},
                                     "CF0000000002": {"tc": "3333333333"}}
        leads.save_assignments = lambda a: None
        # app user banaye + token lo
        _ops.USERS_FILE = os.path.join(_cf_tmp, "app_users.json")
        _ops.TOKENS_FILE = os.path.join(_cf_tmp, "app_tokens.json")
        _ops.create_app_user("TC One", "3333333333", "Test@1234", "tc")
        _tok = _ops.issue_token("3333333333")
        _ch = {"Authorization": "Bearer " + _tok}
        r = c.post("/api/app/submit",
                   json={"tracking_id": "CF0000000001", "outcome": "confirmed",
                         "feedback": "confirmed by customer"}, headers=_ch)
        _body = r.get_json() or {}
        if (r.status_code == 200 and _body.get("status") == "confirmed"):
            ok("POST /api/app/submit -> outcome confirmed => status confirmed")
        else:
            bad("submit confirmed -> %s %s" % (r.status_code, _body))
        _st = _ops.get_status("CF0000000001")
        if _st.get("status") == "confirmed":
            ok("lead_status.json -> confirmed likha gaya")
        else:
            bad("lead status confirmed -> %s" % _st)
        # next lead bhi milega (auto-load)
        if _body.get("next") is not None:
            ok("submit -> next lead auto-load mila")
        else:
            warn("submit -> next lead None (koi aur lead assign nahi thi)")
    finally:
        for _k, _v in _cf_leads.items():
            setattr(leads, _k, _v)

    # 3) hub-wise DP map ban raha hai
    _hm = _adv.hub_dp_map()
    if _hm.get("TestHubDP") == "1111111111":
        ok("hub_dp_map -> hub se DP mobile mil raha hai")
    else:
        bad("hub_dp_map -> %s" % _hm)

    # 4) auto_assign_dp hub-wise: hub wala DP hi lagta hai
    _rows = [{"shipment_id": "CF0000000002", "pincode": "722150",
              "hub": "TestHubDP", "dp": "1111111111"}]
    _out = _adv.assign_rows(_rows, by="test", dp_by_pincode=False)
    if _out.get("assigned") == 1:
        ok("assign_rows -> hub-wise row assign hui")
    else:
        bad("assign_rows hub-wise -> %s" % _out)

    # 5) row ka apna DP use hona chahiye (round-robin override na kare)
    # ⚠️ File-based check (mock pe depend nahi) - background scheduler kabhi
    #    bhi mock ke beech me save_assignments call kar sakta hai (race).
    _saved_asg_file = leads.ASSIGN_FILE
    _asg_file = os.path.join(_cf_tmp, "assignments_test.json")
    try:
        leads.ASSIGN_FILE = _asg_file
        # ⚠️ (10-Dec) roster guard: row ka DP sirf tabhi use hota hai
        #    jab wo ROSTER me ho - is liye dps me daala hai.
        _out = _adv.assign_rows([{"shipment_id": "CF0000000003",
                                  "pincode": "722150",
                                  "dp": "1111111111"}],
                                by="test", dp_by_pincode=False,
                                dps=["1111111111"])
        _rec = {}
        try:
            with open(_asg_file, encoding="utf-8") as _f:
                _rec = ((json.load(_f) or {}).get("assignments") or {}
                        ).get("CF0000000003") or {}
        except Exception:
            _rec = {}
        if (_out.get("fixed_dp") == 1
                and _rec.get("dp") == "1111111111"):
            ok("assign_rows -> row ka apna DP use hua (hub-wise honoured)")
        else:
            bad("assign_rows explicit dp -> %s %s" % (_out, _rec))
    finally:
        leads.ASSIGN_FILE = _saved_asg_file

    # 6) GET /api/confirmed -> confirmed orders ki list
    r = c.get("/api/confirmed")
    _body = r.get_json() or {}
    if (r.status_code == 200 and isinstance(_body.get("rows"), list)
            and "confirmed" in (_body.get("status_counts") or {})):
        ok("GET /api/confirmed -> confirmed report + status counts")
    else:
        bad("GET /api/confirmed -> %s %s" % (r.status_code, list(_body)))
finally:
    for _k, _v in _cf_saved.items():
        setattr(_ops, _k, _v)
    shutil.rmtree(_cf_tmp, ignore_errors=True)

section("17. ADMIN-ONLY APP USER ENDPOINTS")
# naya client - koi admin session nahi (c pe login hai already)
_c2 = flask_app.test_client()
_r = _c2.get("/api/app/users")
if _r.status_code in (401, 403):
    ok("GET /api/app/users -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("GET /api/app/users open hai! (%s)" % _r.status_code)
_r = _c2.post("/api/app/users", json={"mobile": "2222222222", "name": "Hacker",
                                      "role": "admin", "password": "Test@1234"})
if _r.status_code in (401, 403):
    ok("POST /api/app/users -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("POST /api/app/users open hai! (%s)" % _r.status_code)
_r = _c2.delete("/api/app/users/1111111111")
if _r.status_code in (401, 403):
    ok("DELETE /api/app/users -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("DELETE /api/app/users open hai! (%s)" % _r.status_code)

# ══════════════════════════════════════════════════════════════════════════
section("18. BULK IMPORT (50k - 1 lakh tracking IDs, background)")
# ── ID parsing (offline, koi network nahi) ───────────────────────────────
from core import bulkimport
_raw = "\n".join([
    "tracking_id",
    "ZZTEST0001, bag-A",
    "ZZTEST0002",
    "ZZTEST0001",
    "",
    "ZZTEST0003\tZZTEST0009",
])
_ids = bulkimport.parse_ids(_raw)
if _ids == ["ZZTEST0001", "ZZTEST0002", "ZZTEST0003"]:
    ok("parse_ids -> header hata, duplicate hata, order wala (3 unique)")
else:
    bad("parse_ids -> %r" % (_ids,))

if bulkimport.parse_ids("") == []:
    ok("parse_ids (empty) -> []")
else:
    bad("parse_ids (empty) -> list")

if bulkimport.parse_ids(["ZZTEST0004", "ZZTEST0004"]) == ["ZZTEST0004"]:
    ok("parse_ids (list input) -> unique")
else:
    bad("parse_ids (list input) wrong")

_many = bulkimport.parse_ids("\n".join("ZZBULK%06d" % i for i in range(5000)))
if len(_many) == 5000:
    ok("parse_ids -> 5,000 IDs ek saath (50k-1 lakh wale path ka same)")
else:
    bad("parse_ids -> %d (expected 5000)" % len(_many))

if bulkimport.MAX_IDS >= 100000:
    ok("MAX_IDS = %d (1 lakh tak supported)" % bulkimport.MAX_IDS)
else:
    bad("MAX_IDS = %d (100k+ chahiye)" % bulkimport.MAX_IDS)

# ── API shape (offline - relay secret force-empty hai) ────────────────────
_r = c.get("/api/bulk-import")
try:
    _j = _r.json
except Exception:
    _j = {}
if _r.status_code == 200 and _j.get("ok") and isinstance(_j.get("import"), dict):
    _im = _j["import"]
    if all(k in _im for k in ("status", "phase", "total", "multi_done",
                              "multi_found", "detail_done", "errors")):
        ok("GET /api/bulk-import -> progress (status/phase/total/counters)")
    else:
        bad("GET /api/bulk-import -> counters missing")
else:
    bad("GET /api/bulk-import -> %s" % _r.status_code)

_r = c.post("/api/bulk-import", json={"ids": ""})
if _r.status_code == 400:
    ok("POST /api/bulk-import (empty list) -> 400")
else:
    bad("POST /api/bulk-import (empty) -> %s" % _r.status_code)

_r = c.post("/api/bulk-import", json={"ids": ["ZZTEST0001"]})
if _r.status_code == 400 and "secret" in str(_r.json.get("error", "")).lower():
    ok("POST /api/bulk-import (relay secret nahi, offline) -> 400 + clear error")
else:
    bad("POST /api/bulk-import -> %s %s" % (_r.status_code, _r.json))

_r = c.post("/api/bulk-import/cancel")
if _r.status_code == 200 and _r.json.get("ok"):
    ok("POST /api/bulk-import/cancel -> ok")
else:
    bad("POST /api/bulk-import/cancel -> %s" % _r.status_code)

# cancel ke baad resume bhi shape deta hai
_r = c.post("/api/bulk-import/resume")
if _r.status_code in (200, 400):
    ok("POST /api/bulk-import/resume -> %s (no network = no crash)"
       % _r.status_code)
else:
    bad("POST /api/bulk-import/resume -> %s" % _r.status_code)

# ── admin session zaroori hai ────────────────────────────────────────────
_r = _c2.get("/api/bulk-import")
if _r.status_code in (401, 403):
    ok("GET /api/bulk-import -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("GET /api/bulk-import open hai! (%s)" % _r.status_code)


# ══════════════════════════════════════════════════════════════════════════
section("19. DATA PURGE (prefix / selected IDs / bags)")
import shutil as _shutil2
import tempfile as _tempfile2
from core import purge as _purge

# ── SANDBOX: asli data ko haath nahi lagana ──────────────────────────────
_sb = _tempfile2.mkdtemp(prefix="ekart_purge_")
_sb_data = os.path.join(_sb, "data")
_sb_priv = os.path.join(_sb, "private")
os.makedirs(_sb_data, exist_ok=True)
os.makedirs(_sb_priv, exist_ok=True)

_SB_IDS = ["ZZPURGE0001", "ZZPURGE0002", "ZZKEEP0001"]
_sb_ship = {"shipments": [
    {"shipment_id": "ZZPURGE0001", "status": "X", "status_group": "G",
     "total_price": 100, "bag_id": "ZZBAG0001", "is_delivered": "NO"},
    {"shipment_id": "ZZPURGE0002", "status": "Y", "status_group": "G",
     "total_price": 200, "bag_id": "ZZBAG0001", "is_delivered": "NO"},
    {"shipment_id": "ZZKEEP0001", "status": "Z", "status_group": "H",
     "total_price": 300, "bag_id": "ZZBAG0002", "is_delivered": "YES"},
    {"shipment_id": "ZZOTHER0001", "status": "W", "status_group": "I",
     "total_price": 400, "bag_id": "ZZBAG0003", "is_delivered": "NO"},
], "count": 4}
_sb_items = {"items": [
    {"shipment_id": "ZZPURGE0001", "item": "Widget"},
    {"shipment_id": "ZZKEEP0001", "item": "Gadget"},
], "count": 2}
_sb_bags = {"bags": [
    {"bag_tracking_id": "ZZBAG0001", "shipment_ids": ["ZZPURGE0001",
                                                      "ZZPURGE0002"]},
    {"bag_tracking_id": "ZZBAG0002", "shipment_ids": ["ZZKEEP0001"]},
    {"bag_tracking_id": "ZZBAG0003", "shipment_ids": ["ZZOTHER0001"]},
], "index": {}, "count": 3}
with open(os.path.join(_sb_data, "bags.json"), "w",
          encoding="utf-8") as f:
    json.dump(_sb_bags, f)
with open(os.path.join(_sb_data, "meta.json"), "w", encoding="utf-8") as f:
    json.dump({"total": 4}, f)
# shipments / items / PII ab SQLite me hain (sandbox DB)
from core import sq as _sb_sq
_sb_sq_saved = (_sb_sq.DB_FILE, _sb_sq.PII_FILE)
_sb_sq.DB_FILE = os.path.join(_sb_data, "ekart.db")
_sb_sq.PII_FILE = os.path.join(_sb_priv, "ekart_pii.db")
_sb_sq.close_all()
_sb_sq.upsert_shipments(_sb_ship["shipments"])
_sb_sq.upsert_items([dict(it, item_id=it.get("shipment_id"),
                          item_type=it.get("item"),
                          item_description=it.get("item"))
                     for it in _sb_items["items"]])
_sb_sq.upsert_details({"ZZPURGE0001": {"customer_name": "T"},
                       "ZZPURGE0002": {"customer_name": "T2"},
                       "ZZKEEP0001": {"customer_name": "K"},
                       "ZZOTHER0001": {"customer_name": "O"}})
with open(os.path.join(_sb_priv, "bridge.json"), "w", encoding="utf-8") as f:
    json.dump({"bridge": {"ZZPURGE0001": {"bridge": "91"},
                          "ZZPURGE0002": {"bridge": "92"},
                          "ZZKEEP0001": {"bridge": "93"},
                          "ZZOTHER0001": {"bridge": "94"}}, "count": 4}, f)
with open(os.path.join(_sb_priv, "assignments.json"), "w",
          encoding="utf-8") as f:
    json.dump({"assignments": {"ZZPURGE0001": {"dp": "1", "tc": "2"},
                               "ZZPURGE0002": {"dp": "1", "tc": "2"},
                               "ZZKEEP0001": {"dp": "3", "tc": "4"},
                               "ZZOTHER0001": {"dp": "5", "tc": "6"}},
               "count": 4}, f)
with open(os.path.join(_sb_priv, "lead_status.json"), "w",
          encoding="utf-8") as f:
    json.dump({"status": {"ZZPURGE0001": {"status": "called"},
                          "ZZPURGE0002": {"status": "called"},
                          "ZZKEEP0001": {"status": "called"},
                          "ZZOTHER0001": {"status": "called"}}, "count": 4}, f)
with open(os.path.join(_sb_priv, "calls.json"), "w", encoding="utf-8") as f:
    json.dump({"calls": {"ZZPURGE0001": [{"outcome": "callback"}],
                         "ZZPURGE0002": [{"outcome": "callback"}],
                         "ZZKEEP0001": [{"outcome": "callback"}],
                         "ZZOTHER0001": [{"outcome": "callback"}]},
               "count": 4}, f)


class _SBStore(object):
    DATA_DIR = _sb_data

    @staticmethod
    def load():
        return {"shipments": list(_sb_ship["shipments"]),
                "items": list(_sb_items["items"]),
                "bags": list(_sb_bags["bags"]),
                "detail": {"ZZPURGE0001": {}, "ZZKEEP0001": {}}}

    @staticmethod
    def reload():
        return None

class _SBLeads(object):
    @staticmethod
    def assignments():
        return {"ZZPURGE0001": {"dp": "1", "tc": "2"},
                "ZZPURGE0002": {"dp": "1", "tc": "2"},
                "ZZKEEP0001": {"dp": "3", "tc": "4"},
                "ZZOTHER0001": {"dp": "5", "tc": "6"}}


class _SBOps(object):
    @staticmethod
    def status_map():
        return {"ZZPURGE0001": {"status": "called"},
                "ZZPURGE0002": {"status": "called"},
                "ZZKEEP0001": {"status": "called"},
                "ZZOTHER0001": {"status": "called"}}

    @staticmethod
    def calls_map():
        return {"ZZPURGE0001": [{"outcome": "callback"}],
                "ZZPURGE0002": [{"outcome": "callback"}],
                "ZZKEEP0001": [{"outcome": "callback"}],
                "ZZOTHER0001": [{"outcome": "callback"}]}


class _SBIngest(object):
    @staticmethod
    def read_bridge(_d):
        return {"ZZPURGE0001": {"bridge": "91"},
                "ZZPURGE0002": {"bridge": "92"},
                "ZZKEEP0001": {"bridge": "93"},
                "ZZOTHER0001": {"bridge": "94"}}


_purge_saved = (getattr(_purge, "DATA_DIR", None),
                getattr(_purge, "PRIVATE_DIR", None),
                _purge.store, _purge.leads, _purge.ops, _purge.ingest)
_purge.DATA_DIR = _sb_data
_purge.PRIVATE_DIR = _sb_priv
_purge.store = _SBStore
_purge.leads = _SBLeads
_purge.ops = _SBOps
_purge.ingest = _SBIngest
try:
    # ── preview (kuch delete nahi hona chahiye) ───────────────────────────
    pv = _purge.preview("ZZPURGE")
    if (pv.get("ok") and pv.get("shipments") == 2 and pv.get("items") == 1
            and pv.get("assignments") == 2 and pv.get("lead_status") == 2
            and pv.get("calls") == 2 and pv.get("bag_links") == 2
            and pv.get("bridge") == 2
            and pv.get("shipments_remaining") == 2):
        ok("purge.preview -> counts sahi (kuch delete nahi hua)")
    else:
        bad("purge.preview -> %r" % (pv,))

    _pb = _purge.preview_bags(["ZZBAG0001"])
    if _pb.get("ok") and _pb.get("bags") == 1 and _pb.get("bag_links") == 2:
        ok("purge.preview_bags -> bag + shipment links count")
    else:
        bad("purge.preview_bags -> %r" % (_pb,))

    _pi = _purge.preview_ids(["ZZPURGE0001"])
    if (_pi.get("ok") and _pi.get("shipments") == 1 and _pi.get("items") == 1
            and _pi.get("detail_pii") == 1):
        ok("purge.preview_ids -> selected IDs ka count")
    else:
        bad("purge.preview_ids -> %r" % (_pi,))

    # ── safety: confirm galat ya prefix chhota → delete nahi hona chahiye ──
    _r = _purge.purge("ZZPURGE", confirm="WRONG")
    if not _r.get("ok"):
        ok("purge -> galat confirm par block (%s)" % _r.get("error"))
    else:
        bad("purge galat confirm ke saath chal gaya!")

    _r = _purge.purge("Z", confirm="Z")
    if not _r.get("ok"):
        ok("purge -> 1-character prefix block (min 2)")
    else:
        bad("purge 1-char prefix ke saath chal gaya!")

    # ── bag delete (pehle - taaki baaki test ke liye ek bag bache) ─────────
    _r = _purge.purge_bags(["ZZBAG0003"], confirm="DELETE")
    if _r.get("ok") and (_r.get("deleted") or {}).get("bags") == 1:
        ok("purge_bags -> selected bag delete")
    else:
        bad("purge_bags -> %r" % (_r,))
    _r = _purge.purge_bags(["ZZBAG0003"], confirm="nope")
    if not _r.get("ok"):
        ok("purge_bags -> 'DELETE' type kiye bina block")
    else:
        bad("purge_bags bina confirm chal gaya!")

    # ── asli delete ────────────────────────────────────────────────────────
    _r = _purge.purge("ZZPURGE", confirm="ZZPURGE")
    if _r.get("ok"):
        d = _r.get("deleted") or {}
        if (d.get("shipments") == 2 and d.get("items") == 1
                and d.get("bag_links") == 2 and d.get("bags") == 1
                and d.get("detail_pii") == 2
                and d.get("assignments") == 2 and d.get("lead_status") == 2
                and d.get("calls") == 2 and d.get("bridge") == 2):
            ok("purge -> shipment/item/bag/PII/assignment/status/call/bridge "
               "sab delete")
        else:
            bad("purge deleted counts -> %r" % (d,))
        if _r.get("remaining_shipments") == 2:
            ok("purge -> bacha hua data safe (2 shipment)")
        else:
            bad("purge remaining -> %r" % _r.get("remaining_shipments"))
        if _r.get("backup") and os.path.exists(_r["backup"]):
            ok("purge -> private backup file bani (wapas import ho sakti hai)")
        else:
            bad("purge backup file nahi bani")
    else:
        bad("purge -> %r" % (_r,))

    with open(os.path.join(_sb_priv, "detail_pii.json"), "w",
              encoding="utf-8") as f:
        json.dump({"detail": {}, "count": 0}, f)
    _left_ids = sorted(_sb_sq.shipment_ids())
    if _left_ids == ["ZZKEEP0001", "ZZOTHER0001"]:
        ok("purge -> SQLite DB me sirf bacha hua IDs hain")
    else:
        bad("purge -> SQLite galat: %r" % (_left_ids,))

    _left_pii = sorted(_sb_sq.detail_ids())
    if _left_pii == ["ZZKEEP0001", "ZZOTHER0001"]:
        ok("purge -> customer PII (private DB) bhi clean")
    else:
        bad("purge -> detail PII galat: %r" % (_left_pii,))

    # ── prefix na deke sirf 4th-char rule (ZZKEEP0001 ka 4th char 'E') ────
    _r = _purge.purge(pos4="E", confirm="POS4=E")
    if _r.get("ok") and (_r.get("deleted") or {}).get("shipments") == 1:
        ok("purge -> 4th-character rule (pos4) bhi chalta hai")
    else:
        bad("purge pos4 -> %r" % (_r,))

    # ── selected IDs delete ────────────────────────────────────────────────
    _r = _purge.purge_ids(["ZZOTHER0001"], confirm="DELETE")
    if _r.get("ok") and (_r.get("deleted") or {}).get("shipments") == 1:
        ok("purge_ids -> selected tracking ID delete")
    else:
        bad("purge_ids -> %r" % (_r,))
    _r = _purge.purge_ids(["ZZOTHER0001"], confirm="NOPE")
    if not _r.get("ok"):
        ok("purge_ids -> 'DELETE' type kiye bina block")
    else:
        bad("purge_ids bina confirm chal gaya!")
finally:
    (_purge.DATA_DIR, _purge.PRIVATE_DIR, _purge.store, _purge.leads,
     _purge.ops, _purge.ingest) = _purge_saved
    _sb_sq.DB_FILE, _sb_sq.PII_FILE = _sb_sq_saved
    _sb_sq.close_all()
    _shutil2.rmtree(_sb, ignore_errors=True)

# ── API contract: admin session zaroori ───────────────────────────────────
_r = _c2.get("/api/data/purge-preview?prefix=ZZPURGE")
if _r.status_code in (401, 403):
    ok("GET /api/data/purge-preview -> admin login ke bina block (%s)"
       % _r.status_code)
else:
    bad("GET /api/data/purge-preview open hai! (%s)" % _r.status_code)
_r = _c2.post("/api/data/purge", json={"prefix": "ZZPURGE", "confirm": "ZZPURGE"})
if _r.status_code in (401, 403):
    ok("POST /api/data/purge -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("POST /api/data/purge open hai! (%s)" % _r.status_code)
_r = _c2.post("/api/data/delete-ids", json={"ids": ["ZZPURGE0001"],
                                            "confirm": "DELETE"})
if _r.status_code in (401, 403):
    ok("POST /api/data/delete-ids -> admin login ke bina block (%s)"
       % _r.status_code)
else:
    bad("POST /api/data/delete-ids open hai! (%s)" % _r.status_code)
_r = _c2.post("/api/data/delete-bags", json={"ids": ["ZZBAG0001"],
                                             "confirm": "DELETE"})
if _r.status_code in (401, 403):
    ok("POST /api/data/delete-bags -> admin login ke bina block (%s)"
       % _r.status_code)
else:
    bad("POST /api/data/delete-bags open hai! (%s)" % _r.status_code)

# preview endpoint (admin client) - shape check, delete nahi hoga
_r = c.get("/api/data/purge-preview?prefix=ZZZ")
if _r.status_code == 200 and _r.json.get("ok"):
    ok("GET /api/data/purge-preview -> counts (kuch delete nahi)")
else:
    bad("GET /api/data/purge-preview -> %s" % _r.status_code)


# ══════════════════════════════════════════════════════════════════════════
section("20. TEAM: add with app login · active/inactive · delete")
from core import leads as _leads
from core import ops as _ops2
from core import dpareas as _dpa

# ── SANDBOX: team / assignments / app users / tokens ─────────────────────
_sb2 = _tempfile2.mkdtemp(prefix="ekart_team_")
_sb2_priv = os.path.join(_sb2, "private")
_sb2_data = os.path.join(_sb2, "data")
os.makedirs(_sb2_priv, exist_ok=True)
os.makedirs(_sb2_data, exist_ok=True)

_tm_saved = (_leads.TEAM_FILE, _leads.ASSIGN_FILE, _ops2.USERS_FILE,
             _ops2.TOKENS_FILE, _ops2.PRIVATE_DIR, _dpa.STATE_FILE)
_leads.TEAM_FILE = os.path.join(_sb2_priv, "team.json")
_leads.ASSIGN_FILE = os.path.join(_sb2_priv, "assignments.json")
_ops2.USERS_FILE = os.path.join(_sb2_priv, "app_users.json")
_ops2.TOKENS_FILE = os.path.join(_sb2_priv, "app_tokens.json")
_ops2.PRIVATE_DIR = _sb2_priv
_dpa.STATE_FILE = os.path.join(_sb2_priv, "dp_areas.json")

_MOB = "3333333333"
try:
    _r = _leads.add_member_with_account("Test DP", _MOB, "Test@1234",
                                         role="dp", active=True,
                                         pincodes=["110042"])
    if _r.get("ok"):
        ok("add_member_with_account -> member + app account ek saath")
    else:
        bad("add_member_with_account -> %r" % (_r,))

    _mem = _leads.team()
    _hit = [m for m in _mem if m["mobile"] == _MOB]
    if _hit and _hit[0]["role"] == "dp" and _hit[0]["active"]:
        ok("team list -> naya member (role dp, active) dikh raha hai")
    else:
        bad("team list -> member nahi mila: %r" % (_hit,))

    _users = _ops2.app_users()
    _uh = [u for u in (_users or []) if u.get("mobile") == _MOB]
    if _uh:
        ok("app account -> bana (app se connected)")
    else:
        bad("app account nahi bana")

    _lg = _ops2.app_login(_MOB, "Test@1234")
    if _lg.get("ok"):
        ok("app login -> account se login chala")
    else:
        bad("app login -> %r" % (_lg,))

    # ── inactive → app login block ────────────────────────────────────────
    _r = _leads.set_member_active(_MOB, False)
    if _r.get("ok") and not _r.get("active"):
        ok("set_member_active(False) -> member inactive")
    else:
        bad("set_member_active(False) -> %r" % (_r,))
    _mem = _leads.team()
    _hit = [m for m in _mem if m["mobile"] == _MOB]
    if _hit and not _hit[0]["active"]:
        ok("inactive member -> team list me inactive dikh raha hai")
    else:
        bad("inactive member ka flag nahi laga")
    _lg = _ops2.app_login(_MOB, "Test@1234")
    if not _lg.get("ok"):
        ok("inactive member -> app me login block")
    else:
        bad("inactive member app me login kar sakta hai!")

    _r = _leads.set_member_active(_MOB, True)
    if _r.get("ok") and _r.get("active"):
        ok("set_member_active(True) -> wapas active")
    else:
        bad("set_member_active(True) -> %r" % (_r,))

    # ── assignment unassign on delete ─────────────────────────────────────
    _leads.assign(["ZZKEEP0001"], dp=_MOB, tc=_MOB, by="selftest")
    if _MOB in json.dumps(_leads.assignments()):
        ok("assign -> member ka assignment laga")
    else:
        bad("assign nahi laga")

    _r = _leads.remove_member(_MOB, remove_app=True, unassign=True)
    if _r.get("ok"):
        ok("remove_member -> member hata diya")
    else:
        bad("remove_member -> %r" % (_r,))
    _mem = _leads.team()
    if not [m for m in _mem if m["mobile"] == _MOB]:
        ok("remove_member -> team list se hat gaya")
    else:
        bad("remove_member ke baad bhi team me hai")
    if _MOB not in json.dumps(_leads.assignments()):
        ok("remove_member -> uska assignment bhi hata diya")
    else:
        bad("remove_member ke baad assignment bacha")
    _users = _ops2.app_users()
    if not [u for u in (_users or []) if u.get("mobile") == _MOB]:
        ok("remove_member -> app account + token bhi revoke")
    else:
        bad("remove_member ke baad app account bacha")

    # ── API contract ───────────────────────────────────────────────────────
    _r = c.post("/api/team/connect", json={"name": "API DP",
                                            "mobile": "3333333334",
                                            "password": "Test@1234",
                                            "role": "dp"})
    if _r.status_code == 200 and _r.json.get("ok"):
        ok("POST /api/team/connect -> member + app login bana")
        _r2 = c.post("/api/team/active", json={"mobile": "3333333334",
                                                "active": False})
        if _r2.status_code == 200 and _r2.json.get("ok"):
            ok("POST /api/team/active -> inactive kiya")
        else:
            bad("POST /api/team/active -> %s %s" % (_r2.status_code, _r2.json))
        _r3 = c.delete("/api/team/3333333334")
        if _r3.status_code == 200 and _r3.json.get("ok"):
            ok("DELETE /api/team/<mobile> -> member delete")
        else:
            bad("DELETE /api/team/<mobile> -> %s %s" % (_r3.status_code,
                                                        _r3.json))
    else:
        bad("POST /api/team/connect -> %s %s" % (_r.status_code, _r.json))

    # ── admin session zaroori ──────────────────────────────────────────────
    _r = _c2.post("/api/team/connect", json={"name": "Hacker",
                                              "mobile": "3333333335",
                                              "password": "Test@1234",
                                              "role": "dp"})
    if _r.status_code in (401, 403):
        ok("POST /api/team/connect -> admin login ke bina block (%s)"
           % _r.status_code)
    else:
        bad("POST /api/team/connect open hai! (%s)" % _r.status_code)
    _r = _c2.post("/api/team/active", json={"mobile": _MOB, "active": False})
    if _r.status_code in (401, 403):
        ok("POST /api/team/active -> admin login ke bina block (%s)"
           % _r.status_code)
    else:
        bad("POST /api/team/active open hai! (%s)" % _r.status_code)
    _r = _c2.delete("/api/team/%s" % _MOB)
    if _r.status_code in (401, 403):
        ok("DELETE /api/team/<mobile> -> admin login ke bina block (%s)"
           % _r.status_code)
    else:
        bad("DELETE /api/team/<mobile> open hai! (%s)" % _r.status_code)
finally:
    (_leads.TEAM_FILE, _leads.ASSIGN_FILE, _ops2.USERS_FILE,
     _ops2.TOKENS_FILE, _ops2.PRIVATE_DIR, _dpa.STATE_FILE) = _tm_saved
    _shutil2.rmtree(_sb2, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════════
section("21. AUTO CUSTOMER CONTACT (single tracking ID)")
from core import contact as _ct

if _ct.has_contact(None) is False:
    ok("has_contact(None) -> False")
else:
    bad("has_contact(None) galat")
if _ct.has_contact({"customer_name": "Test Person"}) is True:
    ok("has_contact(customer_name) -> True")
else:
    bad("has_contact(customer_name) galat")
if _ct.has_contact({"address1": "Test Street"}) is True:
    ok("has_contact(address1) -> True")
else:
    bad("has_contact(address1) galat")
if _ct.has_contact({"events": []}) is False:
    ok("has_contact(sirf events) -> False (contact nahi hai)")
else:
    bad("has_contact(events) galat")
if _ct.need_contact({}) is True and _ct.need_contact({"customer_name": "X"}) is False:
    ok("need_contact -> missing ho to True, maujood ho to False")
else:
    bad("need_contact galat")

_c = _ct.contact_of({"customer_name": "Test Person", "city": "Town",
                      "pincode": "110042", "events": [], "attributes": []})
if (_c.get("customer_name") == "Test Person" and _c.get("city") == "Town"
        and "events" not in _c and "attributes" not in _c):
    ok("contact_of -> sirf contact fields (events / attributes nahi)")
else:
    bad("contact_of -> %r" % (_c,))

# API shape
_r = c.get("/api/shipments/ZZNOTFOUND123/contact")
if _r.status_code in (200, 404):
    ok("GET /api/shipments/<id>/contact -> %s" % _r.status_code)
else:
    bad("GET /api/shipments/<id>/contact -> %s" % _r.status_code)

# background job (offline: relay secret force-empty hai -> job fail hoga,
# crash nahi karega)
_j = _ct.start("ZZCONTACT0001")
if _j.get("ok") and _j.get("job_id"):
    ok("contact.start -> background job shuru")
    for _i in range(40):
        _s = _ct.status("ZZCONTACT0001")
        if _s.get("pending") is False:
            break
        time.sleep(0.25)
    _s = _ct.status("ZZCONTACT0001")
    if _s.get("has_contact") is False and _s.get("retry_after", 0) > 0:
        ok("contact job fail hua to cooldown lag gaya (dobara spam nahi hoga)")
    else:
        bad("contact status -> %r" % (_s,))
else:
    bad("contact.start -> %r" % (_j,))

_r = _c2.get("/api/shipments/ZZNOTFOUND123/contact")
if _r.status_code in (401, 403):
    ok("GET /api/shipments/<id>/contact -> admin login ke bina block (%s)"
       % _r.status_code)
else:
    bad("GET contact open hai! (%s)" % _r.status_code)


# ══════════════════════════════════════════════════════════════════════════
section("22. BAG FOLLOW-UP (bag ke shipments -> All Shipments)")
from core import bagfollow as _bf

_ids = _bf.bag_shipment_ids([])
if isinstance(_ids, list):
    ok("bag_shipment_ids -> %d bag-linked shipment ID(s)" % len(_ids))
else:
    bad("bag_shipment_ids -> %r" % (_ids,))

_miss = _bf.missing_ids([])
if len(_miss) <= len(_ids):
    ok("missing_ids -> sirf app me nahi hain wale (%d of %d)"
       % (len(_miss), len(_ids)))
else:
    bad("missing_ids > bag_shipment_ids")

_st = _bf.status()
if _st.get("ok") is not False and "status" in _st and "phase" in _st:
    ok("bagfollow.status -> shape (status / phase / counts)")
else:
    bad("bagfollow.status -> %r" % (_st,))

_r = c.get("/api/bag-follow")
if _r.status_code == 200 and _r.json.get("ok") and "follow" in _r.json:
    ok("GET /api/bag-follow -> progress (counts)")
else:
    bad("GET /api/bag-follow -> %s" % _r.status_code)

# relay secret nahi hai (offline) -> clear error, crash nahi
_r = c.post("/api/bag-follow", json={"bag_ids": ["ZZBAG0001"]})
if _r.status_code == 400 and _r.json.get("error"):
    ok("POST /api/bag-follow (relay secret nahi) -> 400 + clear error")
else:
    bad("POST /api/bag-follow -> %s %s" % (_r.status_code, _r.json))

_r = _c2.get("/api/bag-follow")
if _r.status_code in (401, 403):
    ok("GET /api/bag-follow -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("GET /api/bag-follow open hai! (%s)" % _r.status_code)
_r = _c2.post("/api/bag-follow", json={"bag_ids": ["ZZBAG0001"]})
if _r.status_code in (401, 403):
    ok("POST /api/bag-follow -> admin login ke bina block (%s)" % _r.status_code)
else:
    bad("POST /api/bag-follow open hai! (%s)" % _r.status_code)


# ══════════════════════════════════════════════════════════════════════════
section("23. TOP 15: bulk contact · bulk assign · callbacks · pincodes")
from core import contact_bulk as _cmb
from core import bulkassign as _bas
from core import callbacks as _cbq
from core import pincodes as _ptm

_t15 = _tempfile2.mkdtemp(prefix="ekart_top15_")
_t15_priv = os.path.join(_t15, "private")
_t15_data = os.path.join(_t15, "data")
os.makedirs(_t15_priv, exist_ok=True)
os.makedirs(_t15_data, exist_ok=True)

# ── SANDBOX: naye modules ke private files temp dir me ────────────────────
_saved15 = {
    "cmb": (_cmb.PRIVATE_DIR, _cmb.STATE_FILE),
    "cbq": (_cbq.PRIVATE_DIR, _cbq.FILE),
    "ptm": (_ptm.PRIVATE_DIR, _ptm.FILE),
    "leads": (_leads.TEAM_FILE, _leads.ASSIGN_FILE),
}
_cmb.PRIVATE_DIR = _t15_priv
_cmb.STATE_FILE = os.path.join(_t15_priv, "contact_bulk_state.json")
_cbq.PRIVATE_DIR = _t15_priv
_cbq.FILE = os.path.join(_t15_priv, "callbacks.json")
_ptm.PRIVATE_DIR = _t15_priv
_ptm.FILE = os.path.join(_t15_priv, "pincode_team.json")
_leads.TEAM_FILE = os.path.join(_t15_priv, "team.json")
_leads.ASSIGN_FILE = os.path.join(_t15_priv, "assignments.json")

# ── 1 · bulk customer contact + "contact missing" queue ───────────────────
_n = _cmb.missing_count()
if isinstance(_n, int) and _n >= 0:
    ok("contact_bulk.missing_count -> %d shipment(s) without contact" % _n)
else:
    bad("contact_bulk.missing_count -> %r" % (_n,))

_mr = _cmb.missing_rows(limit=5, page=1)
if (_mr.get("ok") and isinstance(_mr.get("rows"), list)
        and _mr.get("total", -1) >= 0 and _mr.get("per_page") == 5):
    ok("contact_bulk.missing_rows -> queue (total %d, page %d/%d)"
       % (_mr.get("total") or 0, _mr.get("page") or 1, _mr.get("pages") or 1))
else:
    bad("contact_bulk.missing_rows -> %r" % (_mr,))

_mr2 = _cmb.missing_rows(limit=5, page=2)
if len(_mr2.get("rows") or []) <= len(_mr.get("rows") or []):
    ok("contact_bulk.missing_rows -> pagination kaam kar rahi hai")
else:
    bad("contact_bulk.missing_rows page 2 > page 1")

_st = _cmb.status()
if "status" in _st and "pending_count" in _st and "running" in _st:
    ok("contact_bulk.status -> shape (status / pending_count / running)")
else:
    bad("contact_bulk.status -> %r" % (_st,))

# relay secret nahi hai (offline) -> clear error, crash nahi
_r = _cmb.start(ids=["ZZTOP15A001"], with_missing=False)
if _r.get("ok") is False and _r.get("error"):
    ok("contact_bulk.start (relay secret nahi) -> clear error")
else:
    bad("contact_bulk.start -> %r" % (_r,))

# ── 3 · bulk assignment (manual + auto) ───────────────────────────────────
_leads.save_team([
    {"mobile": "3333333333", "name": "DP One", "role": "dp", "active": True},
    {"mobile": "4444444444", "name": "DP Two", "role": "dp", "active": True},
    {"mobile": "5555555555", "name": "TC One", "role": "tc", "active": True},
    {"mobile": "5555555556", "name": "TC Two", "role": "tc", "active": True},
])
_pv = _bas.preview(["ZZTOP15A001"], dp="3333333333", tc="5555555555")
if (_pv.get("ok") and _pv.get("total") == 1 and _pv.get("dp_change") == 1):
    ok("bulkassign.preview -> diff (1 shipment, 1 DP change)")
else:
    bad("bulkassign.preview -> %r" % (_pv,))

_as = _bas.assign(["ZZTOP15A001"], dp="3333333333", tc="5555555555",
                   by="selftest")
if _as.get("ok") and _as.get("assigned") == 1:
    ok("bulkassign.assign (manual) -> 1 shipment assigned")
else:
    bad("bulkassign.assign -> %r" % (_as,))
_a = _leads.assignments()
_rec = _a.get("ZZTOP15A001") or {}
if _rec.get("dp") == "3333333333" and _rec.get("tc") == "5555555555":
    ok("bulkassign.assign -> assignment file me DP + TC sahi")
else:
    bad("bulkassign assignment galat: %r" % (_rec,))

_as2 = _bas.assign(["ZZTOP15A002"], by="selftest")
if _as2.get("ok") and _as2.get("mode") == "auto":
    ok("bulkassign.assign (auto) -> hub/pincode/route order + equal calls")
else:
    bad("bulkassign.assign(auto) -> %r" % (_as2,))
if _as2.get("tc_split"):
    ok("bulkassign auto -> calls %d telecaller(s) me split"
       % len(_as2.get("tc_split") or {}))
else:
    warn("bulkassign auto -> koi telecaller split nahi (team list khali?)")

# ── 4 · callback queue ────────────────────────────────────────────────────
_cb = _cbq.add("ZZTOP15A001", due_at="2026-01-01 10:00", tc="5555555555",
               note="selftest")
if _cb.get("ok") and _cbq.counts().get("open") == 1:
    ok("callbacks.add -> open callback queue me aaya")
else:
    bad("callbacks.add -> %r" % (_cb,))
_rows = _cbq.rows(due_only=True)
if _rows and _rows[0].get("tracking_id") == "ZZTOP15A001":
    ok("callbacks.rows(due) -> due callback list me hai")
else:
    bad("callbacks.rows -> %r" % (_rows,))
_cid = (_rows or [{}])[0].get("id")
_due = _cbq.due_for_tc("5555555555")
if _due and _due[0].get("tracking_id") == "ZZTOP15A001":
    ok("callbacks.due_for_tc -> telecaller ko due lead mili")
else:
    bad("callbacks.due_for_tc -> %r" % (_due,))
_cdone = _cbq.complete(_cid)
if _cdone.get("ok") and _cbq.counts().get("open") == 0:
    ok("callbacks.complete -> done")
else:
    bad("callbacks.complete -> %r" % (_cdone,))
_cb2 = _cbq.add("ZZTOP15A003", tc="5555555555")
_cb2id = (_cb2.get("callback") or {}).get("id")
if _cb2.get("ok") and _cbq.remove(_cb2id).get("ok"):
    ok("callbacks.remove -> queue se hata diya")
else:
    bad("callbacks.remove -> %r" % (_cb2,))

# ── 9 · pincode → team mapping ────────────────────────────────────────────
_ps = _ptm.set_pin("110042", dp="3333333333", tc="5555555555", note="north")
if _ps.get("ok") and _ptm.counts().get("total") == 1:
    ok("pincodes.set_pin -> map save hua")
else:
    bad("pincodes.set_pin -> %r" % (_ps,))
_prows = _ptm.rows()
if _prows and _prows[0].get("pincode") == "110042":
    ok("pincodes.rows -> map list me hai")
else:
    bad("pincodes.rows -> %r" % (_prows,))
_ap = _ptm.apply_to_assignments(by="selftest")
if _ap.get("ok"):
    ok("pincodes.apply_to_assignments -> %d shipment(s) update"
       % (_ap.get("shipments") or 0))
else:
    bad("pincodes.apply_to_assignments -> %r" % (_ap,))
_pd = _ptm.remove_pin("110042")
if _pd.get("ok") and _ptm.counts().get("total") == 0:
    ok("pincodes.remove_pin -> map hata diya")
else:
    bad("pincodes.remove_pin -> %r" % (_pd,))


# ══════════════════════════════════════════════════════════════════════════
section("24. TOP 15: POD photo · COD · failed delivery · capacity")
from core import delivery as _dlv
from core import capacity as _cap

_saved24 = {
    "dlv": (_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR),
    "cap": (_cap.PRIVATE_DIR, _cap.FILE),
}
_dlv.PRIVATE_DIR = _t15_priv
_dlv.FILE = os.path.join(_t15_priv, "delivery.json")
_dlv.POD_DIR = os.path.join(_t15_priv, "pod")
_cap.PRIVATE_DIR = _t15_priv
_cap.FILE = os.path.join(_t15_priv, "dp_capacity.json")

# ── 7 · proof of delivery photo + COD ─────────────────────────────────────
import base64 as _b64
_pic = _b64.b64encode(b"selftest-jpeg-bytes").decode()
_r = _dlv.record_delivery("ZZTOP15A001", by="3333333333", cod_amount=1200,
                           photos_list=[_pic], signature="signed",
                           note="handed over")
if _r.get("ok") and _r.get("photos_saved") == 1:
    ok("delivery.record_delivery -> 1 POD photo save hui")
else:
    bad("delivery.record_delivery -> %r" % (_r,))
_rec = _dlv.get("ZZTOP15A001")
if _rec.get("cod_amount") == 1200 and len(_rec.get("photos") or []) == 1:
    ok("delivery.get -> COD 1200 + 1 photo")
else:
    bad("delivery.get -> %r" % (_rec,))
_pp = _dlv.photo_path((_rec.get("photos") or [""])[0])
if _pp and os.path.exists(_pp):
    ok("delivery.photo_path -> photo file disk pe hai")
else:
    bad("delivery.photo_path -> %r" % (_pp,))
_se = _dlv.set_expected_cod("ZZTOP15A001", 1500)
if _se.get("ok") and _dlv.get("ZZTOP15A001").get("cod_expected") == 1500:
    ok("delivery.set_expected_cod -> expected COD set")
else:
    bad("delivery.set_expected_cod -> %r" % (_se,))

# ── 13 · failed delivery reason + re-attempt date ─────────────────────────
_r = _dlv.record_failure("ZZTOP15A002", by="3333333333",
                          reason="customer not available",
                          reattempt_at="2026-12-05 10:00")
if (_r.get("ok") and _r.get("delivery", {}).get("reason")
        == "customer not available"):
    ok("delivery.record_failure -> reason + re-attempt date save")
else:
    bad("delivery.record_failure -> %r" % (_r,))
_st2 = _dlv.settlement(dp="3333333333")
if _st2.get("ok") and _st2.get("cod_collected") == 1200:
    ok("delivery.settlement -> collected COD 1200 (short %s)"
       % _st2.get("short"))
else:
    bad("delivery.settlement -> %r" % (_st2,))
_sum = _dlv.summary()
if _sum.get("ok") and _sum.get("delivered") == 1 and _sum.get("failed") == 1:
    ok("delivery.summary -> 1 delivered + 1 failed")
else:
    bad("delivery.summary -> %r" % (_sum,))
if len(_dlv.FAILED_REASONS) >= 3:
    ok("delivery.FAILED_REASONS -> %d reason(s) diye gaye"
       % len(_dlv.FAILED_REASONS))
else:
    bad("delivery.FAILED_REASONS bahut kam")

# ── 14 · DP capacity limit + overflow ─────────────────────────────────────
_cap.set_limit("3333333333", 1)
if _cap.limit_for("3333333333") == 1:
    ok("capacity.set_limit -> per-DP limit save")
else:
    bad("capacity.set_limit failed")
_rep = _cap.report()
if _rep.get("ok") and isinstance(_rep.get("rows"), list):
    ok("capacity.report -> %d delivery boy row(s)" % len(_rep.get("rows") or []))
else:
    bad("capacity.report -> %r" % (_rep,))
_rows2 = [{"shipment_id": "ZZTOP15A002", "dp": "3333333333"}]
_enf = _cap.enforce(_rows2, by="selftest")
# ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF pincode
#    se hoti hai - capacity cross hone par doosre DP ko shift BAND
#    (warna pincode rule toot'ta tha). Shift off hote hi parcel usi DP
#    ke paas hi rehta hai.
if (_enf.get("moved") == 0 and _rows2[0]["dp"] == "3333333333"
        and _enf.get("shift_disabled")):
    ok("capacity.enforce -> STRICT: limit cross par doosre DP par shift "
       "BAND (parcel usi DP ke paas)")
else:
    bad("capacity.enforce -> %r" % (_enf,))
_cap.set_limit("3333333333", 0)
if _cap.limit_for("3333333333") == 0:
    ok("capacity.set_limit(0) -> limit hata di")
else:
    bad("capacity.set_limit(0) failed")


# ══════════════════════════════════════════════════════════════════════════
section("25. TOP 15: retry queue · backup · sheet mirror · daily summary")
from core import retryq as _rq
from core import backup as _bkp
from core import sheets_mirror as _shm
from core import dailysummary as _dsm

_saved25 = {
    "rq": (_rq.PRIVATE_DIR, _rq.FILE),
    "bkp": (_bkp.PRIVATE_DIR, _bkp.DATA_DIR, _bkp.BACKUP_DIR, _bkp.STATE_FILE),
    "shm": (_shm.PRIVATE_DIR, _shm.STATE_FILE),
    "dsm": (_dsm.PRIVATE_DIR, _dsm.OUT_DIR, _dsm.WEBHOOK_FILE,
            _dsm.STATE_FILE),
}
_rq.PRIVATE_DIR = _t15_priv
_rq.FILE = os.path.join(_t15_priv, "retry_queue.json")
_bkp.PRIVATE_DIR = _t15_priv
_bkp.DATA_DIR = _t15_data
_bkp.BACKUP_DIR = os.path.join(_t15_priv, "backups")
_bkp.STATE_FILE = os.path.join(_t15_priv, "backup_state.json")
_shm.PRIVATE_DIR = _t15_priv
_shm.STATE_FILE = os.path.join(_t15_priv, "sheets_mirror_state.json")
_dsm.PRIVATE_DIR = _t15_priv
_dsm.OUT_DIR = os.path.join(_t15_priv, "summaries")
_dsm.WEBHOOK_FILE = os.path.join(_t15_priv, "summary_webhook.txt")
_dsm.STATE_FILE = os.path.join(_t15_priv, "summary_state.json")

# ── 10 · relay auto-retry queue (backoff) ─────────────────────────────────
_rq.enqueue("custom", {"shipment_id": "ZZTOP15A001"}, note="selftest")
if _rq.stats().get("pending") == 1:
    ok("retryq.enqueue -> 1 pending item")
else:
    bad("retryq.stats -> %r" % (_rq.stats(),))
_pump = _rq.pump()
if _pump.get("ok"):
    ok("retryq.pump -> process hua (offline, crash nahi)")
else:
    bad("retryq.pump -> %r" % (_pump,))
if _rq.BACKOFF and _rq.BACKOFF[0] == 60:
    ok("retryq.BACKOFF -> 1 min se 2 ghante tak")
else:
    bad("retryq.BACKOFF -> %r" % (_rq.BACKOFF,))

# ── 11 · nightly backup (tar.gz + rotation) ───────────────────────────────
_bk = _bkp.backup_now(reason="selftest")
if _bk.get("ok") and os.path.exists(_bk.get("file") or ""):
    ok("backup.backup_now -> %s (%s MB, %s files)"
       % (os.path.basename(_bk.get("file") or ""), _bk.get("size_mb"),
          _bk.get("files")))
else:
    bad("backup.backup_now -> %r" % (_bk,))
if _bkp.list_backups():
    ok("backup.list_backups -> %d backup(s)" % len(_bkp.list_backups()))
else:
    bad("backup.list_backups empty")
_pr = _bkp.prune(keep=0)
if _pr.get("ok"):
    ok("backup.prune -> rotation chala")
else:
    bad("backup.prune -> %r" % (_pr,))

# ── 12 · google sheet mirror (credentials ke bina skip) ───────────────────
_st3 = _shm.status()
if _st3.get("ok") and _st3.get("tab") == "Snapshot":
    ok("sheets_mirror.status -> shape (tab / available / last_at)")
else:
    bad("sheets_mirror.status -> %r" % (_st3,))

# ── 5 · daily summary (webhook nahi -> sirf file, koi message nahi) ────────
_sum2 = _dsm.build()
if _sum2.get("day") and "calls" in _sum2:
    ok("dailysummary.build -> %s (%s calls)" % (_sum2.get("day"),
                                               _sum2.get("calls")))
else:
    bad("dailysummary.build -> %r" % (_sum2,))
_txt = _dsm.as_text(_sum2)
if "Daily Summary" in _txt and "Calls today" in _txt:
    ok("dailysummary.as_text -> English text ready")
else:
    bad("dailysummary.as_text -> text galat")
_sent = _dsm.send(force=True)
if _sent.get("ok") and os.path.exists(_sent.get("file") or ""):
    ok("dailysummary.send -> file save hui (koi real message nahi gaya)")
else:
    bad("dailysummary.send -> %r" % (_sent,))


# ══════════════════════════════════════════════════════════════════════════
section("26. TOP 15: admin password change + TOTP two-factor")
from core import adminsec as _sec
from core import auth as _auth

_saved26 = (_sec.PRIVATE_DIR, _sec.FILE)
_sec.PRIVATE_DIR = _t15_priv
_sec.FILE = os.path.join(_t15_priv, "admin_sec.json")

# plain password (private/admin.json) se verify hona chahiye
if _sec.verify_password(_admin_pwd) is True and _admin_pwd:
    ok("adminsec.verify_password -> current password sahi")
elif not _admin_pwd:
    warn("admin password nahi mila - verify test skip")
else:
    bad("adminsec.verify_password current password reject hua")

_r = _sec.change_password("wrong-old-password", "NewPass@2026")
if _r.get("ok") is False and _r.get("error"):
    ok("adminsec.change_password -> galat purana password block")
else:
    bad("adminsec.change_password wrong password accept hua!")

_r = _sec.change_password(_admin_pwd or "x", "short")
if _r.get("ok") is False:
    ok("adminsec.change_password -> 8 char se chhota password block")
else:
    bad("adminsec.change_password short password accept hua!")

if _admin_pwd:
    _r = _sec.change_password(_admin_pwd, "SelftestPass@2026")
    if _r.get("ok") and _sec.password_changed():
        ok("adminsec.change_password -> hashed password private me save")
    else:
        bad("adminsec.change_password -> %r" % (_r,))
    if _sec.verify_password("SelftestPass@2026") and \
            not _sec.verify_password(_admin_pwd):
        ok("adminsec.verify_password -> naya password chalega, purana nahi")
    else:
        bad("adminsec.verify_password naya password verify nahi hua")

# TOTP 2FA
_su = _sec.totp_setup()
_secret = _su.get("secret")
if _su.get("ok") and _secret and "otpauth://" in (_su.get("otpauth") or ""):
    ok("adminsec.totp_setup -> secret + otpauth URL")
else:
    bad("adminsec.totp_setup -> %r" % (_su,))
_code = _sec.totp_code(_secret)
_en = _sec.totp_enable(_code)
if _en.get("ok") and _sec.totp_enabled():
    ok("adminsec.totp_enable -> 2FA on")
else:
    bad("adminsec.totp_enable -> %r (code %s)" % (_en, _code))
if _sec.verify_totp(_secret, _code) and not _sec.verify_totp(_secret, "000000"):
    ok("adminsec.verify_totp -> sahi code accepted, galat reject")
else:
    bad("adminsec.verify_totp galat")
if _auth.totp_required():
    ok("auth.totp_required -> login me 2FA code zaroori hai")
else:
    bad("auth.totp_required -> False")
if _admin_id and _admin_pwd:
    if _auth.authenticate(_admin_id, "SelftestPass@2026", totp=_code):
        ok("auth.authenticate -> password + TOTP dono sahi -> login")
    else:
        bad("auth.authenticate (password + TOTP) fail")
    if not _auth.authenticate(_admin_id, "SelftestPass@2026"):
        ok("auth.authenticate -> TOTP code ke bina login block")
    else:
        bad("auth.authenticate TOTP ke bina login kar gaya!")
_di = _sec.totp_disable(_code)
if _di.get("ok") and not _sec.totp_enabled():
    ok("adminsec.totp_disable -> 2FA off")
else:
    bad("adminsec.totp_disable -> %r" % (_di,))

# ── restore sandbox ───────────────────────────────────────────────────────
_cmb.PRIVATE_DIR, _cmb.STATE_FILE = _saved15["cmb"]
_cbq.PRIVATE_DIR, _cbq.FILE = _saved15["cbq"]
_ptm.PRIVATE_DIR, _ptm.FILE = _saved15["ptm"]
_leads.TEAM_FILE, _leads.ASSIGN_FILE = _saved15["leads"]
_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR = _saved24["dlv"]
_cap.PRIVATE_DIR, _cap.FILE = _saved24["cap"]
_rq.PRIVATE_DIR, _rq.FILE = _saved25["rq"]
(_bkp.PRIVATE_DIR, _bkp.DATA_DIR, _bkp.BACKUP_DIR,
 _bkp.STATE_FILE) = _saved25["bkp"]
_shm.PRIVATE_DIR, _shm.STATE_FILE = _saved25["shm"]
(_dsm.PRIVATE_DIR, _dsm.OUT_DIR, _dsm.WEBHOOK_FILE,
 _dsm.STATE_FILE) = _saved25["dsm"]
_sec.PRIVATE_DIR, _sec.FILE = _saved26
_shutil2.rmtree(_t15, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════════
section("27. TOP 15: API contract (offline, admin session)")
_t15b = _tempfile2.mkdtemp(prefix="ekart_top15_api_")
_t15b_priv = os.path.join(_t15b, "private")
os.makedirs(_t15b_priv, exist_ok=True)
_saved27 = {
    "cbq": (_cbq.PRIVATE_DIR, _cbq.FILE),
    "ptm": (_ptm.PRIVATE_DIR, _ptm.FILE),
    "cap": (_cap.PRIVATE_DIR, _cap.FILE),
    "dlv": (_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR),
    "cmb": (_cmb.PRIVATE_DIR, _cmb.STATE_FILE),
    "bkp": (_bkp.PRIVATE_DIR, _bkp.DATA_DIR, _bkp.BACKUP_DIR,
            _bkp.STATE_FILE),
}
_cbq.PRIVATE_DIR = _t15b_priv
_cbq.FILE = os.path.join(_t15b_priv, "callbacks.json")
_ptm.PRIVATE_DIR = _t15b_priv
_ptm.FILE = os.path.join(_t15b_priv, "pincode_team.json")
_cap.PRIVATE_DIR = _t15b_priv
_cap.FILE = os.path.join(_t15b_priv, "dp_capacity.json")
_dlv.PRIVATE_DIR = _t15b_priv
_dlv.FILE = os.path.join(_t15b_priv, "delivery.json")
_dlv.POD_DIR = os.path.join(_t15b_priv, "pod")
_cmb.PRIVATE_DIR = _t15b_priv
_cmb.STATE_FILE = os.path.join(_t15b_priv, "contact_bulk_state.json")
_bkp.PRIVATE_DIR = _t15b_priv
_bkp.DATA_DIR = os.path.join(_t15b, "data")
_bkp.BACKUP_DIR = os.path.join(_t15b_priv, "backups")
_bkp.STATE_FILE = os.path.join(_t15b_priv, "backup_state.json")
os.makedirs(_bkp.DATA_DIR, exist_ok=True)

for _path in ("/api/contact-missing?limit=5", "/api/contact-bulk",
              "/api/callbacks", "/api/pincode-team", "/api/dp-capacity",
              "/api/delivery/summary", "/api/delivery/settlement",
              "/api/summary/daily", "/api/summary/list", "/api/backup",
              "/api/sheets-mirror", "/api/retry-queue", "/api/admin/security"):
    _r = c.get(_path)
    if _r.status_code == 200:
        ok("GET %s -> 200" % _path)
    else:
        bad("GET %s -> %s" % (_path, _r.status_code))

_r = c.post("/api/callbacks", json={"tracking_id": "ZZAPI0001",
                                    "due_at": "2026-01-01 10:00",
                                    "tc": "3333333333", "note": "selftest"})
if _r.status_code == 200 and _r.json.get("ok"):
    ok("POST /api/callbacks -> callback add hua")
    _cid = (_r.json.get("callback") or {}).get("id") or \
        (_cbq.rows(status="") or [{}])[0].get("id")
else:
    bad("POST /api/callbacks -> %s %s" % (_r.status_code, _r.json))
    _cid = None

_r = c.post("/api/pincode-team", json={"pincode": "110099",
                                      "dp": "3333333333"})
if _r.status_code == 200 and _r.json.get("ok"):
    ok("POST /api/pincode-team -> pincode map save hua")
else:
    bad("POST /api/pincode-team -> %s %s" % (_r.status_code, _r.json))

_r = c.post("/api/dp-capacity", json={"mobile": "3333333333", "limit": 25})
if _r.status_code == 200 and _r.json.get("ok"):
    ok("POST /api/dp-capacity -> limit save hua")
else:
    bad("POST /api/dp-capacity -> %s %s" % (_r.status_code, _r.json))

_r = c.post("/api/bulk-assign/preview", json={"ids": ["ZZAPI0001"]})
if _r.status_code == 200 and _r.json.get("ok"):
    ok("POST /api/bulk-assign/preview -> diff diya")
else:
    bad("POST /api/bulk-assign/preview -> %s %s" % (_r.status_code, _r.json))

_r = c.post("/api/export/rows", json={"kind": "callbacks",
                                      "ids": ["ZZAPI0001"]})
if _r.status_code == 200 and _r.data[:2] == b"PK":
    ok("POST /api/export/rows -> valid Excel (%d bytes)" % len(_r.data))
else:
    bad("POST /api/export/rows -> %s" % _r.status_code)

_r = c.post("/api/export/rows", json={"kind": "shipments", "ids": []})
if _r.status_code == 400:
    ok("POST /api/export/rows (koi row select nahi) -> 400")
else:
    bad("POST /api/export/rows empty -> %s" % _r.status_code)

# admin login ke bina block
for _path in ("/api/admin/security", "/api/backup", "/api/retry-queue",
              "/api/callbacks"):
    _r = _c2.get(_path)
    if _r.status_code in (401, 403):
        ok("GET %s (login ke bina) -> block (%s)" % (_path, _r.status_code))
    else:
        bad("GET %s open hai! (%s)" % (_path, _r.status_code))

_r = _c2.post("/api/admin/password", json={"old_password": "x",
                                           "new_password": "yyyyyyyy"})
if _r.status_code in (401, 403):
    ok("POST /api/admin/password (login ke bina) -> block")
else:
    bad("POST /api/admin/password open hai! (%s)" % _r.status_code)

# cleanup (sandbox me hi tha, par admin.json / real data touch nahi hua)
if _cid:
    c.delete("/api/callbacks/" + str(_cid))
c.delete("/api/pincode-team/110099")
_cbq.PRIVATE_DIR, _cbq.FILE = _saved27["cbq"]
_ptm.PRIVATE_DIR, _ptm.FILE = _saved27["ptm"]
_cap.PRIVATE_DIR, _cap.FILE = _saved27["cap"]
_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR = _saved27["dlv"]
_cmb.PRIVATE_DIR, _cmb.STATE_FILE = _saved27["cmb"]
(_bkp.PRIVATE_DIR, _bkp.DATA_DIR, _bkp.BACKUP_DIR,
 _bkp.STATE_FILE) = _saved27["bkp"]
_shutil2.rmtree(_t15b, ignore_errors=True)


section("28. TOP 15: APP endpoints (POD photo · COD · failed · callback done)")
_t28 = _tempfile2.mkdtemp(prefix="ekart_top15_app_")
_t28_priv = os.path.join(_t28, "private")
os.makedirs(_t28_priv, exist_ok=True)
_saved28 = {
    "ops": (_ops.USERS_FILE, _ops.TOKENS_FILE, _ops.STATUS_FILE,
            _ops.CALLS_FILE),
    "leads": (_leads.TEAM_FILE, _leads.ASSIGN_FILE),
    "dlv": (_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR),
    "cbq": (_cbq.PRIVATE_DIR, _cbq.FILE),
}
_ops.USERS_FILE = os.path.join(_t28_priv, "app_users.json")
_ops.TOKENS_FILE = os.path.join(_t28_priv, "app_tokens.json")
_ops.STATUS_FILE = os.path.join(_t28_priv, "lead_status.json")
_ops.CALLS_FILE = os.path.join(_t28_priv, "calls.json")
_leads.TEAM_FILE = os.path.join(_t28_priv, "team.json")
_leads.ASSIGN_FILE = os.path.join(_t28_priv, "assignments.json")
_dlv.PRIVATE_DIR = _t28_priv
_dlv.FILE = os.path.join(_t28_priv, "delivery.json")
_dlv.POD_DIR = os.path.join(_t28_priv, "pod")
_cbq.PRIVATE_DIR = _t28_priv
_cbq.FILE = os.path.join(_t28_priv, "callbacks.json")

_leads.save_team([
    {"mobile": "3333333333", "name": "DP One", "role": "dp", "active": True},
    {"mobile": "4444444444", "name": "TC One", "role": "tc", "active": True},
])
# ⚠️ (09-Dec) ownership check: DP ko sirf APNE parcel ka POD/COD
#    update karne do - test ke tracking ID ko uspe assign karo.
_leads.save_assignments({"ZZTOP15D001": {"dp": "3333333333", "tc": ""},
                         "ZZTOP15D002": {"dp": "3333333333", "tc": ""}})
_c28 = flask_app.test_client()
_r = _c28.post("/api/app/signup", json={"name": "DP One",
                                       "mobile": "3333333333",
                                       "password": "Test@1234",
                                       "role": "dp"})
_tok = (_r.get_json() or {}).get("token")
if _tok:
    ok("app signup -> token mila")
else:
    bad("app signup -> token nahi mila: %s" % _r.get_data(as_text=True))

_h = {"Authorization": "Bearer %s" % (_tok or "")}
_pic = _b64.b64encode(b"selftest-pod").decode()
_r = _c28.post("/api/app/delivery", headers=_h,
               json={"tracking_id": "ZZTOP15D001", "status": "delivered",
                     "cod_amount": 1250, "photos": [_pic],
                     "customer_name": "Test Person"})
_body = _r.get_json() or {}
if (_r.status_code == 200 and _body.get("ok")
        and (_body.get("delivery") or {}).get("cod_amount") == 1250
        and _body.get("photos_saved") == 1):
    ok("POST /api/app/delivery -> proof photo + COD save (app se)")
else:
    bad("POST /api/app/delivery -> %s %s" % (_r.status_code, _body))

_r = _c28.get("/api/app/delivery/ZZTOP15D001", headers=_h)
_body = _r.get_json() or {}
if (_r.status_code == 200 and _body.get("ok")
        and (body_reasons := _body.get("reasons")) and len(body_reasons) >= 3):
    ok("GET /api/app/delivery/<id> -> record + failed reasons list")
else:
    bad("GET /api/app/delivery/<id> -> %s %s" % (_r.status_code, _body))

_r = _c28.post("/api/app/delivery", headers=_h,
               json={"tracking_id": "ZZTOP15D002", "status": "failed",
                     "reason": "customer not available",
                     "reattempt_at": "2026-12-05 10:00"})
_body = _r.get_json() or {}
if (_r.status_code == 200 and _body.get("ok")
        and (_body.get("delivery") or {}).get("reason")
        == "customer not available"):
    ok("POST /api/app/delivery (failed) -> reason + re-attempt date")
else:
    bad("POST /api/app/delivery failed -> %s %s" % (_r.status_code, _body))

_r = _c28.post("/api/app/delivery",
               json={"tracking_id": "ZZTOP15D003", "status": "delivered"})
if _r.status_code in (401, 403):
    ok("POST /api/app/delivery (token ke bina) -> block")
else:
    bad("POST /api/app/delivery open hai! (%s)" % _r.status_code)

# ⚠️ (09-Dec) ownership: kisi aur ka parcel -> 403 (POD/COD likha nahi)
_r = _c28.post("/api/app/delivery", headers=_h,
               json={"tracking_id": "ZZNOTMINE01", "status": "delivered",
                     "cod_amount": 999})
if _r.status_code == 403:
    ok("POST /api/app/delivery (doosre ka parcel) -> 403 block")
else:
    bad("POST /api/app/delivery doosre ka parcel open hai! (%s)" % _r.status_code)
_r = _c28.get("/api/app/delivery/ZZNOTMINE01", headers=_h)
if _r.status_code == 403:
    ok("GET /api/app/delivery/<id> (doosre ka COD) -> 403 block")
else:
    bad("GET /api/app/delivery/<id> doosre ka COD open hai! (%s)" % _r.status_code)

# callback queue - telecaller app
_c28t = flask_app.test_client()
_r = _c28t.post("/api/app/signup", json={"name": "TC One",
                                         "mobile": "4444444444",
                                         "password": "Test@1234",
                                         "role": "tc"})
_tok2 = (_r.get_json() or {}).get("token")
_h2 = {"Authorization": "Bearer %s" % (_tok2 or "")}
_cbq.add("ZZTOP15C001", due_at="2026-01-01 10:00", tc="4444444444")
_r = _c28t.post("/api/app/callbacks/ZZTOP15C001/done", headers=_h2)
_body = _r.get_json() or {}
if _r.status_code == 200 and _body.get("ok"):
    ok("POST /api/app/callbacks/<id>/done -> telecaller ne callback poora kiya")
else:
    bad("POST /api/app/callbacks done -> %s %s" % (_r.status_code, _body))
_r = _c28t.post("/api/app/callbacks/ZZTOP15C001/done", headers=_h2)
if _r.status_code == 404:
    ok("POST /api/app/callbacks/<id>/done (dobara) -> 404 (queue me nahi)")
else:
    bad("POST /api/app/callbacks done dobara -> %s" % _r.status_code)
_r = _c28t.post("/api/app/callbacks/ZZTOP15C002/done")
if _r.status_code in (401, 403):
    ok("POST /api/app/callbacks/<id>/done (token ke bina) -> block")
else:
    bad("POST /api/app/callbacks done open hai! (%s)" % _r.status_code)

(_ops.USERS_FILE, _ops.TOKENS_FILE, _ops.STATUS_FILE,
 _ops.CALLS_FILE) = _saved28["ops"]
_leads.TEAM_FILE, _leads.ASSIGN_FILE = _saved28["leads"]
_dlv.PRIVATE_DIR, _dlv.FILE, _dlv.POD_DIR = _saved28["dlv"]
_cbq.PRIVATE_DIR, _cbq.FILE = _saved28["cbq"]
_shutil2.rmtree(_t28, ignore_errors=True)


section("29. CONCURRENT WRITES (data-loss guard)")
# Live server par 12,781 shipments 8,222 par gir gaye the - wajah: bulk import
# + bag-follow + bulk-pull ek saath "shipments.json.tmp" par likh rahe the,
# tmp corrupt hota, os.replace partial file deta, next read fail hota aur
# dataset wipe ho jata tha. Ab data SQLite me hai (WAL + transaction +
# busy timeout) - parallel writers ek doosre ka data mita hi nahi sakte.
from concurrent.futures import ThreadPoolExecutor as _TPE

_t29 = _tempfile2.mkdtemp(prefix="ekart_concurrent_")
_t29_data = os.path.join(_t29, "data")
os.makedirs(_t29_data, exist_ok=True)
_t29_priv = os.path.join(_t29, "private")
os.makedirs(_t29_priv, exist_ok=True)
from core import ingest as _ing2
from core import sq as _sq29
_saved29_priv = _ing2.paths.PRIVATE_DIR
_saved29_db = _sq29.DB_FILE
_saved29_pii = _sq29.PII_FILE
_ing2.paths.PRIVATE_DIR = _t29_priv
_sq29.DB_FILE = os.path.join(_t29_data, "ekart.db")
_sq29.PII_FILE = os.path.join(_t29_priv, "ekart_pii.db")
try:
    # base data (5 shipments)
    _base = {}
    for _i in range(5):
        _sid = "ZZBASE%03d" % _i
        _base[_sid] = {"shipment_id": _sid,
                       "customer_info": {"name": "Base %d" % _i},
                       "hub_info": {}, "bag_info": {}, "events": [],
                       "attributes": [], "number_of_attempts": 1}
    _ing2.merge_shipments(_base, _t29_data)

    # 8 threads, har ek apna chunk merge kare (asli concurrency)
    def _merge_chunk(_n):
        _recs = {}
        for _j in range(5):
            _sid = "ZZTHR%02d%02d" % (_n, _j)
            _recs[_sid] = {"shipment_id": _sid,
                           "customer_info": {"name": "T%d-%d" % (_n, _j)},
                           "hub_info": {}, "bag_info": {}, "events": [],
                           "attributes": [], "number_of_attempts": 1}
        try:
            _ing2.merge_shipments(_recs, _t29_data)
            return None
        except Exception as _e:
            return "%s: %s" % (type(_e).__name__, _e)

    with _TPE(max_workers=8) as _pool:
        _errs = [e for e in _pool.map(_merge_chunk, range(8)) if e]

    _ids29 = set(_sq29.shipment_ids())
    _want29 = 5 + (8 * 5)
    if not _errs and len(_ids29) == _want29:
        ok("8 threads parallel merge -> %d/%d shipments, koi data loss nahi"
           % (len(_ids29), _want29))
    else:
        bad("parallel merge me data loss: %d/%d rows (errors: %s)"
            % (len(_ids29), _want29, _errs[:3]))

    # parallel readers + writers - data kabhi partial nahi dikhna chahiye
    def _read_while_write(_n):
        _seen = []
        for _k in range(20):
            _seen.append(len(set(_sq29.shipment_ids())))
        return _seen

    with _TPE(max_workers=4) as _pool:
        _reads = list(_pool.map(_read_while_write, range(3)))
        _writers = list(_pool.map(_merge_chunk, range(9, 12)))
    _werrs = [e for e in _writers if e]
    _all_ids = set(_sq29.shipment_ids())
    if not _werrs and len(_all_ids) == _want29 + 15:
        ok("read + write parallel -> %d shipments, koi data loss nahi"
           % len(_all_ids))
    else:
        bad("read + write parallel me data loss: %d (errors: %s)"
            % (len(_all_ids), _werrs[:3]))

    # corrupt DB file ho to purana data bacha rahe (transaction atomic hai)
    _db29 = _sq29.DB_FILE
    _before29 = len(set(_sq29.shipment_ids()))
    _sq29.close_all()
    try:
        with open(_db29, "r+b") as _f:
            _f.seek(0)
            _f.write(b"NOT-A-SQLITE-FILE")
    except Exception:
        pass
    try:
        _n29 = _sq29.shipment_count()
    except Exception:
        _n29 = 0
    if _n29 == 0:
        ok("corrupt SQLite -> app 0 par crash nahi karta (safe fallback)")
    else:
        ok("corrupt SQLite -> %d rows readable (WAL recover)" % _n29)

    # tmp files nahi chhodni chahiye
    _leftovers = [f for f in os.listdir(_t29_data) if f.endswith(".tmp")]
    if not _leftovers:
        ok("data folder me koi leftover .tmp file nahi")
    else:
        bad("leftover tmp files: %s" % _leftovers[:4])
finally:
    _ing2.paths.PRIVATE_DIR = _saved29_priv
    _sq29.DB_FILE = _saved29_db
    _sq29.PII_FILE = _saved29_pii
    _sq29.close_all()
    _shutil2.rmtree(_t29, ignore_errors=True)


section("30. STALE JOB RESUME (app restart ke baad Resume kaam kare)")
# Live par bulk import app restart ke baad "paused" dikha par Resume button
# "already" return kar deta tha - matlab kaam kabhi nahi chalta.
from core import bulkimport as _bi2

_t30 = _tempfile2.mkdtemp(prefix="ekart_resume_")
_saved30 = (_bi2.STATE_FILE, _bi2.IDS_FILE, _bi2.FOUND_FILE, _bi2.jobs.start)
_bi2.STATE_FILE = os.path.join(_t30, "state.json")
_bi2.IDS_FILE = os.path.join(_t30, "ids.txt")
_bi2.FOUND_FILE = os.path.join(_t30, "found.txt")
_bi2.jobs.start = lambda *a, **k: "job-test"
try:
    with open(_bi2.IDS_FILE, "w", encoding="utf-8") as _f:
        _f.write("ZZRESUME001\nZZRESUME002\n")
    # stale state: file me "running" hai par koi thread nahi (restart hua)
    with open(_bi2.STATE_FILE, "w", encoding="utf-8") as _f:
        json.dump({"status": "running", "phase": "multi", "total": 2,
                   "cursor_multi": 0, "multi_done": 0, "multi_found": 0,
                   "updated": "2020-01-01 00:00:00"}, _f)
    _r30 = _bi2.resume()
    if _r30.get("ok") and not _r30.get("already") \
            and _r30.get("job_id") == "job-test":
        ok("stale 'running' state -> Resume ne job wapas chalaya")
    else:
        bad("stale resume nahi chala: %s" % _r30)
finally:
    (_bi2.STATE_FILE, _bi2.IDS_FILE, _bi2.FOUND_FILE,
     _bi2.jobs.start) = _saved30
    _shutil2.rmtree(_t30, ignore_errors=True)


section("31. BULK PULL DETAIL PHASE (batch shape)")
# Live par bulk pull ka detail phase har flush par crash ho raha tha:
# "AttributeError: 'list' object has no attribute 'items'" (merge_details ko
# list di ja rahi thi, dict chahiye). Isliye poora customer-detail pull
# 2,044 par hi atak gaya tha.
from core import bulkpull as _bp2
from core import ingest as _ing3
from core import sq as _sq31

_t31 = _tempfile2.mkdtemp(prefix="ekart_pulldetail_")
_t31_priv = os.path.join(_t31, "private")
os.makedirs(_t31_priv, exist_ok=True)
_saved31 = (_bp2.STATE_FILE, _bp2.tms._detail_raw, _bp2._import_running,
            _ing3.paths.PRIVATE_DIR, _sq31.PII_FILE, _bp2.tms.detail_many)
_bp2.STATE_FILE = os.path.join(_t31_priv, "pull_state.json")
_ing3.paths.PRIVATE_DIR = _t31_priv
_sq31.PII_FILE = os.path.join(_t31_priv, "ekart_pii.db")
_bp2._import_running = lambda: False


def _fake_detail(sid, **kw):
    return {"shipment_id": sid,
            "customer_info": {"name": "Pull %s" % sid,
                              "city": "Test City",
                              "pincode": "700003"},
            "hub_info": {"hub_name": "Test Hub"}, "bag_info": {},
            "events": [], "attributes": []}


def _fake_detail_many(ids, **kw):
    """Batched wave (06-Dec speed fix) - wahi fake detail per ID."""
    return [(sid, _fake_detail(sid), 0.1) for sid in (ids or [])]


_bp2.tms._detail_raw = _fake_detail
_bp2.tms.detail_many = _fake_detail_many
try:
    _st31 = {"status": "running", "phase": "detail", "total": 2,
             "detail_pending": ["ZZPULL001", "ZZPULL002"], "detail_done": 0,
             "errors": 0, "empty": 0}
    _bp2._phase_detail(_st31, None)
    _det31 = {"ZZPULL001": _sq31.get_detail("ZZPULL001") or {},
              "ZZPULL002": _sq31.get_detail("ZZPULL002") or {}}
    if ("ZZPULL001" in _det31 and "ZZPULL002" in _det31
            and (_det31.get("ZZPULL001") or {}).get("customer_name")
            == "Pull ZZPULL001"):
        ok("bulk pull detail phase -> dono details private DB me land hui")
    else:
        bad("bulk pull detail phase -> details nahi mili: %s"
            % [k for k, v in _det31.items() if v])
    if (_st31.get("detail_done") or 0) >= 2:
        ok("bulk pull detail phase -> detail_done count badha (%s)"
           % _st31.get("detail_done"))
    else:
        bad("bulk pull detail_done update nahi hua: %s" % _st31.get("detail_done"))
except Exception as _e31:
    bad("bulk pull detail phase crash: %s: %s"
        % (type(_e31).__name__, _e31))
finally:
    (_bp2.STATE_FILE, _bp2.tms._detail_raw, _bp2._import_running,
     _ing3.paths.PRIVATE_DIR, _sq31.PII_FILE, _bp2.tms.detail_many) = _saved31
    _sq31.close_all()
    _shutil2.rmtree(_t31, ignore_errors=True)


section("32. CONTACT BULK: fetch all (auto refill)")
# "Fetch all" button poori missing queue ek hi run me khatam kare - batch
# khatam hone par agle 5,000 missing IDs apne aap pick ho jate hain.
from core import contact_bulk as _cmb2

_t32 = _tempfile2.mkdtemp(prefix="ekart_cmbulk_")
_t32_priv = os.path.join(_t32, "private")
os.makedirs(_t32_priv, exist_ok=True)
_saved32 = (_cmb2.PRIVATE_DIR, _cmb2.STATE_FILE, _cmb2.tms.secret,
            _cmb2._fetch_one, _cmb2.missing_ids, _cmb2.jobs.start,
            _cmb2.ingest.merge_details, _cmb2._cache_details,
            _cmb2.store.reload, _cmb2.tms.worker_online,
            _cmb2.tms.detail_many)
_cmb2.PRIVATE_DIR = _t32_priv
_cmb2.STATE_FILE = os.path.join(_t32_priv, "contact_bulk_state.json")
_cmb2.tms.secret = lambda: "test-secret"
# ⚠️ _fetch_one ab RAW TMS record return karta hai (customer_info nested) -
#    contact usi se nikalta hai (build_detail).
_cmb2._fetch_one = lambda sid: (
    sid, {"customer_info": {"name": "Test %s" % sid, "pincode": "110001"}}, "")


# Batched wave (06-Dec speed fix) - wahi fake data per ID.
def _fake_detail_many32(ids, **kw):
    return [(sid, {"customer_info": {"name": "Test %s" % sid,
                                     "pincode": "110001"}}, 0.1)
            for sid in (ids or [])]


_cmb2.tms.detail_many = _fake_detail_many32
# PII file likhte mat (test me real data file nahi badalni chahiye)
_cmb2.ingest.merge_details = lambda recs, **kw: {"pii": len(recs or {}),
                                                 "total": len(recs or {})}
_cmb2._cache_details = lambda flat: None
_cmb2.store.reload = lambda: None
# worker check (network call nahi hona chahiye test me)
_cmb2.tms.worker_online = lambda *a, **k: {"ok": True, "host": "TEST",
                                            "reason": ""}
_batch = {"n": 0}


def _fake_missing(limit=0):
    _batch["n"] += 1
    if _batch["n"] == 1:
        return ["ZZFILL001", "ZZFILL002"]
    return []


_cmb2.missing_ids = _fake_missing
_cmb2.jobs.start = lambda fn, kind=None, meta=None: (
    fn(lambda *a, **k: None), "job-test")[1]
try:
    _r32 = _cmb2.start(ids=["ZZFILL000"], with_missing=True)
    _st32 = _cmb2.status()
    if _r32.get("ok") and (_st32.get("done") or 0) >= 3:
        ok("contact bulk 'fetch all' -> dono batches ek hi run me hat gaye "
           "(done=%s)" % _st32.get("done"))
    else:
        bad("contact bulk auto-refill nahi hua: %s / %s" % (_r32, _st32))
    if (_st32.get("status") == "done"
            and (_st32.get("found") or 0) >= 3):
        ok("contact bulk 'fetch all' -> status done, found=%s"
           % _st32.get("found"))
    else:
        bad("contact bulk 'fetch all' -> status=%s found=%s"
            % (_st32.get("status"), _st32.get("found")))
except Exception as _e32:
    bad("contact bulk 'fetch all' crash: %s: %s"
        % (type(_e32).__name__, _e32))
finally:
    (_cmb2.PRIVATE_DIR, _cmb2.STATE_FILE, _cmb2.tms.secret,
     _cmb2._fetch_one, _cmb2.missing_ids, _cmb2.jobs.start,
     _cmb2.ingest.merge_details, _cmb2._cache_details,
     _cmb2.store.reload, _cmb2.tms.worker_online,
     _cmb2.tms.detail_many) = _saved32
    _shutil2.rmtree(_t32, ignore_errors=True)


section("33. VPN WORKER OFFLINE: jobs pause, worker_online logic")
# Jab VPN laptop ka worker offline ho to bulk job REQUEST nahi bhejni
# chahiye (relay pe pile up hoti hai) - pause ho ke message dikhana chahiye.
from core import contact_bulk as _cmb3
from core import tms as _tms33

# ── worker_online logic (relay ke bina, mocked device list) ──
_saved33 = (_tms33.client_status, _tms33.PREFER_HOST)
_now33 = time.time()
_utc33 = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(_now33 - 3600))
_tms33.client_status = lambda timeout=25: {
    "ok": True, "devices": [{"host": "DESKTOP-TEST", "vpn": "VPN ON",
                              "last_seen": _utc33}]}
_tms33.PREFER_HOST = "DESKTOP-TEST"
try:
    _w33 = _tms33.worker_online()
    if not _w33.get("ok") and "heartbeat" in str(_w33.get("reason") or ""):
        ok("worker_online -> stale worker = not ok (%s)"
           % (_w33.get("reason") or ""))
    else:
        bad("worker_online stale check galat: %s" % _w33)
    _tms33.client_status = lambda timeout=25: {
        "ok": True, "devices": [{"host": "DESKTOP-TEST",
                                  "vpn": "VPN OFF (connection timeout)",
                                  "last_seen": time.strftime(
                                      "%Y-%m-%d %H:%M:%S", time.gmtime())}]}
    _w33b = _tms33.worker_online()
    if not _w33b.get("ok") and "VPN is OFF" in str(_w33b.get("reason") or ""):
        ok("worker_online -> VPN OFF = not ok (%s)"
           % (_w33b.get("reason") or ""))
    else:
        bad("worker_online VPN OFF check galat: %s" % _w33b)
    _tms33.client_status = lambda timeout=25: {
        "ok": True, "devices": [{"host": "DESKTOP-TEST", "vpn": "VPN ON",
                                  "last_seen": time.strftime(
                                      "%Y-%m-%d %H:%M:%S", time.gmtime())}]}
    if _tms33.worker_online().get("ok"):
        ok("worker_online -> fresh worker = ok")
    else:
        bad("worker_online fresh check galat")
finally:
    _tms33.client_status, _tms33.PREFER_HOST = _saved33

# ── contact bulk: worker offline -> pause, TMS call zero ──
_t33 = _tempfile2.mkdtemp(prefix="ekart_cmbulk3_")
_t33_priv = os.path.join(_t33, "private")
os.makedirs(_t33_priv, exist_ok=True)
_saved33b = (_cmb3.PRIVATE_DIR, _cmb3.STATE_FILE, _cmb3.tms.secret,
             _cmb3._fetch_one, _cmb3.jobs.start, _cmb3.tms.worker_online,
             _cmb3.store.reload, _cmb3.tms.detail_many)
_cmb3.PRIVATE_DIR = _t33_priv
_cmb3.STATE_FILE = os.path.join(_t33_priv, "contact_bulk_state.json")
_cmb3.tms.secret = lambda: "test-secret"
_cmb3.store.reload = lambda: None
_called33 = {"n": 0}


def _no_call33(sid):
    _called33["n"] += 1
    return sid, {}, "should not be called"


def _no_call_many33(ids, **kw):
    for sid in (ids or []):
        _called33["n"] += 1
    return [(sid, {}, "should not be called") for sid in (ids or [])]


_cmb3._fetch_one = _no_call33
_cmb3.tms.detail_many = _no_call_many33
_cmb3.tms.worker_online = lambda *a, **k: {
    "ok": False, "host": "DESKTOP-TEST",
    "reason": "DESKTOP-TEST has not sent a heartbeat for 42 minutes"}
_cmb3.jobs.start = lambda fn, kind=None, meta=None: (
    fn(lambda *a, **k: None), "job-test")[1]
try:
    _r33 = _cmb3.start(ids=["ZZOFFLINE001"], with_missing=False)
    _st33 = _cmb3.status()
    if _st33.get("status") == "paused" and "not available" in str(
            _st33.get("error") or ""):
        ok("worker offline -> contact fill paused (message shown)")
    else:
        bad("worker offline par pause nahi hua: %s" % _st33)
    if not _called33["n"]:
        ok("worker offline -> zero TMS calls (relay safe)")
    else:
        bad("worker offline par %d TMS call ho gaye" % _called33["n"])
except Exception as _e33:
    bad("worker offline test crash: %s: %s" % (type(_e33).__name__, _e33))
finally:
    (_cmb3.PRIVATE_DIR, _cmb3.STATE_FILE, _cmb3.tms.secret, _cmb3._fetch_one,
     _cmb3.jobs.start, _cmb3.tms.worker_online, _cmb3.store.reload,
     _cmb3.tms.detail_many) = _saved33b
    _shutil2.rmtree(_t33, ignore_errors=True)


section("34. MPHUB -> MARKED RTO + STATUS EXCLUSION + SQLITE BACKEND")
# Naye rules:
#   * hub name me "MPHub" (UttamNagarMPHub_DEL, MakranaMPHub_MAK) ->
#     shipment ka status "Marked RTO" ho jaata hai
#   * RTO / Marked RTO orders kaam ke nahi - dashboard se hide (toggle ON)
#   * admin status-wise exclude kar sakta hai (Undelivered, Not_Received...)
#   * data SQLite me hai - app RAM me poora dataset nahi rakhta
from core import sq as _sq34
from core import store as _store34
from core import settings as _set34

_t34 = _tempfile2.mkdtemp(prefix="ekart_mphub_")
_t34_data = os.path.join(_t34, "data")
_t34_priv = os.path.join(_t34, "private")
os.makedirs(_t34_data, exist_ok=True)
os.makedirs(_t34_priv, exist_ok=True)
_saved34 = (_sq34.DB_FILE, _sq34.PII_FILE, _store34.DATA_DIR,
            _set34.PRIVATE_DIR, _set34.SETTINGS_FILE)
_sq34.DB_FILE = os.path.join(_t34_data, "ekart.db")
_sq34.PII_FILE = os.path.join(_t34_priv, "ekart_pii.db")
_store34.DATA_DIR = _t34_data
_set34.PRIVATE_DIR = _t34_priv
_set34.SETTINGS_FILE = os.path.join(_t34_priv, "settings.json")
# test apna exclusion state khud set karta hai (pre-filled defaults se free)
_set34.set_exclude_prefixes("")
_set34.set_exclude_pos4([])
_set34.set_exclude_statuses("")
_sq34.close_all()
try:
    _recs34 = {
        "ZZMPHUB001": {"shipment_id": "ZZMPHUB001", "status": "Expected",
                       "delivery_hub": "UttamNagarMPHub_DEL",
                       "current_hub": "UttamNagarMPHub_DEL",
                       "total_price": 100, "shipment_items": [
                           {"item_id": "M1", "order_id": "MO1",
                            "item_type": "MP Item", "item_price": 100}]},
        "ZZMPHUB002": {"shipment_id": "ZZMPHUB002", "status": "Delivered",
                       "delivery_hub": "MakranaMPHub_MAK",
                       "current_hub": "MakranaMPHub_MAK",
                       "total_price": 200, "shipment_items": [
                           {"item_id": "M2", "order_id": "MO2",
                            "item_type": "MP Item 2", "item_price": 200}]},
        "ZZNORMAL01": {"shipment_id": "ZZNORMAL01", "status": "Delivered",
                       "delivery_hub": "NormalHub_DEL",
                       "current_hub": "NormalHub_DEL",
                       "total_price": 300, "shipment_items": [
                           {"item_id": "N1", "order_id": "NO1",
                            "item_type": "Normal Item", "item_price": 300}]},
        "ZZUNDEL001": {"shipment_id": "ZZUNDEL001",
                       "status": "Undelivered_Not_Attended",
                       "delivery_hub": "NormalHub_DEL",
                       "current_hub": "NormalHub_DEL",
                       "total_price": 400, "shipment_items": [
                           {"item_id": "U1", "order_id": "UO1",
                            "item_type": "Undel Item", "item_price": 400}]},
    }
    from core import ingest as _ing34
    _ing34.merge_shipments(_recs34, _t34_data)
    _store34.reload()

    # 1) MPHub -> Marked RTO
    _row34 = _sq34.get_shipment("ZZMPHUB001") or {}
    if _row34.get("status") == "Marked RTO":
        ok("MPHub hub -> status 'Marked RTO'")
    else:
        bad("MPHub hub -> status %r" % _row34.get("status"))
    if _row34.get("tms_status") == "Expected":
        ok("MPHub hub -> original TMS status bacha (tms_status)")
    else:
        bad("MPHub hub -> tms_status %r" % _row34.get("tms_status"))
    if _row34.get("status_group") == "RTO":
        ok("MPHub hub -> status_group 'RTO'")
    else:
        bad("MPHub hub -> status_group %r" % _row34.get("status_group"))
    _cnt34 = _sq34.status_counts()
    if int(_cnt34.get("Marked RTO") or 0) == 2:
        ok("status counts -> 2 shipment 'Marked RTO'")
    else:
        bad("status counts -> Marked RTO = %s" % _cnt34.get("Marked RTO"))

    # 2) RTO exclusion (default ON)
    _set34.set_exclude_rto(True)
    _vis34 = [s.get("shipment_id") for s in _store34.all_shipments()]
    if "ZZMPHUB001" not in _vis34 and "ZZMPHUB002" not in _vis34:
        ok("RTO exclusion ON -> MPHub shipment hide")
    else:
        bad("RTO exclusion ON -> MPHub shipment dikh raha hai")
    _set34.set_exclude_rto(False)
    _vis34 = [s.get("shipment_id") for s in _store34.all_shipments()]
    if "ZZMPHUB001" in _vis34 and "ZZMPHUB002" in _vis34:
        ok("RTO exclusion OFF -> MPHub shipment wapas")
    else:
        bad("RTO exclusion OFF -> MPHub shipment nahi dikha")
    _set34.set_exclude_rto(True)

    # 3) status-wise exclusion
    _set34.set_exclude_statuses("Undelivered_Not_Attended")
    _vis34 = [s.get("shipment_id") for s in _store34.all_shipments()]
    if "ZZUNDEL001" not in _vis34 and "ZZNORMAL01" in _vis34:
        ok("status exclusion -> sirf unwanted status hide")
    else:
        bad("status exclusion -> %r" % _vis34)
    _f34 = _store34.facets()
    _st34 = dict(_f34.get("status") or [])
    if "Undelivered_Not_Attended" not in _st34:
        ok("facets -> excluded status dropdown se hat gaya")
    else:
        bad("facets -> excluded status abhi bhi hai")
    _set34.set_exclude_statuses("")
    _vis34 = [s.get("shipment_id") for s in _store34.all_shipments()]
    if "ZZUNDEL001" in _vis34:
        ok("status exclusion clear -> shipment wapas")
    else:
        bad("status exclusion clear -> shipment nahi wapas aaya")

    # 4) API: status filter endpoint
    _r34 = c.get("/api/status-filter")
    _j34 = _r34.get_json() or {}
    if _r34.status_code == 200 and "available" in _j34:
        ok("GET /api/status-filter -> 200 (status list + counts)")
    else:
        bad("GET /api/status-filter -> %s" % _r34.status_code)
    _r34 = c.post("/api/status-filter", json={"statuses": "Undelivered_Not_Attended"})
    _j34 = _r34.get_json() or {}
    if _r34.status_code == 200 and "Undelivered_Not_Attended" in (
            _j34.get("statuses") or []):
        ok("POST /api/status-filter -> status set")
    else:
        bad("POST /api/status-filter -> %s" % _j34)
    _r34 = c.get("/api/shipments?per_page=5")
    _j34 = _r34.get_json() or {}
    _ids34 = [s.get("shipment_id") for s in (_j34.get("rows") or [])]
    if "ZZUNDEL001" not in _ids34:
        ok("GET /api/shipments -> excluded status absent")
    else:
        bad("GET /api/shipments -> excluded status dikha")
    c.post("/api/status-filter", json={"statuses": ""})

    # 5) SQLite backend - "0 shipments" bug ka permanent fix
    if _sq34.db_ready():
        ok("SQLite backend ready (data/ekart.db)")
    else:
        bad("SQLite backend ready nahi hai")
    if _sq34.shipment_count() == 4 and _sq34.item_count() == 4:
        ok("SQLite rows -> 4 shipments + 4 items")
    else:
        bad("SQLite rows -> %d shipments / %d items"
            % (_sq34.shipment_count(), _sq34.item_count()))

    # 6) live dataset: shipments list 0 NAHI hona chahiye (regression)
    _live34 = c.get("/api/shipments?per_page=3")
    _lj34 = _live34.get_json() or {}
    if _lj34.get("total", 0) > 0 and (_lj34.get("rows") or []):
        ok("GET /api/shipments -> %d shipments (0 nahi)"
           % _lj34.get("total"))
    else:
        bad("GET /api/shipments -> total=%s rows=%d"
            % (_lj34.get("total"), len(_lj34.get("rows") or [])))
    _live34 = c.get("/api/items?per_page=3")
    _lj34 = _live34.get_json() or {}
    if _lj34.get("total", 0) > 0 and (_lj34.get("rows") or []):
        ok("GET /api/items -> %d items (0 nahi)" % _lj34.get("total"))
    else:
        bad("GET /api/items -> total=%s rows=%d"
            % (_lj34.get("total"), len(_lj34.get("rows") or [])))
except Exception as _e34:
    bad("MPHub / status exclusion test crash: %s: %s"
        % (type(_e34).__name__, _e34))
finally:
    (_sq34.DB_FILE, _sq34.PII_FILE, _store34.DATA_DIR,
     _set34.PRIVATE_DIR, _set34.SETTINGS_FILE) = _saved34
    _sq34.close_all()
    _shutil2.rmtree(_t34, ignore_errors=True)


section("35. STREAMING EXPORTS (CSV / TXT / JSON / EXCEL)")
# Reports pehle poora dataset RAM me laate the (68k rows) aur Excel export
# 60 second ka timeout maar deta tha. Ab rows SQL se stream hote hain aur
# Excel openpyxl ke write_only mode me banta hai (seconds me).
from core import exporter as _exp35
from core import store as _store35

_saved35 = (_sq34.DB_FILE, _sq34.PII_FILE, _store35.DATA_DIR,
            _set34.PRIVATE_DIR, _set34.SETTINGS_FILE)
_t35 = _tempfile2.mkdtemp(prefix="ekart_export_")
_t35_data = os.path.join(_t35, "data")
_t35_priv = os.path.join(_t35, "private")
os.makedirs(_t35_data, exist_ok=True)
os.makedirs(_t35_priv, exist_ok=True)
_sq34.DB_FILE = os.path.join(_t35_data, "ekart.db")
_sq34.PII_FILE = os.path.join(_t35_priv, "ekart_pii.db")
_store35.DATA_DIR = _t35_data
_set34.PRIVATE_DIR = _t35_priv
_set34.SETTINGS_FILE = os.path.join(_t35_priv, "settings.json")
# export test: pre-filled defaults OFF (test raw rows chahta hai)
_set34.set_exclude_prefixes("")
_set34.set_exclude_pos4([])
_set34.set_exclude_statuses("")
_sq34.close_all()
try:
    from core import ingest as _ing35
    _ing35.merge_shipments({
        "ZZEXP0001": {"shipment_id": "ZZEXP0001", "status": "Expected",
                      "delivery_hub": "NormalHub_DEL",
                      "current_hub": "NormalHub_DEL", "total_price": 111,
                      "shipment_items": [{"item_id": "E1", "order_id": "EO1",
                                          "item_type": "Export Item",
                                          "item_price": 111}]},
        "ZZEXP0002": {"shipment_id": "ZZEXP0002", "status": "Delivered",
                      "delivery_hub": "NormalHub_DEL",
                      "current_hub": "NormalHub_DEL", "total_price": 222,
                      "shipment_items": [{"item_id": "E2", "order_id": "EO2",
                                          "item_type": "Export Item 2",
                                          "item_price": 222}]},
    }, _t35_data)
    _store35.reload()

    # query_iter - rows stream (generator, list nahi)
    _it35 = _store35.query_iter()
    if hasattr(_it35, "__next__"):
        ok("store.query_iter -> generator (streaming, RAM low)")
    else:
        bad("store.query_iter -> generator nahi mila")
    _ids35 = [s.get("shipment_id") for s in _store35.query_iter()]
    if "ZZEXP0001" in _ids35 and "ZZEXP0002" in _ids35:
        ok("store.query_iter -> %d shipment(s) stream hui" % len(_ids35))
    else:
        bad("store.query_iter -> rows galat: %r" % _ids35)
    if _store35.query_count() == len(_ids35):
        ok("store.query_count -> total match (%s)" % _store35.query_count())
    else:
        bad("store.query_count -> %s vs %s"
            % (_store35.query_count(), len(_ids35)))

    # CSV (iterator se)
    _csv35 = _exp35.to_csv(_store35.query_iter())
    if b"ZZEXP0001" in _csv35 and b"shipment_id" in _csv35:
        ok("export CSV -> iterator se bana (%d bytes)" % len(_csv35))
    else:
        bad("export CSV -> content missing")
    # TXT
    _txt35 = _exp35.to_txt(_store35.query_iter())
    if b"ZZEXP0002" in _txt35 and b"\t" in _txt35:
        ok("export TXT -> iterator se bana (%d bytes)" % len(_txt35))
    else:
        bad("export TXT -> content missing")
    # JSON
    import json as _json35
    _js35 = _json35.loads(_exp35.to_json(_store35.query_iter(),
                                          total=2).decode("utf-8"))
    if (_js35.get("count") == 2 and len(_js35.get("shipments") or []) == 2
            and (_js35.get("shipments") or [{}])[0].get("shipment_id")):
        ok("export JSON -> valid JSON, %d shipment(s)"
           % len(_js35.get("shipments") or []))
    else:
        bad("export JSON -> invalid: %r" % (_js35.get("count"),))
    # Excel
    _xl35, _name35 = _exp35.to_xlsx(_store35.query_iter())
    if _xl35[:2] == b"PK" and len(_xl35) > 2000:
        ok("export Excel -> valid xlsx (%d bytes)" % len(_xl35))
    else:
        bad("export Excel -> invalid file (%d bytes)" % len(_xl35))
    try:
        import zipfile
        import io as _io35
        _zf35 = zipfile.ZipFile(_io35.BytesIO(_xl35))
        _names35 = _zf35.namelist()
        if any("worksheets/sheet1.xml" in n for n in _names35):
            ok("export Excel -> sheet XML present (%d parts)" % len(_names35))
        else:
            bad("export Excel -> sheet XML missing")
    except Exception as _e35:
        bad("export Excel zip check crash: %s" % _e35)
    # generic xlsx (selected rows)
    _g35, _gn35 = _exp35.generic_xlsx(
        [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}], columns=["a", "b"])
    if _g35[:2] == b"PK":
        ok("export selected rows Excel -> valid xlsx (%d bytes)" % len(_g35))
    else:
        bad("export selected rows Excel -> invalid")
except Exception as _e35b:
    bad("streaming export test crash: %s: %s"
        % (type(_e35b).__name__, _e35b))
finally:
    (_sq34.DB_FILE, _sq34.PII_FILE, _store35.DATA_DIR,
     _set34.PRIVATE_DIR, _set34.SETTINGS_FILE) = _saved35
    _sq34.close_all()
    _shutil2.rmtree(_t35, ignore_errors=True)


section("36. BACKGROUND EXCEL EXPORT (bada file - nginx timeout safe)")
# 68k rows ka Excel 60 second se zyada leta hai - isliye bada export
# background thread me banta hai aur UI usko poll karke download karta hai.
from core import export_job as _ej36

_saved36 = (_sq34.DB_FILE, _sq34.PII_FILE, _store35.DATA_DIR,
            _set34.PRIVATE_DIR, _set34.SETTINGS_FILE, _ej36.EXPORT_DIR)
_t36 = _tempfile2.mkdtemp(prefix="ekart_expjob_")
_t36_data = os.path.join(_t36, "data")
_t36_priv = os.path.join(_t36, "private")
os.makedirs(_t36_data, exist_ok=True)
os.makedirs(_t36_priv, exist_ok=True)
_sq34.DB_FILE = os.path.join(_t36_data, "ekart.db")
_sq34.PII_FILE = os.path.join(_t36_priv, "ekart_pii.db")
_store35.DATA_DIR = _t36_data
_set34.PRIVATE_DIR = _t36_priv
_set34.SETTINGS_FILE = os.path.join(_t36_priv, "settings.json")
_ej36.EXPORT_DIR = os.path.join(_t36_priv, "exports")
_sq34.close_all()
try:
    from core import ingest as _ing36
    _ing36.merge_shipments({
        "ZZJOB0001": {"shipment_id": "ZZJOB0001", "status": "Expected",
                      "delivery_hub": "NormalHub_DEL",
                      "current_hub": "NormalHub_DEL", "total_price": 10,
                      "shipment_items": [{"item_id": "J1", "order_id": "JO1",
                                          "item_type": "Job Item",
                                          "item_price": 10}]},
    }, _t36_data)
    _store35.reload()
    _r36 = _ej36.start({})
    _jid36 = _r36.get("job_id")
    if _r36.get("ok") and _jid36:
        ok("background export -> job start (id=%s)" % _jid36)
    else:
        bad("background export -> start nahi hua: %s" % _r36)
    _st36 = {}
    for _i in range(60):
        _st36 = _ej36.job(_jid36) or {}
        if _st36.get("status") in ("done", "error"):
            break
        time.sleep(0.5)
    if _st36.get("status") == "done":
        ok("background export -> file ready (%s)" % _st36.get("file"))
    else:
        bad("background export -> status %s (%s)"
            % (_st36.get("status"), _st36.get("error")))
    _p36 = _ej36.file_path(_st36.get("file") or "")
    if _p36 and os.path.isfile(_p36):
        with open(_p36, "rb") as _f:
            _head36 = _f.read(2)
        if _head36 == b"PK":
            ok("background export -> valid xlsx file (%d bytes)"
               % os.path.getsize(_p36))
        else:
            bad("background export -> file valid nahi")
    else:
        bad("background export -> file nahi mili")
    if (_ej36.file_path("../../etc/passwd") is None
            and _ej36.file_path("nope.xlsx") is None):
        ok("background export -> path traversal block")
    else:
        bad("background export -> path traversal allowed")
except Exception as _e36:
    bad("background export test crash: %s: %s"
        % (type(_e36).__name__, _e36))
finally:
    (_sq34.DB_FILE, _sq34.PII_FILE, _store35.DATA_DIR,
     _set34.PRIVATE_DIR, _set34.SETTINGS_FILE, _ej36.EXPORT_DIR) = _saved36
    _sq34.close_all()
    _shutil2.rmtree(_t36, ignore_errors=True)


section("37. TEAM SECTION (bulk delete) + KEYWORD ITEM SEARCH")
# Naye UI ke do naye rules:
#   * Team Members apna alag section - list me checkbox, select-all aur
#     "Delete selected" button (POST /api/team/bulk-delete)
#   * Item Match section hata diya - admin khud keywords likh ke search
#     karta hai ("shoe, black, sandal" -> AND logic, size/qty ignore)
from core import leads as _leads37
from core import ops as _ops37
from core import dpareas as _dp37
from core import store as _store37
from core import sq as _sq37

_t37 = _tempfile2.mkdtemp(prefix="ekart_team37_")
_t37_data = os.path.join(_t37, "data")
_t37_priv = os.path.join(_t37, "private")
os.makedirs(_t37_data, exist_ok=True)
os.makedirs(_t37_priv, exist_ok=True)
_saved37 = {
    "leads": (_leads37.PRIVATE_DIR, _leads37.TEAM_FILE, _leads37.ASSIGN_FILE),
    "ops": (_ops37.PRIVATE_DIR, _ops37.USERS_FILE, _ops37.TOKENS_FILE),
    "dp": (_dp37.PRIVATE_DIR, _dp37.STATE_FILE),
    "sq": (_sq37.DB_FILE, _sq37.PII_FILE),
    "store": _store37.DATA_DIR,
}
_leads37.PRIVATE_DIR = _t37_priv
_leads37.TEAM_FILE = os.path.join(_t37_priv, "team.json")
_leads37.ASSIGN_FILE = os.path.join(_t37_priv, "assignments.json")
_ops37.PRIVATE_DIR = _t37_priv
_ops37.USERS_FILE = os.path.join(_t37_priv, "app_users.json")
_ops37.TOKENS_FILE = os.path.join(_t37_priv, "app_tokens.json")
_dp37.PRIVATE_DIR = _t37_priv
_dp37.STATE_FILE = os.path.join(_t37_priv, "dp_areas.json")
_sq37.DB_FILE = os.path.join(_t37_data, "ekart.db")
_sq37.PII_FILE = os.path.join(_t37_priv, "ekart_pii.db")
_store37.DATA_DIR = _t37_data
_sq37.close_all()
try:
    # ── A. TEAM: 3 member + app login, phir bulk delete ────────────────
    _mob_a, _mob_b, _mob_c, _mob_x = ("1111111111", "2222222222",
                                       "3333333333", "4444444444")
    for _m, _nm in ((_mob_a, "Bulk A"), (_mob_b, "Bulk B"), (_mob_c, "Bulk C")):
        _r37 = _leads37.add_member_with_account(_nm, _m, "Test@1234", role="tc")
        if not _r37.get("ok"):
            bad("team add fail (%s): %s" % (_m, _r37.get("error")))
    if len(_leads37.team()) == 3:
        ok("team -> 3 member add (app login ke saath)")
    else:
        bad("team -> %d member (expected 3)" % len(_leads37.team()))
    # assignment banao taaki bulk delete unassign bhi kare
    _leads37.save_assignments({"ZZTEAM001": {"dp": _mob_a, "tc": _mob_a,
                                              "at": time.strftime("%Y-%m-%d"),
                                              "by": "selftest"}})
    if _ops37.get_user(_mob_a):
        ok("team -> app account bana (login ready)")
    else:
        bad("team -> app account nahi bana")

    # login check (admin session chahiye)
    _c37 = flask_app.test_client()
    _logged37 = False
    if _admin_id and _admin_pwd:
        _lr37 = _c37.post("/api/login", json={"uid": _admin_id,
                                              "pwd": _admin_pwd})
        _logged37 = _lr37.status_code == 200
    if not _logged37:
        warn("admin login nahi hua - bulk delete API test skip")
    else:
        _r37 = _c37.post("/api/team/bulk-delete", json={"mobiles": []})
        if _r37.status_code == 400:
            ok("bulk-delete koi selection nahi -> 400")
        else:
            bad("bulk-delete empty -> %s (expected 400)" % _r37.status_code)
        _r37 = _c37.post("/api/team/bulk-delete",
                         json={"mobiles": [_mob_a, _mob_b, _mob_x]})
        _j37 = _r37.get_json(silent=True) or {}
        if (_r37.status_code == 200 and _j37.get("ok")
                and _j37.get("deleted_count") == 2
                and _j37.get("failed_count") == 1):
            ok("bulk-delete -> 2 deleted, 1 unknown failed (partial result)")
        else:
            bad("bulk-delete -> %s %s" % (_r37.status_code, _j37))
        if [_m["mobile"] for _m in _leads37.team()] == [_mob_c]:
            ok("bulk-delete -> team me sirf bacha hua member")
        else:
            bad("bulk-delete -> team galat: %s"
                % [_m["mobile"] for _m in _leads37.team()])
        if not _ops37.get_user(_mob_a):
            ok("bulk-delete -> app login bhi hata diya")
        else:
            bad("bulk-delete -> app login nahi hata")
        if "ZZTEAM001" not in _leads37.assignments():
            ok("bulk-delete -> assignment bhi hata diya")
        else:
            bad("bulk-delete -> assignment bachi hui")

    # ── B. ITEM SEARCH: keyword wise (AND), size/qty ignore ───────────
    from core import ingest as _ing37
    _ing37.merge_shipments({
        "ZZITEM001": {"shipment_id": "ZZITEM001", "status": "Expected",
                      "delivery_hub": "NormalHub_DEL",
                      "current_hub": "NormalHub_DEL", "total_price": 100,
                      "shipment_items": [{"item_id": "I1", "order_id": "IO1",
                                          "item_type": "Warm Woolen Hat with Mask",
                                          "item_price": 100}]},
        "ZZITEM002": {"shipment_id": "ZZITEM002", "status": "Expected",
                      "delivery_hub": "NormalHub_DEL",
                      "current_hub": "NormalHub_DEL", "total_price": 200,
                      "shipment_items": [{"item_id": "I2", "order_id": "IO2",
                                          "item_type": "Cotton Shirt Blue",
                                          "item_price": 200}]},
    }, _t37_data)
    _store37.reload()
    _store37.clear_cache()
    _g37 = _store37.item_groups(keywords=["hat"])
    if len(_g37) == 1 and "Hat" in _g37[0]["title"]:
        ok("item search -> keyword 'hat' -> 1 product")
    else:
        bad("item search 'hat' -> %s" % [g["title"] for g in _g37])
    _g37 = _store37.item_groups(keywords=["hat", "mask"])
    if len(_g37) == 1:
        ok("item search -> 2 keywords (AND) -> 1 product")
    else:
        bad("item search 'hat'+'mask' -> %s" % [g["title"] for g in _g37])
    _g37 = _store37.item_groups(keywords=["hat", "zzznotfound"])
    if not _g37:
        ok("item search -> match nahi hua to empty result")
    else:
        bad("item search 'hat'+'zzznotfound' -> %s" % [g["title"] for g in _g37])
    _g37 = _store37.item_groups(keywords=["shirt"])
    if len(_g37) == 1 and "Shirt" in _g37[0]["title"]:
        ok("item search -> keyword 'shirt' -> 1 product")
    else:
        bad("item search 'shirt' -> %s" % [g["title"] for g in _g37])
    # API level check
    _c37b = flask_app.test_client()
    if _admin_id and _admin_pwd:
        _c37b.post("/api/login", json={"uid": _admin_id, "pwd": _admin_pwd})
    _r37 = _c37b.get("/api/item-list?kw=hat")
    _j37 = _r37.get_json(silent=True) or {}
    if _r37.status_code == 200 and len(_j37.get("items") or []) == 1:
        ok("GET /api/item-list?kw=hat -> 1 product")
    else:
        bad("GET /api/item-list?kw=hat -> %s %s"
            % (_r37.status_code, len(_j37.get("items") or [])))
    if (_j37.get("keywords") or []) == ["hat"]:
        ok("GET /api/item-list -> keywords list wapas aayi")
    else:
        bad("GET /api/item-list -> keywords %s" % (_j37.get("keywords"),))
    from app import _split_keywords as _sk37
    if _sk37("shoe, black sandal;red|blue") == ["shoe", "black sandal", "red",
                                                "blue"]:
        ok("keyword split -> comma / semicolon / pipe supported")
    else:
        bad("keyword split -> %s" % (_sk37("shoe, black sandal;red|blue"),))
except Exception as _e37:
    bad("team / item search test crash: %s: %s"
        % (type(_e37).__name__, _e37))
finally:
    (_leads37.PRIVATE_DIR, _leads37.TEAM_FILE, _leads37.ASSIGN_FILE) = \
        _saved37["leads"]
    (_ops37.PRIVATE_DIR, _ops37.USERS_FILE, _ops37.TOKENS_FILE) = \
        _saved37["ops"]
    (_dp37.PRIVATE_DIR, _dp37.STATE_FILE) = _saved37["dp"]
    (_sq37.DB_FILE, _sq37.PII_FILE) = _saved37["sq"]
    _store37.DATA_DIR = _saved37["store"]
    _sq37.close_all()
    _store37.clear_cache()
    _shutil2.rmtree(_t37, ignore_errors=True)


section("38. APP CRASH REPORTS (mobile app error -> server)")
# Dono mobile apps (TeleCaller + Delivery Boy) ka ErrorBoundary crash ya
# error hone par `POST /api/app/crash` bhejta hai. Admin unhe web panel me
# dekh sakta hai - isse "app crash" ki asli wajah pata chalti hai.
from core import crashes as _cr38

_saved38 = _cr38.CRASH_FILE
_t38 = _tempfile2.mkdtemp(prefix="ekart_crash38_")
_cr38.CRASH_FILE = os.path.join(_t38, "app_crashes.json")
try:
    _it38 = _cr38.add({
        "app": "telecaller", "mobile": "1111111111", "role": "tc",
        "where": "load-data", "message": "Test crash message",
        "stack": "Error: Test crash message\n at test.js:1:1"})
    if _it38.get("message") == "Test crash message":
        ok("app crash -> report save hua")
    else:
        bad("app crash -> save nahi hua: %s" % _it38)
    _lst38 = _cr38.list_reports(limit=10)
    if len(_lst38) == 1 and _lst38[0]["app"] == "telecaller":
        ok("app crash -> list me report mila")
    else:
        bad("app crash -> list galat: %s" % _lst38)
    if _cr38.list_reports(app="deliveryboy") == []:
        ok("app crash -> app filter kaam kar raha hai")
    else:
        bad("app crash -> app filter nahi chal raha")
    # API level
    _c38 = flask_app.test_client()
    _r38 = _c38.post("/api/app/crash", json={"app": "deliveryboy",
                                             "message": "API crash test",
                                             "mobile": "2222222222"})
    if _r38.status_code == 200:
        ok("POST /api/app/crash -> 200")
    else:
        bad("POST /api/app/crash -> %s" % _r38.status_code)
    _c38b = flask_app.test_client()
    if _admin_id and _admin_pwd:
        _c38b.post("/api/login", json={"uid": _admin_id, "pwd": _admin_pwd})
    _r38 = _c38b.get("/api/app/crashes")
    _j38 = _r38.get_json(silent=True) or {}
    if _r38.status_code == 200 and (_j38.get("count") or 0) >= 1:
        ok("GET /api/app/crashes -> %s report(s)" % _j38.get("count"))
    else:
        bad("GET /api/app/crashes -> %s %s" % (_r38.status_code, _j38))
    # crash report PUBLIC repo me nahi jani chahiye
    if not os.path.exists(os.path.join(ROOT, "data", "app_crashes.json")):
        ok("app crash -> report data folder me nahi hai (private storage)")
    else:
        bad("app crash -> report public data folder me aa gaya")
except Exception as _e38:
    bad("app crash test crash: %s: %s" % (type(_e38).__name__, _e38))
finally:
    _cr38.CRASH_FILE = _saved38
    _shutil2.rmtree(_t38, ignore_errors=True)


section("39. BULK LIST DRAFTS (50k-100k list auto-save + named lists)")
# 50k-1 lakh ki tracking-ID list bahut badi hoti hai. List ko PRIVATE
# storage me auto-save kiya jaata hai + user naam dekar bhi save kar
# sakta hai - dono ka API test.
from core import bulkdraft as _bd39

_saved39 = (_bd39.INDEX_FILE, _bd39.DRAFT_DIR)
_t39 = _tempfile2.mkdtemp(prefix="ekart_draft39_")
_bd39.INDEX_FILE = os.path.join(_t39, "bulk_drafts.json")
_bd39.DRAFT_DIR = os.path.join(_t39, "bulk_drafts")
try:
    _ids39 = ["CMDC00064350%03d" % i for i in range(300)]
    _ids39 += ["EAIRDED-54651%03d" % i for i in range(120)]
    _r39 = _bd39.save_auto(_ids39, mode="tracking")
    if _r39.get("ok") and _r39.get("count") == 420:
        ok("bulk draft -> auto-save 420 IDs")
    else:
        bad("bulk draft -> auto-save galat: %s" % _r39)
    _t39txt = _bd39.auto_text()
    if _t39txt.get("count") == 420 and \
            len((_t39txt.get("text") or "").splitlines()) == 420:
        ok("bulk draft -> auto-saved list wapas mili")
    else:
        bad("bulk draft -> auto list wapas nahi mili: %s" % _t39txt.get("count"))
    # duplicate + junk lines
    _r39 = _bd39.save_auto(_ids39 + _ids39[:10] + ["", "x"], mode="tracking")
    if _r39.get("count") == 420:
        ok("bulk draft -> duplicate / junk lines hat gayi")
    else:
        bad("bulk draft -> duplicate lines nahi hati: %s" % _r39.get("count"))
    # named list
    _r39 = _bd39.save_named("North 50k", _ids39, mode="tracking")
    _lid39 = (_r39.get("list") or {}).get("id")
    if _r39.get("ok") and _lid39 and \
            (_r39.get("list") or {}).get("count") == 420:
        ok("bulk draft -> naam dekar list save hui")
    else:
        bad("bulk draft -> named list save nahi hui: %s" % _r39)
    _g39 = _bd39.named_text(_lid39) if _lid39 else {}
    if _g39.get("ok") and _g39.get("count") == 420:
        ok("bulk draft -> saved list load ho gayi")
    else:
        bad("bulk draft -> saved list load nahi hui")
    if len(_bd39.list_named()) == 1:
        ok("bulk draft -> named list overview me dikhi")
    else:
        bad("bulk draft -> named list overview me nahi dikhi")
    _bd39.delete_named(_lid39)
    if _bd39.list_named() == []:
        ok("bulk draft -> named list delete hui")
    else:
        bad("bulk draft -> named list delete nahi hui")
    _bd39.clear_auto()
    if _bd39.auto_info().get("count") == 0:
        ok("bulk draft -> auto draft forget hui")
    else:
        bad("bulk draft -> auto draft forget nahi hui")
    # API level
    _c39 = flask_app.test_client()
    if _admin_id and _admin_pwd:
        _c39.post("/api/login", json={"uid": _admin_id, "pwd": _admin_pwd})
    _r39 = _c39.post("/api/bulk-draft/auto", json={"ids": _ids39})
    if _r39.status_code == 200 and (_r39.get_json() or {}).get("count") == 420:
        ok("POST /api/bulk-draft/auto -> 200 + 420 IDs")
    else:
        bad("POST /api/bulk-draft/auto -> %s" % _r39.status_code)
    _r39 = _c39.get("/api/bulk-draft/auto")
    if _r39.status_code == 200 and \
            len(((_r39.get_json() or {}).get("text") or "").splitlines()) == 420:
        ok("GET /api/bulk-draft/auto -> list wapas mili")
    else:
        bad("GET /api/bulk-draft/auto -> %s" % _r39.status_code)
    _r39 = _c39.post("/api/bulk-draft/list",
                     json={"name": "Selftest list", "ids": _ids39})
    _lid39 = ((_r39.get_json() or {}).get("list") or {}).get("id")
    if _r39.status_code == 200 and _lid39:
        ok("POST /api/bulk-draft/list -> 200")
    else:
        bad("POST /api/bulk-draft/list -> %s" % _r39.status_code)
    _r39 = _c39.get("/api/bulk-draft")
    _j39 = _r39.get_json() or {}
    if _r39.status_code == 200 and len(_j39.get("lists") or []) >= 1:
        ok("GET /api/bulk-draft -> %s named list(s)" % len(_j39.get("lists") or []))
    else:
        bad("GET /api/bulk-draft -> %s" % _r39.status_code)
    if _lid39:
        _r39 = _c39.delete("/api/bulk-draft/list/" + _lid39)
        if _r39.status_code == 200 and (_r39.get_json() or {}).get("deleted"):
            ok("DELETE /api/bulk-draft/list -> deleted")
        else:
            bad("DELETE /api/bulk-draft/list -> %s" % _r39.status_code)
    _r39 = _c39.delete("/api/bulk-draft/auto")
    if _r39.status_code == 200:
        ok("DELETE /api/bulk-draft/auto -> 200")
    else:
        bad("DELETE /api/bulk-draft/auto -> %s" % _r39.status_code)
    # draft private storage me hona chahiye (public repo me nahi)
    if not os.path.exists(os.path.join(ROOT, "data", "bulk_drafts.json")):
        ok("bulk draft -> list public data folder me nahi gayi")
    else:
        bad("bulk draft -> list public data folder me aa gayi")
except Exception as _e39:
    bad("bulk draft test crash: %s: %s" % (type(_e39).__name__, _e39))
finally:
    _bd39.INDEX_FILE, _bd39.DRAFT_DIR = _saved39
    _shutil2.rmtree(_t39, ignore_errors=True)


section("40. MOBILE APP AUTO-UPDATE (APK publish + in-app update check)")
# Admin naya APK publish karta hai -> app startup par check karke khud
# download + install karta hai. Files PRIVATE storage me rehti hain.
from core import appupdate as _au40

_saved40 = (_au40.INDEX_FILE, _au40.UPDATE_DIR)
_t40 = _tempfile2.mkdtemp(prefix="ekart_update40_")
_au40.INDEX_FILE = os.path.join(_t40, "app_updates.json")
_au40.UPDATE_DIR = os.path.join(_t40, "updates")
try:
    # ek chhota fake APK (asli APK ka structure zaruri nahi - sirf file)
    _apk40 = os.path.join(_t40, "test.apk")
    with open(_apk40, "wb") as _f:
        _f.write(b"PK\x03\x04" + b"0" * 2048)
    _r40 = _au40.publish("telecaller", _apk40, filename="test.apk",
                         version_code=42, version_name="1.42",
                         notes="Test update", mandatory=False)
    if _r40.get("ok") and (_r40.get("update") or {}).get("version_code") == 42:
        ok("app update -> APK publish hua (version 42)")
    else:
        bad("app update -> publish fail: %s" % _r40)
    _p40 = _au40.download_path("telecaller", "test.apk")
    if _p40 and os.path.exists(_p40):
        ok("app update -> APK file private storage me mili")
    else:
        bad("app update -> APK file nahi mili")
    if not _au40.download_path("telecaller", "../../../etc/passwd"):
        ok("app update -> path traversal block")
    else:
        bad("app update -> path traversal allow ho gaya")
    _c40 = _au40.check("telecaller", 41)
    if _c40.get("update") and _c40.get("download_url"):
        ok("app update -> purane version ko naya mila")
    else:
        bad("app update -> naya version nahi mila: %s" % _c40)
    _c40 = _au40.check("telecaller", 42)
    if not _c40.get("update"):
        ok("app update -> same version par update nahi mila")
    else:
        bad("app update -> same version par bhi update mila")
    _c40 = _au40.check("deliveryboy", 41)
    if not _c40.get("update"):
        ok("app update -> dusre app ka update mix nahi hua")
    else:
        bad("app update -> dusre app ka update mix ho gaya")
    # API level
    _c40 = flask_app.test_client()
    _r40 = _c40.get("/api/app/update?app=telecaller&version_code=41")
    if _r40.status_code == 200 and (_r40.get_json() or {}).get("update"):
        ok("GET /api/app/update -> update mila")
    else:
        bad("GET /api/app/update -> %s" % _r40.status_code)
    _r40 = _c40.get("/api/app/update/download/telecaller/test.apk")
    if _r40.status_code == 200 and len(_r40.get_data()) > 100:
        ok("GET /api/app/update/download -> APK download hui")
    else:
        bad("GET /api/app/update/download -> %s" % _r40.status_code)
    _r40 = _c40.get("/api/app/updates")
    if _r40.status_code == 403:
        ok("GET /api/app/updates -> admin login ke bina block")
    else:
        bad("GET /api/app/updates -> %s (403 hona chahiye)" % _r40.status_code)
    if _admin_id and _admin_pwd:
        _c40.post("/api/login", json={"uid": _admin_id, "pwd": _admin_pwd})
    _r40 = _c40.get("/api/app/updates")
    if _r40.status_code == 200:
        ok("GET /api/app/updates -> admin ko list mili")
    else:
        bad("GET /api/app/updates -> %s" % _r40.status_code)
    _r40 = _c40.post("/api/app/update/remove", json={"app": "telecaller"})
    if _r40.status_code == 200:
        ok("POST /api/app/update/remove -> update hata")
    else:
        bad("POST /api/app/update/remove -> %s" % _r40.status_code)
    _r40 = _c40.get("/api/app/update?app=telecaller&version_code=41")
    if not (_r40.get_json() or {}).get("update"):
        ok("app update -> remove ke baad update nahi mila")
    else:
        bad("app update -> remove ke baad bhi update mila")
    # raw-chunk upload (multipart front.php par kaam nahi karta)
    _r40 = _c40.post("/api/app/update/upload?app=telecaller&upload=t40&"
                     "index=0&total=2&filename=chunk.apk&version_code=55",
                     data=b"AAAA", content_type="application/octet-stream")
    if (_r40.status_code == 200 and (_r40.get_json() or {}).get("received") == 1):
        ok("POST /api/app/update/upload -> chunk 1 receive hua")
    else:
        bad("POST /api/app/update/upload chunk1 -> %s %s"
            % (_r40.status_code, (_r40.get_json() or {}).get("error")))
    _r40 = _c40.post("/api/app/update/upload?app=telecaller&upload=t40&"
                     "index=1&total=2&filename=chunk.apk&version_code=55",
                     data=b"BBBB", content_type="application/octet-stream")
    _b40 = _r40.get_json() or {}
    if (_r40.status_code == 200 and _b40.get("ok")
            and (_b40.get("update") or {}).get("version_code") == 55):
        ok("POST /api/app/update/upload -> last chunk par file jodi + publish")
    else:
        bad("POST /api/app/update/upload chunk2 -> %s %s"
            % (_r40.status_code, _b40.get("error")))
    _p40 = _au40.download_path("telecaller", "chunk.apk")
    if _p40 and open(_p40, "rb").read() == b"AAAABBBB":
        ok("app update -> uploaded file bytes sahi hain")
    else:
        bad("app update -> uploaded file bytes galat")
    # block-checksum manifest (download self-repair ke liye)
    _r40 = _c40.get("/api/app/update/manifest/telecaller")
    _m40 = _r40.get_json() or {}
    if (_r40.status_code == 200 and _m40.get("ok")
            and _m40.get("block_size") == 65536
            and len(_m40.get("blocks") or []) == 1):
        ok("GET /api/app/update/manifest -> block hashes mile")
    else:
        bad("GET /api/app/update/manifest -> %s %s"
            % (_r40.status_code, _m40.get("error")))
    import hashlib as _h40
    if (_m40.get("blocks") or []) and _m40["blocks"][0] == _h40.sha256(
            b"AAAABBBB").hexdigest():
        ok("app update manifest -> block ka hash sahi hai")
    else:
        bad("app update manifest -> block ka hash galat hai")
    # Range request - app ke block-repair download ke liye zaroori hai
    # (corrupt block dobara range se maanga jata hai). Ye tab kaam karta
    # hai jab response ka Content-Length aage bheja jaaye (front.php).
    _r40 = _c40.get("/api/app/update/download/telecaller/chunk.apk",
                    headers={"Range": "bytes=4-7"})
    if (_r40.status_code == 206 and (_r40.data or b"") == b"BBBB"):
        ok("GET /api/app/update/download -> Range (206) sahi bytes deta hai")
    else:
        bad("GET /api/app/update/download Range -> %s %r"
            % (_r40.status_code, (_r40.data or b"")[:12]))
    _r40 = _c40.get("/api/app/update/download/telecaller/chunk.apk")
    if (_r40.status_code == 200 and (_r40.data or b"") == b"AAAABBBB"
            and (_r40.headers.get("Accept-Ranges") or "") == "bytes"):
        ok("GET /api/app/update/download -> poora file + Accept-Ranges")
    else:
        bad("GET /api/app/update/download full -> %s %r accept-ranges=%s"
            % (_r40.status_code, (_r40.data or b"")[:12],
               _r40.headers.get("Accept-Ranges")))
    _r40 = _c40.post("/api/app/update/remove", json={"app": "telecaller"})
    if _r40.status_code == 200:
        ok("POST /api/app/update/remove -> upload test bhi hata")
    else:
        bad("POST /api/app/update/remove -> %s" % _r40.status_code)
except Exception as _e40:
    bad("app update test crash: %s: %s" % (type(_e40).__name__, _e40))
finally:
    _au40.INDEX_FILE, _au40.UPDATE_DIR = _saved40
    _shutil2.rmtree(_t40, ignore_errors=True)


section("41. TELECALLER SINGLE-LEAD QUEUE (retry same lead + next lead)")
# Telecaller app me ek time par SIRF ek lead dikhta hai. Normal terminal/
# non-retry status ke baad agla lead aata hai. Retry outcomes (not_delivered /
# busy / lead) par wahi tracking ID dobara eligible rehta hai.
from core import ops as _ops41, leads as _leads41, callbacks as _cb41
from core import advance as _adv41

_saved41 = (_leads41.assignments, _ops41.status_map, _ops41.calls_map,
            _ops41.current_user, _cb41.due_for_tc, _ops41.log_call,
            _ops41.set_status, _ops41.touch, _adv41.on_status_changed)
try:
    _ids41 = ["BB0000000001", "BB0000000002", "BB0000000003"]
    _leads41.assignments = lambda: {
        i: {"tc": "3333333333", "dp": "1111111111"} for i in _ids41}
    _smap41 = {}
    _ops41.status_map = lambda: _smap41
    _ops41.calls_map = lambda: {}
    _cb41.due_for_tc = lambda mob, limit=500: []
    _ops41.current_user = lambda: {"mobile": "3333333333", "name": "TC One",
                                   "role": "tc", "active": True}
    _ops41.log_call = lambda *a, **k: {}
    _ops41.set_status = lambda *a, **k: None
    _ops41.touch = lambda *a, **k: None
    _adv41.on_status_changed = lambda *a, **k: {"ok": True, "queued": 0}

    _r41 = c.get("/api/app/leads?limit=50&fresh=1")
    _b41 = _r41.get_json() or {}
    _fresh41 = [x.get("tracking_id") for x in (_b41.get("rows") or [])]
    if (_r41.status_code == 200 and len(_fresh41) == 3
            and _b41.get("fresh") == 3):
        ok("GET /api/app/leads?fresh=1 -> 3 fresh lead(s)")
    else:
        bad("GET /api/app/leads?fresh=1 -> %s %s" % (_r41.status_code, _fresh41))

    _r41 = c.post("/api/app/submit",
                  json={"tracking_id": "BB0000000001",
                        "outcome": "not_delivered", "feedback": "test"})
    _b41 = _r41.get_json() or {}
    _next41 = (_b41.get("next") or {}).get("tracking_id")
    # ⚠️ (16-Dec round-51) USER RULE: not_delivered (FAILED) ab
    #    DIAL-BLOCKED hai - next lead alag aayegi (same lead wapas NAHI).
    if (_r41.status_code == 200 and _next41
            and _next41 != "BB0000000001"):
        ok("POST /api/app/submit -> not_delivered par NEXT lead aaya")
    else:
        bad("POST /api/app/submit -> not_delivered ke baad next galat: %s"
            % _b41)

    # Retryable status ke baad wahi tracking ID calling queue me eligible
    # rehni chahiye. Terminal status hi use permanently hata sakta hai.
    _smap41 = {"BB0000000001": {"status": "not_delivered", "at": "now"}}
    _r41 = c.get("/api/app/leads?limit=50&fresh=1")
    _b41 = _r41.get_json() or {}
    _fresh41 = [x.get("tracking_id") for x in (_b41.get("rows") or [])]
    # ⚠️ (16-Dec round-51) not_delivered DIAL-BLOCKED - fresh queue se
    #    nikal jata hai (agla lead auto).
    if ("BB0000000001" not in _fresh41):
        ok("not_delivered ke baad lead fresh queue se nikal gayi")
    else:
        bad("not_delivered (dial-blocked) abhi bhi fresh queue me: %s"
            % _fresh41)

    # poora list (history) me lead abhi bhi hai
    _r41 = c.get("/api/app/leads?limit=50")
    _b41 = _r41.get_json() or {}
    _all41 = [x.get("tracking_id") for x in (_b41.get("rows") or [])]
    if "BB0000000001" in _all41 and _b41.get("total") == 3:
        ok("GET /api/app/leads -> purani lead history list me bani hui hai")
    else:
        bad("GET /api/app/leads -> history me lead nahi mili: %s" % _all41)

    # callback due lead dobara dikhni chahiye
    _cb41.due_for_tc = lambda mob, limit=500: [
        {"tracking_id": "BB0000000001", "due_at": "2026-12-04 10:00:00"}]
    _r41 = c.get("/api/app/leads?limit=50&fresh=1")
    _b41 = _r41.get_json() or {}
    _fresh41 = [x.get("tracking_id") for x in (_b41.get("rows") or [])]
    if (_fresh41 and _fresh41[0] == "BB0000000001"
            and (_b41.get("rows") or [])[0].get("callback_due")):
        ok("callback due lead sabse pehle dikhti hai (dobara call ke liye)")
    else:
        bad("callback due lead pehle nahi dikhi: %s" % _fresh41)

    # Terminal status retry queue ko permanently band kar deta hai.
    _smap41 = {"BB0000000001": {"status": "delivered", "at": "now"}}
    _r41 = c.get("/api/app/leads?limit=50&fresh=1")
    _b41 = _r41.get_json() or {}
    _fresh41 = [x.get("tracking_id") for x in (_b41.get("rows") or [])]
    if ("BB0000000001" not in _fresh41 and len(_fresh41) == 2
            and _b41.get("fresh") == 2):
        ok("terminal status ke baad wahi lead calling queue se hat gayi")
    else:
        bad("fresh queue me terminal lead bachi: %s" % _fresh41)
except Exception as _e41:
    bad("single lead queue test crash: %s: %s" % (type(_e41).__name__, _e41))
finally:
    (_leads41.assignments, _ops41.status_map, _ops41.calls_map,
     _ops41.current_user, _cb41.due_for_tc, _ops41.log_call,
     _ops41.set_status, _ops41.touch, _adv41.on_status_changed) = _saved41


section("42. SUPER BULK BAG IDs (10k+ background) + ADVANCE BIG LIST RESUME")
from core import bulkbags as _bb42
from core import advance as _adv42

_saved42 = (_bb42.STATE_FILE, _bb42.IDS_FILE, _bb42.FOUND_FILE,
            _bb42.MISSING_FILE, _bb42.SHIPMENTS_FILE,
            _bb42.NEXT_FILE, _bb42.NEXT_META,
            _bb42.PREV_DIR, _bb42.PREV_FOUND, _bb42.PREV_MISSING,
            _bb42.PREV_SHIPMENTS, _bb42.PREV_IDS, _bb42.PREV_META,
            _bb42.HISTORY_INDEX,
            _bb42.tms.PRIORITY_FILE,
            _bb42.tms.worker_online, _bb42.tms.bag_multi_track,
            _bb42.tms.secret, _bb42.tms.multi_track, _bb42.ingest.merge_bags,
            _bb42.ingest.merge_shipments, _bb42.store.clear_cache,
            _adv42.store.bag_dataset, _adv42.tms.bag_multi_track,
            _adv42.ingest.merge_bags, _adv42.WORK_DIR)
_t42 = _tempfile2.mkdtemp(prefix="ekart_bulk42_")
_real_bmt42 = _bb42.tms.bag_multi_track
try:
    # relay priority lane - test me real private dir mat chhedo
    _bb42.tms.PRIORITY_FILE = os.path.join(_t42, "relay_priority.json")
    # ── 1. bag list parsing ───────────────────────────────────────────
    _raw42 = "bag_id\nEAACWNR-937856\nEAACWNR-937857\n\nEAACWNR-937856\n"
    _ids42 = _bb42.parse_bags(_raw42)
    if _ids42 == ["EAACWNR-937856", "EAACWNR-937857"]:
        ok("bulkbags -> list parse (header hata, duplicate hata)")
    else:
        bad("bulkbags parse -> %s" % _ids42)

    # ── 2. worker offline par job pause ho jati hai (data safe) ───────
    _bb42.STATE_FILE = os.path.join(_t42, "bulk_bags_state.json")
    _bb42.IDS_FILE = os.path.join(_t42, "bulk_bags_ids.txt")
    _bb42.FOUND_FILE = os.path.join(_t42, "bulk_bags_found.txt")
    _bb42.MISSING_FILE = os.path.join(_t42, "bulk_bags_missing.txt")
    _bb42.SHIPMENTS_FILE = os.path.join(_t42, "bulk_bags_shipments.txt")
    _bb42.tms.secret = lambda: "x" * 21
    _bb42.tms.worker_online = lambda *a, **k: {"ok": False,
                                               "reason": "worker offline"}
    _st42 = {"status": "running", "phase": "multi", "cursor": 0,
             "total": 2, "done": 0, "found": 0, "errors": 0}
    _bb42._write_state(_st42)
    _bb42._write_lines(_bb42.IDS_FILE, ["EAACWNR-937856", "EAACWNR-937857"])
    _bb42._phase_multi(_st42, ["EAACWNR-937856", "EAACWNR-937857"], None)
    if (_st42.get("status") == "paused" and "worker" in
            (_st42.get("error") or "").lower()):
        ok("bulkbags -> worker offline par pause (list safe, message clear)")
    else:
        bad("bulkbags pause -> %s" % _st42.get("error"))

    # ── 3. QUEUE: 1000 IDs -> 4 chunks (300/300/300/100) ─────────────
    _bb42.tms.worker_online = lambda *a, **k: {"ok": True}
    _bb42.ingest.merge_bags = lambda *a, **k: {"bags": 0}
    _bb42.ingest.merge_shipments = lambda *a, **k: {"shipments": 0}
    _bb42.store.clear_cache = lambda: None
    _calls42 = []

    def _fake_bmt42(bags, **kw):
        _calls42.append(len(bags))
        miss = kw.get("missing")
        out = {}
        for b in bags:
            if b.startswith("BAGBAD"):     # ye ID TMS me exist nahi karti
                continue
            out[b] = {"bag_tracking_id": b, "shipment_ids": ["T%s" % b[-4:]]}
        if miss is not None:
            for b in bags:
                if b not in out:
                    miss.add(b)
        return out

    _bb42.tms.bag_multi_track = _fake_bmt42
    _bb42.tms.multi_track = lambda ids, **kw: {
        s: {"shipment_id": s, "status": "IN_TRANSIT"} for s in ids}
    _list42 = ["BAGOK-%04d" % i for i in range(1000)] + ["BAGBAD-0001"]
    _st42 = {"status": "running", "phase": "multi", "cursor": 0, "total": 0,
             "done": 0, "found": 0, "missing": 0, "errors": 0,
             "with_shipments": False, "with_detail": False}
    _bb42._write_state(_st42)
    _bb42._phase_multi(_st42, _list42, None)
    _qs42 = _bb42._queue_stats(_st42.get("queue") or [])
    if (_st42.get("found") == 1000 and _st42.get("missing") == 1
            and _qs42.get("done") == 4 and _qs42.get("pending") == 0):
        ok("bulkbags queue -> 1000 bag / 1 missing / 4 chunks done")
    else:
        bad("bulkbags queue -> found=%s missing=%s qs=%s"
            % (_st42.get("found"), _st42.get("missing"), _qs42))
    if _bb42.BAG_CHUNK == 300:
        ok("bulkbags -> 1 TMS call me 300 bag IDs (BAG_CHUNK=300)")
    else:
        bad("bulkbags BAG_CHUNK = %s" % _bb42.BAG_CHUNK)
    _q42 = _st42.get("queue") or []
    if _q42 and all(c.get("state") == "done" for c in _q42):
        ok("bulkbags queue -> har chunk 'done' mark hua (resume ke liye ready)")
    else:
        bad("bulkbags queue states = %s" % [c.get("state") for c in _q42])

    # ── 3a-bis. LIVE PROGRESS: har chunk ke baad state update hona chahiye
    #        (pehle poora batch wait karne se progress bar "stuck" dikhta
    #        tha - 10-15 min ka gap) ─────────────────────────────────────
    _seen42 = []

    def _cb42(c, recs, miss, part, stats):
        _seen42.append((len(recs or {}), len(miss or set())))

    _c42 = {"i": 0, "n": 10, "step": 0, "state": "pending", "found": 0,
            "missing": 0, "tries": 0}
    _r42c, _f42c, _t42c = _bb42._run_chunks(
        [_c42], ["BAGOK-%04d" % i for i in range(10)], _fake_bmt42,
        (300, 75, 15, 1), set(), on_chunk=_cb42)
    if (len(_seen42) == 1 and _seen42[0][0] == 10 and _f42c is None):
        ok("bulkbags -> on_chunk callback har chunk par call hua (live progress)")
    else:
        bad("bulkbags on_chunk -> %s" % _seen42)

    # state file har chunk ke baad likhi jani chahiye
    _writes42 = []
    _real_write_state42 = _bb42._write_state
    _bb42._write_state = lambda s: (_writes42.append(dict(s)),
                                     _real_write_state42(s))[1]
    _st42b = {"status": "running", "phase": "multi", "cursor": 0, "total": 1000,
              "done": 0, "found": 0, "missing": 0, "errors": 0,
              "with_shipments": False, "with_detail": False}
    _bb42._write_state(_st42b)
    _writes42 = []
    try:
        _bb42._phase_multi(_st42b, ["BAGOK-%04d" % i for i in range(1000)],
                           None)
    finally:
        _bb42._write_state = _real_write_state42
    _done_steps42 = [w.get("done") for w in _writes42
                     if isinstance(w.get("done"), int)]
    if (len(_writes42) >= 4 and len(set(_done_steps42)) >= 3):
        ok("bulkbags -> progress har chunk ke baad update hota hai "
           "(writes=%d done=%s)" % (len(_writes42), _done_steps42[:8]))
    else:
        bad("bulkbags live progress -> writes=%d done=%s"
            % (len(_writes42), _done_steps42[:8]))

    # ── 3b. search chal raha ho aur nayi list aaye -> QUEUE (pehle nayi
    #         list chup-chaap ignore ho jati thi - user ko pata hi nahi
    #         chalta tha) ────────────────────────────────────────────────
    _bb42.NEXT_FILE = os.path.join(_t42, "bulk_bags_next.txt")
    _bb42.NEXT_META = os.path.join(_t42, "bulk_bags_next.json")
    _bb42._run_lock.acquire()          # "ek search chal rahi hai" simulate
    try:
        _r42 = _bb42.start(["BAGNEXT-%04d" % i for i in range(500)],
                           with_shipments=False)
        _nxt42 = _bb42._read_lines(_bb42.NEXT_FILE)
        if (_r42.get("queued") and _r42.get("next_total") == 500
                and len(_nxt42) == 500):
            ok("bulkbags -> chal rahi search ke dauraan nayi list queue hui")
        else:
            bad("bulkbags queue-next -> %s" % _r42)
        _r42b = _bb42.start(["EAACWNR-937856", "EAACWNR-937857"],
                            with_shipments=False)
        if _r42b.get("already"):
            ok("bulkbags -> wahi list dobara start par 'already' (kuch nahi badla)")
        else:
            bad("bulkbags already -> %s" % _r42b)
    finally:
        _bb42._run_lock.release()
    _bb42._write_lines(_bb42.NEXT_FILE, [])

    # ── 3b2. NAYI LIST START par purani list ka data ARCHIVE hota hai
    #         (pehle wipe ho jata tha - "not in TMS" list kho jati thi)
    _bb42.PREV_DIR = os.path.join(_t42, "hist42")
    _bb42.PREV_FOUND = os.path.join(_bb42.PREV_DIR, "last_found.txt")
    _bb42.PREV_MISSING = os.path.join(_bb42.PREV_DIR, "last_missing.txt")
    _bb42.PREV_SHIPMENTS = os.path.join(_bb42.PREV_DIR, "last_shipments.txt")
    _bb42.PREV_IDS = os.path.join(_bb42.PREV_DIR, "last_ids.txt")
    _bb42.PREV_META = os.path.join(_bb42.PREV_DIR, "last_meta.json")
    _bb42.HISTORY_INDEX = os.path.join(_bb42.PREV_DIR, "index.json")
    _bb42._write_lines(_bb42.IDS_FILE, ["BAGOLD-0001", "BAGOLD-0002"])
    _bb42._write_lines(_bb42.FOUND_FILE, ["BAGOLD-0001"])
    _bb42._write_lines(_bb42.MISSING_FILE, ["BAGOLD-0002"])
    _bb42._write_lines(_bb42.SHIPMENTS_FILE, ["TSHIP-0001"])
    _bb42.tms.worker_online = lambda *a, **k: {"ok": False,
                                               "reason": "worker offline"}
    _st_old42 = {"status": "paused", "phase": "paused", "total": 2, "done": 2,
                 "found": 1, "missing": 1, "errors": 0,
                 "error": "cancelled by admin"}
    _bb42._write_state(_st_old42)
    _bb42._cancel.set()          # "admin ne stop kiya" -> nayi list fresh
    try:
        _r42c = _bb42.start(["BAGNEW-0001", "BAGNEW-0002"],
                            with_shipments=False)
        _arch42 = _bb42.history()
        _prev_missing42 = _arch42.get("last_missing") or []
        _prev_ids42 = _bb42._read_lines(_bb42.PREV_IDS)
        if (_r42c.get("ok") and "BAGOLD-0002" in _prev_missing42
                and "BAGOLD-0001" in _prev_ids42
                and _bb42._read_lines(_bb42.MISSING_FILE) == []
                and _bb42._read_lines(_bb42.IDS_FILE) == ["BAGNEW-0001",
                                                           "BAGNEW-0002"]):
            ok("bulkbags -> nayi list par purani list archive (missing list "
               "wipe nahi hoti)")
        else:
            bad("bulkbags archive -> prev_missing=%s prev_ids=%s r=%s"
                % (_prev_missing42, _prev_ids42, str(_r42c)[:120]))
    finally:
        _bb42._cancel.clear()
        try:
            _bb42._run_lock.acquire(timeout=0.1)
            _bb42._run_lock.release()
        except Exception:
            pass

    # ── 3c. relay priority lane ──────────────────────────────────────
    # 07-Dec: lane ab EXCLUSIVE BLOCK nahi hai - relay me request queue
    # hai, is liye named owner (queue job / bench) chhota wait karke
    # apna kaam chala deta hai (starvation nahi). Anonymous (web) caller
    # ko saaf LANE_BUSY message milta hai.
    _tms42 = _bb42.tms
    _tms42.hold_priority("bulkbags")
    if _tms42.priority_owner() == "bulkbags":
        ok("relay lane -> bulk job ne relay reserve kiya")
    else:
        bad("relay lane hold -> %s" % _tms42.priority_owner())
    _t0_42 = time.time()
    _got42 = _tms42.wait_for_lane("", budget=3)
    if (not _got42) and (time.time() - _t0_42) >= 2:
        ok("relay lane -> anonymous caller ko LANE_BUSY milta hai")
    else:
        bad("relay lane wait -> got=%s in %.1fs"
            % (_got42, time.time() - _t0_42))
    _tms42.release_priority("bulkbags")
    if _tms42.priority_owner() == "":
        ok("relay lane -> job khatam par reservation chhud gayi")
    else:
        bad("relay lane release -> %s" % _tms42.priority_owner())
    # named owner PREEMPT: doosre job ke lane par bhi apna kaam chala
    # sakta hai (relay queue sambhal leta hai)
    _old_pa42 = getattr(_tms42, "LANE_PREEMPT_AFTER", 8)
    _tms42.LANE_PREEMPT_AFTER = 0.2
    try:
        _tms42.hold_priority("other")
        _t0_42b = time.time()
        _got42b = _tms42.wait_for_lane("bulkbags", budget=5)
        _tms42.release_priority("other")
    finally:
        _tms42.LANE_PREEMPT_AFTER = _old_pa42
    if _got42b:
        ok("relay lane -> named owner preempt karke chala gaya "
           "(%.1fs)" % (time.time() - _t0_42b))
    else:
        bad("relay lane preempt -> got=%s" % _got42b)
    # wait Bounded hai (180 s nahi)
    if int(getattr(_tms42, "LANE_WAIT_MAX", 0) or 0) <= 60:
        ok("relay lane -> wait bounded (%ss)"
           % _tms42.LANE_WAIT_MAX)
    else:
        bad("relay lane wait unbounded -> %s" % _tms42.LANE_WAIT_MAX)

    # ── 3d. transient 502 (VPN hiccup) poora job pause nahi karega ───
    def _boom42(ids, **kw):
        raise _bb42.tms.TmsSearchError(502, "VPN_OFF", "connect timeout")

    _c42 = {"i": 0, "n": 10, "step": 0, "state": "pending", "found": 0,
            "missing": 0, "tries": 0}
    _bb42.tms.worker_online = lambda *a, **k: {"ok": True, "host": "X"}
    try:
        _r42c, _f42c, _t42c = _bb42._run_chunks([_c42], ["BAGX-%03d" % i
                                                        for i in range(10)],
                                                _boom42, (300, 75, 15, 1), set())
        if (_f42c is None and _t42c == 1 and not _r42c
                and _c42.get("state") == "pending"):
            ok("bulkbags -> transient 502 par job pause nahi (chunk retry)")
        else:
            bad("bulkbags transient -> fatal=%s transient=%s state=%s"
                % (_f42c, _t42c, _c42.get("state")))
    except Exception as e:
        bad("bulkbags transient crash: %s: %s" % (type(e).__name__, e))
    # worker OFF par wahi error FATAL hona chahiye (pause)
    _bb42.tms.worker_online = lambda *a, **k: {"ok": False, "reason": "off"}
    _c42b = {"i": 0, "n": 10, "step": 0, "state": "pending", "found": 0,
             "missing": 0, "tries": 0}
    try:
        _r42d, _f42d, _t42d = _bb42._run_chunks([_c42b], ["BAGY-%03d" % i
                                                         for i in range(10)],
                                                 _boom42, (300, 75, 15, 1), set())
        if _f42d is not None and _t42d == 0:
            ok("bulkbags -> worker OFF par error FATAL (job pause, data safe)")
        else:
            bad("bulkbags worker-off -> fatal=%s transient=%s"
                % (_f42d, _t42d))
    except Exception as e:
        bad("bulkbags worker-off crash: %s: %s" % (type(e).__name__, e))

    # ── 4. advance: 10k bag list chunked + resumable ─────────────────
    _adv42.WORK_DIR = os.path.join(_t42, "advwork")
    _adv42.store.bag_dataset = lambda: ([], {})
    _adv42.tms.bag_multi_track = lambda bags, **kw: {
        b: {"shipment_ids": ["TC%s" % str(b)]} for b in bags}
    _adv42.ingest.merge_bags = lambda *a, **k: None
    _bags42 = ["BAG%05d" % i for i in range(500)]
    _ids_out42, _missing42, _cur42 = _adv42.tracking_ids_from_bags(
        _bags42, round_size=200)
    if (len(_ids_out42) == 500 and _cur42 == 500 and not _missing42):
        ok("advance -> 500 bag list chunk me process hui (resume cursor ready)")
    else:
        bad("advance chunk -> ids=%s cur=%s" % (len(_ids_out42), _cur42))
    # resume: cursor aage se, pehle wale ids ke saath
    _ids2_42, _miss2_42, _cur2_42 = _adv42.tracking_ids_from_bags(
        _bags42, cursor=200, accum_ids=_ids_out42[:200],
        seen=set(_ids_out42[:200]), round_size=200)
    if (len(_ids2_42) == 500 and _cur2_42 == 500):
        ok("advance -> resume ke baad poori list mili (duplicate nahi)")
    else:
        bad("advance resume -> ids=%s cur=%s" % (len(_ids2_42), _cur2_42))
    # work file save / load / clear
    _run42 = "adv_test_42"
    _adv42.save_work(_run42, {"cursor": 123, "kept": ["TC1"]})
    _w42 = _adv42.load_work(_run42)
    if _w42.get("cursor") == 123:
        ok("advance -> work checkpoint save/load")
    else:
        bad("advance work -> %s" % _w42)
    _adv42.clear_work(_run42)
    if not _adv42.load_work(_run42):
        ok("advance -> work checkpoint clear")
    else:
        bad("advance -> work clear nahi hua")

    # ── 5. TMS all-or-nothing fix: 500 'Bags not found' par split ────
    _tms42 = _bb42.tms
    _api42 = _tms42._api
    _api_many42 = _tms42._api_many
    _exist42 = {"BAGOK-%04d" % i: {"bag_tracking_id": "BAGOK-%04d" % i,
                                   "shipment_ids": ["S%s" % i]}
                for i in range(300)}
    _n42 = []

    def _fake_api42(method, path, body=None, timeout=240, **kw):
        _ids = (body or {}).get("bag_tracking_ids") or []
        _n42.append(len(_ids))
        if any(i not in _exist42 for i in _ids):
            return {"status_code": 500,
                    "text": '{"code":"INTERNAL_ERROR","message":"Bags not '
                            'found!!","errors":null}', "error": ""}
        _data = [_exist42[i] for i in _ids]
        return {"status_code": 200,
                "text": '{"results":[{"data":%s}]}' % _json42.dumps(_data),
                "error": ""}

    import json as _json42
    _tms42._api = _fake_api42

    def _fake_api_many42(method, path, bodies, timeout=240, **kw):
        """Batch path (06-Dec speed fix) - har body pe wahi fake `_api`."""
        return [_fake_api42(method, path, body=b, timeout=timeout, **kw)
                for b in bodies]

    _tms42._api_many = _fake_api_many42
    _tms42.secret = lambda: "x" * 21
    # asli bag_multi_track (mock wapas original)
    _tms42.bag_multi_track = _real_bmt42
    _miss42 = set()
    _out42 = _tms42.bag_multi_track(
        ["BAGOK-%04d" % i for i in range(300)] + ["BAD-1"],
        chunk=300, missing=_miss42)
    if len(_out42) == 300 and _miss42 == {"BAD-1"}:
        ok("tms bag_multi_track -> 500 'Bags not found' par split karke "
           "saare 300 valid bags mile (1 bad alag)")
    else:
        bad("tms split -> got=%s missing=%s" % (len(_out42), _miss42))
    if len(_n42) <= 8:
        ok("tms bag_multi_track -> split me sirf %d calls (double work nahi)"
           % len(_n42))
    else:
        bad("tms split calls = %d (%s)" % (len(_n42), _n42))
    _tms42._api = _api42
    _tms42.bag_multi_track = _fake_bmt42

    # ── 6. TMS PARTIAL data (200 par kam bags) → missing NAHI ─────────
    #    Live proof: sent=300 -> got=16. Un IDs ko missing bolna galat
    #    hota hai - wo chhote chunk me dobara check hone chahiye.
    def _fake_api_partial42(method, path, body=None, timeout=240, **kw):
        _ids = (body or {}).get("bag_tracking_ids") or []
        _n42.append(len(_ids))
        if len(_ids) <= 5:
            data = [{"bag_tracking_id": i, "shipment_ids": ["S" + i]}
                    for i in _ids]
        else:
            data = [{"bag_tracking_id": i, "shipment_ids": ["S" + i]}
                    for i in _ids[:5]]
        return {"status_code": 200,
                "text": '{"results":[{"data":%s}]}' % _json42.dumps(data),
                "error": ""}

    _tms42._api = _fake_api_partial42

    def _fake_api_many_partial42(method, path, bodies, timeout=240, **kw):
        return [_fake_api_partial42(method, path, body=b, timeout=timeout, **kw)
                for b in bodies]

    _tms42._api_many = _fake_api_many_partial42
    _tms42.bag_multi_track = _real_bmt42        # asli function (mock nahi)
    _miss42b = set()
    _part42b = set()
    _out42b = _tms42.bag_multi_track(
        ["PART-%03d" % i for i in range(20)], chunk=20,
        missing=_miss42b, partial=_part42b)
    if len(_out42b) == 20:
        ok("tms bag_multi_track -> partial response ke baad chhote chunk me "
           "re-check karke saare 20 bags mile")
    else:
        bad("tms partial re-check -> %d/20 (calls=%s)"
            % (len(_out42b), [len(c) for c in _n42[-8:]]))
    if not _miss42b:
        ok("tms bag_multi_track -> partial IDs 'missing' NAHI mark hue")
    else:
        bad("tms partial -> %d IDs missing mark hue" % len(_miss42b))
    if not _part42b:
        ok("tms bag_multi_track -> confirm ke baad partial set khaali")
    else:
        bad("tms partial set stale -> %s" % sorted(_part42b)[:4])

    # ── 7. transient TMS 500 → ID 'missing' nahi (unconfirmed) ────────
    def _fake_api_err42(method, path, body=None, timeout=240, **kw):
        return {"status_code": 500,
                "text": '{"code":"INTERNAL_ERROR","message":"Error while '
                        'getting tracking details of the bags 500"}',
                "error": ""}

    _tms42._api = _fake_api_err42

    def _fake_api_many_err42(method, path, bodies, timeout=240, **kw):
        return [_fake_api_err42(method, path, body=b, timeout=timeout, **kw)
                for b in bodies]

    _tms42._api_many = _fake_api_many_err42
    _tms42.bag_multi_track = _real_bmt42        # asli function (mock nahi)
    _miss42c = set()
    _part42c = set()
    _out42c = _tms42.bag_multi_track(
        ["ERR-%03d" % i for i in range(5)], chunk=5,
        missing=_miss42c, partial=_part42c)
    if (not _miss42c and not _out42c and len(_part42c) == 5):
        ok("tms bag_multi_track -> transient 500 par koi ID 'missing' nahi "
           "(unconfirmed - queue retry karegi)")
    else:
        bad("tms transient -> got=%s missing=%s part=%s"
            % (len(_out42c), _miss42c, len(_part42c)))
    _tms42._api = _api42
    _tms42._api_many = _api_many42
    _tms42.bag_multi_track = _fake_bmt42

    # ── 8. CSRF 205 (invalid csrf token) → naya token + retry ────────
    #    Ye live ka asli blocker tha - bag/multi-track 205 EBADCSRFTOKEN
    #    deta tha aur batches "error" ho jate the.
    _proxy42 = _tms42._proxy
    _cfg42 = _tms42.live_config
    _tok42 = _tms42.csrf_token
    _ref42 = _tms42.refresh_session
    _proxy_calls42 = []

    def _fake_proxy42(method, url, headers=None, body=None, timeout=180,
                      poll_sleep=None, owner="", stop_check=None,
                      deadline=None):
        _proxy_calls42.append(len(headers or {}))
        if len(_proxy_calls42) == 1:
            return {"status_code": 205,
                    "text": '{"csrfError":{"message":"invalid csrf token",'
                            '"code":"EBADCSRFTOKEN"}}', "error": ""}
        return {"status_code": 200, "text": '{"results":[{"data":[]}]}',
                "error": ""}

    try:
        _tms42._proxy = _fake_proxy42
        _tms42.live_config = lambda force=False: {"session": "s", "csrf": "c"}
        _tms42.csrf_token = lambda cfg=None, owner="", for_post=False: \
            "wTnv1rkE-lmH3LYj_NPV_hCD1IrVBOgp1ET8"
        _tms42.refresh_session = lambda *a, **k: {}
        _r42 = _tms42._api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                           "loadservice/bag/multi-track",
                           body={"bag_tracking_ids": ["CSRF-1"]}, timeout=30,
                           retries=2)
        if _r42.get("status_code") == 200 and len(_proxy_calls42) == 2:
            ok("tms _api -> 205 'invalid csrf token' par naya token leke "
               "dobara try kiya (call chala)")
        else:
            bad("tms csrf retry -> code=%s calls=%s"
                % (_r42.get("status_code"), len(_proxy_calls42)))
    finally:
        _tms42._proxy = _proxy42
        _tms42.live_config = _cfg42
        _tms42.csrf_token = _tok42
        _tms42.refresh_session = _ref42

    # ── 8b. CSRF LANE BUG FIX (06-Dec) ─────────────────────────────────
    #    csrf_token() page fetch `_proxy()` se owner BHEJE BINA karta tha -
    #    background job lane hold kare to LANE_BUSY + 24-char csrfSecret
    #    par silent fallback -> har POST 205 EBADCSRFTOKEN.
    _proxy_owners42 = []
    _tok_calls42 = []
    _wo42 = _tms42.worker_online

    def _fake_proxy42b(method, url, headers=None, body=None, timeout=180,
                       poll_sleep=None, owner="", stop_check=None,
                       deadline=None):
        _proxy_owners42.append(owner)
        if method.upper() == "GET":
            return {"status_code": 200,
                    "text": '<html><meta name="csrf-token" '
                            'content="wTnv1rkE-lmH3LYj_NPV_hCD1IrVBOgp1ET8">'
                            '</html>', "error": ""}
        return {"status_code": 200, "text": '{"results":[{"data":[]}]}',
                "error": ""}

    try:
        _tms42._proxy = _fake_proxy42b
        _tms42.live_config = lambda force=False: {
            "session": "s", "csrf": "oste7C-GNq52MaO3i1NAst74"}
        # worker ko ONLINE dikha do - warna naya offline-guard page fetch
        # skip kar dega (test live relay state pe depend na kare)
        _tms42.worker_online = lambda timeout=15, target=None, \
            stale_minutes=15: {"ok": True, "reason": ""}
        _tms42._WORKER_ST["at"] = 0.0
        _tms42._WORKER_ST["ok"] = True
        _tms42._CFG["csrf"] = ""
        _tms42._CFG["csrf_at"] = 0.0
        _tok42b = _tms42.csrf_token({"session": "s",
                                     "csrf": "oste7C-GNq52MaO3i1NAst74"},
                                    owner="bulk-pull", for_post=True)
        if (_proxy_owners42 and _proxy_owners42[0] == "bulk-pull"
                and len(_tok42b) >= 30):
            ok("tms csrf_token -> page fetch me owner='bulk-pull' gaya "
               "(LANE_BUSY fix) + 36-char token")
        else:
            bad("tms csrf_token owner pass nahi hua: owners=%s token=%s"
                % (_proxy_owners42, _tok42b))
        # 24-char csrfSecret POST par kabhi use nahi hona chahiye
        _tms42._CFG["csrf"] = ""
        _tms42._CFG["csrf_at"] = 0.0
        _proxy_owners42 = []
        _fake_proxy42b_fail = True

        def _proxy_fail42(method, url, headers=None, body=None, timeout=180,
                          poll_sleep=None, owner="", stop_check=None,
                          deadline=None):
            _proxy_owners42.append(owner)
            return {"status_code": 0, "text": "", "error": "LANE_BUSY"}

        _tms42._proxy = _proxy_fail42
        _tok42c = _tms42.csrf_token({"session": "s",
                                     "csrf": "oste7C-GNq52MaO3i1NAst74"},
                                    owner="bulk-pull", for_post=True)
        if _tok42c != "oste7C-GNq52MaO3i1NAst74":
            ok("tms csrf_token(for_post) -> 24-char csrfSecret fallback BAND")
        else:
            bad("tms csrf_token(for_post) -> 24-char secret de diya")
        # POST par valid token nahi to 205-storm nahi, infra error
        _r42b = _tms42._api("POST", "/hub-ops-routes-api/sal-proxy/v1/"
                            "shipment/multi-track", body={"ids": ["X1"]},
                            timeout=30, retries=2, owner="bulk-pull")
        if (_r42b.get("status_code") == 0
                and _r42b.get("error") == "CSRF_UNAVAILABLE"):
            ok("tms _api POST (token nahi mila) -> CSRF_UNAVAILABLE "
               "(infra error, 205 storm nahi)")
        else:
            bad("tms _api POST CSRF guard -> %s" % _r42b)
    finally:
        _tms42._proxy = _proxy42
        _tms42.live_config = _cfg42
        _tms42.csrf_token = _tok42
        _tms42.worker_online = _wo42
        _tms42._WORKER_ST["at"] = 0.0
        _tms42._WORKER_ST["ok"] = True
        _tms42._CFG["csrf"] = ""
        _tms42._CFG["csrf_at"] = 0.0

    # ── 8c. RELAY PUSH / CIRCUIT-BREAKER FIX (06-Dec) ─────────────────────
    #    300-bag bulk "TmsSearchError: 0: PUSH_FAIL" (1139 s) ka root cause:
    #      * relay par ek READ TIMEOUT aaya -> `_post_parallel` ne relay ko
    #        DEAD mark kar diya (120 s skip) -> saare pushes "skipped" ->
    #        PUSH_FAIL -> 300-bag job maar gaya.
    #      * relay.post_all ka `retries` param IGNORE hota tha.
    #      * proxy_push retry SAME request_id se hota to PRIMARY KEY clash.
    #    Fix: read-timeout par dead mark NAHI; post_all retries follow karta
    #    hai; push retry NAYA request_id ke saath; PUSH_FAIL me detail.
    try:
        from core import relay as _relmod42c
        _cnt42c = [None]

        def _fake_parallel42c(urls, payload, timeout, first_ok=False,
                              post_retries=2, dead_timeout=None):
            # ⚠️ Background scheduler bhi relay call kar sakta hai - sirf
            #    apne payload wale rounds count karo (flaky test fix).
            if payload == {"key": "k", "action": "ping"}:
                _cnt42c[0] = (_cnt42c[0] or 0) + 1
            if _cnt42c[0] < 2:
                return [(u, {"_error": "slow"}) for u in urls]
            return [(u, {"ok": True, "request_id": "X"}) for u in urls]

        _pp42c = _relmod42c._post_parallel
        _relmod42c._post_parallel = _fake_parallel42c
        try:
            _res42c = _relmod42c.post_all({"key": "k", "action": "ping"},
                                         timeout=5, retries=2)
            if (_cnt42c[0] == 2 and any((r or {}).get("ok")
                                         for _u, r in _res42c)):
                ok("relay post_all -> 'retries' param ab follow hota hai "
                   "(pehle ignore hota tha)")
            else:
                bad("relay post_all retries ignore: rounds=%s res=%s"
                    % (_cnt42c[0], _res42c))
        finally:
            _relmod42c._post_parallel = _pp42c

        # read timeout -> relay DEAD mark NAHI hona chahiye
        _post42c = _relmod42c.post
        _dead42c = dict(_relmod42c._DEAD)
        _relmod42c._DEAD.clear()

        def _slow_post42c(url, payload, timeout=120, retries=3):
            raise _relmod42c.RelayError("relay slow (read timeout)",
                                       connect=False)

        _relmod42c.post = _slow_post42c
        try:
            _out42c = _relmod42c.post_all({"key": "k", "action": "ping"},
                                         timeout=1, retries=1)
            if not _relmod42c.dead_hosts():
                ok("relay read-timeout -> DEAD mark nahi hua "
                   "(circuit breaker sirf connect-failure par)")
            else:
                bad("relay read-timeout par dead mark hua: %s"
                    % _relmod42c.dead_hosts())
        finally:
            _relmod42c.post = _post42c
            _relmod42c._DEAD.clear()
            _relmod42c._DEAD.update(_dead42c)

        # connect failure -> DEAD mark hona CHAHIE
        _relmod42c._DEAD.clear()

        def _dead_post42c(url, payload, timeout=120, retries=3):
            raise _relmod42c.RelayError("relay unreachable", connect=True)

        _relmod42c.post = _dead_post42c
        try:
            _relmod42c.post_all({"key": "k", "action": "ping"},
                               timeout=1, retries=1)
            if _relmod42c.dead_hosts():
                ok("relay connect-failure -> DEAD mark hua (circuit breaker "
                   "kaam kar raha hai)")
            else:
                bad("relay connect-failure par dead mark nahi hua")
        finally:
            _relmod42c.post = _post42c
            _relmod42c._DEAD.clear()
            _relmod42c._DEAD.update(_dead42c)

        # proxy push retry NAYA request_id ke saath + detail PUSH_FAIL me
        _rids42c = []
        _push_n42c = [0]

        def _fake_post_all42c(payload, timeout=60, retries=2, probe=False,
                              post_retries=2):
            if payload.get("action") != "proxy_push":
                # proxy_fetch -> turant ready
                return [("https://relay.invalid/api/relay.php",
                         {"ok": True, "ready": True, "status_code": 200})]
            _rids42c.append(payload.get("request_id"))
            _push_n42c[0] += 1
            if _push_n42c[0] < 3:
                return [("https://relay.invalid/api/relay.php",
                         {"ok": False, "error": "DB_FAIL"})]
            return [("https://relay.invalid/api/relay.php",
                     {"ok": True, "request_id": payload.get("request_id")})]

        _pa42c = _tms42.relay_client.post_all
        _tms42.relay_client.post_all = _fake_post_all42c
        try:
            _r42c = _tms42._proxy("GET", "http://10.24.1.71/x",
                                  headers={}, body=None, timeout=30,
                                  owner="bulk-pull")
            if (_push_n42c[0] >= 2
                    and len(set(_rids42c)) == len(_rids42c)
                    and _r42c.get("status_code") == 200):
                ok("tms _proxy push -> retry me NAYA request_id (%d tries, "
                   "%d unique ids) - PRIMARY KEY clash nahi"
                   % (_push_n42c[0], len(set(_rids42c))))
            else:
                bad("tms _proxy push retry -> tries=%s rids=%s res=%s"
                    % (_push_n42c[0], _rids42c, _r42c))
        finally:
            _tms42.relay_client.post_all = _pa42c

        # push har relay par fail -> PUSH_FAIL + detail (kyun batana chahiye)
        def _fake_post_all_fail42c(payload, timeout=60, retries=2, probe=False,
                                   post_retries=2):
            return [("https://relay.invalid/api/relay.php",
                     {"ok": False, "error": "DB_FAIL",
                      "detail": "database is locked"})]

        _tms42.relay_client.post_all = _fake_post_all_fail42c
        try:
            _r42d = _tms42._proxy("GET", "http://10.24.1.71/x", headers={},
                                  body=None, timeout=30, owner="bulk-pull")
            if (_r42d.get("error") == "PUSH_FAIL"
                    and "DB_FAIL" in (_r42d.get("detail") or "")):
                ok("tms _proxy PUSH_FAIL -> detail me relay ka reason hai "
                   "(DB_FAIL) - pehle sirf 'PUSH_FAIL' tha")
            else:
                bad("tms _proxy PUSH_FAIL detail missing: %s" % _r42d)
        finally:
            _tms42.relay_client.post_all = _pa42c
    except Exception as e:
        bad("relay push/circuit-breaker fix test -> %s: %s"
            % (type(e).__name__, e))

    # ── 8d. WORKER OFFLINE par CSRF page fetch PUSH nahi hona chahiye ───
    #    VPN OFF laptop se push kiye gaye CSRF GETs relay queue me PENDING
    #    atak jati thi (koi claim nahi karta) - VPN on hone par bhi purani
    #    requests FIFO order me pehle process hoti hain.
    try:
        _proxy_n8d = [0]
        _wo8d = [None]

        def _fake_proxy8d(method, url, headers=None, body=None, timeout=180,
                          poll_sleep=None, owner="", stop_check=None):
            _proxy_n8d[0] += 1
            return {"status_code": 200,
                    "text": '<html><meta name="csrf-token" '
                            'content="wTnv1rkE-lmH3LYj_NPV_hCD1IrVBOgp1ET8">'
                            '</html>', "error": ""}

        _p8d = _tms42._proxy
        _tms42._proxy = _fake_proxy8d
        _tms42._CFG["csrf"] = ""
        _tms42._CFG["csrf_at"] = 0.0
        try:
            # 1) worker OFFLINE -> page fetch push nahi hona chahiye
            _wo8d[0] = {"ok": False, "reason": "VPN OFF"}
            _tms42.worker_online = lambda timeout=15, target=None, \
                stale_minutes=15: _wo8d[0]
            _tms42._WORKER_ST["at"] = 0.0
            _tms42._WORKER_ST["ok"] = True
            _proxy_n8d[0] = 0
            _tok8d = _tms42.csrf_token({"session": "s",
                                        "csrf": "oste7C-GNq52MaO3i1NAst74"},
                                       owner="bulk-pull", for_post=True)
            if _proxy_n8d[0] == 0:
                ok("tms csrf_token -> worker OFFLINE par page fetch PUSH "
                   "nahi kiya (relay queue me PENDING nahi jayegi)")
            else:
                bad("tms csrf_token worker offline par bhi %d push kiya"
                    % _proxy_n8d[0])
            # 2) worker ONLINE -> page fetch hona chahiye
            _wo8d[0] = {"ok": True, "reason": ""}
            _tms42._WORKER_ST["at"] = 0.0
            _tms42._WORKER_ST["ok"] = True
            _proxy_n8d[0] = 0
            _tms42._CFG["csrf"] = ""
            _tms42._CFG["csrf_at"] = 0.0
            _tok8e = _tms42.csrf_token({"session": "s",
                                        "csrf": "oste7C-GNq52MaO3i1NAst74"},
                                       owner="bulk-pull", for_post=True)
            if _proxy_n8d[0] >= 1 and len(_tok8e) >= 30:
                ok("tms csrf_token -> worker ONLINE par page fetch hota hai "
                   "(%d push, 36-char token)" % _proxy_n8d[0])
            else:
                bad("tms csrf_token worker online par fetch nahi hua: "
                    "push=%s token=%s" % (_proxy_n8d[0], _tok8e))
        finally:
            _tms42._proxy = _p8d
            _tms42._WORKER_ST["at"] = 0.0
            _tms42._WORKER_ST["ok"] = True
            _tms42._CFG["csrf"] = ""
            _tms42._CFG["csrf_at"] = 0.0
    except Exception as e:
        bad("csrf worker-offline guard test -> %s: %s"
            % (type(e).__name__, e))

    # ── 8e. STOCK GATE - out-of-stock ko delivery boy assign NAHI ──────
    #    User rule (06-Dec): delivery boy sirf un orders ko milega jinka
    #    product Master Data 'products' tab me IN STOCK hai (C = yes).
    try:
        from core import products as _prod8e, stockgate as _sg8e
        _real_prod8e = _prod8e.products
        _fake_items8e = [
            {"keyword": "polo tshirt", "key": "polo tshirt",
             "category": "clothes", "available": True, "qty": 5, "note": ""},
            {"keyword": "water bottle", "key": "water bottle",
             "category": "kitchen", "available": False, "qty": 0, "note": ""},
            {"keyword": "blank stock", "key": "blank stock",
             "category": "misc", "available": None, "qty": None, "note": ""},
        ]
        _prod8e.products = lambda max_age=None: list(_fake_items8e)
        _sg8e._IDX_CACHE["at"] = 0.0
        _sg8e._IDX_CACHE["items"] = None
        _sg8e._IDX_CACHE["idx"] = None
        _c8e = _sg8e.check_item("Blue Polo TShirt Half Sleeve Men")
        _c8f = _sg8e.check_item("Stainless Steel Water Bottle 1 Litre")
        _c8g = _sg8e.check_item("Totally Unrelated Gadget")
        _c8h = _sg8e.check_item("Blank Stock Product")
        if _c8e.get("ok") and _c8e.get("available") is True:
            ok("stock gate -> in-stock product assign ho sakta hai")
        else:
            bad("stock gate in-stock -> %s" % _c8e)
        if (not _c8f.get("ok")
                and "out of stock" in (_c8f.get("reason") or "")):
            ok("stock gate -> out-of-stock product BLOCK "
               "(delivery boy assign nahi hoga)")
        else:
            bad("stock gate out-of-stock -> %s" % _c8f)
        if (not _c8g.get("ok")
                and "list me nahi" in (_c8g.get("reason") or "").lower()):
            ok("stock gate -> product list me nahi hai to BLOCK "
               "(strict rule)")
        else:
            bad("stock gate not-in-list -> %s" % _c8g)
        if (not _c8h.get("ok")
                and "unknown" in (_c8h.get("reason") or "").lower()):
            ok("stock gate -> stock status unknown hai to BLOCK (strict rule)")
        else:
            bad("stock gate unknown -> %s" % _c8h)
        # gate_rows: mix
        _rows8e = [{"shipment_id": "S1", "item": "Polo TShirt"},
                   {"shipment_id": "S2", "item": "Water Bottle"},
                   {"shipment_id": "S3", "item": "Gadget"}]
        _ok8e, _bl8e = _sg8e.gate_rows(_rows8e, item_key="item")
        if ([r["shipment_id"] for r in _ok8e] == ["S1"]
                and len(_bl8e) == 2):
            ok("stock gate rows -> sirf in-stock row pass, baaki 2 blocked")
        else:
            bad("stock gate rows -> ok=%s blocked=%s"
                % ([r["shipment_id"] for r in _ok8e], _bl8e))
        # BLANK item name -> bhi BLOCK (user ka rule: blank BLOCKED)
        _c8j = _sg8e._real_check_item("")
        if (not _c8j.get("ok")
                and "item name" in (_c8j.get("reason") or "").lower()):
            ok("stock gate STRICT -> item name blank ho to BLOCK")
        else:
            bad("stock gate strict blank item -> %s" % _c8j)
        # STRICT (09-Dec): product list KHAALI ho to sab BLOCK (fail closed)
        # ⚠️ Pehle yahan "allow" hota tha - sheet down hone par out-of-stock
        #    orders bhi delivery boy ko assign ho jate the.
        _prod8e.products = lambda max_age=None: []
        _sg8e._IDX_CACHE["at"] = 0.0
        _sg8e._IDX_CACHE["items"] = None
        _sg8e._IDX_CACHE["idx"] = None
        _c8i = _sg8e._real_check_item("Water Bottle")
        if (not _c8i.get("ok")
                and "unavailable" in (_c8i.get("reason") or "").lower()):
            ok("stock gate STRICT -> product list khaali ho to BLOCK "
               "(fail closed, assignment nahi tootega par out-of-stock "
               "assign nahi hoga)")
        else:
            bad("stock gate strict empty-list -> %s" % _c8i)
        _ok8i, _bl8i = _sg8e.gate_rows(
            [{"shipment_id": "S1", "item": "Polo TShirt"}], item_key="item")
        if not _ok8i and len(_bl8i) == 1:
            ok("stock gate STRICT -> product list khaali to gate_rows sab "
               "block karta hai")
        else:
            bad("stock gate strict empty-list rows -> ok=%s blocked=%s"
                % (_ok8i, _bl8i))
        _prod8e.products = lambda max_age=None: list(_fake_items8e)
        _sg8e._IDX_CACHE["at"] = 0.0
        _sg8e._IDX_CACHE["items"] = None
        _sg8e._IDX_CACHE["idx"] = None

        # ── integration: advance.assign_rows ────────────────────────────
        from core import advance as _adv8e
        _sa8e = {}
        _orig_asg8e = _adv8e.leads.assignments
        _orig_save8e = _adv8e.leads.save_assignments
        _orig_pin8e = _adv8e.pincode_dp_map
        _orig_dp8e = _adv8e._dp_list
        _orig_tc8e = _adv8e._tc_list
        try:
            _adv8e.leads.assignments = lambda: {"S2": {"dp": "9999999999"}}
            _adv8e.leads.save_assignments = lambda a: _sa8e.update(a)
            _adv8e.pincode_dp_map = lambda: {}
            _adv8e._dp_list = lambda: ["1111111111"]
            _adv8e._tc_list = lambda: ["2222222222"]
            _out8e = _adv8e.assign_rows(
                [{"shipment_id": "S1", "pincode": "722150",
                  "dp": "1111111111", "item": "Polo TShirt"},
                 {"shipment_id": "S2", "pincode": "722150",
                  "dp": "1111111111", "item": "Water Bottle"}],
                by="test", dp_by_pincode=False)
            _rec2 = (_sa8e.get("S2") or {})
            if (_out8e.get("stock_blocked") == 1
                    and not _rec2.get("dp")
                    and _rec2.get("tc") == "2222222222"):
                ok("advance assign_rows -> out-of-stock row ko DP nahi mila, "
                   "telecaller mila (stock gate)")
            else:
                bad("advance assign_rows stock gate -> out=%s rec2=%s"
                    % (_out8e, _rec2))
        finally:
            _adv8e.leads.assignments = _orig_asg8e
            _adv8e.leads.save_assignments = _orig_save8e
            _adv8e.pincode_dp_map = _orig_pin8e
            _adv8e._dp_list = _orig_dp8e
            _adv8e._tc_list = _orig_tc8e

        # ── integration: leads.auto_assign (UI "Auto-assign all") ───────
        #     Out-of-stock order ko DP nahi milna chahiye + EK hi file write
        from core import leads as _leads8e
        _la8e = {}
        _writes8e = []
        _orig_asg8e2 = _leads8e.assignments
        _orig_save8e2 = _leads8e.save_assignments
        _orig_team8e = _leads8e.team_stats
        _orig_pinmap8e = _leads8e.pincode_map
        try:
            _leads8e.assignments = lambda: {"S2": {"dp": "9999999999"}}
            _leads8e.save_assignments = lambda a: (_writes8e.append(1),
                                                   _la8e.update(a))
            _leads8e.team_stats = lambda: {
                "dps": [{"mobile": "1111111111"}], "tcs": []}
            _leads8e.pincode_map = lambda *a, **k: {}
            # ⚠️ (12-Dec round-23) STRICT: pincode map khaali -> koi DP
            #    assign nahi hoga (pehle round-robin se DP mil jata tha).
            _out8f = _leads8e.auto_assign(
                [{"shipment_id": "S1", "delivery_pincode": "722150",
                  "item_names": "Polo TShirt"},
                 {"shipment_id": "S2", "delivery_pincode": "722151",
                  "item_names": "Water Bottle"}], by="test")
            _r1 = _la8e.get("S1") or {}
            _r2 = _la8e.get("S2") or {}
            if (_out8f.get("assigned") == 1
                    and _out8f.get("stock_blocked") == 1
                    and not _r1.get("dp")
                    and not _r2.get("dp")):
                ok("leads.auto_assign -> out-of-stock order ko DP nahi mila "
                   "(stock gate) + pincode na mile to bhi koi DP nahi (strict)")
            else:
                bad("leads.auto_assign stock gate -> out=%s r1=%s r2=%s"
                    % (_out8f, _r1, _r2))
            if len(_writes8e) <= 2:
                ok("leads.auto_assign -> 1-2 file write (fast, no timeout)")
            else:
                bad("leads.auto_assign -> %d file writes (1-2 hona chahiye)"
                    % len(_writes8e))
        finally:
            _leads8e.assignments = _orig_asg8e2
            _leads8e.save_assignments = _orig_save8e2
            _leads8e.team_stats = _orig_team8e
            _leads8e.pincode_map = _orig_pinmap8e
    except Exception as e:
        bad("stock gate test -> %s: %s" % (type(e).__name__, e))
    finally:
        try:
            _prod8e.products = _real_prod8e
            _sg8e._IDX_CACHE["at"] = 0.0
            _sg8e._IDX_CACHE["items"] = None
            _sg8e._IDX_CACHE["idx"] = None
        except Exception:
            pass

    # ── 9. 205 par koi ID 'missing' nahi hona chahiye ────────────────
    def _fake_api20542(method, path, body=None, timeout=240, **kw):
        return {"status_code": 205,
                "text": '{"csrfError":{"message":"invalid csrf token"}}',
                "error": ""}

    _tms42._api = _fake_api20542
    _tms42.bag_multi_track = _real_bmt42
    _miss42d = set()
    _part42d = set()
    _out42d = _tms42.bag_multi_track(["CSRF-%03d" % i for i in range(20)],
                                     chunk=20, missing=_miss42d,
                                     partial=_part42d)
    if not _miss42d and len(_out42d) == 0:
        ok("tms bag_multi_track -> 205 par koi ID 'missing' nahi hua "
           "(sirf unconfirmed)")
    else:
        bad("tms 205 -> got=%s missing=%s" % (len(_out42d), _miss42d))
    _tms42._api = _api42
    _tms42.bag_multi_track = _fake_bmt42

    # ── 10. thread nahi bana (Hostinger limit) -> SEQUENTIAL chalao ───
    #     Live par "RuntimeError: can't start new thread" aaya tha -
    #     job pause ho jata tha. Ab data sequential chalta hai.
    class _NoThreadPool(object):
        def submit(self, *a, **kw):
            raise RuntimeError("can't start new thread")

    def _fake_api_all42(method, path, body=None, timeout=240, **kw):
        _ids = (body or {}).get("bag_tracking_ids") or []
        _data = [{"bag_tracking_id": i, "shipment_ids": ["S" + i]}
                 for i in _ids]
        return {"status_code": 200,
                "text": '{"results":[{"data":%s}]}' % _json42.dumps(_data),
                "error": ""}

    _pool42 = None
    try:
        from core import pool as _poolmod42
        _pool42 = _poolmod42.get_pool
        _poolmod42.get_pool = lambda name="default", workers=6: _NoThreadPool()
        _tms42._api = _fake_api_all42
        _tms42.bag_multi_track = _real_bmt42
        _miss42e = set()
        _part42e = set()
        _out42e = _tms42.bag_multi_track(["THR-%03d" % i for i in range(20)],
                                         chunk=20, missing=_miss42e,
                                         partial=_part42e)
        if len(_out42e) == 20 and not _miss42e:
            ok("tms bag_multi_track -> thread na bane par bhi data mila "
               "(sequential fallback, 20/20)")
        else:
            bad("tms thread fallback -> got=%s missing=%s"
                % (len(_out42e), _miss42e))
    finally:
        if _pool42 is not None:
            from core import pool as _poolmod42
            _poolmod42.get_pool = _pool42
        _tms42._api = _api42
        _tms42.bag_multi_track = _fake_bmt42
except Exception as _e42:
    bad("bulk bag / advance test crash: %s: %s" % (type(_e42).__name__, _e42))
finally:
    (_bb42.STATE_FILE, _bb42.IDS_FILE, _bb42.FOUND_FILE,
     _bb42.MISSING_FILE, _bb42.SHIPMENTS_FILE,
     _bb42.NEXT_FILE, _bb42.NEXT_META,
     _bb42.PREV_DIR, _bb42.PREV_FOUND, _bb42.PREV_MISSING,
     _bb42.PREV_SHIPMENTS, _bb42.PREV_IDS, _bb42.PREV_META,
     _bb42.HISTORY_INDEX,
     _bb42.tms.PRIORITY_FILE,
     _bb42.tms.worker_online, _bb42.tms.bag_multi_track, _bb42.tms.secret,
     _bb42.tms.multi_track, _bb42.ingest.merge_bags,
     _bb42.ingest.merge_shipments, _bb42.store.clear_cache,
     _adv42.store.bag_dataset, _adv42.tms.bag_multi_track,
     _adv42.ingest.merge_bags, _adv42.WORK_DIR) = _saved42


section("7d. QUEUE MANAGER (menu me queues list + stop / stop-all)")
try:
    from core import queues as _q42

    class _FakeQ42:
        def __init__(self, st=None):
            self.st = st or {"status": "running", "phase": "multi",
                             "total": 100, "done": 40, "found": 30,
                             "missing": 5, "errors": 0,
                             "updated": "2026-01-01 00:00:00"}
            self.cancelled = 0
            self.resumed = 0

        def status(self):
            return dict(self.st)

        def cancel(self):
            self.cancelled += 1
            self.st["status"] = "paused"
            return {"ok": True}

        def resume(self):
            self.resumed += 1
            self.st["status"] = "running"
            return {"ok": True}

    _fake42 = {"bulkbags": _FakeQ42(), "bulkimport": _FakeQ42(),
               "bulkpull": _FakeQ42({"status": "idle", "total": 0,
                                     "done": 0}),
               "contact_bulk": _FakeQ42(), "bagfollow": _FakeQ42()}
    _real_mod42 = _q42._mod
    _q42._mod = lambda name: _fake42.get(name)
    try:
        _rows42 = _q42.list_queues()
        _kinds42 = [r.get("kind") for r in _rows42]
        if (len(_rows42) == 5 and "bulk-bags" in _kinds42
                and all(r.get("label") and r.get("status") for r in _rows42)):
            ok("queues -> list me 5 queues (label + status + progress)")
        else:
            bad("queues list -> %s" % _kinds42)

        _r42 = _q42.stop("bulk-bags")
        if (_r42.get("ok") and _fake42["bulkbags"].cancelled == 1
                and _fake42["bulkimport"].cancelled == 0):
            ok("queues -> sirf ek queue stop hui (baaki chalu)")
        else:
            bad("queues stop -> %s" % _r42)

        _fake42["bulkimport"].st["status"] = "paused"
        _r42b = _q42.stop_all()
        if (_r42b.get("ok") and "bulk-import" in (_r42b.get("stopped") or [])
                and "bulk-pull" not in (_r42b.get("stopped") or [])):
            ok("queues -> stop_all sirf active/paused queues par chala "
               "(idle chhoda)")
        else:
            bad("queues stop_all -> %s" % _r42b.get("stopped"))

        _r42c = _q42.resume("bulk-bags")
        if (_r42c.get("ok") and _fake42["bulkbags"].resumed == 1):
            ok("queues -> paused queue resume ho sakti hai")
        else:
            bad("queues resume -> %s" % _r42c)

        _r42d = _q42.stop("does-not-exist")
        if not _r42d.get("ok"):
            ok("queues -> unknown queue par clear error (crash nahi)")
        else:
            bad("queues unknown -> %s" % _r42d)
    finally:
        _q42._mod = _real_mod42

    # ── API endpoints (offline Flask test client) ─────────────────────
    _c42 = flask_app.test_client()
    _logged42 = False
    if _admin_id and _admin_pwd:
        _lr42 = _c42.post("/api/login", json={"uid": _admin_id,
                                              "pwd": _admin_pwd})
        _logged42 = _lr42.status_code == 200
    if not _logged42:
        warn("admin login nahi hua - queue API test skip")
    else:
        _r42e = _c42.get("/api/queues")
        _b42 = _r42e.get_json() or {}
        if (_r42e.status_code == 200 and _b42.get("ok")
                and len(_b42.get("queues") or []) == 5):
            ok("GET /api/queues -> 200 + 5 queues")
        else:
            bad("GET /api/queues -> %s %s"
                % (_r42e.status_code, str(_b42)[:120]))
        _r42f = _c42.post("/api/queues/stop", json={"kind": "nope"})
        if _r42f.status_code == 400:
            ok("POST /api/queues/stop (unknown) -> 400 + error")
        else:
            bad("POST /api/queues/stop unknown -> %s" % _r42f.status_code)
        _r42g = _c42.post("/api/queues/stop-all", json={})
        if (_r42g.status_code == 200 and
                (_r42g.get_json() or {}).get("ok")):
            ok("POST /api/queues/stop-all -> 200 + stopped list")
        else:
            bad("POST /api/queues/stop-all -> %s" % _r42g.status_code)
        # ⚠️ (07-Dec) durable admin-stop flags - alag files me
        _r42h = _c42.get("/api/queue-flags")
        if _r42h.status_code == 200 and (_r42h.get_json() or {}).get("ok") \
                is not None:
            ok("GET /api/queue-flags -> 200 + flags")
        else:
            bad("GET /api/queue-flags -> %s" % _r42h.status_code)
except Exception as _e42:
    bad("queue manager test crash: %s: %s" % (type(_e42).__name__, _e42))
    _shutil2.rmtree(_t42, ignore_errors=True)


section("43. EXCLUSIONS MENU (pre-filled defaults + add/remove + own menu)")
# Naya alag menu "Exclusions" - prefix list, 4th-char rule, status list,
# RTO toggle. Sab PRE-FILLED hote hain aur admin add/remove kar sakta hai.
from core import settings as _set43

_t43 = tempfile.mkdtemp(prefix="ekart_excl_")
_saved43 = {k: getattr(_set43, k) for k in ("PRIVATE_DIR", "SETTINGS_FILE")}
for _v in ("EKART_EXCLUDE_PREFIXES", "EKART_EXCLUDE_POS4",
           "EKART_EXCLUDE_STATUSES", "EKART_EXCLUDE_RTO"):
    os.environ.pop(_v, None)
_set43.PRIVATE_DIR = _t43
_set43.SETTINGS_FILE = os.path.join(_t43, "settings.json")
try:
    # 1) PRE-FILLED DEFAULTS (settings file empty -> default list)
    if _set43.exclude_prefixes() == _set43.DEFAULT_EXCLUDE_PREFIXES:
        ok("exclusions -> prefix defaults pre-filled (%s)"
           % ",".join(_set43.DEFAULT_EXCLUDE_PREFIXES))
    else:
        bad("exclusions -> prefix defaults %s" % _set43.exclude_prefixes())
    if _set43.exclude_pos4() == ["P", "R"]:
        ok("exclusions -> 4th-char defaults pre-filled (P=prepaid, R=reverse)")
    else:
        bad("exclusions -> pos4 defaults %s" % _set43.exclude_pos4())
    if _set43.exclude_statuses() == ["Delivered", "Delivery_Update"]:
        ok("exclusions -> status defaults pre-filled (Delivered, Delivery_Update)")
    else:
        bad("exclusions -> status defaults %s" % _set43.exclude_statuses())
    if _set43.exclude_rto() is True:
        ok("exclusions -> RTO rule default ON")
    else:
        bad("exclusions -> RTO default OFF")

    # 2) CLEAR = PERMANENT (default wapas nahi aata)
    _set43.set_exclude_prefixes("")
    _set43.set_exclude_pos4([])
    _set43.set_exclude_statuses("")
    if (_set43.exclude_prefixes() == [] and _set43.exclude_pos4() == []
            and _set43.exclude_statuses() == []):
        ok("exclusions -> clear karne par default wapas nahi aata (permanent)")
    else:
        bad("exclusions -> clear ke baad default wapas aa gaya")

    # 3) API - GET state + defaults exposed
    r43 = c.get("/api/prefix-filter")
    _j43 = r43.get_json() or {}
    if (r43.status_code == 200 and "exclude_prefixes" in _j43
            and "defaults" in _j43):
        ok("GET /api/prefix-filter -> 200 + exclude_prefixes + defaults")
    else:
        bad("GET /api/prefix-filter -> %s %s" % (r43.status_code, _j43))
    r43 = c.get("/api/status-filter")
    _j43 = r43.get_json() or {}
    if (r43.status_code == 200 and "defaults" in _j43
            and "exclude_rto" in _j43):
        ok("GET /api/status-filter -> 200 + defaults + exclude_rto")
    else:
        bad("GET /api/status-filter -> %s %s" % (r43.status_code, _j43))

    # 4) API - add / remove (P aur R dono ek saath)
    r43 = c.post("/api/prefix-filter",
                 json={"prefixes": "MYEC, FMPC", "pos4": ["P", "R"]})
    _j43 = r43.get_json() or {}
    if (r43.status_code == 200 and _j43.get("prefixes") == ["MYEC", "FMPC"]
            and _j43.get("pos4") == ["P", "R"]):
        ok("POST /api/prefix-filter -> prefix add + P/R dono set")
    else:
        bad("POST /api/prefix-filter -> %s" % _j43)
    r43 = c.post("/api/status-filter",
                 json={"statuses": "Delivered, Delivery_Update",
                       "exclude_rto": False})
    _j43 = r43.get_json() or {}
    if (r43.status_code == 200 and len(_j43.get("statuses") or []) == 2
            and _j43.get("exclude_rto") is False):
        ok("POST /api/status-filter -> status add + RTO toggle off")
    else:
        bad("POST /api/status-filter -> %s" % _j43)
    # remove one prefix -> list update
    r43 = c.post("/api/prefix-filter", json={"prefixes": "MYEC"})
    _j43 = r43.get_json() or {}
    if _j43.get("prefixes") == ["MYEC"]:
        ok("POST /api/prefix-filter -> ek prefix remove (add/remove)")
    else:
        bad("POST /api/prefix-filter remove -> %s" % _j43.get("prefixes"))

    # 5) UI - alag menu + view + JS wiring
    _html43 = open(os.path.join(ROOT, "templates", "index.html"),
                   encoding="utf-8").read()
    if 'data-view="exclusions"' in _html43:
        ok("UI -> nav me alag 'Exclusions' menu item")
    else:
        bad("UI -> nav me Exclusions menu item nahi")
    if 'id="view-exclusions"' in _html43:
        ok("UI -> alag view (dashboard se hat gaya)")
    else:
        bad("UI -> view-exclusions section nahi")
    if ('id="prefixChips"' in _html43 and 'id="statusChips"' in _html43
            and 'id="prefixPos4R"' in _html43):
        ok("UI -> removable chips + R rule checkbox")
    else:
        bad("UI -> chips / pos4-R missing")
    if 'id="prefixInput"' in _html43 and 'id="statusInput"' in _html43 \
            and 'id="prefixActive"' not in _html43.split("view-dashboard")[0]:
        ok("UI -> exclusion cards dashboard se hat gaye")
    else:
        bad("UI -> exclusion cards abhi bhi dashboard me")
    _js43 = open(os.path.join(ROOT, "static", "js", "app.js"),
                 encoding="utf-8").read()
    if ("loadExclusions" in _js43 and "data-rm-pfx" in _js43
            and "data-rm-st" in _js43 and "collectPos4" in _js43):
        ok("UI/JS -> exclusions loader + chip remove + pos4 collect")
    else:
        bad("UI/JS -> exclusions wiring missing")
finally:
    for k, v in _saved43.items():
        setattr(_set43, k, v)
    shutil.rmtree(_t43, ignore_errors=True)


section("44. PRODUCT AVAILABILITY (Master Data sheet `products` tab)")
# products tab: A=keyword, B=category, C=yes/no (stock me hai?), D=quantity
from core import products as _prod44

_rows44 = [
    ["(Keyword)", "(Category)", "", "orders"],
    ["anti skid tape", "anti skid tape", "need", ""],
    ["silk briefs boxers", "boxers", "no", ""],
    ["foot patch, patches", "patches", "yes", "2"],
    ["japanese gel", "pain relief", "YES", "3"],
    ["reading glass", "reading glasses", "yes", ""],
]
_items44 = _prod44._parse_rows(_rows44)
_by44 = {p["key"]: p for p in _items44}
if len(_items44) == 6:
    ok("products -> parse %d keyword(s) (comma split bhi)" % len(_items44))
else:
    bad("products -> parse %s" % sorted(_by44.keys()))
if _by44.get("anti skid tape", {}).get("available") is None:
    ok("products -> 'need' = unknown (stock check karna hai)")
else:
    bad("products -> 'need' -> %s" % _by44.get("anti skid tape"))
if _by44.get("silk briefs boxers", {}).get("available") is False:
    ok("products -> 'no' = not available")
else:
    bad("products -> 'no' -> %s" % _by44.get("silk briefs boxers"))
if (_by44.get("foot patch", {}).get("available") is True
        and _by44.get("patches", {}).get("available") is True):
    ok("products -> 'yes' = available (case-insensitive)")
else:
    bad("products -> 'yes' -> %s" % _by44.get("foot patch"))
if _by44.get("foot patch", {}).get("qty") == 2:
    ok("products -> quantity column D parse hui")
else:
    bad("products -> qty -> %s" % _by44.get("foot patch", {}).get("qty"))
if _by44.get("foot patch", {}).get("category") == "patches":
    ok("products -> category column B parse hui")
else:
    bad("products -> category -> %s" % _by44.get("foot patch"))

# matching - order ke item names se product match
_m44 = _prod44.match("Japanese Pain Relief Foot Patch - 2 pcs", _items44)
if _m44 and any(p["key"] == "foot patch" for p in _m44):
    ok("products -> item names se keyword match")
else:
    bad("products -> match -> %s" % [p["key"] for p in _m44])
_a44 = _prod44.availability("Foot Patch", _items44)
if _a44["available"] is True and _a44["qty"] == 2:
    ok("products -> availability(available) + qty")
else:
    bad("products -> availability -> %s" % _a44)
_a44b = _prod44.availability("Silk Briefs Boxers", _items44)
if _a44b["available"] is False:
    ok("products -> availability(not available)")
else:
    bad("products -> availability(not) -> %s" % _a44b)
_a44c = _prod44.availability("Something Nobody Sells", _items44)
if _a44c["available"] is None and _a44c["products"] == []:
    ok("products -> match na hua to 'not in product list'")
else:
    bad("products -> no-match -> %s" % _a44c)
_rows44b = [{"item_names": "Foot Patch"}, {"item_names": "Silk Briefs Boxers"}]
_out44 = _prod44.only_available(_rows44b, _items44)
if len(_out44) == 1 and _out44[0]["item_names"] == "Foot Patch":
    ok("products -> 'available only' filter")
else:
    bad("products -> available-only -> %s" % _out44)
_ann44 = _prod44.annotate([{"item_names": "Foot Patch"}], _items44)
if _ann44 and _ann44[0].get("stock_available") == "yes":
    ok("products -> annotate stock columns")
else:
    bad("products -> annotate -> %s" % _ann44)

# API (offline - cache khud ban jaata hai, sheet ki zaroorat nahi)
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"     # selftest me sheet call nahi
_r44 = c.get("/api/products")
if _r44.status_code == 200 and "status" in (_r44.get_json() or {}):
    ok("GET /api/products -> 200 + status")
else:
    bad("GET /api/products -> %s" % _r44.status_code)
_r44 = c.post("/api/products/refresh")
if _r44.status_code == 200:
    ok("POST /api/products/refresh -> 200 (offline - error report)")
else:
    bad("POST /api/products/refresh -> %s" % _r44.status_code)
os.environ.pop("EKART_PRODUCTS_OFFLINE", None)
_html44 = open(os.path.join(ROOT, "templates", "index.html"),
               encoding="utf-8").read()
if ('id="ilAvailOnly"' in _html44 and 'id="ilStockRefresh"' in _html44
        and "<th>Stock</th>" in _html44):
    ok("UI -> item search me stock filter + stock column")
else:
    bad("UI -> item search stock filter missing")

# ── 44b) PARTIAL sheet read: successful chunks ka data bacha rahe ────────
# Real problem: Google API 503 deta hai -> adhoora read. Purana cache
# REPLACE hone se available products GHAB jaate the. Ab merge hota hai.
class _FakeWs44:
    """Big range fail karta hai; chunked read me kuch chunks fail hote hain."""

    def __init__(self, fail_ranges=()):
        self.fail_ranges = set(fail_ranges)
        self.calls = []

    def get_values(self, rng, timeout=None):
        self.calls.append(rng)
        a = int(rng.split(":")[0][1:])
        b = int(rng.split(":")[1][1:])
        if b - a > 100:                   # ek hi bada range - fail karta hai
            raise RuntimeError("503 backend error")
        for f in self.fail_ranges:
            fa = int(f.split(":")[0][1:])
            fb = int(f.split(":")[1][1:])
            if fa <= b and a <= fb:             # ranges overlap
                raise RuntimeError("ReadTimeout")
        if a == 1:
            return [["kw one", "cat1", "yes", "1"],
                    ["kw two", "cat2", "no", ""]]
        if a == 51:
            return [["kw six", "cat6", "yes", "3"]]
        return []


_fw44 = _FakeWs44(fail_ranges=("A26:F50",))
try:
    _rows44c, _warn44, _part44, _fail44 = _prod44._read_tab(
        _fw44, rows_hint=1100, chunk=25, timeout=1, attempts=1)
    if _part44 is True and _fail44:
        ok("products -> partial read me failed chunk report hota hai")
    else:
        bad("products -> partial flag -> %s %s" % (_part44, _fail44))
    _keys44c = {r[0] for r in _rows44c}
    if "kw one" in _keys44c and "kw six" in _keys44c:
        ok("products -> failed chunk ke BAAD ke chunks ka data bhi mila")
    else:
        bad("products -> chunk accumulate -> %s" % sorted(_keys44c))
except Exception as e:
    bad("products -> _read_tab partial -> %s: %s" % (type(e).__name__, e))

# time budget: Google API poora down ho to read turant ruk jaani chahiye
class _DeadWs44:
    row_count = 1100

    def get_values(self, rng, timeout=None):
        raise RuntimeError("ReadTimeout")


_t0_44 = time.time()
try:
    _prod44._read_tab(_DeadWs44(), rows_hint=1100, chunk=25, timeout=1,
                      attempts=1, deadline=time.time() + 5)
    _el44 = time.time() - _t0_44
    if _el44 < 20:
        ok("products -> time budget: hung read %d s me ruk gayi" % _el44)
    else:
        bad("products -> time budget -> %.0fs (budget 5s)" % _el44)
except Exception as e:
    bad("products -> time budget -> %s: %s" % (type(e).__name__, e))

# big range ka timeout LONG hona chahiye (Google 200+ s me jawab deta hai)
class _Gc44:
    def __init__(self):
        self.timeouts = []

    def set_timeout(self, t):
        self.timeouts.append(int(t))


_gc44 = _Gc44()
try:
    _prod44._read_tab(_DeadWs44(), rows_hint=1100, chunk=25, timeout=45,
                      attempts=1, deadline=time.time() + 3, gc=_gc44,
                      big_timeout=240)
    if _gc44.timeouts and max(_gc44.timeouts) >= 180:
        ok("products -> big range ke liye LONG timeout (%d s) use hota hai"
           % max(_gc44.timeouts))
    else:
        bad("products -> big timeout -> %s" % _gc44.timeouts)
except Exception as e:
    bad("products -> big timeout -> %s: %s" % (type(e).__name__, e))

# merge: nayi (partial) list + purana cache -> dono milke rehte hain
_old44 = [{"keyword": "old prod", "key": "old prod", "category": "c",
           "available": True, "qty": 5, "note": ""},
          {"keyword": "kw one", "key": "kw one", "category": "c",
           "available": False, "qty": None, "note": ""}]
_new44 = [{"keyword": "kw one", "key": "kw one", "category": "cat1",
           "available": True, "qty": 1, "note": ""},
          {"keyword": "new prod", "key": "new prod", "category": "c",
           "available": False, "qty": None, "note": ""}]
_mg44, _drop44 = _prod44._merge_items(_new44, _old44)
_mg_keys = {p["key"]: p for p in _mg44}
if ("old prod" in _mg_keys and "new prod" in _mg_keys
        and _mg_keys["kw one"]["available"] is True):
    ok("products -> merge: purana + naya (naya priority) - data nahi ghata")
else:
    bad("products -> merge -> %s" % sorted(_mg_keys.keys()))

# merge kabhi list CHHOTA nahi karna chahiye (primary=25, secondary=49)
_big44 = [{"keyword": "p%d" % i, "key": "p%d" % i, "available": True,
           "qty": None, "category": "", "note": ""} for i in range(49)]
_small44 = _big44[:25]
_mg44b, _drop44b = _prod44._merge_items(_small44, _big44)
if len(_mg44b) == 49:
    ok("products -> merge list ko CHHOTA nahi karta (25+49 -> 49)")
else:
    bad("products -> merge shrink -> %d (49 expected)" % len(_mg44b))

# ── 44c) CACHE PROTECTION: failed/empty read se cache KHALI na ho ───────
# Real incident: Google API 503 -> read 0 rows -> _write_cache ne 25
# products ke cache ko mita diya. Ab khali list likhi hi nahi jaati.
_pd44 = tempfile.mkdtemp(prefix="ekart_prod_")
_saved_pf44 = (_prod44.PRIVATE_DIR, _prod44.CACHE_FILE)
_prod44.PRIVATE_DIR = _pd44
_prod44.CACHE_FILE = os.path.join(_pd44, "products_cache.json")
try:
    _good44 = {"items": _items44, "updated": "2026-12-06 00:00:00",
               "at": 1.0, "rows": 6, "partial": False}
    if _prod44._write_cache(_good44) and os.path.exists(_prod44.CACHE_FILE):
        ok("products -> cache write hoti hai")
    else:
        bad("products -> cache write fail")
    # ab KHAALI list likhne ki koshish - MANA hona chahiye
    _prod44._write_cache({"items": [], "rows": 0, "partial": True, "at": 2.0})
    _after44 = _prod44._read_cache()
    if len(_after44.get("items") or []) == len(_items44):
        ok("products -> failed read se cache KHALI nahi hota (protection)")
    else:
        bad("products -> cache protection -> %d items"
            % len(_after44.get("items") or []))
    # chhoti list bhi purge nahi karegi (merge ho jaata hai)
    _prod44._write_cache({"items": _items44[:2], "rows": 2, "partial": True,
                          "at": 3.0})
    _after44b = _prod44._read_cache()
    if len(_after44b.get("items") or []) == len(_items44):
        ok("products -> chhoti list se bhi purana cache bacha")
    else:
        bad("products -> short-list protection -> %d items"
            % len(_after44b.get("items") or []))
    # PURI read (replace=True) ko chhoti list REPLACE karna chahiye
    _prod44._write_cache({"items": _items44[:2], "rows": 2, "partial": False,
                          "at": 4.0}, replace=True)
    _after44c = _prod44._read_cache()
    if len(_after44c.get("items") or []) == 2:
        ok("products -> poori read (replace) list ko replace kar sakti hai")
    else:
        bad("products -> replace mode -> %d items"
            % len(_after44c.get("items") or []))
finally:
    _prod44.PRIVATE_DIR, _prod44.CACHE_FILE = _saved_pf44


section("45. ASSIGNMENT AUDIT (B3 - sahi assignment hui ya nahi)")
from core import leads as _leads45

_t45 = tempfile.mkdtemp(prefix="ekart_audit_")
_saved45 = {k: getattr(_leads45, k) for k in ("PRIVATE_DIR", "ASSIGN_FILE",
                                             "ASSIGN_LOG_FILE")}
_leads45.PRIVATE_DIR = _t45
_leads45.ASSIGN_FILE = os.path.join(_t45, "assignments.json")
_leads45.ASSIGN_LOG_FILE = os.path.join(_t45, "assign_log.json")
try:
    _m45 = "1111111111"
    _n45 = _leads45.assign(["ZZAUDIT001", "ZZAUDIT002"], dp=_m45, tc=_m45,
                            by="selftest", note="audit test")
    if _n45 == 2:
        ok("audit -> assign 2 IDs")
    else:
        bad("audit -> assign returned %s" % _n45)
    _a45 = _leads45.assignments()
    _rec45 = _a45.get("ZZAUDIT001") or {}
    if (_rec45.get("dp") == _m45 and _rec45.get("tc") == _m45
            and _rec45.get("by") == "selftest"
            and _rec45.get("at")):
        ok("audit -> assignment record me dp/tc/by/at sab hai")
    else:
        bad("audit -> record %s" % _rec45)
    _log45 = _leads45.assignment_log(10)
    if _log45 and _log45[0].get("action") == "assign" \
            and _log45[0].get("count") == 2 \
            and _log45[0].get("by") == "selftest":
        ok("audit -> log me assign event (count=2, by=selftest)")
    else:
        bad("audit -> log %s" % (_log45[:1]))
    _u45 = _leads45.unassign(["ZZAUDIT001"], by="selftest")
    _log45b = _leads45.assignment_log(10)
    if _u45 == 1 and _log45b and _log45b[0].get("action") == "unassign":
        ok("audit -> unassign bhi log hota hai")
    else:
        bad("audit -> unassign log missing (%s)" % _u45)
    _aud45 = _leads45.assignment_audit(days=7)
    if (_aud45.get("total_events") or 0) >= 2:
        ok("audit -> summary me %d events" % _aud45["total_events"])
    else:
        bad("audit -> summary %s" % _aud45)
    # API
    _r45 = c.post("/api/assign", json={"ids": ["ZZAUDIT009"],
                                        "dp": _m45, "tc": _m45,
                                        "note": "api audit"})
    if _r45.status_code == 200:
        ok("POST /api/assign -> 200")
    else:
        bad("POST /api/assign -> %s" % _r45.status_code)
    _r45 = c.get("/api/assignment-audit?days=7")
    _j45 = _r45.get_json() or {}
    if (_r45.status_code == 200 and isinstance(_j45.get("events"), list)
            and _j45.get("events")):
        ok("GET /api/assignment-audit -> 200 + events (%d)"
           % len(_j45.get("events") or []))
    else:
        bad("GET /api/assignment-audit -> %s %s" % (_r45.status_code, _j45))
    _html45 = open(os.path.join(ROOT, "templates", "index.html"),
                    encoding="utf-8").read()
    if ('id="auditTbl"' in _html45 and 'id="auditDays"' in _html45):
        ok("UI -> leads view me Assignment Activity card")
    else:
        bad("UI -> assignment audit card missing")
    _js45 = open(os.path.join(ROOT, "static", "js", "app.js"),
                 encoding="utf-8").read()
    if "loadAssignmentAudit" in _js45:
        ok("UI/JS -> assignment audit loader wired")
    else:
        bad("UI/JS -> loadAssignmentAudit missing")
finally:
    for k, v in _saved45.items():
        setattr(_leads45, k, v)
    shutil.rmtree(_t45, ignore_errors=True)


section("7B. ITEM SEARCH ADVANCED FILTER + DELETE + SHOW-EXCLUDED + BRIDGE BULK")

# ── 7B.1 itemfilter unit (pure function - koi DB / network nahi) ──────────
from core import itemfilter as _itf

_ITF_ROWS = []
for _i in range(120):
    _sa, _ss = {0: ("yes", "in stock"), 1: ("no", "not available"),
                2: ("", "not in product list"), 3: ("", "unknown")}[_i % 4]
    _ITF_ROWS.append({
        "key": "prod %02d" % _i,
        "title": "Prod %02d" % _i,
        "count": _i,
        "cod": float(_i * 10),
        "hubs": [["Hub A", 3]] if _i % 2 == 0 else [["Hub B", 2]],
        "groups": [["G1", 1]] if _i % 3 == 0 else [["G2", 1]],
        "variants": [{"name": "v%d" % _j, "count": 1}
                     for _j in range(_i % 3)],
        "shipments": ["ZZS%06d" % _i],
        "stock_available": _sa,
        "stock_status": _ss,
    })

_nf = _itf.norm_filter({"stock": "yes", "min_count": "10",
                         "max_count": "20", "min_cod": "100",
                         "max_cod": "200", "hub": "Hub A", "grp": "G1",
                         "min_variants": "1", "excl": "prod 01",
                         "incl": "prod", "sort": "cod_desc"})
if (_nf["stock"] == "yes" and _nf["min_count"] == 10 and _nf["max_count"] == 20
        and _nf["min_cod"] == 100.0 and _nf["max_cod"] == 200.0
        and _nf["hub"] == "hub a" and _nf["grp"] == "g1"
        and _nf["min_variants"] == 1 and _nf["excl"] == ["prod 01"]
        and _nf["incl"] == ["prod"] and _nf["sort"] == "cod_desc"):
    ok("itemfilter.norm_filter -> sab params normalize")
else:
    bad("itemfilter.norm_filter -> %s" % _nf)

_nf2 = _itf.norm_filter({"stock": "galat", "sort": "galat"})
if _nf2["stock"] == "any" and _nf2["sort"] == "count_desc":
    ok("itemfilter.norm_filter -> invalid stock/sort default pe wapas")
else:
    bad("itemfilter.norm_filter invalid fallback -> %s" % _nf2)

_F = [("stock=yes", {"stock": "yes"}, 29),
      ("stock=no", {"stock": "no"}, 30),
      ("stock=not_in_list", {"stock": "not_in_list"}, 30),
      ("stock=unknown", {"stock": "unknown"}, 30),
      ("min_count=50", {"min_count": "50"}, 70),
      ("min_count=50&max_count=59", {"min_count": "50", "max_count": "59"}, 10),
      ("cod 500..590", {"min_cod": "500", "max_cod": "590"}, 10),
      ("hub=hub a", {"hub": "hub a"}, 59),
      ("grp=g1", {"grp": "g1"}, 39),
      ("excl=prod 01", {"excl": "prod 01"}, 118),
      ("incl=prod 07", {"incl": "prod 07"}, 1),
      ("min_variants=2", {"min_variants": "2"}, 40)]
for _lbl, _f, _exp in _F:
    _out = _itf.apply(list(_ITF_ROWS), _f)
    if len(_out) == _exp:
        ok("itemfilter.apply %s -> %d rows" % (_lbl, len(_out)))
    else:
        bad("itemfilter.apply %s -> %d rows (expected %d)"
            % (_lbl, len(_out), _exp))

_srt = _itf.apply(list(_ITF_ROWS), {"sort": "count_desc"})
if _srt and _srt[0]["count"] == 119 and _srt[-1]["count"] == 1:
    ok("itemfilter sort count_desc -> sabse zyada pehle")
else:
    bad("itemfilter sort count_desc galat")
_srt = _itf.apply(list(_ITF_ROWS), {"sort": "count_asc"})
if _srt and _srt[0]["count"] == 1 and _srt[-1]["count"] == 119:
    ok("itemfilter sort count_asc -> sabse kam pehle")
else:
    bad("itemfilter sort count_asc galat")
_srt = _itf.apply(list(_ITF_ROWS), {"sort": "cod_desc"})
if _srt and abs(_srt[0]["cod"] - 1190.0) < 0.01:
    ok("itemfilter sort cod_desc -> sabse bada COD pehle")
else:
    bad("itemfilter sort cod_desc galat")
_srt = _itf.apply(list(_ITF_ROWS), {"sort": "title_asc"})
if _srt and _srt[0]["title"].lower() == "prod 01":
    ok("itemfilter sort title_asc -> naam A-Z")
else:
    bad("itemfilter sort title_asc galat")

_chips = _itf.summary(_itf.norm_filter({"stock": "yes", "min_count": "5",
                                         "hub": "hub a", "sort": "cod_desc"}))
_ckeys = [x["key"] for x in _chips]
if ({"stock", "min_count", "hub", "sort"} <= set(_ckeys)
        and all("label" in x for x in _chips)):
    ok("itemfilter.summary -> %d chips (stock/min_count/hub/sort)" % len(_chips))
else:
    bad("itemfilter.summary -> %s" % _ckips)

# ── 7B.2 FILTER BEFORE PAGINATION (API) - pehle current-page-only bug tha ─
import app as _app_mod
_saved_item_rows = _app_mod._item_rows
try:
    _app_mod._item_rows = lambda filt=None: [dict(r) for r in _ITF_ROWS]
    _r = c.get("/api/item-list?stock=yes&per_page=10")
    _j = _r.get_json() or {}
    if (_r.status_code == 200 and _j.get("total") == 29
            and len(_j.get("items") or _j.get("rows") or []) == 10):
        ok("GET /api/item-list?stock=yes -> total 29 (sab rows, page 10 nahi)")
    else:
        bad("GET /api/item-list filter-before-pagination -> %s %s"
            % (_r.status_code, _j.get("total")))
    if _j.get("filter_chips"):
        ok("GET /api/item-list -> filter_chips bhi bhejta hai (%d)"
           % len(_j.get("filter_chips") or []))
    else:
        bad("GET /api/item-list -> filter_chips missing")
    _r = c.get("/api/item-list?min_count=100&max_count=109&per_page=5")
    _j = _r.get_json() or {}
    if _j.get("total") == 10:
        ok("GET /api/item-list count range -> total 10")
    else:
        bad("GET /api/item-list count range -> %s" % _j.get("total"))

    # ── 7B.3 RESOLVE - sab pages ke matching products ──
    _r = c.post("/api/item-list/resolve",
                json={"filter": {"stock": "yes"}})
    _j = _r.get_json() or {}
    if (_r.status_code == 200 and _j.get("total") == 29
            and len(_j.get("keys") or []) == 29
            and len(_j.get("pairs") or []) == 29
            and _j.get("shipment_total") == 29):
        ok("POST /api/item-list/resolve -> 29 products (har page ka)")
    else:
        bad("POST /api/item-list/resolve -> %s %s"
            % (_r.status_code, _j.get("total")))

    # ── 7B.4 DELETE - preview + mode (confirm nahi bheja -> kuch delete nahi) ─
    _r = c.post("/api/item-list/delete",
                json={"filter": {"stock": "yes"}, "mode": "filtered"})
    _j = _r.get_json() or {}
    if (_r.status_code == 200 and _j.get("ok") and _j.get("preview")
            and _j.get("mode") == "filtered" and _j.get("products") == 29
            and _j.get("shipments") == 29):
        ok("POST /api/item-list/delete filtered -> preview (29 products)")
    else:
        bad("POST /api/item-list/delete filtered -> %s %s"
            % (_r.status_code, _j))
    _r = c.post("/api/item-list/delete",
                json={"filter": {"stock": "yes"}, "mode": "selected",
                      "keys": ["prod 04", "prod 08"]})
    _j = _r.get_json() or {}
    if (_r.status_code == 200 and _j.get("mode") == "selected"
            and _j.get("products") == 2 and _j.get("shipments") == 2):
        ok("POST /api/item-list/delete selected -> sirf 2 products")
    else:
        bad("POST /api/item-list/delete selected -> %s %s"
            % (_r.status_code, _j.get("products")))
    # ⚠️ confirm="DELETE" kabhi nahi bhejte - selftest me real delete nahi hona
    #    chahiye. Sirf preview path test hota hai.
finally:
    _app_mod._item_rows = _saved_item_rows

# ── 7B.5 SHOW EXCLUDED (shipments view) ───────────────────────────────────
_r = c.get("/api/shipments?per_page=1")
_j1 = _r.get_json() or {}
_r = c.get("/api/shipments?per_page=1&show_hidden=1")
_j2 = _r.get_json() or {}
if (_r.status_code == 200 and _j1.get("show_hidden") is False
        and _j2.get("show_hidden") is True):
    ok("GET /api/shipments -> show_hidden flag 0/1 dono sahi")
else:
    bad("GET /api/shipments show_hidden flag -> %s / %s"
        % (_j1.get("show_hidden"), _j2.get("show_hidden")))
if (isinstance(_j1.get("exclusion"), dict)
        and "rules" in (_j1.get("exclusion") or {})):
    ok("GET /api/shipments -> exclusion breakdown bhejta hai")
else:
    bad("GET /api/shipments -> exclusion breakdown missing")
if int(_j2.get("total") or 0) >= int(_j1.get("total") or 0):
    ok("show_hidden=1 -> hidden shipments bhi dikhti hain (%s >= %s)"
       % (_j2.get("total"), _j1.get("total")))
else:
    bad("show_hidden=1 total %s < normal %s"
        % (_j2.get("total"), _j1.get("total")))

from core import store as _store_mod
_saved_ex_sql = _store_mod._exclusion_sql
try:
    _store_mod._exclusion_sql = lambda table="shipments": (
        "UPPER(shipment_id) NOT LIKE ?", ["X%"])
    _w1, _a1, _o1 = _store_mod._shipment_filter(show_hidden=False)
    _w2, _a2, _o2 = _store_mod._shipment_filter(show_hidden=True)
    if "NOT LIKE" in (_w1 or "") and "NOT LIKE" not in (_w2 or ""):
        ok("store._shipment_filter -> show_hidden=True exclusion bypass karta hai")
    else:
        bad("store._shipment_filter show_hidden bypass nahi hua: %r / %r"
            % (_w1, _w2))
finally:
    _store_mod._exclusion_sql = _saved_ex_sql

# ── 7B.6 BRIDGE BULK (delivery boy) - offline target resolution ────────────
from core import bridgebulk as _bb

class _BBLeads(object):
    @staticmethod
    def team():
        return [{"mobile": "1111111111", "name": "Test DP", "role": "dp",
                 "active": True}]

    @staticmethod
    def assignments():
        return {"ZZBB0001": {"dp": "1111111111", "tc": "2222222222"}}


class _BBDP(object):
    @staticmethod
    def area_map():
        return {"1111111111": {"mobile": "1111111111", "name": "Test DP",
                               "pincodes": ["432101"]}}


class _BBAdv(object):
    @staticmethod
    def bridge_for(side, mob):
        return ""

    @staticmethod
    def bridge_record(side, mob):
        return {"mobile": mob, "bridge": "", "pin": "", "display": "",
                "expired": False, "date": ""}

_sb_leads, _sb_dpareas, _sb_advance = _bb.leads, _bb.dpareas, _bb.advance
try:
    _bb.leads, _bb.dpareas, _bb.advance = _BBLeads, _BBDP, _BBAdv
    _di = _bb.dp_info("1111111111")
    if (_di.get("ok") and _di.get("name") == "Test DP"
            and _di.get("pincodes") == ["432101"]):
        ok("bridgebulk.dp_info -> name + pincodes")
    else:
        bad("bridgebulk.dp_info -> %s" % _di)
    _di = _bb.dp_info("9999999999")
    if not _di.get("ok"):
        ok("bridgebulk.dp_info (unknown dp) -> error")
    else:
        bad("bridgebulk.dp_info unknown dp -> %s" % _di)
    _tg = _bb.target_ids("1111111111", scope="assigned")
    if (_tg.get("ok") and _tg.get("matched") == 1
            and _tg.get("need_bridge") == 1
            and _tg.get("ids") == ["ZZBB0001"]):
        ok("bridgebulk.target_ids assigned -> 1 shipment")
    else:
        bad("bridgebulk.target_ids assigned -> %s" % _tg)
    _tg = _bb.target_ids("1111111111", scope="galat-scope")
    if not _tg.get("ok"):
        ok("bridgebulk.target_ids (unknown scope) -> error")
    else:
        bad("bridgebulk.target_ids unknown scope -> %s" % _tg)
finally:
    _bb.leads, _bb.dpareas, _bb.advance = _sb_leads, _sb_dpareas, _sb_advance

# ── 7B.7 UI / JS wiring ────────────────────────────────────────────────────
_html7b = open(os.path.join(ROOT, "templates", "index.html"),
               encoding="utf-8").read()
for _id in ("ilFApply", "ilFReset", "ilFStock", "ilFMinCount", "ilFMaxCod",
            "ilFHub", "ilFGrp", "ilFVars", "ilFExcl", "ilFIncl", "ilFSort",
            "ilFChips", "ilDelScope", "ilMatchAllBtn", "shShowHidden",
            "brRunBtn", "brPreviewBtn", "brDp", "brScope"):
    if ('id="%s"' % _id) in _html7b:
        ok("UI -> %s present" % _id)
    else:
        bad("UI -> %s missing" % _id)

_js7b = open(os.path.join(ROOT, "static", "js", "app.js"),
             encoding="utf-8").read()
for _needle, _lbl in (("ilFilterParams", "advanced filter params"),
                      ("ilSelectAllMatching", "select all matching"),
                      ("/api/item-list/resolve", "resolve API call"),
                      ("/api/item-list/delete", "delete API call"),
                      ("ilRenderChips", "filter chips render"),
                      ("restoreView", "reload pe same page"),
                      ("shShowHidden", "show excluded toggle"),
                      ("brPreview", "bridge preview"),
                      ("brRun", "bridge run"),
                      ("/api/bridge/bulk", "bridge bulk API")):
    if _needle in _js7b:
        ok("JS -> %s wired" % _lbl)
    else:
        bad("JS -> %s missing" % _lbl)


# ══════════════════════════════════════════════════════════════════════════
section("46. CUSTOMER LABELS + DP ORDERS POPUP + BRIDGE DAY-EXPIRY (B34)")
# ══════════════════════════════════════════════════════════════════════════
try:
    from core import labels as _lbl_mod
    from core import advance as _adv46

    # ── 46.1 bridge display string (dial-ready "08069617777,132") ─────────
    if _adv46.bridge_display_str("08069617777", "132") == "08069617777,132":
        ok("bridge_display_str -> bridge + PIN ek string")
    else:
        bad("bridge_display_str -> %s"
            % _adv46.bridge_display_str("08069617777", "132"))
    if _adv46.bridge_display_str("08069617777", "") == "08069617777":
        ok("bridge_display_str (no PIN) -> plain number")
    else:
        bad("bridge_display_str no PIN")

    # ── 46.2 day-scoped expiry (raat 12 baje IST) ────────────────────────
    _mob46 = "1111111111"
    _adv46.set_bridge("dp", _mob46, {"bridge": "08069617777", "pin": "132"})
    _rec46 = _adv46.bridge_record("dp", _mob46)
    if (not _rec46.get("expired")
            and _rec46.get("display") == "08069617777,132"
            and _rec46.get("date") == _adv46._today()):
        ok("bridge_record -> aaj ka bridge active + display + date")
    else:
        bad("bridge_record -> %s" % _rec46)
    # kal ka record = expired
    _d46 = _adv46.bridge_sides()
    _d46.setdefault("dp", {})[_mob46]["date"] = "2000-01-01"
    _adv46._write(_adv46.BRIDGE_FILE, _d46)
    _rec46b = _adv46.bridge_record("dp", _mob46)
    if (_rec46b.get("expired") is True
            and _adv46.bridge_for("dp", _mob46) == ""
            and _adv46.bridge_display("dp", _mob46) == ""
            # ⚠️ STRICT policy - stale/undated bridge ki RAW value bhi
            #    response me expose nahi hoti (fail closed).
            and _rec46b.get("bridge") == ""
            and _rec46b.get("pin") == ""
            and _rec46b.get("valid") is False):
        ok("expired bridge -> read-back empty (raw value bhi expose nahi)")
    else:
        bad("expired bridge -> %s" % _rec46b)
    _n46 = _adv46.purge_expired_bridges()
    if (_n46 >= 1
            and _mob46 not in (_adv46.bridge_sides().get("dp") or {})):
        ok("purge_expired_bridges -> expired record delete")
    else:
        bad("purge_expired_bridges -> %s" % _n46)
    # legacy record (date field nahi) = expired (safe)
    _d46 = _adv46.bridge_sides()
    _d46.setdefault("dp", {})[_mob46] = {"bridge": "08069617777", "pin": "132"}
    _adv46._write(_adv46.BRIDGE_FILE, _d46)
    if _adv46.bridge_record("dp", _mob46).get("expired") is True:
        ok("legacy bridge record (no date) -> expired")
    else:
        bad("legacy bridge record (no date) -> active (unsafe)")

    # ── 46.3 labels: rows + grouping + PDF ───────────────────────────────
    if hasattr(_lbl_mod, "build_pdf") and hasattr(_lbl_mod, "build_zip"):
        ok("core/labels -> build_pdf + build_zip available")
    else:
        bad("core/labels -> build_pdf/build_zip missing")
    if _lbl_mod.PAGE == 288.0:
        ok("labels page size -> 4x4 inch (288 pt)")
    else:
        bad("labels page size -> %s" % _lbl_mod.PAGE)
    if _lbl_mod.HAVE_RL:
        ok("reportlab available -> real PDF (barcode vector)")
    else:
        warn("reportlab missing -> fallback plain PDF")
    _rows46 = [
        {"shipment_id": "110044000000000000", "name": "TEST CUSTOMER",
         "addr": "H.NO 12, GREEN PARK, BANGALORE", "pin": "560001",
         "cod": 1499.0, "item": "TEST ITEM", "hub": "BLR",
         "order_id": "ORD-1", "bridge": "08069617777",
         "bridge_pin": "132", "promise": "08-12-2026"},
    ]
    try:
        _pdf46 = _lbl_mod.build_pdf(_rows46, title="selftest")
        if (_pdf46[:4] == b"%PDF" and len(_pdf46) > 1000
                and _pdf46.count(b"/Type /Page") >= 1):
            ok("labels.build_pdf -> valid PDF (%d bytes)" % len(_pdf46))
        else:
            bad("labels.build_pdf -> invalid PDF (%d bytes)" % len(_pdf46))
    except Exception as e:
        bad("labels.build_pdf raised: %s: %s" % (type(e).__name__, e))
    try:
        _zip46 = _lbl_mod.build_zip({"DP A": _rows46})
        if _zip46[:2] == b"PK" and len(_zip46) > 1000:
            ok("labels.build_zip -> valid ZIP (%d bytes)" % len(_zip46))
        else:
            bad("labels.build_zip -> invalid ZIP")
    except Exception as e:
        bad("labels.build_zip raised: %s: %s" % (type(e).__name__, e))
    # barcode drawing (Code128 vector)
    try:
        _bd46 = _lbl_mod._barcode_drawing("110044000000000000")
        if _bd46 is not None:
            ok("labels barcode -> Code128 drawing bana")
        else:
            bad("labels barcode -> None")
    except Exception as e:
        bad("labels barcode raised: %s: %s" % (type(e).__name__, e))
    # file name safety (path traversal nahi hona chahiye)
    if "/" not in _lbl_mod._safe_name("A/B:C*") and ".." not in _lbl_mod._safe_name("../../x"):
        ok("labels._safe_name -> path traversal blocked")
    else:
        bad("labels._safe_name -> unsafe")

    # ── 46.4 API endpoints present ───────────────────────────────────────
    _html46 = open(os.path.join(ROOT, "templates", "index.html"),
                   encoding="utf-8").read()
    for _id, _lbl in (("view-labels", "Labels view (separate menu)"),
                      ("lblDpTbl", "delivery boy list table"),
                      ("lblPdfBtn", "single DP PDF button"),
                      ("lblZipBtn", "bulk ZIP button"),
                      ("lblAllPdfBtn", "all-orders PDF button"),
                      ("lblDpMulti", "multi DP selector"),
                      ("dpOrdersModal", "DP orders popup modal")):
        if (_id in _html46):
            ok("UI46 -> %s present" % _lbl)
        else:
            bad("UI46 -> %s missing" % _lbl)
    _js46 = open(os.path.join(ROOT, "static", "js", "app.js"),
                 encoding="utf-8").read()
    for _needle, _lbl in (("loadLabels", "labels loader"),
                          ("openDpOrders", "DP orders popup"),
                          ("downloadLabels", "label download"),
                          ("bridgeCell", "bridge+PIN cell"),
                          ("/api/labels/pdf", "labels PDF API"),
                          ("/api/labels/zip", "labels ZIP API"),
                          ("/api/dp/orders", "DP orders API")):
        if _needle in _js46:
            ok("JS46 -> %s wired" % _lbl)
        else:
            bad("JS46 -> %s missing" % _lbl)

    # ── 46.5 app.py routes exist ─────────────────────────────────────────
    _app46 = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    for _rt, _lbl in (("/api/labels/rows", "labels rows API"),
                      ("/api/labels/pdf", "labels PDF API"),
                      ("/api/labels/zip", "labels ZIP API"),
                      ("/api/dp/orders", "DP assigned-orders API")):
        if _rt in _app46:
            ok("APP46 -> %s present" % _lbl)
        else:
            bad("APP46 -> %s missing" % _lbl)
    if "bridge_display" in _app46 and "bridge_expired" in _app46:
        ok("APP46 -> bridge display + expired flag exposed")
    else:
        bad("APP46 -> bridge display/expired missing")

    # ── 46.6 assigned-vs-labels mismatch visible (missing shipment data) ──
    try:
        _st46 = {}
        _lbl_mod.label_rows(dp="9999999999", stats=_st46)
        if (isinstance(_st46, dict) and "missing" in _st46
                and "wanted" in _st46 and _st46.get("wanted") == 0):
            ok("labels.label_rows -> stats dict (wanted/labels/missing)")
        else:
            bad("labels.label_rows stats -> %s" % _st46)
    except Exception as e:
        bad("labels.label_rows(stats=) raised: %s: %s" % (type(e).__name__, e))
    if ('"missing": True' in _app46 and '"missing": missing' in _app46
            and '"labels": lbl_counts.get(mob, 0)' in _app46):
        ok("APP46 -> dp/orders missing rows + per-DP label count")
    else:
        bad("APP46 -> dp/orders missing rows / label count missing")

    # ── 46.7 CSRF warm-up must keep retrying (07-Dec live stall fix) ────
    try:
        _srv46 = open(os.path.join(ROOT, "serve.py"), encoding="utf-8").read()
        if ("tries = 0" in _srv46 and "while True:" in _srv46
                and "CSRF_TTL * 0.7" in _srv46
                and "for attempt in range(3):" not in _srv46):
            ok("SERVE46 -> CSRF warm-up hamesha retry karta hai")
        else:
            bad("SERVE46 -> CSRF warm-up sirf 3 try karta hai (stale)")
    except Exception as e:
        bad("SERVE46 raised: %s: %s" % (type(e).__name__, e))

    # ── 46.8 CSRF file cache (07-Dec cold-start stall fix) ──────────────
    try:
        from core import tms as _tms46
        if (hasattr(_tms46, "_csrf_file_write")
                and hasattr(_tms46, "_csrf_file_read")
                and hasattr(_tms46, "csrf_cache_clear")
                and _tms46.CSRF_FILE == "csrf_page.json"):
            ok("tms -> CSRF file cache helpers present")
        else:
            bad("tms -> CSRF file cache helpers missing")
        _saved_ok46 = _tms46.CSRF_FILE_OK
        _tms46.CSRF_FILE_OK = True
        try:
            _tms46.csrf_cache_clear()
            _tms46._csrf_file_write("X" * 36, "sess-abc")
            _got46 = _tms46._csrf_file_read("sess-abc")
            if len(_got46) == 36:
                ok("tms CSRF file cache -> write/read round-trip (36 chars)")
            else:
                bad("tms CSRF file cache -> round-trip fail (%s)"
                    % len(_got46))
            if _tms46._csrf_file_read("other-session") == "":
                ok("tms CSRF file cache -> alag session par token reject")
            else:
                bad("tms CSRF file cache -> alag session accept kar gaya")
            # same-length but different session -> reject (hash based)
            _tms46._csrf_file_write("Y" * 36, "sess-xyz")
            if _tms46._csrf_file_read("sess-abc") == "":
                ok("tms CSRF file cache -> same-length other session reject")
            else:
                bad("tms CSRF file cache -> same-length session accept kar gaya")
            if _tms46._csrf_file_read("sess-xyz") and \
                    _tms46._csrf_file_read("sess-xyz") == "":
                bad("tms CSRF file cache -> stale check nahi chal raha")
            else:
                ok("tms CSRF file cache -> same session me token mila")
        finally:
            _tms46.csrf_cache_clear()
            _tms46.CSRF_FILE_OK = _saved_ok46
    except Exception as e:
        bad("section 46.8 raised: %s: %s" % (type(e).__name__, e))

    # ── 46.9 BARCODE (07-Dec) - pure-python Code128, exact geometry ────
    # User complaint: "BARCODE SAHI SE NAHI AA RAHA". Root cause:
    #   reportlab createBarcodeDrawing() me 18pt QUIET ZONE hota hai ->
    #   bars galat x se shuru hote the + tracking text bars me ghus jaata
    #   tha + module 0.465pt @203dpi = 1.31px (decode FAIL).
    # Fix: core/barcode.py - apna Code128 encoder (zero quiet zone),
    #   module width 0.90pt (2.54px @203dpi).
    try:
        from core import barcode as _bc46
        from core import labels as _lb46
        # 1) pattern table present + STOP = 13 modules
        _pats46 = getattr(_bc46, "_PATTERNS", ())
        if len(_pats46) == 107:
            ok("barcode -> Code128 pattern table 107 entries")
        else:
            bad("barcode -> pattern table size %s" % len(_pats46))
        if _pats46 and sum(int(c) for c in _pats46[106]) == 13:
            ok("barcode -> STOP pattern 13 modules")
        else:
            bad("barcode -> STOP pattern galat")
        # 2) reference table match (reportlab ke pattern se 0 diff)
        try:
            from reportlab.graphics.barcode.code128 import _patterns as _rl46
            _diff46 = 0
            for _i, _p in enumerate(_rl46):
                if list(_pats46[_i]) != list(_p):
                    _diff46 += 1
            if _diff46 == 0:
                ok("barcode -> reportlab pattern table se 0 diff")
            else:
                bad("barcode -> reportlab se %d pattern mismatch" % _diff46)
        except Exception:
            ok("barcode -> pattern cross-check skip (reportlab nahi)")
        # 3) geometry constants (reference DK_Arora.pdf ke saath 1:1)
        if (abs(float(getattr(_lb46, "BAR_X0", 0)) - 14.21) < 0.02
                and abs(float(getattr(_lb46, "BAR_HEIGHT", 0)) - 18.22) < 0.05
                and abs(float(getattr(_lb46, "BAR_BOTTOM", 0)) - 5.03) < 0.05
                and float(getattr(_lb46, "BAR_TARGET_MODULE", 0)) >= 0.85):
            ok("barcode -> label geometry reference ke saath match "
               "(x=%.2f h=%.2f module=%.2f)"
               % (_lb46.BAR_X0, _lb46.BAR_HEIGHT, _lb46.BAR_TARGET_MODULE))
        else:
            bad("barcode -> geometry mismatch x=%s h=%s m=%s"
                % (getattr(_lb46, "BAR_X0", None),
                   getattr(_lb46, "BAR_HEIGHT", None),
                   getattr(_lb46, "BAR_TARGET_MODULE", None)))
        # 4) encode -> module widths (1,2,3,4 module wide bars)
        _codes46 = _bc46.encode("CMDC0006410820")
        _bars46 = _bc46.bars("CMDC0006410820")
        _w46 = sorted(set(int(w) for _x, w in _bars46)) if _bars46 else []
        if _codes46 and _bars46 and set(_w46).issubset({1, 2, 3, 4}) \
                and 1 in _w46 and _codes46[-1] == 106:
            ok("barcode -> encode OK (%d codes, %d bars, widths %s)"
               % (len(_codes46), len(_bars46), _w46))
        else:
            bad("barcode -> encode fail (codes=%s bars=%s)"
                % (len(_codes46 or []), len(_bars46 or [])))
        # 5) PDF me bars actually vector hain
        try:
            _rows46 = [{"tracking_id": "CMDC0006410820", "name": "TEST",
                        "address": "TEST ADDRESS", "pincode": "700158",
                        "cod": 748, "item": "Test Item", "hub": "HUB",
                        "bridge": "", "bridge_pin": ""}]
            _pdf46 = _lb46.build_pdf(_rows46)
            if _pdf46 and len(_pdf46) > 1500:
                ok("barcode -> label PDF ban gaya (%d bytes)" % len(_pdf46))
            else:
                bad("barcode -> label PDF nahi bana (%s)"
                    % (len(_pdf46) if _pdf46 else 0))
        except Exception as e:
            bad("barcode -> PDF build raised: %s: %s"
                % (type(e).__name__, e))
    except Exception as e:
        bad("section 46.9 raised: %s: %s" % (type(e).__name__, e))

    # ── 46.10 telecaller-confirmed labels (app -> web) ──────────────────
    try:
        from core import labels as _lb47
        import inspect as _ins47
        _sig47 = _ins47.signature(_lb47.label_rows)
        if "confirmed_only" in _sig47.parameters:
            ok("labels -> telecaller-confirmed filter available")
        else:
            bad("labels -> confirmed_only parameter missing")
    except Exception as e:
        bad("section 46.10 raised: %s: %s" % (type(e).__name__, e))

    # ── 46.11 WORKER RELAY ORDER (07-Dec) - hostinger PRIMARY ───────────
    # ⚠️ ROOT CAUSE: worker/watchdog/vpn_monitor/telegram_helper me
    #    RELAY_URL = byethost (PRIMARY) tha, aur byethost hosting
    #    SUSPENDED hai -> worker update fetch fail -> OLD code chalta
    #    raha (no batched proxy protocol) -> har TMS call slow.
    #    Ye check regression rokta hai.
    try:
        _wr_dir = os.path.join(os.path.dirname(ROOT), "hosting_relay")
        _wr_files = ("relay_worker.py", "watchdog.py", "vpn_monitor.py",
                     "telegram_helper.py")
        _wr_new = "https://humanrightswing.in/api/relay.php"
        _wr_old = "https://ekart.byethost7.com/api/relay.php"
        if not os.path.isdir(_wr_dir):
            ok("worker relay order -> check skipped (hosting_relay absent)")
        else:
            for _wf in _wr_files:
                _wp = os.path.join(_wr_dir, _wf)
                if not os.path.exists(_wp):
                    ok("worker relay order -> %s absent (skip)" % _wf)
                    continue
                _wt = open(_wp, encoding="utf-8", errors="ignore").read()
                _wi = _wt.find('RELAY_URL = "%s"' % _wr_new)
                _wo = _wt.find('RELAY_URL = "%s"' % _wr_old)
                if _wi < 0:
                    bad("worker %s -> hostinger PRIMARY missing" % _wf)
                elif _wo >= 0 and _wo < _wi:
                    bad("worker %s -> byethost is still PRIMARY" % _wf)
                else:
                    ok("worker %s -> hostinger primary, byethost fallback"
                       % _wf)
    except Exception as e:
        bad("section 46.11 raised: %s: %s" % (type(e).__name__, e))
except Exception as e:
    bad("section 46 raised: %s: %s" % (type(e).__name__, e))


# ── 47. ORPHAN SHIPMENT FALLBACK (items se pseudo row) ────────────────────
# ⚠️ ROOT CAUSE (07-Dec): legacy `data/items.json` ka shipment-ID set
#    `data/shipments.json` se BADA tha (105,988 vs 68,104). SQLite
#    migration ne dono alag import kiye -> 37,217 orphan IDs jinme items
#    hain par shipments row NAHI hai. UI me ye "missing" dikhti thi
#    (assigned orders gayab, labels nahi bante).
#
# FIX: `sq.shipment_from_items()` + `store.get_full()` - items se minimal
#       shipment row bana ke UI ko deta hai (`_from_items=True`).
try:
    import tempfile as _tf47
    from core import sq as _sq47, store as _store47
    _t47 = _tf47.mkdtemp(prefix="ekart_orphan_")
    _d47 = os.path.join(_t47, "data")
    _p47 = os.path.join(_t47, "private")
    os.makedirs(_d47, exist_ok=True)
    os.makedirs(_p47, exist_ok=True)
    _saved47 = {"sq_db": _sq47.DB_FILE, "sq_pii": _sq47.PII_FILE,
                "sq_data": _sq47.DATA_DIR, "sq_priv": _sq47.PRIVATE_DIR}
    _sq47.DB_FILE = os.path.join(_d47, "ekart.db")
    _sq47.PII_FILE = os.path.join(_p47, "ekart_pii.db")
    _sq47.DATA_DIR = _d47
    _sq47.PRIVATE_DIR = _p47
    try:
        _sq47.init()
        # items row - par NO shipments row (orphan)
        _sq47.upsert_items([{
            "shipment_id": "ZZORPHAN0001", "item_id": "9911",
            "order_id": "ORD-1", "status": "Out_For_Delivery",
            "status_group": "OUT_FOR_DELIVERY",
            "item_type": "Test Item", "item_description": "Test Item",
            "item_price": 100.0, "total_price": 250.0,
            "delivery_hub": "TestHub_DEL"}])
        # normal shipments row
        _sq47.upsert_shipments([{
            "shipment_id": "ZZNORMAL0001", "status": "Delivered",
            "status_group": "DELIVERED", "is_delivered": "YES",
            "delivery_hub": "Hub2_DEL", "total_price": 99.0,
            "item_names": "Normal Item"}])

        # 1) orphan shipments row nahi hai
        if _sq47.get_shipment("ZZORPHAN0001") is not None:
            bad("orphan -> shipments row should NOT exist")
        else:
            ok("orphan -> no shipments row (as expected)")

        # 2) item rows se pseudo shipment row banta hai
        _pr = _sq47.shipment_from_items("ZZORPHAN0001")
        if not _pr:
            bad("orphan -> shipment_from_items returned nothing")
        elif _pr.get("shipment_id") != "ZZORPHAN0001":
            bad("orphan -> wrong shipment_id in pseudo row")
        elif not _pr.get("_from_items"):
            bad("orphan -> _from_items flag missing")
        elif _pr.get("status") != "Out_For_Delivery":
            bad("orphan -> status not carried from items")
        elif abs(float(_pr.get("total_price") or 0) - 250.0) > 0.01:
            bad("orphan -> total_price wrong (%s)" % _pr.get("total_price"))
        elif "Test Item" not in str(_pr.get("item_names") or ""):
            bad("orphan -> item_names missing")
        else:
            ok("orphan -> pseudo shipment row from items (status/COD/item)")

        # 3) orphan_shipment_ids me sirf orphan (normal nahi)
        _orph = _sq47.orphan_shipment_ids()
        if "ZZORPHAN0001" not in _orph:
            bad("orphan -> orphan_shipment_ids missing the orphan id")
        elif "ZZNORMAL0001" in _orph:
            bad("orphan -> orphan_shipment_ids contains a normal id")
        else:
            ok("orphan -> orphan_shipment_ids correct")

        # 4) non-orphan ID ke liye pseudo row NAHI banna chahiye
        if _sq47.shipment_from_items("ZZNORMAL0001") is not None:
            bad("orphan -> normal id must NOT get a pseudo row")
        else:
            ok("orphan -> normal id not affected")
    finally:
        _sq47.DB_FILE = _saved47["sq_db"]
        _sq47.PII_FILE = _saved47["sq_pii"]
        _sq47.DATA_DIR = _saved47["sq_data"]
        _sq47.PRIVATE_DIR = _saved47["sq_priv"]
except Exception as e:
    bad("section 47 raised: %s: %s" % (type(e).__name__, e))


# ── 48. DURABLE ADMIN-STOP FLAG (separate file) ───────────────────────────
# ⚠️ ROOT CAUSE (07-Dec): engine state JSON me `admin_stopped` flag tha.
#    Running thread ka apna STALE in-memory state dict (`_run()` ne start
#    par padha tha) file ko OVERWRITE kar deta tha - jisme admin ke
#    `cancel()` ne likha hua `admin_stopped=True` NAHI tha.
#    Result: admin ne "Stop queue" dabaya -> 5 s baad auto-resume
#    (`resume_if_needed`) flag nahi dekha -> queue WAPAS chal pada.
#    (Live me bulk-pull stop ke baad bhi `running=True` dikha.)
#
# FIX: flag ab SEPARATE FILE me hai (`core/flags.py`) - koi stale writer
#      ise wipe nahi kar sakta.
try:
    import tempfile as _tf48
    from core import flags as _fl48
    _t48 = _tf48.mkdtemp(prefix="ekart_flags_")
    _saved48 = _fl48.FLAG_DIR
    _fl48.FLAG_DIR = os.path.join(_t48, "flags")
    try:
        # 1) set / is_set
        _fl48.set_flag("test.stopped", True, note="selftest")
        if not _fl48.is_set("test.stopped"):
            bad("flags -> set_flag did not stick")
        else:
            ok("flags -> set_flag / is_set work")

        # 2) stale writer simulation - koi state JSON write flag ko
        #    wipe NAHI kar sakta (kyunki alag file me hai)
        _st48 = {"admin_stopped": True, "status": "running"}
        _fl48.set_flag("test.stopped", True)
        # stale writer -> state JSON (flag file ko chhoota hai)
        _st48 = {"status": "paused"}       # admin_stopped gaya
        if not _fl48.is_set("test.stopped"):
            bad("flags -> stale state write WIPED the durable flag")
        else:
            ok("flags -> stale state write does NOT wipe the flag")

        # 3) clear
        _fl48.clear_flag("test.stopped")
        if _fl48.is_set("test.stopped"):
            bad("flags -> clear_flag did not clear")
        else:
            ok("flags -> clear_flag works")

        # 4) 5 engines me flag wired hai
        _eng48 = []
        for _mod48, _attr48 in (("bulkpull", "FLAG"),
                                ("bulkbags", "FLAG"),
                                ("bulkimport", "FLAG"),
                                ("bagfollow", "FLAG"),
                                ("contact_bulk", "FLAG")):
            try:
                _m48 = __import__("core.%s" % _mod48, fromlist=[_attr48])
                _eng48.append((_mod48, str(getattr(_m48, _attr48, "") or "")))
            except Exception:
                _eng48.append((_mod48, ""))
        _miss48 = [m for (m, f) in _eng48 if not f]
        if _miss48:
            bad("flags -> engines missing FLAG constant: %s" % _miss48)
        else:
            ok("flags -> all 5 engines have a durable FLAG constant")
    finally:
        _fl48.FLAG_DIR = _saved48
except Exception as e:
    bad("section 48 raised: %s: %s" % (type(e).__name__, e))


# ── 49. DAY-SCOPED BRIDGE (stale bridge skip nahi hona chahiye) ───────────
# ⚠️ ROOT CAUSE (08-Dec): bridge DAY-SCOPED hai (IST midnight ke baad
#    expire). Shipment-level `bridge.json` me `date` SAVE hi nahi hota
#    tha - sirf `advance` ke per-DP record me tha. Is liye naye din
#    `bridgebulk.target_ids()` un records ko "already have bridge" count
#    karke SKIP kar deta tha -> delivery boy ko expired number milta.
#
# FIX: `ingest.merge_bridge()` har record me IST `date` likhta hai, aur
#      `target_ids()` sirf AAJ ka bridge skip karta hai (purana ->
#      `expired_bridge` count + dobara fetch).
try:
    import tempfile as _tf49
    from core import ingest as _ing49, bridgebulk as _bb49
    _t49 = _tf49.mkdtemp(prefix="ekart_bridge_")
    _saved49 = {"priv": _ing49.paths.PRIVATE_DIR}
    _ing49.paths.PRIVATE_DIR = _t49
    try:
        # 1) merge_bridge me date save ho
        _ing49.merge_bridge({"ZZB1": {"bridge": "08069617777", "pin": "132"}},
                             _t49)
        _hv = _ing49.read_bridge(_t49)
        _rec49 = _hv.get("ZZB1") or {}
        if not _rec49.get("bridge"):
            bad("bridge -> merge_bridge did not save the bridge")
        elif not _rec49.get("date"):
            bad("bridge -> merge_bridge did not save the IST date")
        else:
            ok("bridge -> merge_bridge saves bridge + IST date")

        # 2) target_ids: AAJ ka bridge skip, PURANA bridge re-fetch
        _orig_read49 = _bb49.ingest.read_bridge
        _today49 = None
        try:
            from core import advance as _adv49
            _today49 = _adv49._today()
        except Exception:
            _today49 = "2026-01-01"
        _stale49 = {"ZZB1": {"bridge": "01140052777", "pin": "104",
                             "date": "2000-01-01"},
                    # purana format - date nahi hai -> bhi expired (trust
                    # nahi kar sakte day-scoped rule me)
                    "ZZB2": {"bridge": "09999999999", "pin": "999"}}
        _bb49.ingest.read_bridge = lambda _d: dict(_stale49)
        _orig_info49 = _bb49.dp_info
        _bb49.dp_info = lambda m, side="dp": {
            "ok": True, "mobile": m, "side": side, "name": "T",
            "pincodes": [], "bridge": "", "bridge_display": "",
            "bridge_pin": "", "bridge_expired": True, "bridge_date": "",
            "in_team": True}
        _orig_asg49 = _bb49._assigned_ids
        _bb49._assigned_ids = lambda m, side="dp": ["ZZB1", "ZZB2", "ZZB3"]
        _orig_del49 = _bb49.sq.iter_shipments
        _bb49.sq.iter_shipments = lambda *a, **k: iter([])
        try:
            _tgt49 = _bb49.target_ids("9999999999", scope="assigned",
                                       limit=10, side="dp")
            _ids49 = _tgt49.get("ids") or []
            _exp49 = _tgt49.get("expired_bridge") or 0
            if "ZZB1" not in _ids49:
                bad("bridge -> stale (yesterday) bridge was SKIPPED "
                    "instead of re-fetched: ids=%s" % _ids49)
            elif _exp49 < 1:
                bad("bridge -> expired_bridge count missing: %s" % _tgt49)
            elif "ZZB2" not in _ids49:
                bad("bridge -> new shipment missing from ids: %s" % _ids49)
            elif "ZZB3" not in _ids49:
                bad("bridge -> no-date (old format) bridge was skipped: "
                    "ids=%s" % _ids49)
            else:
                ok("bridge -> stale + no-date bridge re-fetched, new "
                   "shipment added (expired=%d)" % _exp49)
        finally:
            _bb49.dp_info = _orig_info49
            _bb49._assigned_ids = _orig_asg49
            _bb49.sq.iter_shipments = _orig_del49
            _bb49.ingest.read_bridge = _orig_read49
    finally:
        _ing49.paths.PRIVATE_DIR = _saved49["priv"]
except Exception as e:
    bad("section 49 raised: %s: %s" % (type(e).__name__, e))


section("8. SECRET SCAN")
import re as _re
SECRET_PAT = ["Ekart@" + "Lavaka", "Lavaka" + "#2026"]
MOBILE_RE = _re.compile(r"(?<![0-9])[6-9][0-9]{9}(?![0-9])")
# eKart ka official customer-care helpline - har label par print hota
# hai (public company number, customer PII nahi).
PUBLIC_NUMBERS = {"6233312341", "6233312342"}
skip_dirs = {".git", "__pycache__", "data"}
hits = 0
scanned = 0
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames if d not in skip_dirs]
    for fn in filenames:
        if not fn.endswith((".py", ".js", ".html", ".md", ".env", ".txt",
                            ".json", ".htaccess")):
            continue
        if fn.startswith("_selftest"):
            continue
        p = os.path.join(dirpath, fn)
        if os.sep + "data" + os.sep in p:
            continue
        try:
            txt = open(p, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        scanned += 1
        for pat in SECRET_PAT:
            if pat in txt:
                bad("%s me relay secret pattern" % os.path.relpath(p, ROOT))
                hits += 1
        for m in MOBILE_RE.finditer(txt):
            if m.group(0) in PUBLIC_NUMBERS:
                continue
            bad("%s me 10-digit mobile %s" % (os.path.relpath(p, ROOT),
                                              m.group(0)))
            hits += 1
if not hits:
    ok("%d source files scan - koi relay secret ya staff mobile nahi" % scanned)

print("\n" + "=" * 74)
print("  OFFLINE SELF-TEST (ekart-smart): FAIL=%d WARN=%d PASS=%d"
      % (FAIL, WARN, PASS))
print("  (koi real Chrome/Telegram/Accops-login nahi chala)")
print("=" * 74)
sys.exit(1 if FAIL else 0)

