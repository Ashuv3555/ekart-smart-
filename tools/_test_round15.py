"""ROUND 15 (10-Dec) - BAGS_AUTO_SKIP + ADMIN STATUS CHANGE + TEAM CHANGES.

Covers:
  1) core/bagscreator.py  - shipped bag IDs AUTO SKIP (jinse shipment aa
                            chuki hai -> dobara check nahi hote)
  2) core/ops.py          - admin status edit (single + bulk) + audit +
                            team-changes list (TC / DP / admin)
  3) app.py routes        - /api/lead-status (single + bulk),
                            /api/team-changes
  4) STATUS SEPARATION    - TMS shipment status (Delivered/RTO/Cancelled)
                            aur HAMARA internal status alag hain
  5) TeleCaller app       - NEXT LEAD + AUTO DIAL (static check)

⚠️ Ye test offline hai - koi live TMS / sheet / Chrome call NAHI hota.
   Sirf temp private/data folders use hote hain.
"""
import io
import json
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="r15_")
os.environ["EKART_PRIVATE_DIR"] = os.path.join(TMP, "private")
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_AUTOPULL"] = "0"
os.environ["EKART_CSRF_FILE_CACHE"] = "0"
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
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


# ═════════════════════════════════════════════════ 1) BAGS AUTO SKIP
section("1) bagscreator - shipped bag IDs AUTO SKIP")

# fake bag dataset: 1 bag jiski shipment aa chuki hai, 1 jiski nahi
_fake_bags = {
    "bags": [
        # POORA bag - linked SAARI shipments aa chuki hain -> auto skip.
        {"bag_tracking_id": "EDELDBR-2180105", "shipment_ids": ["SHP001"]},
        # Metadata-only bag: shipment_ids hone par bhi actual shipments row
        # nahi hai, isliye ise skip NAHI karna chahiye.
        {"bag_tracking_id": "EDELDBR-2180106", "shipment_ids": ["SHP_META_ONLY"]},
        {"bag_tracking_id": "EDRKDEL-363749", "shipment_ids": ["SHP003"]},
        # PARTIAL bag - ek linked shipment missing -> skip NAHI (baaki
        # IDs abhi bhi fetch karne hain).
        {"bag_tracking_id": "EDELDBR-2180107", "shipment_ids": ["SHP001", "SHP002"]},
    ],
    "index": {"SHP001": ["EDELDBR-2180105"]},
}
with io.open(os.path.join(os.environ["EKART_DATA_DIR"], "bags.json"),
             "w", encoding="utf-8") as _f:
    json.dump(_fake_bags, _f)

from core import bagscreator, ingest  # noqa: E402

# Bags Creator ka skip decision ACTUAL shipment rows par based hai, sirf
# bags.json metadata par nahi.
ingest.merge_shipments({
    "SHP001": {"shipment_id": "SHP001", "status": "In_Transit"},
    "SHP003": {"shipment_id": "SHP003", "status": "In_Transit"},
}, os.environ["EKART_DATA_DIR"])

shipped = bagscreator.shipped_bag_ids(force=True)
ok("shipped_bag_ids: sirf shipment wale bags", shipped == {"EDELDBR-2180105", "EDRKDEL-363749"},
   sorted(shipped))

skip, todo = bagscreator._split_shipped(["EDELDBR-2180105", "EDELDBR-2180106"])
ok("_split_shipped: shipped -> skip", skip == ["EDELDBR-2180105"], skip)
ok("_split_shipped: baaki -> todo", todo == ["EDELDBR-2180106"], todo)
skip2, todo2 = bagscreator._split_shipped(["edel dbr-2180105".replace(" ", ""), "EDELDBR-2180106"])
ok("_split_shipped: case-insensitive", skip2 == ["edel dbr-2180105".replace(" ", "")], skip2)
# PARTIAL bag (ek linked shipment missing) -> skip NAHI hona chahiye
ok("shipped_bag_ids: partial bag skip nahi hota",
   "EDELDBR-2180107" not in shipped, sorted(shipped))
skip3, todo3 = bagscreator._split_shipped(["EDELDBR-2180107"])
ok("_split_shipped: partial bag todo me", skip3 == [] and
   todo3 == ["EDELDBR-2180107"], (skip3, todo3))

# ── start(): sirf todo IDs bulkbags ko jate hain ────────────────────────
_bc_state = {
    "ids": ["EDELDBR-2180105", "EDELDBR-2180106", "EDRKDEL-363749"],
    "sheet_total": 3, "sheet_cells": 3, "sheet_rows": 1,
    "hubs": [{"hub": "HUB1", "name": "HUB1", "total": 3,
              "ids": ["EDELDBR-2180105", "EDELDBR-2180106", "EDRKDEL-363749"]}],
}
_bagscreator_state = bagscreator.state
_bagscreator_refresh = bagscreator._refresh_now
_bulkbags_start = bagscreator.bulkbags.start
_captured = {}


