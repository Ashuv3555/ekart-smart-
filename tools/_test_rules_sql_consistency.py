"""OFFLINE TEST - exclusion rules: Python row-level vs SQL clause CONSISTENCY.

BUG CLASS: agar Python ka `rules.shipment_visible()` aur SQL ka
`rules.legacy_where()` alag decide karein to:
  * ingest-time side tables (vis_*/hid_*) alag ban jaate hain
  * kuch rows SQL view me hidden, kuch visible -> data "ghumti" rehti hai
  * purge guard (visible_overlap) galat verdict de sakta hai

Ye test multiple rule-configurations me synthetic rows compare karta hai:
  Python: rules.shipment_visible(row) / rules.item_visible(row)
  SQL   : in-memory SQLite + rules.legacy_where(table)

Edge cases cover:
  * < 4 char IDs (SUBSTR -> '')
  * exactly 4 char IDs
  * prefix at start vs middle
  * NULL / empty status
  * case variations in status
  * MPHub derived 'Marked RTO' (shipment: delivery_hub + current_hub,
    item: sirf delivery_hub)

Plus: status_hidden_full (bags view) vs status_hidden_where (SQL).

No network, no sheet, no TMS - pure offline.
"""
import os
import shutil
import sqlite3
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_rules_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import rules, settings  # noqa: E402

PASS = 0
FAIL = 0
FAILS = []


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILS.append("%s | %s" % (name, extra))
        print("  FAIL  %s  %s" % (name, extra))


# ── synthetic rows ────────────────────────────────────────────────────────
IDS = [
    "MYEC000123456",       # prefix match
    "FMPC000999999",       # prefix match
    "SDLCX000111111",      # prefix match
    "FMPPX000222222",      # prefix match (default list)
    "VIPC0588641362",      # 4th char P -> pos4 match
    "VELC0376541582",      # 4th char L -> visible
    "NYKC0000827734",      # normal
    "ABC",                 # < 4 chars
    "ABCD",                # exactly 4
    "ABP",                 # 3 chars, 3rd is P (should NOT match pos4)
    "",                    # empty
    "myec000123456",       # lower-case prefix
    "XXXXMPHUB00001",      # normal id
]
STATUSES = ["Delivered", "Delivery_Update", "Marked RTO", "Undelivered",
            "In Transit", "delivered", "DELIVERED", "", None, "RTO",
            "Marked_RTO"]
HUBS = ["", "Delhi", "MPHUB", "MPHUB North", "BANGALORE", None]


def make_rows():
    out = []
    for i, sid in enumerate(IDS):
        for j, st in enumerate(STATUSES):
            for k, hub in enumerate(HUBS):
                out.append({
                    "shipment_id": sid,
                    "status": st,
                    "status_group": "g",
                    "delivery_hub": hub,
                    "current_hub": (HUBS[(k + 1) % len(HUBS)] or ""),
                })
    return out


CONFIGS = [
    ("defaults", ["MYEC", "FMPC", "SDLC", "FMPP"], ["P", "R"],
     ["Delivered", "Delivery_Update"], True),
    ("user-live", ["FMPC", "MYEC", "SDLC", "MYSC"], ["P", "R"],
     ["Marked RTO", "Delivered", "Delivery_Update"], True),
    ("prefix-only", ["MYEC"], [], [], False),
    ("pos4-only", [], ["R"], [], False),
    ("status-only", [], [], ["Undelivered"], False),
    ("no-rules", [], [], [], False),
    ("lower-status", [], [], ["delivered"], False),
]


def sql_visible(rows, table, where, params, empty_means_none=False):
    """SQL se visible rows nikalo (in-memory table).

    empty_means_none=True -> koi rule nahi hai to KOI row match nahi
    hoti (hidden_where / status_hidden_where ka "no rules" behaviour).
    """
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE shipments (shipment_id TEXT, status TEXT, "
                "status_group TEXT, delivery_hub TEXT, current_hub TEXT)")
    con.execute("CREATE TABLE items (shipment_id TEXT, status TEXT, "
                "status_group TEXT, delivery_hub TEXT, current_hub TEXT)")
    for r in rows:
        con.execute("INSERT INTO %s VALUES (?,?,?,?,?)" % table,
                    (r.get("shipment_id"), r.get("status"),
                     r.get("status_group"), r.get("delivery_hub"),
                     r.get("current_hub")))
    if where:
        q = "SELECT shipment_id, status, delivery_hub, current_hub FROM %s " \
            "WHERE %s" % (table, where)
        sel = con.execute(q, params).fetchall()
    elif empty_means_none:
        sel = []
    else:
        sel = con.execute("SELECT shipment_id, status, delivery_hub, "
                          "current_hub FROM %s" % table).fetchall()
    out = set()
    for x in sel:
        out.add((x["shipment_id"], x["status"], x["delivery_hub"],
                 x["current_hub"]))
    con.close()
    return out


