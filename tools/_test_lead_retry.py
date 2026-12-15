"""Focused offline regressions for LEAD retry / BUSY / shipment-row logic.

Covers:
  * reopened LEAD reassignment (STRICT: pincode-only - hub/round-robin
    fallback band), stock gate, and capacity enforcement;
  * BUSY keeps the acting delivery boy and telecaller even when pincode
    revalidation removes the delivery boy first;
  * unsupported app statuses / outcomes / delivery states return HTTP 400;
  * terminal and excluded shipments do not return to app queues;
  * Bags Creator skips only bags backed by actual ``shipments`` rows;
  * Bulk Bags refetches ledger IDs whose shipment rows are absent.

No live TMS / Google Sheet / network calls are made.
"""
import io
import json
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="ekart_lead_retry_")
DATA = os.path.join(TMP, "data")
PRIVATE = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = DATA
os.environ["EKART_PRIVATE_DIR"] = PRIVATE
os.environ["EKART_AUTOPULL"] = "0"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_CSRF_FILE_CACHE"] = "0"
os.makedirs(DATA, exist_ok=True)
os.makedirs(PRIVATE, exist_ok=True)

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


def section(name):
    print("\n=== %s ===" % name)


from core import advance, bagscreator, bulkbags, capacity, dpareas, ingest  # noqa: E402
from core import leads, ops, pinwatch, sq, stockgate, store  # noqa: E402

# Test-only mobiles start with 5 so the repository PII scanner does not
# treat them as real 10-digit Indian staff numbers.
DP1 = "5000000001"
DP2 = "5000000002"
TC1 = "5000000003"
TC2 = "5000000004"