def _fake_start(ids=None, with_shipments=True, with_detail=False,
               recheck=False):
    _captured["ids"] = list(ids or [])
    _captured["recheck"] = bool(recheck)
    return {"ok": True, "already": False, "queued": False, "bags": {}}


try:
    bagscreator.state = lambda: dict(_bc_state)
    bagscreator._refresh_now = lambda timeout=25: {"ok": True}
    bagscreator.bulkbags.start = _fake_start
    r = bagscreator.start()
    ok("start(): sirf non-shipped IDs check hote hain",
       _captured.get("ids") == ["EDELDBR-2180106"], _captured.get("ids"))
    ok("start(): skipped_shipped count", int(r.get("skipped_shipped") or 0) == 2, r)
    ok("start(): to_check count", int(r.get("to_check") or 0) == 1, r)
    ok("start(): total = sheet total", int(r.get("sheet_total") or 0) == 3, r)
    ok("start(): message me skip bata", "skip" in (r.get("message") or "").lower(), r.get("message"))

    # ── sab shipped -> kuch check nahi karna ────────────────────────────
    _bc_state2 = dict(_bc_state)
    _bc_state2["ids"] = ["EDELDBR-2180105", "EDRKDEL-363749"]
    bagscreator.state = lambda: dict(_bc_state2)
    r2 = bagscreator.start()
    ok("start(): sab shipped -> started=False", r2.get("started") is False, r2)
    ok("start(): sab shipped -> to_check=0", int(r2.get("to_check") or 0) == 0, r2)

    # ── status(): shipped / to_check counts ──────────────────────────────
    bagscreator.state = lambda: dict(_bc_state)
    st = bagscreator.status(refresh=False)
    ok("status(): shipped count", int(st.get("shipped") or 0) == 2, st.get("shipped"))
    ok("status(): to_check count", int(st.get("to_check") or 0) == 1, st.get("to_check"))
    ok("status(): skipped_shipped count", int(st.get("skipped_shipped") or 0) == 2, st)
    _h = (st.get("hubs") or [{}])[0]
    ok("status(): hub shipped count", int(_h.get("shipped") or 0) == 2, _h)
    ok("status(): hub todo count", int(_h.get("todo") or 0) == 1, _h)
    ok("status(): hub pending = sirf unchecked non-shipped",
       int(_h.get("pending") or 0) == 1, _h)
finally:
    bagscreator.state = _bagscreator_state
    bagscreator._refresh_now = _bagscreator_refresh
    bagscreator.bulkbags.start = _bulkbags_start

# ═════════════════════════════════════════════════ 2) ADMIN STATUS + AUDIT
section("2) ops - admin status change (single + bulk) + audit trail")

from core import ops  # noqa: E402

ops.set_status("R15LEAD001", status="called", by="1234567891")
ok("TC set_status -> status_map me hai",
   (ops.status_map().get("R15LEAD001") or {}).get("status") == "called",
   ops.status_map().get("R15LEAD001"))
ok("TC set_status -> audit nahi banta",
   not (ops.status_map().get("R15LEAD001") or {}).get("edited_by"),
   ops.status_map().get("R15LEAD001"))

r = ops.set_status("R15LEAD001", status="confirmed", by="admin1",
                   name="Admin", note="fake change theek kiya", admin=True)
ok("admin set_status ok", r.get("ok") is True, r)
ok("admin set_status -> previous status", r.get("previous") == "called", r)
_rec = ops.status_map().get("R15LEAD001") or {}
ok("admin set_status -> prev_status record me", _rec.get("prev_status") == "called", _rec)
ok("admin set_status -> prev_outcome record me", _rec.get("prev_outcome") == "", _rec)
ok("admin set_status -> outcome naye status ke saath consistent",
   _rec.get("outcome") == "confirmed", _rec)
ok("admin set_status -> edited_by", _rec.get("edited_by") == "admin1", _rec)
ok("admin set_status -> edited_at", bool(_rec.get("edited_at")), _rec)
ok("admin set_status -> status set hua", _rec.get("status") == "confirmed", _rec)

# bulk (loop) - 3 leads ek saath
for _i in ("R15LEAD002", "R15LEAD003", "R15LEAD004"):
    ops.set_status(_i, status="pending", by="1234567892")
for _i in ("R15LEAD002", "R15LEAD003", "R15LEAD004"):
    ops.set_status(_i, status="delivered", by="admin1", note="bulk fix", admin=True)
for _i in ("R15LEAD002", "R15LEAD003", "R15LEAD004"):
    ok("bulk %s -> delivered" % _i,
       (ops.status_map().get(_i) or {}).get("status") == "delivered",
       ops.status_map().get(_i))

_audit = json.load(io.open(ops.AUDIT_FILE, encoding="utf-8"))
_edits = [c for c in (_audit.get("changes") or []) if c.get("kind") == "status_edit"]
ok("audit file me 4 status_edit", len(_edits) == 4, len(_edits))
ok("audit me from/to status", _edits[0].get("from_status") == "called"
   and _edits[0].get("to_status") == "confirmed", _edits[0] if _edits else None)
