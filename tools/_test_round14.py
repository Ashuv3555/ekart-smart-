"""ROUND 14 (10-Dec) - MASTER DASHBOARD + MANUAL STOCK + PHRASE MATCH.

Covers:
  1) core/phrasematch.py  - whole word / whole phrase matching
  2) core/stock.py        - stock CRUD + live demand + stock gate link
  3) core/masterdash.py   - delivery activity + TC activity + sales +
                            collection + DP salary (per-order rate)
  4) app.py routes        - /api/master/* registered
  5) advance.py           - confirm -> PINCODE-wise DP (hub sirf fallback)
"""
import json
import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="r14_")
os.environ["EKART_PRIVATE_DIR"] = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.makedirs(os.environ["EKART_PRIVATE_DIR"], exist_ok=True)
os.makedirs(os.environ["EKART_DATA_DIR"], exist_ok=True)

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


def section(t):
    print("\n=== %s ===" % t)


# ═════════════════════════════════════════════════ 1) PHRASE MATCH
section("1) core/phrasematch - WHOLE WORD / PHRASE")
from core import phrasematch

ok("'diabetic' matches 'Diabetic Patches Lower Blood'",
   phrasematch.hit("Diabetic Patches Lower Blood Glucose", "diabetic"))
ok("'diabetic' NOT in 'Prediabetic Care'",
   not phrasematch.hit("Prediabetic Care", "diabetic"))
ok("'diabetic' NOT in 'Diabetics' (plural stem alag)",
   not phrasematch.hit("Diabetics", "diabetic"))
ok("'detox foot patches' matches 'Detox Foot Patches (Pack of 2)'",
   phrasematch.hit("Detox Foot Patches (Pack of 2)", "detox foot patches"))
ok("'detox foot patches' NOT in 'Detox only'",
   not phrasematch.hit("Detox only", "detox foot patches"))
ok("case-insensitive", phrasematch.hit("DIABETIC PATCHES", "diabetic"))
ok("hyphen = separator ('foot-patches' == 'foot patches')",
   phrasematch.hit("Detox Foot-Patches", "detox foot patches"))
ok("empty phrase -> no hit", not phrasematch.hit("anything", ""))
ok("hit_any works", phrasematch.hit_any("Diabetic Patches", ["zzz", "diabetic"]))
ok("normalize", phrasematch.normalize("  Diabetic   Patches ") == "diabetic patches")

# ═════════════════════════════════════════════════ 2) MANUAL STOCK
section("2) core/stock - manual stock CRUD + demand")
from core import stock

r = stock.save_row({"item_name": "Diabetic Patches Lower Blood Glucose",
                    "keyword": "diabetic patches",
                    "quantity": 500, "price": 249})
ok("stock save ok", r.get("ok") is True, r)
rid = (r.get("row") or {}).get("id")
ok("stock row id mila", bool(rid), r)

r2 = stock.save_row({"item_name": "Detox Foot Patches",
                     "keyword": "detox foot patches",
                     "quantity": 200, "price": 199})
ok("2nd stock save ok", r2.get("ok") is True, r2)

rows = stock.rows()
ok("2 stock rows", len(rows) == 2, len(rows))
ok("quantity float me", float(rows[0].get("quantity") or 0) == 500.0, rows[0])

# update
r3 = stock.save_row({"id": rid, "item_name": "Diabetic Patches",
                     "keyword": "diabetic patches",
                     "quantity": 600, "price": 250})
ok("stock update ok", r3.get("ok") is True, r3)
ok("update me qty badla",
   float([x for x in stock.rows() if x.get("id") == rid][0]["quantity"]) == 600.0)

# delete
tmp_id = stock.save_row({"item_name": "X", "keyword": "x",
                         "quantity": 1, "price": 1})["row"]["id"]
d = stock.delete_row(tmp_id)
ok("stock delete ok", d.get("ok") is True, d)
ok("delete ke baad row nahi", len(stock.rows()) == 2, stock.rows())