leads.save_team([
    {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
    {"mobile": DP2, "name": "DP Two", "role": "dp", "active": True},
    {"mobile": TC1, "name": "TC One", "role": "tc", "active": True},
    {"mobile": TC2, "name": "TC Two", "role": "tc", "active": True},
])

# ── Active assignment roster ───────────────────────────────────────────────
section("Active delivery-boy roster")
_original_team = leads.team()
_original_areas = dpareas.load()
INACTIVE_DP = "5000000005"
INACTIVE_AREA_DP = "5000000006"
try:
    leads.save_team([
        {"mobile": DP1, "name": "DP One", "role": "dp", "active": True},
        {"mobile": DP2, "name": "DP Two", "role": "dp", "active": True},
        {"mobile": INACTIVE_DP, "name": "Inactive DP",
         "role": "dp", "active": False},
        {"mobile": INACTIVE_AREA_DP, "name": "Inactive Area DP",
         "role": "dp", "active": True},
        {"mobile": TC1, "name": "TC One", "role": "tc", "active": True},
    ])
    dpareas.save_area(INACTIVE_DP, name="Inactive DP",
                      pincodes=["700099"], active=True)
    dpareas.save_area(INACTIVE_AREA_DP, name="Inactive Area DP",
                      pincodes=["700098"], active=False)
    roster = advance._dp_list()
    ok("active team DP roster me hai", DP1 in roster and DP2 in roster, roster)
    ok("inactive team member active area ke saath bhi exclude hai",
       INACTIVE_DP not in roster, roster)
    ok("inactive area roster se exclude hai",
       INACTIVE_AREA_DP not in roster, roster)
finally:
    leads.save_team(_original_team)
    dpareas.save(_original_areas)


def merge_shipments(records):
    ingest.merge_shipments(records, DATA)
    store.clear_cache()


def shipment(sid, pin="", hub="", status="In_Transit"):
    return {"shipment_id": sid, "status": status,
            "delivery_pincode": pin, "delivery_hub": hub,
            "total_price": 100}


# ── Reopened LEAD assignment + BUSY preservation ───────────────────────────
section("LEAD reassignment and BUSY same-lead preservation")

merge_shipments({
    "LEADPIN": shipment("LEADPIN", pin="700001"),
    "LEADHUB": shipment("LEADHUB", hub="HUBX"),
    "LEADRR": shipment("LEADRR"),
    "LEADSTOCK": shipment("LEADSTOCK", pin="700003"),
    "MISSINGDP": shipment("MISSINGDP", pin="700005"),
    "NORMAL": shipment("NORMAL", pin="700006"),
    "NOASSIGN": shipment("NOASSIGN"),
    "BUSYLEAD": shipment("BUSYLEAD", pin="700004"),
    "TCQUEUE": shipment("TCQUEUE"),
    "BADSTATUS": shipment("BADSTATUS"),
    "BADDELIVERY": shipment("BADDELIVERY"),
    "TERMDEL": shipment("TERMDEL"),
    "ADMINREOPEN": shipment("ADMINREOPEN"),
    "TERMCAN": shipment("TERMCAN"),
    "TERM_RTO": shipment("TERM_RTO"),
    "WAITBUSY": shipment("WAITBUSY"),
    "WAITND": shipment("WAITND"),
    "QUEUEEXCL": shipment("QUEUEEXCL"),
})

leads.save_assignments({
    "LEADPIN": {"dp": DP2, "tc": TC1},
    "LEADSTOCK": {"dp": DP2, "tc": TC1},
    "BUSYLEAD": {"dp": DP2, "tc": TC1},
})

stock_calls = []
capacity_calls = []


def fake_gate_rows(rows, item_key="item", items=None, idx=None):
    stock_calls.append([r.get("shipment_id") for r in (rows or [])])
    allowed, blocked = [], []
    for row in rows or []:
        if row.get("shipment_id") == "LEADSTOCK":
            rr = dict(row)
            rr["_stock_reason"] = "not_in_stock"
            blocked.append(rr)
        else:
            allowed.append(row)
    return allowed, blocked


def fake_capacity_enforce(rows, by="capacity"):
    capacity_calls.append([r.get("shipment_id") for r in (rows or [])])
    return {"moved": 0, "from": {}, "load": {}}


def fake_revalidate(ids, by="", status=""):
    # Simulate pincode revalidation clearing the DP.  on_status_changed()
    # must restore the acting DP from its pre-hook snapshot for BUSY.
    if str(status or "").lower() == "busy":
        with leads.assignment_lock():
            a = leads.assignments()
            for sid in ids or []:
                rec = a.get(sid) or {}
                rec["dp"] = ""
                a[sid] = rec
            leads.save_assignments(a)
    return {"ok": True, "checked": list(ids or [])}


saved = {
    "pin_map": advance.pincode_dp_map,
    "hub_map": advance.hub_dp_map,
    "dp_list": advance._dp_list,
    "gate_rows": stockgate.gate_rows,
    "capacity_enforce": capacity.enforce,
    "revalidate": pinwatch.revalidate,
}
advance.pincode_dp_map = lambda: {"700001": DP1, "700003": DP2,
                                 "700005": DP2, "700006": DP1}
advance.hub_dp_map = lambda: {"HUBX": DP2}
advance._dp_list = lambda: [DP1, DP2]
stockgate.gate_rows = fake_gate_rows
capacity.enforce = fake_capacity_enforce
pinwatch.revalidate = fake_revalidate

try:
    out = advance.on_status_changed(
        ["LEADPIN", "LEADHUB", "LEADRR", "LEADSTOCK"],
        "lead", by="admin", actor_role="admin")
    a = leads.assignments()
    ok("reopened LEAD: pincode rule assigns mapped DP",
       (a.get("LEADPIN") or {}).get("dp") == DP1, a.get("LEADPIN"))
    # ⚠️ (12-Dec round-23) STRICT RULE: delivery-boy assignment SIRF
    #    pincode se. HUB fallback aur round-robin fallback BAND.
    ok("reopened LEAD: hub fallback BAND - pincode na hai to koi DP nahi",
       not (a.get("LEADHUB") or {}).get("dp"), a.get("LEADHUB"))
    ok("reopened LEAD: round-robin fallback BAND - pincode na hai to koi DP nahi",
       not (a.get("LEADRR") or {}).get("dp"), a.get("LEADRR"))
    ok("reopened LEAD: calls (TC) phir bhi assign hote hain",
       bool((a.get("LEADHUB") or {}).get("tc")),
       a.get("LEADHUB"))
    ok("reopened LEAD: stock gate runs", bool(stock_calls), stock_calls)
    ok("reopened LEAD: capacity enforcement runs", bool(capacity_calls),
       capacity_calls)
    ok("reopened LEAD: out-of-stock row gets no delivery boy",
       not (a.get("LEADSTOCK") or {}).get("dp"), a.get("LEADSTOCK"))

    # Missing-DP retry uses the normal rule path (stock gate + capacity).
    stock_calls.clear()
    capacity_calls.clear()
    leads.save_assignments({
        "MISSINGDP": {"dp": "", "tc": TC1},
        "NORMAL": {"dp": DP2, "tc": TC1},
        "BUSYLEAD": {"dp": DP2, "tc": TC1},
    })
    missing_out = advance.assign_lead(["MISSINGDP"], by="test-missing")
    a = leads.assignments()
    ok("missing DP fallback: pincode rule fills the DP",
       (a.get("MISSINGDP") or {}).get("dp") == DP2,
       (a.get("MISSINGDP"), missing_out))
    ok("missing DP fallback: stock gate runs",
       any("MISSINGDP" in (ids or []) for ids in stock_calls), stock_calls)
    ok("missing DP fallback: capacity enforcement runs",
       any("MISSINGDP" in (ids or []) for ids in capacity_calls),
       capacity_calls)

    # Normal auto-assignment preserves an existing DP; confirmed mode uses
    # the current pincode rule when a map is available.
    advance.auto_assign_dp(["NORMAL"], by="test-normal")
    ok("normal auto-assign existing DP preserve karta hai",
       (leads.assignments().get("NORMAL") or {}).get("dp") == DP2,
       leads.assignments().get("NORMAL"))
    advance.auto_assign_dp(["NORMAL"], by="test-confirmed", hub_first=True)
    ok("confirmed auto-assign pincode rule apply karta hai",
       (leads.assignments().get("NORMAL") or {}).get("dp") == DP1,
       leads.assignments().get("NORMAL"))

    stock_calls.clear()
    capacity_calls.clear()
    ops.set_status("BUSYLEAD", ops.STATUS_BUSY, by=DP2)
    out = advance.on_status_changed(["BUSYLEAD"], "busy", by=DP2,
                                    actor_role="dp")
    a = leads.assignments()
    ok("BUSY: acting delivery boy is restored/preserved",
       (a.get("BUSYLEAD") or {}).get("dp") == DP2, a.get("BUSYLEAD"))
    ok("BUSY: acting telecaller is preserved",
       (a.get("BUSYLEAD") or {}).get("tc") == TC1, a.get("BUSYLEAD"))
    ok("BUSY: same-lead retry does not invoke capacity shift",
       not capacity_calls, capacity_calls)
    ok("BUSY: same-lead retry does not reassign via stock gate",
       not stock_calls, stock_calls)

    # Normal non-retry statuses (for example cancelled) never create a DP
    # assignment.  Only confirmed (plus explicit lead/pending reopen) may.
    stock_calls.clear()
    capacity_calls.clear()
    leads.save_assignments({"NOASSIGN": {"dp": "", "tc": TC1}})
    hook = advance.on_status_changed(["NOASSIGN"], "cancelled", by="admin",
                                     actor_role="admin")
    ok("cancelled status delivery-boy assignment create nahi karta",
       not (leads.assignments().get("NOASSIGN") or {}).get("dp"),
       leads.assignments().get("NOASSIGN"))
    ok("cancelled status assignment hook skip hota hai",
       (hook or {}).get("skipped") == "not an assignment status", hook)
finally:
    advance.pincode_dp_map = saved["pin_map"]
    advance.hub_dp_map = saved["hub_map"]
    advance._dp_list = saved["dp_list"]
    stockgate.gate_rows = saved["gate_rows"]
    capacity.enforce = saved["capacity_enforce"]
    pinwatch.revalidate = saved["revalidate"]

# ── Capacity ignores terminal / excluded rows ───────────────────────────────
section("Capacity active-load calculation")
leads.save_assignments({
    "CAPACTIVE": {"dp": DP1},
    "CAPTERM": {"dp": DP1},
    "CAPEXCL": {"dp": DP1},
})
ops.set_status("CAPTERM", ops.STATUS_DELIVERED, by=DP1)
saved_excl = store.is_shipment_excluded
store.is_shipment_excluded = lambda sid: str(sid).upper() == "CAPEXCL"
try:
    load = capacity.load_today(DP1)
    ok("capacity counts active rows only", load.get(DP1) == 1, load)
finally:
    store.is_shipment_excluded = saved_excl

# ── App API validation, terminal status, queues, same-lead next ────────────
section("App API validation / terminal queue / BUSY next")
ops.create_app_user("DP App", DP1, "pass1234", role="dp")
ops.create_app_user("DP App Two", DP2, "pass1234", role="dp")
ops.create_app_user("TC App", TC1, "pass1234", role="tc")
dp_token = ops.issue_token(DP1)
dp2_token = ops.issue_token(DP2)
tc_token = ops.issue_token(TC1)

leads.save_assignments({
    "BADSTATUS": {"dp": DP1},
    "BADDELIVERY": {"dp": DP1},
    "TERMDEL": {"dp": DP1},
    "ADMINREOPEN": {"dp": DP1},
    "TERMCAN": {"dp": DP1},
    "TERM_RTO": {"dp": DP1},
    "TCQUEUE": {"dp": DP1, "tc": TC1},
    "WAITBUSY": {"dp": DP1, "tc": TC1},
    "WAITND": {"dp": DP1, "tc": TC1},
    "QUEUEEXCL": {"dp": DP1, "tc": TC1},
})
ops.set_status("TERMDEL", ops.STATUS_DELIVERED, by=DP1)
ops.set_status("ADMINREOPEN", ops.STATUS_DELIVERED, by=DP1)
ops.set_status("TERMCAN", ops.STATUS_CANCELLED, by=DP1)
ops.set_status("TERM_RTO", ops.STATUS_RTO, by=DP1)
ops.set_status("WAITBUSY", ops.STATUS_BUSY, by=DP1)
ops.set_status("WAITND", ops.STATUS_NOT_DELIVERED, by=TC1)

import app as appmod  # noqa: E402
flask_app = appmod.app
flask_app.config["TESTING"] = True
client = flask_app.test_client()

r = client.post("/api/app/status",
                json={"tracking_id": "BADSTATUS", "status": "delivred"},
                headers={"Authorization": "Bearer " + dp_token})
ok("app/status unsupported status -> 400", r.status_code == 400,
   "%s %s" % (r.status_code, r.get_json()))
ok("app/status unsupported status does not write status",
   "BADSTATUS" not in ops.status_map(), ops.status_map().get("BADSTATUS"))

r = client.post("/api/app/status",
                json={"tracking_id": "BADSTATUS", "status": "busy",
                      "outcome": "delivred"},
                headers={"Authorization": "Bearer " + dp_token})
ok("app/status unsupported outcome -> 400", r.status_code == 400,
   "%s %s" % (r.status_code, r.get_json()))

r = client.post("/api/app/delivery",
                json={"tracking_id": "BADDELIVERY", "status": "busy"},
                headers={"Authorization": "Bearer " + dp_token})
ok("app/delivery unsupported delivery status -> 400", r.status_code == 400,
   "%s %s" % (r.status_code, r.get_json()))

r = client.post("/api/app/status",
                json={"tracking_id": "BADSTATUS", "status": "busy"},
                headers={"Authorization": "Bearer " + dp_token})
ok("app/status BUSY -> 200", r.status_code == 200,
   "%s %s" % (r.status_code, r.get_json()))
ok("app/status BUSY writes explicit busy status",
   (ops.status_map().get("BADSTATUS") or {}).get("status") == "busy",
   ops.status_map().get("BADSTATUS"))

r = client.post("/api/app/status",
                json={"tracking_id": "TERMDEL", "status": "busy"},
                headers={"Authorization": "Bearer " + dp_token})
ok("terminal delivered lead cannot be reopened by app",
   r.status_code == 409, "%s %s" % (r.status_code, r.get_json()))
ok("terminal delivered status remains delivered",
   (ops.status_map().get("TERMDEL") or {}).get("status") == "delivered",
   ops.status_map().get("TERMDEL"))

# Admin may explicitly reopen a terminal lead.  Once reopened, the app can
# retry the SAME tracking ID; app users still cannot perform that reopen.
with client.session_transaction() as sess:
    sess["admin"] = True
    sess["admin_id"] = "retry-test"
_saved_gate_rows = stockgate.gate_rows
stockgate.gate_rows = lambda rows, item_key="item": (list(rows or []), [])
try:
    r = client.post("/api/lead-status",
                    json={"ids": ["ADMINREOPEN"], "status": "lead"})
finally:
    stockgate.gate_rows = _saved_gate_rows
ok("admin can explicitly reopen a terminal lead", r.status_code == 200,
   "%s %s" % (r.status_code, r.get_json()))
ok("admin reopen writes LEAD status",
   (ops.status_map().get("ADMINREOPEN") or {}).get("status") == "lead",
   ops.status_map().get("ADMINREOPEN"))
reopened_dp = str((leads.assignments().get("ADMINREOPEN") or {}).get("dp") or "")
reopened_token = dp_token if reopened_dp == DP1 else dp2_token
r = client.post("/api/app/status",
                json={"tracking_id": "ADMINREOPEN", "status": "busy"},
                headers={"Authorization": "Bearer " + reopened_token})
ok("app can retry the same ID after admin reopen", r.status_code == 200,
   "%s %s dp=%s" % (r.status_code, r.get_json(), reopened_dp))

# A legacy POD-only delivery is still terminal until an explicit ops status
# reopens it.  This protects old records without blocking an admin reopen.
from core import delivery  # noqa: E402
delivery.record_delivery("PODLEGACY", by=DP1, cod_amount=0, photos_list=[])
ops.set_status("PODLEGACY", ops.STATUS_LEAD, by="admin")
with flask_app.app_context():
    ok("explicit non-terminal ops status overrides an old POD terminal record",
       appmod._app_terminal_error("PODLEGACY", ops.STATUS_BUSY) is None)

# ⚠️ (12-Dec round-27) STALE ASSERTION FIXED:
#    round-25 me "force blank" ko EXPLICITLY "change to fresh" bana diya
#    gaya tha (POD record bhi 'reopened' hota hai -> COD settlement se
#    hat jata hai). Web UI ye user ko confirm-dialog me clearly warn
#    karti hai ("FORCE ON: ... POD record reopened ho jayega"), to ye
#    INTENDED behaviour hai. Is liye pehle ka assertion (force blank ke
#    baad bhi terminal) ab galat hai.
#    Naya contract:
#      * force blank  -> change to fresh -> POD reopened, lead non-terminal
#      * normal blank -> delivered lead BLOCKED, POD record INTACT
_r = ops.clear_status("PODLEGACY", by="admin", admin=True, force=True)
ok("force blank = change to fresh: POD reopened",
   (delivery.get("PODLEGACY") or {}).get("status") == "reopened",
   delivery.get("PODLEGACY"))
with flask_app.app_context():
    ok("after change-to-fresh the lead is NOT terminal anymore",
       appmod._app_terminal_error("PODLEGACY", ops.STATUS_BUSY) is None)

delivery.record_delivery("PODLEGACY2", by=DP1, cod_amount=0, photos_list=[])
_r2 = ops.clear_status("PODLEGACY2", by="admin", admin=True)
ok("normal blank on delivered lead is BLOCKED", bool((_r2 or {}).get("error")),
   _r2)
ok("normal blank: POD record intact (terminal)",
   (delivery.get("PODLEGACY2") or {}).get("status") == delivery.STATUS_DELIVERED,
   delivery.get("PODLEGACY2"))
with flask_app.app_context():
    ok("POD-only delivery remains terminal without an explicit reopen",
       appmod._app_terminal_error("PODLEGACY2", ops.STATUS_BUSY) is not None)

r = client.get("/api/app/leads?fresh=1&limit=100",
               headers={"Authorization": "Bearer " + tc_token})
rows = (r.get_json() or {}).get("rows") or []
returned = {str(x.get("tracking_id") or "") for x in rows}
ok("TC queue excludes delivered terminal lead", "TERMDEL" not in returned,
   returned)
ok("TC queue excludes cancelled terminal lead", "TERMCAN" not in returned,
   returned)
ok("TC queue excludes RTO terminal lead", "TERM_RTO" not in returned,
   returned)
ok("TC queue keeps BUSY lead for same-ID retry",
   "WAITBUSY" in returned, returned)
# ⚠️ (16-Dec round-51) USER RULE (round-43): not-delivered (FAILED) ab
#    DIAL-BLOCKED hai - TC queue me wapas NAHI aata (admin reopen kare
#    tabhi). Purana "same-ID retry" behaviour user ne badla hai.
ok("TC queue EXCLUDES not-delivered lead (dial-blocked)",
   "WAITND" not in returned, returned)

# Excluded shipments must not be returned to either app queue.
# ⚠️ Ab REAL exclusion rule use hota hai (settings prefix) - canonical
#    count contract (core/dpcount.py) SQLite visibility set se padhta hai.
from core import settings as _settings_mod  # noqa: E402

_saved_prefixes = list(_settings_mod.exclude_prefixes())
_settings_mod.set_exclude_prefixes("QUEUEEXCL")
store.clear_cache()
try:
    r = client.get("/api/app/leads?fresh=1&limit=100",
                   headers={"Authorization": "Bearer " + tc_token})
    returned = {str(x.get("tracking_id") or "")
                for x in ((r.get_json() or {}).get("rows") or [])}
    ok("TC queue excludes hidden shipment", "QUEUEEXCL" not in returned,
       returned)
    r = client.get("/api/app/leads?limit=100",
                   headers={"Authorization": "Bearer " + dp_token})
    returned = {str(x.get("tracking_id") or "")
                for x in ((r.get_json() or {}).get("rows") or [])}
    ok("DP queue excludes hidden shipment", "QUEUEEXCL" not in returned,
       returned)
    ok("DP queue keeps BUSY lead for same-ID retry",
       "WAITBUSY" in returned, returned)
    ok("DP queue excludes terminal lead", "TERMDEL" not in returned,
       returned)
finally:
    _settings_mod.set_exclude_prefixes(",".join(_saved_prefixes))
    store.clear_cache()

ops.set_status("TCQUEUE", ops.STATUS_BUSY, by=TC1)
r = client.post("/api/app/submit",
                json={"tracking_id": "TCQUEUE", "outcome": "busy",
                      "feedback": "Busy"},
                headers={"Authorization": "Bearer " + tc_token})
body = r.get_json() or {}
ok("TC submit BUSY -> 200", r.status_code == 200,
   "%s %s" % (r.status_code, body))
# ⚠️ (16-Dec round-51) USER RULE: "status change karte hi automatic
#    next lead aa jayegi" - BUSY ke baad bhi NEXT lead alag aati hai
#    (same lead wapas nahi - wo busy list me rehti hai).
_nxt = (body.get("next") or {}).get("tracking_id")
ok("TC submit BUSY returns a DIFFERENT lead as next",
   _nxt != "TCQUEUE", body.get("next"))
ok("TC submit BUSY preserves delivery boy",
   (leads.assignments().get("TCQUEUE") or {}).get("dp") == DP1,
   leads.assignments().get("TCQUEUE"))

# Manual assignment must reject an excluded shipment.
saved_excl = store.is_shipment_excluded
store.is_shipment_excluded = lambda sid: str(sid).upper() == "MANUALEXCL"
saved_gate_ids = stockgate.gate_ids
stockgate.gate_ids = lambda ids, item_key="item": (list(ids), [])
try:
    with client.session_transaction() as sess:
        sess["admin"] = True
        sess["admin_id"] = "retry-test"
    r = client.post("/api/assign",
                    json={"ids": ["MANUALEXCL", "MANUALOK"], "dp": DP1})
    body = r.get_json() or {}
    ok("manual assign excludes hidden shipment", r.status_code == 200,
       "%s %s" % (r.status_code, body))
    ok("manual assign reports excluded ID", "MANUALEXCL" in
       (body.get("excluded") or []), body)
    ok("manual assign does not assign hidden shipment",
       "MANUALEXCL" not in leads.assignments(), leads.assignments())
    ok("manual assign still assigns allowed shipment",
       "MANUALOK" in leads.assignments(), leads.assignments())
finally:
    store.is_shipment_excluded = saved_excl
    stockgate.gate_ids = saved_gate_ids

# ── Bags Creator: actual shipment rows, not metadata ───────────────────────
section("Bags Creator actual-row shipment completion")
bags_file = os.path.join(DATA, "bags.json")
with io.open(bags_file, "w", encoding="utf-8") as f:
    json.dump({"bags": [
        {"bag_tracking_id": "BAG-ROW", "shipment_ids": ["BAGSHP1"]},
        {"bag_tracking_id": "BAG-META", "shipment_ids": ["BAGSHP2"]},
        {"bag_tracking_id": "BAG-CASE", "shipment_ids": ["bagcaseid"]},
    ], "index": {}}, f)
merge_shipments({"BAGSHP1": shipment("BAGSHP1"),
                 "BAGCASEID": shipment("BAGCASEID")})
store.clear_cache()
shipped = bagscreator.shipped_bag_ids(force=True)
ok("Bags Creator skips bag with an actual shipment row",
   "BAG-ROW" in shipped, sorted(shipped))
ok("Bags Creator does not skip metadata-only bag",
   "BAG-META" not in shipped, sorted(shipped))
ok("Bags Creator matches shipment IDs case-insensitively",
   "BAG-CASE" in shipped, sorted(shipped))

merge_shipments({"BAGSHP2": shipment("BAGSHP2")})
shipped = bagscreator.shipped_bag_ids(force=False)
ok("Bags Creator cache invalidates after new shipment row arrives",
   "BAG-META" in shipped, sorted(shipped))

# ── Bulk Bags: ledger cannot suppress missing shipment-row refetch ─────────
section("Bulk Bags missing-row ledger refetch")
# ⚠️ Tracking IDs "SHIP..." nahi rakhte - default 4th-char exclusion rule
#    ('P' = prepaid) unhe hide kar deta hai, aur Bulk Bags ab exclusion-first
#    queue banata hai.
merge_shipments({"STOREDID": shipment("STOREDID")})
saved_paths = {
    "state": bulkbags.STATE_FILE,
    "shipments": bulkbags.SHIPMENTS_FILE,
    "done": bulkbags.SHIPMENTS_DONE_FILE,
    "found": bulkbags.FOUND_FILE,
    "private": bulkbags.PRIVATE_DIR,
}
saved_run_chunks = bulkbags._run_chunks
saved_merge = bulkbags.ingest.merge_shipments
fetched_ids = []
merged_records = []

bulk_state = os.path.join(PRIVATE, "bulk_state_test.json")
ship_file = os.path.join(PRIVATE, "bulk_shipments_test.txt")
done_file = os.path.join(PRIVATE, "bulk_done_test.txt")
found_file = os.path.join(PRIVATE, "bulk_found_test.txt")
with io.open(ship_file, "w", encoding="utf-8") as f:
    f.write("STOREDID\n")
with io.open(done_file, "w", encoding="utf-8") as f:
    f.write("STOREDID\nABSENTID\n")
bulkbags.STATE_FILE = bulk_state
bulkbags.SHIPMENTS_FILE = ship_file
bulkbags.SHIPMENTS_DONE_FILE = done_file
bulkbags.FOUND_FILE = found_file
bulkbags.PRIVATE_DIR = PRIVATE


def fake_run_chunks(batch, source, fetch, sizes, known_missing, on_chunk=None):
    out = []
    for c in batch:
        cids = list(c.get("ids") or [])
        fetched_ids.extend(cids)
        recs = {sid: shipment(sid) for sid in cids}
        if on_chunk:
            on_chunk(c, recs, set(), set(), {"calls": 1, "split": 0})
        out.append((c, recs, set(), set(), {"calls": 1, "split": 0}))
    return out, None, False


def recording_merge(records, data_dir):
    merged_records.extend(list((records or {}).keys()))
    return saved_merge(records, data_dir)


bulkbags._run_chunks = fake_run_chunks
bulkbags.ingest.merge_shipments = recording_merge
try:
    bulkbags._cancel.clear()
    bulkbags._phase_shipments({"phase": "follow"}, None)
    ok("Bulk Bags refetches ledger ID with no shipment row",
       "ABSENTID" in fetched_ids, fetched_ids)
    ok("Bulk Bags does not refetch ledger ID whose row exists",
       "STOREDID" not in fetched_ids, fetched_ids)
    ok("Bulk Bags fetched shipment reaches merge_shipments",
       "ABSENTID" in merged_records, merged_records)
    ok("Bulk Bags merged missing row into shipment store",
       "ABSENTID" in set(sq.shipment_ids_in(["ABSENTID"])),
       sq.shipment_ids_in(["ABSENTID"]))

    # Resume case: a stale ledger ID is already inside a DONE chunk.  It
    # must be appended as pending work because no shipment row exists.
    fetched_ids.clear()
    merged_records.clear()
    with io.open(done_file, "w", encoding="utf-8") as f:
        f.write("STOREDID\nRESUMEID\n")
    resume_state = {
        "phase": "follow",
        "ship_queue": [{"ids": ["RESUMEID"], "step": 0, "tries": 0,
                        "state": "done", "found": 0, "missing": 0}],
    }
    bulkbags._phase_shipments(resume_state, None)
    ok("Bulk Bags resume stale DONE chunk ko pending retry me bhejta hai",
       "RESUMEID" in fetched_ids, fetched_ids)
    ok("Bulk Bags resume fetched row merge karta hai",
       "RESUMEID" in merged_records, merged_records)
finally:
    bulkbags._run_chunks = saved_run_chunks
    bulkbags.ingest.merge_shipments = saved_merge
    bulkbags.STATE_FILE = saved_paths["state"]
    bulkbags.SHIPMENTS_FILE = saved_paths["shipments"]
    bulkbags.SHIPMENTS_DONE_FILE = saved_paths["done"]
    bulkbags.FOUND_FILE = saved_paths["found"]
    bulkbags.PRIVATE_DIR = saved_paths["private"]

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
print("----------------------------------------")
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