ok("audit me from/to outcome", _edits[0].get("to_outcome") == "confirmed",
   _edits[0] if _edits else None)

# ── team changes list (TC call + DP delivery + admin edit) ──────────────
ops.log_call("R15LEAD001", by="1234567891", name="TC Ram",
             feedback="Confirmed", customer_mobile="1234567899")
try:
    from core import delivery
    delivery.record_delivery("R15LEAD003", by="1234567893",
                              customer_name="DP Shyam", cod_amount=499)
except Exception as _e:
    print("    (delivery mock skip: %s)" % _e)

rows = ops.team_changes(limit=500)
_kinds = {}
for _r in rows:
    _kinds[_r.get("kind")] = _kinds.get(_r.get("kind"), 0) + 1
ok("team_changes: status_edit rows", _kinds.get("status_edit", 0) >= 1, _kinds)
ok("team_changes: call rows (TC)", _kinds.get("call", 0) >= 1, _kinds)
ok("team_changes: delivery rows (DP)", _kinds.get("delivery", 0) >= 1, _kinds)
ok("team_changes: status rows", _kinds.get("status", 0) >= 1, _kinds)
_ed = [r for r in rows if r.get("kind") == "status_edit"]
ok("team_changes: who + when + what", all(
    r.get("who") and r.get("at") and r.get("tracking_id") for r in _ed), _ed[:2])
ok("team_changes: role admin", _ed and _ed[0].get("role") == "admin", _ed[:1])
_only_admin = ops.team_changes(limit=100, kind="status_edit")
ok("team_changes: kind filter", len(_only_admin) == len(_ed), (len(_only_admin), len(_ed)))

# ═════════════════════════════════════════════════ 2b) STATUS BLANK
section("2b) ops.clear_status - lead vapis blank (dobara calling)")

ops.set_status("R15BLANK001", status="confirmed", by="1234567891")
ok("blank: pehle status set hai",
   (ops.status_map().get("R15BLANK001") or {}).get("status") == "confirmed",
   ops.status_map().get("R15BLANK001"))
rb = ops.clear_status("R15BLANK001", by="admin1", note="dobara calling",
                       admin=True)
ok("blank: ok", rb.get("ok") is True, rb)
ok("blank: previous status bataya", rb.get("previous") == "confirmed", rb)
ok("blank: status_map se entry hat gayi",
   "R15BLANK001" not in ops.status_map(), list(ops.status_map())[:6])
_aud = json.load(io.open(ops.AUDIT_FILE, encoding="utf-8"))
_cl = [c for c in (_aud.get("changes") or []) if c.get("kind") == "status_clear"]
ok("blank: audit me status_clear", len(_cl) == 1, len(_cl))
ok("blank: audit me from_status",
   _cl and _cl[0].get("from_status") == "confirmed", _cl[:1])

# delivered lead blank nahi hoti (safety) - force se hoti hai
try:
    from core import delivery
    delivery.record_delivery("R15BLANK002", by="1234567893",
                              customer_name="Test Customer", cod_amount=99)
except Exception as _e:
    print("    (delivery mock skip: %s)" % _e)
ops.set_status("R15BLANK002", status="delivered", by="1234567893")
_rd = ops.clear_status("R15BLANK002", by="admin1", admin=True)
ok("blank: DELIVER hui lead block hoti hai", _rd.get("ok") is False, _rd)
ok("blank: block hone par status nahi hatta",
   (ops.status_map().get("R15BLANK002") or {}).get("status") == "delivered",
   ops.status_map().get("R15BLANK002"))
_rd2 = ops.clear_status("R15BLANK002", by="admin1", admin=True, force=True)
ok("blank: force se deliver lead bhi blank hoti hai", _rd2.get("ok") is True, _rd2)

_rows2 = ops.team_changes(limit=500)
ok("team_changes: status_clear row dikhta hai",
   any(x.get("kind") == "status_clear" for x in _rows2),
   sorted(set([x.get("kind") for x in _rows2])))

# ═════════════════════════════════════════════════ 3) TMS SEPARATION
section("3) status separation - TMS status vs HAMARA status")
_rec = ops.status_map().get("R15LEAD001") or {}
_bad = [k for k in _rec if k in ("shipment_status", "tms_status", "tms",
                                 "shipment_state", "ekart_status")]
ok("lead_status record me TMS field nahi", not _bad, _bad)
ok("lead_status record me sirf hamare fields",
   set(_rec.keys()) <= {"status", "outcome", "by", "name", "note", "at",
                        "prev_status", "prev_outcome", "edited_at", "edited_by",
                        "actor_role"},
   sorted(_rec.keys()))