# whole-word matching (shared matcher)
m = stock.match_stock("Diabetic Patches Lower Blood Glucose")
ok("match_stock - diabetic patches match", m.get("keyword") == "diabetic patches", m)
m2 = stock.match_stock("Prediabetic Care")
ok("match_stock - prediabetic NO match", not m2, m2)

# demand (empty DB -> 0)
d = stock.demand_for_keyword("diabetic patches")
ok("demand keyword normalize", d.get("keyword") == "diabetic patches")
ok("demand keys present", all(k in d for k in
                              ("total", "pending", "dispatched", "delivered",
                               "cancelled", "cod", "orders")))

# availability (manual stock)
av = stock.availability("Diabetic Patches Lower Blood Glucose")
ok("manual availability - row mila", bool(av.get("row")), av)
ok("manual availability - qty", float(av.get("qty") or 0) == 600.0, av)

# summary
sm = stock.summary()
ok("summary rows = 2", len(sm) == 2, len(sm))
ok("summary me remaining", all("remaining" in x for x in sm), sm)
ok("summary me stock_value", all("stock_value" in x for x in sm), sm)

# ── deduction model (baseline snapshot) ─────────────────────────────────
rbase = stock.save_row({"item_name": "Deduct Test", "keyword": "deduct test",
                        "quantity": 100, "price": 10})
ok("deduct row created", rbase.get("ok") is True, rbase)
ok("baseline snapshot stored",
   "base_delivered" in (rbase.get("row") or {}), rbase.get("row"))

_m = stock._compute({"quantity": 100, "base_dispatched": 2,
                      "base_delivered": 3, "base_pending": 5},
                     {"dispatched": 6, "delivered": 9, "pending": 12})
ok("consumed = new dispatched + new delivered",
   _m["consumed"] == (6 - 2) + (9 - 3), _m)
ok("remaining = qty - consumed", _m["remaining"] == 100 - _m["consumed"], _m)
ok("open_orders = pending", _m["open_orders"] == 12, _m)
ok("shortfall = open - remaining (jab positive)",
   _m["shortfall"] == max(0, 12 - _m["remaining"]), _m)

_m3 = stock._compute({"quantity": 10, "base_dispatched": 0,
                       "base_delivered": 0, "base_pending": 0},
                      {"dispatched": 0, "delivered": 0, "pending": 12})
ok("stock chhootne par shortfall = 2",
   _m3["shortfall"] == 2, _m3)
ok("stock chhootne par low_stock", _m3["low_stock"] is True, _m3)

_m2 = stock._compute({"quantity": 100, "base_dispatched": 0,
                       "base_delivered": 0, "base_pending": 0},
                      {"dispatched": 0, "delivered": 0, "pending": 10})
ok("stock enough -> no shortfall", _m2["shortfall"] == 0, _m2)
ok("stock enough -> not low", _m2["low_stock"] is False, _m2)
ok("stock enough -> remaining = qty", _m2["remaining"] == 100, _m2)

# ═════════════════════════════════════════════════ 3) STOCK GATE LINK
section("3) stockgate - manual stock priority")
from core import stockgate

g = stockgate.check_item("Diabetic Patches Lower Blood Glucose")
ok("gate: manual stock se 'in stock (manual)'",
   g.get("ok") is True and "manual" in str(g.get("label") or ""), g)

g2 = stockgate.check_item("Prediabetic Care")
ok("gate: non-matching item sheet par jata hai (no manual row)",
   "manual" not in str(g2.get("label") or ""), g2)

# out-of-stock manual row -> BLOCK
stock.save_row({"item_name": "Zero Stock Item", "keyword": "zero stock item",
                "quantity": 0, "price": 10})
g3 = stockgate.check_item("Zero Stock Item X")
ok("gate: manual qty 0 -> BLOCKED",
   g3.get("ok") is False and g3.get("available") is False, g3)

# ═════════════════════════════════════════════════ 4) MASTER DASHBOARD
section("4) core/masterdash - activity + sales + salary")
from core import masterdash

