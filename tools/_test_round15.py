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
        {"bag_tracking_id": "EDELDBR-2180105", "shipment_ids": ["SHP001", "SHP002"]},
        {"bag_tracking_id": "EDELDBR-2180106", "shipment_ids": []},
        {"bag_tracking_id": "EDRKDEL-363749", "shipment_ids": ["SHP003"]},
    ],
    "index": {"SHP001": ["EDELDBR-2180105"]},
}
with io.open(os.path.join(os.environ["EKART_DATA_DIR"], "bags.json"),
             "w", encoding="utf-8") as _f:
    json.dump(_fake_bags, _f)

from core import bagscreator  # noqa: E402

shipped = bagscreator.shipped_bag_ids(force=True)
ok("shipped_bag_ids: sirf shipment wale bags", shipped == {"EDELDBR-2180105", "EDRKDEL-363749"},
   sorted(shipped))

skip, todo = bagscreator._split_shipped(["EDELDBR-2180105", "EDELDBR-2180106"])
ok("_split_shipped: shipped -> skip", skip == ["EDELDBR-2180105"], skip)
ok("_split_shipped: baaki -> todo", todo == ["EDELDBR-2180106"], todo)
skip2, todo2 = bagscreator._split_shipped(["edel dbr-2180105".replace(" ", ""), "EDELDBR-2180106"])
ok("_split_shipped: case-insensitive", skip2 == ["edel dbr-2180105".replace(" ", "")], skip2)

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


def _fake_start(ids=None, with_shipments=True, with_detail=False):
    _captured["ids"] = list(ids or [])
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

# ═════════════════════════════════════════════════ 3) TMS SEPARATION
section("3) status separation - TMS status vs HAMARA status")

_rec = ops.status_map().get("R15LEAD001") or {}
_bad = [k for k in _rec if k in ("shipment_status", "tms_status", "tms",
                                 "shipment_state", "ekart_status")]
ok("lead_status record me TMS field nahi", not _bad, _bad)
ok("lead_status record me sirf hamare fields",
   set(_rec.keys()) <= {"status", "outcome", "by", "name", "note", "at",
                        "prev_status", "prev_outcome", "edited_at", "edited_by"},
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

r = _c.get("/api/team-changes?limit=50")
ok("team-changes admin -> 200", r.status_code == 200, r.status_code)
_j = r.get_json() or {}
ok("team-changes payload rows", isinstance(_j.get("rows"), list), list(_j.keys()))
ok("team-changes me admin edit dikhta hai",
   any(x.get("kind") == "status_edit" for x in (_j.get("rows") or [])), _j.get("count"))
ok("team-changes note: TMS alag hai",
   "alag" in (j_note := (_j.get("note") or "")).lower(), j_note)

# ═════════════════════════════════════════════════ 5) FRONTEND WIRING
section("5) frontend wiring - Call Reports + bags_creator card")

_js = io.open(os.path.join(BASE, "static", "js", "app.js"), encoding="utf-8").read()
ok("app.js: repSetStatus function", "async function repSetStatus" in _js)
ok("app.js: single row 'Change' button", "data-rep-set" in _js)
ok("app.js: bulk apply button", "repStatusApply" in _js)
ok("app.js: team-changes report tab", "changes: {" in _js and "/api/team-changes" in _js)
ok("app.js: bags_creator auto skip KPI", "Auto skip" in _js)
ok("app.js: bags_creator start me skip count", "skipped_shipped" in _js)

_html = io.open(os.path.join(BASE, "templates", "index.html"), encoding="utf-8").read()
ok("index.html: status select", 'id="repStatusSel"' in _html)
ok("index.html: bulk apply button", 'id="repStatusApply"' in _html)
ok("index.html: team changes tab", "Team changes" in _html)
ok("index.html: TMS alag ka warning", "TMS ka delivery" in _html)
ok("index.html: bags_creator auto skip note", "Auto skip" in _html)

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