_delivery_file = os.path.join(os.environ["EKART_PRIVATE_DIR"], "delivery.json")
_before = io.open(_delivery_file, encoding="utf-8").read() if os.path.exists(_delivery_file) else ""
ops.set_status("R15LEAD002", status="cancelled", by="admin1", admin=True)
_after = io.open(_delivery_file, encoding="utf-8").read() if os.path.exists(_delivery_file) else ""
ok("lead status change se delivery.json (DP record) nahi badla", _before == _after)

_ts_rows = ops.team_changes(limit=500)
ok("team_changes me TMS delivery/cancellation status nahi",
   all((r.get("change") or "") not in ("Delivered", "RTO", "Cancelled")
       or (r.get("kind") or "") in ("delivery", "status")
       for r in _ts_rows), "unexpected tms row")

_src = io.open(os.path.join(BASE, "app.py"), encoding="utf-8").read()
_i = _src.find("def api_lead_status")
_seg = _src[_i:_i + 2200]
# docstring me "TMS" likha hai - asli check: koi TMS function CALL to nahi
ok("api_lead_status me TMS function call nahi",
   ("tms." not in _seg) and ("refresh_all" not in _seg)
   and ("shipment_status" not in _seg), _seg[:200])

# ═════════════════════════════════════════════════ 4) ROUTES (offline)
section("4) app.py routes - admin session (offline, no network)")

import core.tms as _tms_offline          # noqa: E402
_tms_offline.secret = lambda: ""

from app import app as flask_app          # noqa: E402
flask_app.config["TESTING"] = True
_c = flask_app.test_client()

r = _c.get("/api/team-changes")
ok("team-changes no-login -> 401", r.status_code == 401, r.status_code)
r = _c.post("/api/lead-status", json={"ids": ["X1"], "status": "called"})
ok("lead-status no-login -> 401", r.status_code == 401, r.status_code)

with _c.session_transaction() as _sess:
    _sess["admin"] = True
    _sess["admin_id"] = "round15-admin"

r = _c.post("/api/lead-status", json={"ids": ["R15HTTP001"], "status": "confirmed",
                                      "note": "single change"})
ok("lead-status single -> 200", r.status_code == 200, r.status_code)
_j = r.get_json() or {}
ok("lead-status single -> updated=1", int(_j.get("updated") or 0) == 1, _j)
ok("lead-status single -> status map me",
   (ops.status_map().get("R15HTTP001") or {}).get("status") == "confirmed",
   ops.status_map().get("R15HTTP001"))
ok("lead-status single -> edited_by = admin",
   (ops.status_map().get("R15HTTP001") or {}).get("edited_by") == "round15-admin",
   ops.status_map().get("R15HTTP001"))

r = _c.post("/api/lead-status", json={"ids": ["R15HTTP002", "R15HTTP003", "R15HTTP004"],
                                      "status": "delivered",
                                      "note": "bulk change"})
_j = r.get_json() or {}
ok("lead-status bulk -> 200", r.status_code == 200, r.status_code)
ok("lead-status bulk -> updated=3", int(_j.get("updated") or 0) == 3, _j)
for _i in ("R15HTTP002", "R15HTTP003", "R15HTTP004"):
    ok("lead-status bulk -> %s delivered" % _i,
       (ops.status_map().get(_i) or {}).get("status") == "delivered",
       ops.status_map().get(_i))

r = _c.post("/api/lead-status", json={"ids": [], "status": "called"})
ok("lead-status bina ids -> 400", r.status_code == 400, r.status_code)

# ── STATUS BLANK (dobara calling) ───────────────────────────────────────
ops.set_status("R15HTTPBLANK", status="confirmed", by="1234567891")
r = _c.post("/api/lead-status", json={"ids": ["R15HTTPBLANK"], "status": "blank",
                                      "note": "dobara call karo"})
_j = r.get_json() or {}
ok("lead-status blank -> 200", r.status_code == 200, r.status_code)
ok("lead-status blank -> updated=1", int(_j.get("updated") or 0) == 1, _j)
ok("lead-status blank -> status hat gaya",
   "R15HTTPBLANK" not in ops.status_map(), list(ops.status_map())[:8])
ok("lead-status blank -> message", "blank" in (j2 := (_j.get("message") or "")).lower(), j2)

# blank bulk
for _i in ("R15HTTPBL1", "R15HTTPBL2"):
    ops.set_status(_i, status="not_delivered", by="1234567891")
r = _c.post("/api/lead-status", json={"ids": ["R15HTTPBL1", "R15HTTPBL2"],
                                      "status": "blank"})
_j = r.get_json() or {}
ok("lead-status blank bulk -> updated=2", int(_j.get("updated") or 0) == 2, _j)
ok("lead-status blank bulk -> dono hat gaye",
   ("R15HTTPBL1" not in ops.status_map())
   and ("R15HTTPBL2" not in ops.status_map()), list(ops.status_map())[:8])