# fake delivery + call records
import core.delivery as delivery_mod
import core.ops as ops_mod

dfile = os.path.join(os.environ["EKART_PRIVATE_DIR"], "delivery.json")
cfile = os.path.join(os.environ["EKART_PRIVATE_DIR"], "calls.json")

with open(dfile, "w", encoding="utf-8") as f:
    json.dump({"deliveries": {
        "R14D001": {"tracking_id": "R14D001", "status": "delivered",
                    "by": "5000000021", "name": "DP One",
                    "cod_amount": 500.0, "cod_expected": 600.0,
                    "delivered_at": "2026-12-10 10:00:00"},
        "R14D002": {"tracking_id": "R14D002", "status": "delivered",
                    "by": "5000000021", "name": "DP One",
                    "cod_amount": 300.0, "cod_expected": 300.0,
                    "delivered_at": "2026-12-10 11:00:00"},
        "R14D003": {"tracking_id": "R14D003", "status": "failed",
                    "by": "5000000022", "name": "DP Two",
                    "reason": "customer not available",
                    "failed_at": "2026-12-10 12:00:00"},
    }, "count": 3, "updated": "2026-12-10 12:00:00"}, f)

with open(cfile, "w", encoding="utf-8") as f:
    json.dump({"calls": {
        "R14D001": [
            {"at": "2026-12-10 09:00:00", "by": "5000000031", "name": "TC One",
             "feedback": "confirmed", "outcome": "confirmed"},
            {"at": "2026-12-10 09:30:00", "by": "5000000031", "name": "TC One",
             "feedback": "ringing", "outcome": "not_delivered"},
        ],
        "R14D004": [
            {"at": "2026-12-10 09:45:00", "by": "5000000032", "name": "TC Two",
             "feedback": "wrong", "outcome": "wrong_number"},
        ],
    }, "count": 3, "updated": "2026-12-10 10:00:00"}, f)

dash = masterdash.dashboard(rng="all")
ok("dashboard ok", dash.get("ok") is True)
dp_rows = dash.get("delivery_rows") or []
ok("2 DP rows", len(dp_rows) == 2, dp_rows)
dp1 = [x for x in dp_rows if x.get("mobile") == "5000000021"][0]
ok("DP One delivered = 2", dp1.get("delivered") == 2, dp1)
ok("DP One cod_collected = 800", float(dp1.get("cod_collected") or 0) == 800.0, dp1)
ok("DP One short = 100", float(dp1.get("short") or 0) == 100.0, dp1)
dp2 = [x for x in dp_rows if x.get("mobile") == "5000000022"][0]
ok("DP Two failed = 1", dp2.get("failed") == 1, dp2)

tc_rows = dash.get("telecaller_rows") or []
ok("2 TC rows", len(tc_rows) == 2, tc_rows)
tc1 = [x for x in tc_rows if x.get("mobile") == "5000000031"][0]
ok("TC One calls = 2", tc1.get("calls") == 2, tc1)
ok("TC One confirmed = 1", tc1.get("confirmed") == 1, tc1)
ok("TC One not_delivered = 1", tc1.get("not_delivered") == 1, tc1)
ok("TC One leads_called = 1", tc1.get("leads_called") == 1, tc1)
tc2 = [x for x in tc_rows if x.get("mobile") == "5000000032"][0]
ok("TC Two wrong_number = 1", tc2.get("wrong_number") == 1, tc2)

act = dash.get("activity") or {}
ok("activity deliveries_total = 2", act.get("deliveries_total") == 2, act)
ok("activity calls_total = 3", act.get("calls_total") == 3, act)
ok("activity calls_confirmed = 1", act.get("calls_confirmed") == 1, act)

# salary - per-order rate
sr = masterdash.set_salary_rates({"5000000021": 25, "5000000022": 30})
ok("salary rates save", sr.get("ok") is True, sr)
dash2 = masterdash.dashboard(rng="all")
dp1b = [x for x in (dash2.get("delivery_rows") or [])
        if x.get("mobile") == "5000000021"][0]