def py_visible(rows, item=False):
    out = set()
    for r in rows:
        vis = rules.item_visible(r) if item else rules.shipment_visible(r)
        if vis:
            out.add((r.get("shipment_id"), r.get("status"),
                     r.get("delivery_hub"), r.get("current_hub")))
    return out


print("=" * 74)
print("EXCLUSION RULES - Python vs SQL CONSISTENCY (offline)")
print("=" * 74)

rows = make_rows()
print("  synthetic rows: %d" % len(rows))

for cname, pfx, p4, sts, rto in CONFIGS:
    settings.set_exclude_prefixes(pfx)
    settings.set_exclude_pos4(p4)
    settings.set_exclude_statuses(sts)
    settings.set_value("exclude_rto", bool(rto))

    # rules module reads settings fresh (mtime cache) - verify
    ok("%s: prefixes read back" % cname, rules.prefixes() == pfx,
       "%s != %s" % (rules.prefixes(), pfx))
    ok("%s: pos4 read back" % cname, rules.pos4() == p4,
       "%s != %s" % (rules.pos4(), p4))
    ok("%s: statuses read back" % cname, rules.statuses() == sts,
       "%s != %s" % (rules.statuses(), sts))
    ok("%s: rto read back" % cname, rules.rto_enabled() == bool(rto),
       "%s" % rules.rto_enabled())

    for table in ("shipments", "items"):
        w, p = rules.legacy_where(table)
        got = sql_visible(rows, table, w, p)
        item = (table == "items")
        exp = py_visible(rows, item=item)
        only_py = exp - got
        only_sql = got - exp
        ok("%s/%s: python==sql visible set" % (cname, table),
           not only_py and not only_sql,
           "py_only=%d sql_only=%d e.g.py=%s sql=%s"
           % (len(only_py), len(only_sql),
              list(only_py)[:2], list(only_sql)[:2]))

    # hidden_where = exact complement of legacy_where
    hw, hp = rules.hidden_where("shipments")
    hid = sql_visible(rows, "shipments", hw, hp, empty_means_none=True)
    lw, lp = rules.legacy_where("shipments")
    vis = sql_visible(rows, "shipments", lw, lp)
    total = sql_visible(rows, "shipments", "", [])
    ok("%s: visible+hidden == total" % cname,
       len(vis) + len(hid) == len(total),
       "vis=%d hid=%d total=%d overlap=%d"
       % (len(vis), len(hid), len(total), len(vis & hid)))

    # status_hidden_where (SQL) vs status_hidden_full (bags view)
    sw, sp = rules.status_hidden_where("shipments")
    sql_st = sql_visible(rows, "shipments", sw, sp, empty_means_none=True)
    py_st = set()
    for r in rows:
        if rules.status_hidden_full(r, item=False):
            py_st.add((r.get("shipment_id"), r.get("status"),
                       r.get("delivery_hub"), r.get("current_hub")))
    ok("%s: status_hidden_where == status_hidden_full" % cname,
       sql_st == py_st,
       "sql_only=%d py_only=%d e.g.sql=%s py=%s"
       % (len(sql_st - py_st), len(py_st - sql_st),
          list(sql_st - py_st)[:2], list(py_st - sql_st)[:2]))

# ── pos4 SQL vs Python edge: 3-char id with P at index 2 ────────────────
settings.set_exclude_prefixes([])
settings.set_exclude_pos4(["P"])
settings.set_exclude_statuses([])
settings.set_value("exclude_rto", False)
ok("3-char 'ABP' NOT hidden by pos4 P",
   rules.id_hidden("ABP") is False, rules.id_hidden("ABP"))
ok("4-char 'XABP' hidden by pos4 P",
   rules.id_hidden("XABP") is True, rules.id_hidden("XABP"))
ok("empty id not hidden", rules.id_hidden("") is False)

print()
print("=" * 74)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
if FAILS:
    print("\nFAILURES:")
    for f in FAILS[:40]:
        print("  -", f)
print("=" * 74)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