r = _c.get("/api/team-changes?limit=50")
ok("team-changes admin -> 200", r.status_code == 200, r.status_code)
_j = r.get_json() or {}
ok("team-changes payload rows", isinstance(_j.get("rows"), list), list(_j.keys()))
ok("team-changes me admin edit dikhta hai",
   any(x.get("kind") == "status_edit" for x in (_j.get("rows") or [])), _j.get("count"))
ok("team-changes note: TMS alag hai",
   "alag" in (j_note := (_j.get("note") or "")).lower(), j_note)

# ═══════════════════════════════════════════ 4a) BULK ENGINE (fast write)
section("4a) bulk status set / bulk blank (1000+ leads ek hi write)")

_many = ["R15BULK%03d" % i for i in range(120)]
_rb = ops.set_status_bulk(_many, status="not_delivered", by="1234567891",
                           admin=False)
ok("bulk set: ok", _rb.get("ok") is True, _rb.get("updated"))
ok("bulk set: 120 update", int(_rb.get("updated") or 0) == 120,
   _rb.get("updated"))
_sm = ops.status_map()
ok("bulk set: sab status not_delivered",
   all((_sm.get(i) or {}).get("status") == "not_delivered" for i in _many),
   list(_sm)[:4])

_rb2 = ops.set_status_bulk(_many[:5], status="confirmed", by="admin1",
                            admin=True, note="bulk correction")
ok("bulk set admin: 5 update", int(_rb2.get("updated") or 0) == 5,
   _rb2.get("updated"))
_sm2 = ops.status_map()
ok("bulk set admin: prev_status rakha",
   (_sm2.get("R15BULK000") or {}).get("prev_status") == "not_delivered",
   (_sm2.get("R15BULK000") or {}))
ok("bulk set admin: outcome = status",
   (_sm2.get("R15BULK000") or {}).get("outcome") == "confirmed",
   (_sm2.get("R15BULK000") or {}))

_rb3 = ops.clear_status_bulk(_many, by="admin1", note="dobara calling",
                              admin=True)
ok("bulk blank: 120 clear", int(_rb3.get("updated") or 0) == 120,
   _rb3.get("updated"))
ok("bulk blank: sab status hat gaye",
   all(i not in ops.status_map() for i in _many), list(ops.status_map())[:6])

# bulk blank - delivered lead block
try:
    from core import delivery
    delivery.record_delivery("R15BULKDEL", by="1234567893",
                              customer_name="Test Customer", cod_amount=99)
except Exception as _e:
    print("    (delivery mock skip: %s)" % _e)
ops.set_status("R15BULKDEL", status="delivered", by="1234567893")
_rb4 = ops.clear_status_bulk(["R15BULKDEL", "R15BULKOK"], by="admin1",
                              admin=True)
ok("bulk blank: delivered lead skip hui", int(_rb4.get("skipped") or 0) == 1,
   _rb4.get("skipped"))
ok("bulk blank: delivered lead ka status nahi hatta",
   (ops.status_map().get("R15BULKDEL") or {}).get("status") == "delivered",
   ops.status_map().get("R15BULKDEL"))
_rb5 = ops.clear_status_bulk(["R15BULKDEL"], by="admin1", admin=True,
                              force=True)
ok("bulk blank: force se delivered bhi blank", int(_rb5.get("updated") or 0) == 1,
   _rb5.get("updated"))

# route - bulk 50 ids ek request
_ids50 = ["R15HTTPB%02d" % i for i in range(50)]
r = _c.post("/api/lead-status", json={"ids": _ids50, "status": "called"})
_j = r.get_json() or {}
ok("lead-status bulk 50 -> updated=50", int(_j.get("updated") or 0) == 50,
   _j.get("updated"))
ok("lead-status bulk 50 -> sab rows", len(_j.get("rows") or []) == 50,
   len(_j.get("rows") or []))
r = _c.post("/api/lead-status", json={"ids": _ids50, "status": "blank"})
_j = r.get_json() or {}
ok("lead-status bulk 50 blank -> updated=50", int(_j.get("updated") or 0) == 50,
   _j.get("updated"))
ok("lead-status bulk 50 blank -> sab hat gaye",
   all(i not in ops.status_map() for i in _ids50), list(ops.status_map())[:6])

# ═════════════════════════════════════════════════ 4b) SORT + FILTERS
section("4b) Call Reports - advanced filters + asc/desc sort")

ops.log_call("R15SORT002", by="1234567891", name="TC Ram",
             feedback="Busy", outcome="not_delivered")
ops.log_call("R15SORT003", by="1234567892", name="TC Shyam",
             feedback="Wrong Number", outcome="wrong_number")
ops.log_call("R15SORT001", by="1234567891", name="TC Ram",
             feedback="Confirmed", outcome="confirmed")

r = _c.get("/api/calls?per_page=50&sort=tracking_id&dir=asc")
_j = r.get_json() or {}
_ids = [x.get("tracking_id") for x in (_j.get("rows") or [])]
ok("sort asc: tracking_id ascending", _ids == sorted(_ids), _ids[:6])
ok("sort: response me sort/dir bataya",
   _j.get("sort") == "tracking_id" and _j.get("dir") == "asc", _j.get("sort"))