ok("salary = delivered * rate (2 * 25 = 50)",
   float(dp1b.get("salary") or 0) == 50.0, dp1b)
ok("per_order_rate stored", float(dp1b.get("per_order_rate") or 0) == 25.0, dp1b)
ok("total salary = 50",
   float((dash2.get("salary") or {}).get("total") or 0) == 50.0, dash2.get("salary"))

# sales + collection
sal = dash2.get("sales") or {}
ok("sales keys", all(k in sal for k in ("orders_total", "sales_total",
                                        "cod_collected", "sales_delivered")))
ok("cod_collected = 800", float(sal.get("cod_collected") or 0) == 800.0, sal)

ok("recent_deliveries list", isinstance(dash2.get("recent_deliveries"), list))
ok("recent_calls list", isinstance(dash2.get("recent_calls"), list))
ok("stock block me rows", isinstance((dash2.get("stock") or {}).get("rows"), list))

# range filter
dash_today = masterdash.dashboard(rng="today")
ok("range 'today' payload ok", dash_today.get("ok") is True)
ok("range 'today' -> range field", dash_today.get("range") == "today")

# ── SALES range-aware honi chahiye (Today vs All alag) ─────────────────────
try:
    from core import sq as _sq
    from core import isttime as _ist
    import core.store as _store_mod
    _t_s = _ist.today()
    _sq.upsert_shipments([
        {"shipment_id": "R14S001", "total_price": 1000.0,
         "item_names": "Test Item A", "status": "Expected",
         "first_receive_time": _t_s + " 09:00:00"},
        {"shipment_id": "R14S002", "total_price": 500.0,
         "item_names": "Test Item B", "status": "Expected",
         "first_receive_time": "2020-01-01 09:00:00",
         "latest_update_time": _t_s + " 11:00:00"},
        {"shipment_id": "R14S003", "total_price": 250.0,
         "item_names": "Test Item C", "status": "Expected",
         "first_receive_time": "2020-01-01 09:00:00",
         "latest_update_time": "2020-01-02 09:00:00"},
    ])
    _store_mod.load(force=True)
    _s_all = (masterdash.dashboard(rng="all").get("sales") or {})
    _s_today = (masterdash.dashboard(rng="today").get("sales") or {})
    ok("sales 'all' = 1750 (3 fake orders)",
       float(_s_all.get("sales_total") or 0) == 1750.0, _s_all)
    ok("sales 'today' = 1500 (aaya + movement)",
       float(_s_today.get("sales_total") or 0) == 1500.0, _s_today)
    ok("orders 'today' = 2", int(_s_today.get("orders_total") or 0) == 2, _s_today)
    ok("orders 'all' = 3", int(_s_all.get("orders_total") or 0) == 3, _s_all)
except Exception as _e:
    ok("range-aware sales test chala", False, repr(_e))

# ═════════════════════════════════════════════════ 5) ROUTES + ADVANCE
section("5) app routes + advance pincode-first")
from core import advance

src = open(os.path.join(BASE, "app.py"), encoding="utf-8").read()
for route in ("/api/master/dashboard", "/api/master/salary",
              "/api/master/stock", "/api/master/stock/search",
              "/api/master/stock/save", "/api/master/stock/delete"):
    ok("route %s registered" % route, route in src)

asrc = open(os.path.join(BASE, "core", "advance.py"), encoding="utf-8").read()
i_pin = asrc.find('pin_dp = str(pm.get(pin) or "").strip()')
i_hub = asrc.find('hub_dp = str(hm.get(hub) or "").strip()')
# ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF pincode
#    se - hub fallback aur round-robin fallback dono BAND.
ok("advance: pincode-only strict rule (hub + round-robin fallback hat gaye)",
   i_pin > 0 and i_hub < 0 and "dps[dp_i % len(dps)]" not in asrc,
   (i_pin, i_hub))

