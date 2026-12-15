"""ROUND 43 - dial-blocked regression test."""
import json
import os
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_r43_")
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
print("ROUND 43 - DIAL-BLOCKED (failed/cancelled/received no re-dial)")
print("=" * 76)

from core import ops  # noqa: E402

ok("DIAL_BLOCKED me delivered/cancelled/rto/not_delivered",
   set(ops.DIAL_BLOCKED_STATUSES) ==
   {"delivered", "cancelled", "rto", "not_delivered"},
   ops.DIAL_BLOCKED_STATUSES)
ok("is_dial_blocked('not_delivered') True",
   ops.is_dial_blocked("not_delivered") is True)
ok("is_dial_blocked('busy') False",
   ops.is_dial_blocked("busy") is False)
ok("is_dial_blocked('pending') False",
   ops.is_dial_blocked("pending") is False)
ok("RETRY_STATUSES me not_delivered NAHI",
   "not_delivered" not in ops.RETRY_STATUSES, ops.RETRY_STATUSES)

# dpcount: not_delivered active set me nahi
import app as appmod  # noqa: E402
from core import dpcount, leads, store  # noqa: E402

client = appmod.app.test_client()
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "r43"

# fake assignment: seedha ledger (stock-gate offline fail-closed bypass)
from core import leads as _leads_mod  # noqa: E402
users = _leads_mod.team() or []
mob_tc = "6233312341" if any(u.get("mobile") == "6233312341"
                             for u in users) else (
    users[0].get("mobile") if users else "6233312342")
_su = ops.signup("R43 TC", mob_tc, "r43pass", "tc")
print("  signup:", _su)
a = _leads_mod.assignments()
a["R43BLOCK1"] = {"dp": mob_tc, "tc": mob_tc,
                  "at": "2026-12-15 10:00:00", "by": "r43-test",
                  "pincode": "110018"}
_leads_mod.save_assignments(a)
ok("assignment direct likha", True)
ops.set_status("R43BLOCK1", "not_delivered", by=mob_tc)
from core import store as st_mod  # noqa: E402

# store me row banao (fake) - SQLite direct
from core import sq  # noqa: E402
conn = sq.connect(sq.DB_FILE)
try:
    conn.execute("INSERT OR REPLACE INTO shipments (shipment_id, row_json) "
                 "VALUES (?, ?)", ("R43BLOCK1", json.dumps(
                     {"shipment_id": "R43BLOCK1", "status": "UNDELIVERED",
                      "delivery_pincode": "110018"})))
    conn.commit()
except Exception as e:
    print("  (shipments insert skip)", str(e)[:60])
conn.close()

active = dpcount.active_ids("6233312342")
ok("not_delivered lead active set se BAHAR", "R43BLOCK1" not in active, active)

# /api/app/blocked (TC token se)
tok = ops.issue_token(mob_tc)
rr = client.get("/api/app/blocked",
                headers={"Authorization": "Bearer " + tok})
j = rr.get_json() or {}
rows = j.get("rows") or []
ok("/api/app/blocked -> 200", rr.status_code == 200, rr.status_code)
ok("blocked list me R43BLOCK1 hai",
   any(x.get("tracking_id") == "R43BLOCK1" for x in rows),
   [x.get("tracking_id") for x in rows][:5])
b0 = next((x for x in rows if x.get("tracking_id") == "R43BLOCK1"), {})
ok("changed_by aata hai", bool(b0.get("changed_by")), b0)
ok("blocked_status not_delivered",
   b0.get("blocked_status") == "not_delivered", b0.get("blocked_status"))

# fresh TC queue me NAHI aani chahiye
rr2 = client.get("/api/app/leads?limit=50&fresh=1",
                 headers={"Authorization": "Bearer " + tok})
rows2 = (rr2.get_json() or {}).get("rows") or []
ok("TC queue me blocked lead NAHI",
   all((x.get("tracking_id") != "R43BLOCK1") for x in rows2),
   [x.get("tracking_id") for x in rows2][:5])

# cleanup
try:
    ops.clear_status("R43BLOCK1", by="admin", admin=True, force=True)
except Exception:
    pass

print("\n" + "=" * 76)
print("ROUND 43 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 76)
sys.exit(1 if FAIL else 0)