r = _c.get("/api/calls?per_page=50&sort=tracking_id&dir=desc")
_j = r.get_json() or {}
_ids2 = [x.get("tracking_id") for x in (_j.get("rows") or [])]
ok("sort desc: tracking_id descending", _ids2 == sorted(_ids2, reverse=True),
   _ids2[:6])

r = _c.get("/api/calls?per_page=50&outcome=confirmed")
_j = r.get_json() or {}
_rows = _j.get("rows") or []
ok("filter outcome=confirmed", _rows and all(
    (x.get("outcome") or "") == "confirmed" for x in _rows),
    [x.get("outcome") for x in _rows])
ok("filter outcome: wrong_number alag",
   all((x.get("outcome") or "") != "wrong_number" for x in _rows), _rows[:2])

r = _c.get("/api/calls?per_page=50&who=" + "TC%20Shyam")
_j = r.get_json() or {}
_rows = _j.get("rows") or []
ok("filter who=TC Shyam", _rows and all(
    (x.get("name") or "") == "TC Shyam" for x in _rows),
    [(x.get("name"), x.get("by")) for x in _rows])

r = _c.get("/api/calls?per_page=50&date_from=2000-01-01&date_to=2000-01-02")
_j = r.get_json() or {}
ok("filter date range (future range = 0 rows)", int(_j.get("total") or 0) == 0,
   _j.get("total"))

r = _c.get("/api/team-changes?per_page=50&sort=at&dir=asc")
_j = r.get_json() or {}
_ats = [x.get("at") or "" for x in (_j.get("rows") or [])]
ok("team-changes sort asc", _ats == sorted(_ats), _ats[:4])
r = _c.get("/api/team-changes?per_page=50&kind=status_clear")
_j = r.get_json() or {}
ok("team-changes kind=status_clear filter",
   all((x.get("kind") or "") == "status_clear" for x in (_j.get("rows") or [])),
   [x.get("kind") for x in (_j.get("rows") or [])][:5])

# ── outcome filter HAMARA status par (TMS status nahi) ───────────────────
ops.set_status("R15FILTDEL", status="delivered", by="1234567893")
r = _c.get("/api/delivered?per_page=50&outcome=delivered")
_j = r.get_json() or {}
ok("delivered tab: outcome=delivered filter chalta hai",
   all((x.get("filter_status") or "") == "delivered"
       for x in (_j.get("rows") or [])),
   [(x.get("tracking_id"), x.get("filter_status"), x.get("source"))
    for x in (_j.get("rows") or [])][:4])
ok("delivered tab: filter_status field present",
   all("filter_status" in x for x in (_j.get("rows") or [])),
   list((_j.get("rows") or [{}])[0].keys())[:8])
r = _c.get("/api/delivered?per_page=50&outcome=not_delivered")
_j = r.get_json() or {}
ok("delivered tab: outcome=not_delivered filter alag",
   all((x.get("filter_status") or "") == "not_delivered"
       for x in (_j.get("rows") or [])),
   [(x.get("filter_status"), x.get("source"))
    for x in (_j.get("rows") or [])][:4])

# ── (11-Dec) DELIVERED LIST = SIRF HAMARE TEAM (TMS rows nahi) ──────────
try:
    from core import leads as _leads_t
    _leads_t.add_member("TC Ram", "1234567891", role="tc")
    _leads_t.add_member("DP Shyam", "1234567893", role="dp")
except Exception as _e:
    print("    (team mock skip: %s)" % _e)
try:
    from core import delivery as _dl
    _dl.record_delivery("R15OURDEL", by="1234567893",
                         customer_name="Test Customer", cod_amount=99)
except Exception as _e:
    print("    (delivery mock skip: %s)" % _e)
ops.set_status("R15TCDEL", status="delivered", by="1234567891",
               name="TC Ram")
r = _c.get("/api/delivered?per_page=50")
_j = r.get_json() or {}
_rows = _j.get("rows") or []
_srcs = [x.get("source") for x in _rows]
ok("delivered list: koi 'tms' source nahi", "tms" not in _srcs, _srcs[:6])
ok("delivered list: koi 'app' source nahi (human label chahiye)",
   "app" not in _srcs, _srcs[:6])
ok("delivered list: hamare DP ka mark dikhta hai",
   any(x.get("tracking_id") == "R15OURDEL" and
       x.get("source") == "Delivery boy" for x in _rows),
   [(x.get("tracking_id"), x.get("source")) for x in _rows][:6])
ok("delivered list: hamare TC ka status bhi dikhta hai",
   any(x.get("tracking_id") == "R15TCDEL" and
       x.get("source") == "Telecaller" for x in _rows),
   [(x.get("tracking_id"), x.get("source")) for x in _rows][:6])
ok("delivered list: status column HAMARA status hai (delivered)",
   all((x.get("status") or "") == "delivered" for x in _rows),
   [(x.get("tracking_id"), x.get("status")) for x in _rows][:6])