# ═════════════════════════════════════════════════ 6) ITEM FILTER
section("6) itemfilter - strict whole-word keyword")
from core import itemfilter

f = {"kw": "diabetic patches"}
nf = itemfilter.norm_filter(f)
ok("norm_filter kw parsed", nf.get("kw") == "diabetic patches", nf)

rows_test = [
    {"title": "Diabetic Patches Lower Blood Glucose", "count": 5, "cod": 100,
     "variants": [{"name": "Diabetic Patches Lower Blood Glucose", "count": 5}]},
    {"title": "Prediabetic Care", "count": 3, "cod": 60,
     "variants": [{"name": "Prediabetic Care", "count": 3}]},
]
out = itemfilter.apply([dict(x) for x in rows_test], f)
ok("kw 'diabetic patches' -> sirf exact wala", len(out) == 1, [x["title"] for x in out])
ok("kw 'diabetic' -> 'Prediabetic' filter hota hai",
   len(itemfilter.apply([dict(x) for x in rows_test], {"kw": "diabetic"})) == 1)

# ═════════════════════════════════════════════════ 7) FLASK ROUTES (offline)
section("7) app.py routes - admin session (offline, no network)")

os.environ["EKART_AUTOPULL"] = "0"
os.environ["EKART_CSRF_FILE_CACHE"] = "0"
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

import core.tms as _tms_offline          # noqa: E402
_tms_offline.secret = lambda: ""

from app import app as flask_app          # noqa: E402
flask_app.config["TESTING"] = True
_c = flask_app.test_client()

# no-login -> 401 (route registered + protected)
r = _c.get("/api/master/dashboard?range=7d")
ok("master dashboard no-login -> 401", r.status_code == 401, r.status_code)
r = _c.get("/api/master/stock")
ok("master stock no-login -> 401", r.status_code == 401, r.status_code)

with _c.session_transaction() as _sess:
    _sess["admin"] = True
    _sess["admin_id"] = "round14-test"

r = _c.get("/api/master/dashboard?range=7d")
ok("master dashboard admin -> 200", r.status_code == 200, r.status_code)
_d = r.get_json() or {}
ok("dashboard payload ok", _d.get("ok") is True, _d)
for _k in ("sales", "activity", "salary", "delivery_rows", "telecaller_rows",
           "roster", "recent_deliveries", "recent_calls", "stock"):
    ok("dashboard payload me '%s'" % _k, _k in _d, list(_d.keys()))

r = _c.get("/api/master/stock")
ok("master stock admin -> 200", r.status_code == 200, r.status_code)
_s = r.get_json() or {}
ok("stock payload rows list", isinstance(_s.get("rows"), list), _s)

# stock save + search + delete (through HTTP)
r = _c.post("/api/master/stock/save", json={
    "item_name": "Diabetic Patches Lower Blood Glucose",
    "keyword": "diabetic patches", "quantity": 250, "price": 249})
ok("stock save HTTP 200", r.status_code == 200, r.status_code)
_sid = ((r.get_json() or {}).get("row") or {}).get("id")
ok("stock save id", bool(_sid), r.get_json())

r = _c.get("/api/master/stock/search?keyword=diabetic%20patches")
ok("stock search HTTP 200", r.status_code == 200, r.status_code)
_sd = r.get_json() or {}
ok("stock search demand keys", "demand" in _sd and "orders" in _sd, _sd)

r = _c.post("/api/master/stock/delete", json={"id": _sid})
ok("stock delete HTTP 200", r.status_code == 200, r.status_code)

r = _c.get("/api/master/salary")
ok("salary GET 200", r.status_code == 200, r.status_code)
r = _c.post("/api/master/salary", json={"rates": {"5000000021": 25}})
ok("salary POST 200", r.status_code == 200, r.status_code)
ok("salary rate saved", float(((r.get_json() or {}).get("rates") or {})
                              .get("5000000021") or 0) == 25.0, r.get_json())

print("\n" + "=" * 70)
print("ROUND 14: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 70)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)