ok("delivered list: TMS status field bhi nahi hai",
   all("tms_status" not in x and "status_group" not in x for x in _rows),
   list((_rows or [{}])[0].keys())[:8])
ok("delivered list: note - sirf hamare team",
   "HAMARE" in (j_note2 := (_j.get("note") or "")), j_note2)

# cancelled + confirmed tabs bhi HAMARA status dikhayein
ops.set_status("R15OURCAN", status="cancelled", by="1234567891",
               name="TC Ram")
r = _c.get("/api/cancelled?per_page=50")
_j = r.get_json() or {}
_rows = _j.get("rows") or []
ok("cancelled list: status = HAMARA status (cancelled)",
   all((x.get("status") or "") == "cancelled" for x in _rows),
   [(x.get("tracking_id"), x.get("status")) for x in _rows][:4])
ok("cancelled list: TMS status_group nahi",
   all("status_group" not in x for x in _rows),
   list((_rows or [{}])[0].keys())[:8])
ops.set_status("R15OURCONF", status="confirmed", by="1234567891",
               name="TC Ram")
r = _c.get("/api/confirmed?per_page=50")
_j = r.get_json() or {}
_rows = _j.get("rows") or []
ok("confirmed list: status = HAMARA status (confirmed)",
   all((x.get("status") or "") == "confirmed" for x in _rows),
   [(x.get("tracking_id"), x.get("status")) for x in _rows][:4])
ok("confirmed list: TMS status_group nahi",
   all("status_group" not in x for x in _rows),
   list((_rows or [{}])[0].keys())[:8])

# ── HIDE delivered + cancelled (button) ──────────────────────────────────
ops.log_call("R15HIDEC", by="1234567891", name="TC Ram",
             feedback="Cancel kiya", outcome="cancelled")
ops.log_call("R15HIDED", by="1234567891", name="TC Ram",
             feedback="Delivered", outcome="delivered")
r = _c.get("/api/calls?per_page=50")
_j = r.get_json() or {}
_all_ids = [x.get("tracking_id") for x in (_j.get("rows") or [])]
ok("hide test: setup rows visible",
   "R15HIDEC" in _all_ids and "R15HIDED" in _all_ids, _all_ids[:8])
r = _c.get("/api/calls?per_page=50&hide=delivered,cancelled")
_j = r.get_json() or {}
_hid_ids = [x.get("tracking_id") for x in (_j.get("rows") or [])]
ok("hide=delivered,cancelled: cancelled row chhupa",
   "R15HIDEC" not in _hid_ids, _hid_ids[:8])
ok("hide=delivered,cancelled: delivered row chhupa",
   "R15HIDED" not in _hid_ids, _hid_ids[:8])
ok("hide: baaki rows bache",
   "R15SORT001" in _hid_ids, _hid_ids[:8])
r = _c.get("/api/calls?per_page=50&hide=cancelled")
_j = r.get_json() or {}
_hid2 = [x.get("tracking_id") for x in (_j.get("rows") or [])]
ok("hide=cancelled: sirf cancelled chhupa",
   "R15HIDEC" not in _hid2 and "R15HIDED" in _hid2, _hid2[:8])

# ── leads board me bhi hide ──────────────────────────────────────────────
r = _c.get("/api/leads?per_page=50")
_j = r.get_json() or {}
_lead_all = int(_j.get("total") or 0)
r = _c.get("/api/leads?per_page=50&hide=delivered,cancelled")
_j = r.get_json() or {}
_lead_hid = int(_j.get("total") or 0)
ok("leads: hide filter rows kam karte hain", _lead_hid <= _lead_all,
   (_lead_all, _lead_hid))
ok("leads: hide ke baad koi delivered/cancelled row nahi",
   all(str((x.get("status") or "") + " " + str((x.get("status_group") or ""))
       ).lower().find("delivered") < 0
       and str((x.get("status") or "") + " " +
               str((x.get("status_group") or "")).lower()
       ).find("cancel") < 0
       for x in (_j.get("rows") or [])),
   [(x.get("status"), x.get("status_group"))
    for x in (_j.get("rows") or [])][:5])
r = _c.get("/api/leads?per_page=50&outcome=delivered")
_j = r.get_json() or {}
ok("leads: outcome filter (khaali fields) sab rows rakhta hai",
   int(_j.get("total") or 0) == _lead_all,
   (int(_j.get("total") or 0), _lead_all))

# ── TC fresh queue: blank lead dobara callable ───────────────────────────
import app as _app_mod                 # noqa: E402
ops.set_status("R15TCFRESH", status="not_delivered", by="1234567891")
ok("TC queue: retry status ke saath lead SAME-ID fresh hai",
   _app_mod._tc_lead_is_fresh({"tracking_id": "R15TCFRESH"},
                              ops.status_map()) is True)
ops.set_status("R15TCFRESH", status="delivered", by="1234567891")
ok("TC queue: terminal lead fresh NAHI hai",
   _app_mod._tc_lead_is_fresh({"tracking_id": "R15TCFRESH"},
                              ops.status_map()) is False)
ops.clear_status("R15TCFRESH", by="admin1", admin=True, force=True)
ok("TC queue: blank ke baad lead FRESH hai (dobara call ho sakti hai)",
   _app_mod._tc_lead_is_fresh({"tracking_id": "R15TCFRESH"},
                              ops.status_map()) is True)

# ═════════════════════════════════════════════════ 5) FRONTEND WIRING
section("5) frontend wiring - Call Reports + bags_creator card")

_js = io.open(os.path.join(BASE, "static", "js", "app.js"), encoding="utf-8").read()
ok("app.js: repSetStatus function", "async function repSetStatus" in _js)
ok("app.js: single row 'Change' button", "data-rep-set" in _js)
ok("app.js: bulk apply button", "repStatusApply" in _js)
ok("app.js: team-changes report tab", "changes: {" in _js and "/api/team-changes" in _js)
ok("app.js: bags_creator auto skip KPI", "Auto skip" in _js)
ok("app.js: bags_creator start me skip count", "skipped_shipped" in _js)
ok("app.js: blank status handling", "blank" in _js and "dobara calling" in _js)
ok("app.js: sortable headers", "data-sort" in _js and "sortable" in _js)
ok("app.js: advanced filter params", all(x in _js for x in (
    "repFilterOutcome", "repFilterWho", "repFilterHub",
    "repFilterFrom", "repFilterTo", "repSortDir")))
ok("app.js: select all filtered rows", "repSelectAllFiltered" in _js
   and "REP_SEL_ALL" in _js)
ok("app.js: bulk ids = page selection + all filtered", "repSelectedIds" in _js)
ok("app.js: who dropdown multiple fields", "marked_by_name" in _js
   and "cancelled_by_name" in _js)
ok("app.js: hide delivered+cancelled toggle", "repHideDone" in _js
   and "delivered,cancelled" in _js)
ok("app.js: leads board hide toggle", "leadHideDone" in _js
   and "LEAD_HIDE_DONE" in _js)

_html = io.open(os.path.join(BASE, "templates", "index.html"), encoding="utf-8").read()
ok("index.html: status select", 'id="repStatusSel"' in _html)
ok("index.html: bulk apply button", 'id="repStatusApply"' in _html)
ok("index.html: team changes tab", "Team changes" in _html)
ok("index.html: TMS alag ka warning", "TMS ka delivery" in _html)
ok("index.html: bags_creator auto skip note", "Auto skip" in _html)
ok("index.html: blank option (dobara calling)", 'value="blank"' in _html)
ok("index.html: advanced filter controls", all(x in _html for x in (
    'id="repFilterOutcome"', 'id="repFilterWho"', 'id="repFilterFrom"',
    'id="repFilterTo"', 'id="repFilterHub"', 'id="repSort"',
    'id="repSortDir"', 'id="repFilterClear"')))
ok("index.html: NEW / blank label", "NEW / Blank" in _html)
ok("index.html: select all filtered button", 'id="repSelectAll"' in _html)
ok("index.html: hide delivered+cancelled button", 'id="repHideDone"' in _html
   and "Hide delivered + cancelled" in _html)
ok("index.html: leads board hide button", 'id="leadHideDone"' in _html)
ok("app.js: delivered tab - Our status column", "'status', 'Our status'" in _js)
ok("app.js: delivered tab - human 'Marked by' label",
   "'source', 'Marked by'" in _js and "'marked_by_name', 'Who'" in _js)
ok("app.js: status column friendly label", "REP_STATUS_LABEL[v]" in _js)

# ═════════════════════════════════════════════════ 6) TC APP (static)
section("6) TeleCaller app - NEXT LEAD + AUTO DIAL")

_ap = os.path.join(os.path.dirname(BASE), "Apps", "TeleCallerApp", "App.tsx")
if os.path.exists(_ap):
    _ts = io.open(_ap, encoding="utf-8").read()
    ok("TC: NEXT LEAD button", "NEXT LEAD" in _ts)
    ok("TC: AUTO CALL switch", "AUTO CALL" in _ts)
    ok("TC: autoDialTarget state", "autoDialTarget" in _ts)
    ok("TC: auto dial effect", "autoDialTarget" in _ts and "startInAppCall()" in _ts)
    ok("TC: status change ke baad next lead auto",
       "setAutoDialTarget(sf(next.tracking_id))" in _ts)
    ok("TC: bridge NUMBER+PIN (bridge_display)", "bridge_display" in _ts)
else:
    ok("TC app source mila", False, _ap)

# ═════════════════════════════════════════════════ DONE
print("\n" + "=" * 58)
print("ROUND 15 TEST  PASS=%d  FAIL=%d" % (PASS, FAIL))
print("=" * 58)
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if FAIL else 0)
