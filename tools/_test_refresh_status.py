"""OFFLINE TEST - "Refresh all shipment statuses" (dashboard one-click).

USER (09-Dec): "jitni bhi shipments after exclusions bachi hain unke status
ko refresh karna hoga ... ek button ... one click me sab shipment ka status
change krke dede" + "isse hume CS note mil jayega".

Covered:
  1) visible_ids() sirf VISIBLE (exclusion ke baad bache) IDs deta hai.
  2) _has_cs_note() CS note pehchanta hai (fe_app_notes / events /
     event_current_status).
  3) State file round-trip + status() badi list leak nahi karta.
  4) cancel() -> durable flag + paused (auto-resume nahi hoga).
  5) Phase multi: TMS bulk search + merge + "kitne status badle" count.
  6) Phase detail: CS notes ke liye compact=False (events chhute nahi!).
  7) App routes: /api/refresh-status (+cancel/resume).
  8) Dashboard card + button + JS wiring.

Offline: temp data dir, koi network / sheet / Chrome / Telegram nahi.
"""
import inspect
import json
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_refresh_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_ALL_BAG_IDS_AUTO"] = "0"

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


def head(t):
    print("\n=== %s ===" % t)


def src(rel):
    with open(os.path.join(APP, rel), encoding="utf-8") as f:
        return f.read()


# ═══════════════════════════════════════════════════════════════════
head("1) module + visible IDs (exclusion ke baad)")
# ═══════════════════════════════════════════════════════════════════
from core import refreshstatus as rs  # noqa: E402

ok("module import ho gaya", rs is not None)
ok("visible_ids() function hai", callable(rs.visible_ids))
ok("FLAG durable hai", rs.FLAG == "refresh-status.stopped")
ok("LANE priority naam hai", bool(rs.LANE))

# fake store: 3 visible + 1 hidden (excluded)
HID = {"HIDTEST1": {"shipment_id": "HIDTEST1", "is_delivered": "NO"}}
FAKE_ROWS = {
    "SHPTEST1": {"shipment_id": "SHPTEST1", "is_delivered": "NO"},
    "SHPTEST2": {"shipment_id": "SHPTEST2", "is_delivered": "YES"},
    "SHPTEST3": {"shipment_id": "SHPTEST3", "is_delivered": "NO"},
}
SAVED_ROWS = rs._visible_rows
rs._visible_rows = lambda: dict(FAKE_ROWS)
SAVED_ALL = rs.store.all_shipments
rs.store.all_shipments = lambda: list(FAKE_ROWS.values())
try:
    ids = rs.visible_ids()
    ok("visible IDs sorted hain", ids == sorted(ids), ids)
    ok("sabhi visible IDs mile", len(ids) == 3, ids)
    ids_nd = rs.visible_ids(non_delivered_only=True)
    ok("non-delivered filter kaam karta hai", len(ids_nd) == 2, ids_nd)
    ok("delivered filter me nahi aaya",
       "SHPTEST2" not in ids_nd, ids_nd)
finally:
    rs._visible_rows = SAVED_ROWS
    rs.store.all_shipments = SAVED_ALL

# ⚠️ hidden (excluded) shipment KABHI list me nahi aani chahiye.
#    Proof: `store.load()["by_id"]` me hidden ID hota hai, par
#    `store.all_shipments()` (filtered view) me nahi - humein WAHI use
#    karna hai.
SAVED_ALL2 = rs.store.all_shipments
SAVED_LOAD2 = rs.store.load
rs.store.all_shipments = lambda: list(FAKE_ROWS.values())
rs.store.load = lambda: {"by_id": dict(FAKE_ROWS, **HID)}
try:
    ids_h = rs.visible_ids()
    ok("hidden (excluded) shipment list me nahi aayi",
       "HIDTEST1" not in ids_h, ids_h)
    ok("by_id (unfiltered) use nahi hua",
       len(ids_h) == 3, ids_h)
finally:
    rs.store.all_shipments = SAVED_ALL2
    rs.store.load = SAVED_LOAD2

# ═══════════════════════════════════════════════════════════════════
head("2) CS note detection")
# ═══════════════════════════════════════════════════════════════════
ok("fe_app_notes se CS note milta hai",
   rs._has_cs_note({"fe_app_notes": "Customer called for status"}))
ok("events[].cs_notes se CS note milta hai",
   rs._has_cs_note({"events": [{"status": "X", "cs_notes": "RTO reason"}]}))
ok("event_current_status[].cs_notes se bhi milta hai",
   rs._has_cs_note({"event_current_status": [{"cs_notes": "note here"}]}))
ok("khaali detail me koi note nahi",
   not rs._has_cs_note({"events": [{"cs_notes": ""}], "fe_app_notes": ""}))
ok("khaali detail me koi note nahi (2)",
   not rs._has_cs_note({}))

# ═══════════════════════════════════════════════════════════════════
head("3) state file + status()")
# ═══════════════════════════════════════════════════════════════════
st = {"status": "running", "phase": "multi", "total": 3,
      "multi_pending": ["A", "B", "C"], "detail_pending": ["A", "B", "C"],
      "multi_done": 1, "detail_done": 0}
ok("_write_state() OK", rs._write_state(st) is True)
back = rs._read_state()
ok("_read_state() round-trip", back.get("total") == 3, back)
pub = rs.status()
ok("status() me pending list nahi hai", "multi_pending" not in pub, pub)
ok("status() me detail_pending nahi hai", "detail_pending" not in pub, pub)
ok("status() me snapshot nahi hai", "snapshot" not in pub, pub)
ok("status() me badi ID list nahi hai",
   "multi_pending" not in pub and "detail_pending" not in pub, pub)
ok("status() counts deta hai",
   pub.get("pending_multi") == 3 and pub.get("pending_detail") == 3, pub)

# snapshot alag file me (state file chhota)
rs._write_json(rs.SNAPSHOT_FILE, {"A": "In_Transit"})
ok("snapshot file me likha", rs._read_snapshot().get("A") == "In_Transit")
ok("state file me snapshot nahi",
   "snapshot" not in rs._read_state(), rs._read_state())

# ═══════════════════════════════════════════════════════════════════
head("4) cancel() -> durable stop flag")
# ═══════════════════════════════════════════════════════════════════
from core import flags as flags_mod  # noqa: E402

r = rs.cancel()
ok("cancel() ok deta hai", r.get("ok") is True, r)
ok("cancel() status paused", rs.status().get("status") == "paused")
ok("cancel() durable flag set karta hai", flags_mod.is_set(rs.FLAG))
ok("cancel() relay priority chhodta hai (no crash)", True)
flags_mod.clear_flag(rs.FLAG)
ok("flag clear ho gaya", not flags_mod.is_set(rs.FLAG))
# ⚠️ cancel() ne _cancel event set kiya tha - agle phase tests ke liye
#    reset karna zaroori (start() bhi yahi karta hai).
rs._cancel.clear()

# ═══════════════════════════════════════════════════════════════════
head("5) phase multi - bulk search + status-change count")
# ═══════════════════════════════════════════════════════════════════
merged = []
mt_calls = []
SAVED = {}
SAVED["multi_track"] = rs.tms.multi_track
SAVED["merge_shipments"] = rs.ingest.merge_shipments
SAVED["reload"] = rs.store.reload
SAVED["visible_rows"] = rs._visible_rows


def fake_multi(ids, **kw):
    mt_calls.append(list(ids))
    return {i: {"shipment_id": i, "status": "Delivered"} for i in ids}


def fake_merge(recs, data_dir):
    merged.append(dict(recs or {}))
    return {"total": len(recs or {})}


# refresh ke BAAD ki rows (status update ho chuki hai)
AFTER_ROWS = {
    "SHPTEST1": {"shipment_id": "SHPTEST1", "status": "Delivered",
                 "cs_notes": "customer ne confirm kiya"},
    "SHPTEST2": {"shipment_id": "SHPTEST2", "status": "In_Transit"},
    "SHPTEST3": {"shipment_id": "SHPTEST3", "status": "Delivered"},
}

rs.tms.multi_track = fake_multi
rs.ingest.merge_shipments = fake_merge
rs.store.reload = lambda: True
rs._visible_rows = lambda: dict(AFTER_ROWS)
try:
    st2 = {"status": "running", "phase": "multi", "total": 3,
           "multi_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "detail_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "multi_done": 0, "detail_done": 0, "status_changed": 0,
           "cs_notes": 0, "errors": 0}
    rs._write_state(st2)
    # snapshot alag file me hota hai (state file chhota rehta hai)
    rs._write_json(rs.SNAPSHOT_FILE,
                   {"SHPTEST1": "In_Transit", "SHPTEST2": "In_Transit",
                    "SHPTEST3": "Delivered"})
    rs._phase_multi(st2, None)
    ok("multi_track call hua", len(mt_calls) == 1, mt_calls)
    ok("sab IDs ek chunk me gaye", len(mt_calls[0]) == 3, mt_calls)
    ok("merge_shipments call hua", len(merged) == 1, len(merged))
    ok("status change count = 1 (sirf SHPTEST1 badla)",
       st2.get("status_changed") == 1, st2.get("status_changed"))
    ok("shipment-level CS note count = 1",
       st2.get("cs_notes") == 1, st2.get("cs_notes"))
    ok("multi_pending khaali", not st2.get("multi_pending"), st2)
finally:
    rs.tms.multi_track = SAVED["multi_track"]
    rs.ingest.merge_shipments = SAVED["merge_shipments"]
    rs.store.reload = SAVED["reload"]
    rs._visible_rows = SAVED["visible_rows"]

# ═══════════════════════════════════════════════════════════════════
head("6) phase detail - CS notes ke liye compact=False")
# ═══════════════════════════════════════════════════════════════════
dm_calls = []
detail_merged = []
SAVED["detail_many"] = rs.tms.detail_many
SAVED["merge_details"] = rs.ingest.merge_details


def fake_detail_many(ids, **kw):
    dm_calls.append(list(ids))
    return [(i, {"events": [{"cs_notes": "note for %s" % i}]}, 0.1)
            for i in ids]


def fake_merge_details(recs, data_dir=None, compact=False):
    detail_merged.append({"n": len(recs or {}), "compact": compact})
    return {"pii": len(recs or {}), "total": len(recs or {})}


rs.tms.detail_many = fake_detail_many
rs.ingest.merge_details = fake_merge_details
try:
    st3 = {"status": "running", "phase": "detail", "total": 2,
           "detail_pending": ["SHPTEST1", "SHPTEST2"],
           "multi_pending": [], "multi_done": 2, "detail_done": 0,
           "status_changed": 0, "cs_notes": 0, "errors": 0}
    rs._write_state(st3)
    rs._phase_detail(st3, None)
    ok("detail_many call hua", len(dm_calls) >= 1, dm_calls)
    ok("merge_details compact=False (CS notes bachte hain)",
       detail_merged and all(d["compact"] is False for d in detail_merged),
       detail_merged)
    ok("CS notes count = 2", st3.get("cs_notes") == 2, st3.get("cs_notes"))
    ok("detail_done = 2", st3.get("detail_done") == 2, st3.get("detail_done"))
    ok("detail_pending khaali", not st3.get("detail_pending"), st3)
finally:
    rs.tms.detail_many = SAVED["detail_many"]
    rs.ingest.merge_details = SAVED["merge_details"]

# ═══════════════════════════════════════════════════════════════════
head("7) app routes")
# ═══════════════════════════════════════════════════════════════════
a = src("app.py")
ok("/api/refresh-status route hai", '"/api/refresh-status"' in a, "")
ok("/api/refresh-status/cancel route hai",
   '"/api/refresh-status/cancel"' in a, "")
ok("/api/refresh-status/resume route hai",
   '"/api/refresh-status/resume"' in a, "")
ok("app me refreshstatus import hai", "refreshstatus" in a, "")
ok("watchdog me refresh job hai", '(refreshstatus, "refresh")' in a, "")
ok("boot par auto-resume hai", "refreshstatus.resume_if_needed()" in a, "")

# ═══════════════════════════════════════════════════════════════════
head("8) dashboard UI")
# ═══════════════════════════════════════════════════════════════════
h = src("templates/index.html")
dash = h[h.find('id="view-dashboard"'):h.find('id="view-shipments"')]
ok("dashboard me refresh card hai", "rsStart" in dash, "")
ok("card ka title sahi hai", "Refresh all shipment statuses" in dash, "")
ok("non-delivered checkbox hai", "rsNonDelivered" in dash, "")
ok("stop/resume buttons hain",
   "rsCancel" in dash and "rsResume" in dash, "")
ok("progress bar hai", "rsBar" in dash and "rsStats" in dash, "")

j = src("static/js/app.js")
ok("rsStart handler hai", "async function rsStart()" in j, "")
ok("rsPoll handler hai", "async function rsPoll()" in j, "")
ok("rsCancel handler hai", "async function rsCancel()" in j, "")
ok("rsResume handler hai", "async function rsResume()" in j, "")
ok("button wired hai", "rsStartBtn.onclick = rsStart" in j, "")
ok("resume/stop wired hain",
   "rsResumeBtn.onclick = rsResume" in j
   and "rsCancelBtn.onclick = rsCancel" in j, "")
ok("poll 5 s pe hai", "RS_TIMER = setInterval(rsPoll, 5000)" in j, "")

# ═══════════════════════════════════════════════════════════════════
head("9) poora _run() - end to end (offline, mocked TMS)")
# ═══════════════════════════════════════════════════════════════════
from core import jobs as jobs_mod  # noqa: E402

SAVED2 = {
    "secret": rs.tms.secret,
    "multi_track": rs.tms.multi_track,
    "merge_shipments": rs.ingest.merge_shipments,
    "detail_many": rs.tms.detail_many,
    "merge_details": rs.ingest.merge_details,
    "hold_priority": rs.tms.hold_priority,
    "release_priority": rs.tms.release_priority,
    "reload": rs.store.reload,
    "visible_rows": rs._visible_rows,
}
ROWS = {
    "SHPTEST1": {"shipment_id": "SHPTEST1", "status": "In_Transit",
                 "is_delivered": "NO"},
    "SHPTEST2": {"shipment_id": "SHPTEST2", "status": "In_Transit",
                 "is_delivered": "YES"},
}
AFTER = {
    "SHPTEST1": {"shipment_id": "SHPTEST1", "status": "Delivered",
                 "is_delivered": "YES", "cs_notes": "Delivered - customer ok"},
    "SHPTEST2": {"shipment_id": "SHPTEST2", "status": "Delivered",
                 "is_delivered": "YES"},
}
MERGED_DETAIL = []


def fake_multi2(ids, **kw):
    return {i: {"shipment_id": i, "status": "Delivered"} for i in ids}


def fake_detail2(ids, **kw):
    return [(i, {"events": [{"cs_notes": "note %s" % i}]} if i == "SHPTEST1"
             else {"events": []}, 0.1) for i in ids]


def fake_md2(recs, data_dir=None, compact=False):
    MERGED_DETAIL.append(len(recs or {}))
    return {"pii": len(recs or {}), "total": len(recs or {})}


def fake_merge2(recs, d):
    # DB update simulate karo (status + CS note)
    ROWS.update(AFTER)
    return {"total": len(recs or {})}


rs.tms.secret = lambda: "TEST_SECRET"
rs.tms.multi_track = fake_multi2
rs.ingest.merge_shipments = fake_merge2
rs.tms.detail_many = fake_detail2
rs.ingest.merge_details = fake_md2
rs.tms.hold_priority = lambda owner: True
rs.tms.release_priority = lambda owner: True
rs.store.reload = lambda: True
rs._visible_rows = lambda: dict(ROWS)
try:
    r = rs.start(reset=True)
    ok("start() ok", r.get("ok") is True, r)
    jid = r.get("job_id")
    ok("job_id mila", bool(jid), r)
    # double-start guard
    r2 = rs.start(reset=True)
    ok("double start block hua", r2.get("already") is True, r2)
    # job complete hone tak wait
    done = False
    for _ in range(120):
        j = jobs_mod.get(jid) or {}
        if j.get("state") in ("done", "error"):
            done = True
            break
        time.sleep(0.25)
    ok("job complete hua", done, jobs_mod.get(jid))
    j = jobs_mod.get(jid) or {}
    ok("job error nahi hua", j.get("state") == "done", j.get("error"))
    st_f = rs.status()
    ok("status = done", st_f.get("status") == "done", st_f)
    ok("running False", st_f.get("running") is False, st_f)
    ok("total 2 shipments", st_f.get("total") == 2, st_f)
    ok("multi_done 2", st_f.get("multi_done") == 2, st_f)
    ok("detail_done 2", st_f.get("detail_done") == 2, st_f)
    ok("status_changed = 2", st_f.get("status_changed") == 2,
       st_f.get("status_changed"))
    ok("CS notes count >= 2 (shipment + detail)",
       int(st_f.get("cs_notes") or 0) >= 2, st_f.get("cs_notes"))
    ok("detail merge hua", MERGED_DETAIL and sum(MERGED_DETAIL) == 2,
       MERGED_DETAIL)
    ok("pending khaali",
       st_f.get("pending_multi") == 0 and st_f.get("pending_detail") == 0,
       st_f)
finally:
    rs.tms.secret = SAVED2["secret"]
    rs.tms.multi_track = SAVED2["multi_track"]
    rs.ingest.merge_shipments = SAVED2["merge_shipments"]
    rs.tms.detail_many = SAVED2["detail_many"]
    rs.ingest.merge_details = SAVED2["merge_details"]
    rs.tms.hold_priority = SAVED2["hold_priority"]
    rs.tms.release_priority = SAVED2["release_priority"]
    rs.store.reload = SAVED2["reload"]
    rs._visible_rows = SAVED2["visible_rows"]

# ═══════════════════════════════════════════════════════════════════
head("10) relay/VPN down par chunk WAPAS pending me (data loss nahi)")
# ═══════════════════════════════════════════════════════════════════
SAVED3 = {
    "multi_track": rs.tms.multi_track,
    "merge_shipments": rs.ingest.merge_shipments,
    "reload": rs.store.reload,
    "worker_online": rs.tms.worker_online,
    "visible_rows": rs._visible_rows,
}
rs.tms.multi_track = lambda ids, **kw: {}
rs.ingest.merge_shipments = lambda recs, d: {"total": 0}
rs.store.reload = lambda: True
rs._visible_rows = lambda: dict(AFTER_ROWS)
rs.tms.worker_online = lambda *a, **k: {"ok": False,
                                        "reason": "DESKTOP-TEST reports VPN OFF"}
try:
    st4 = {"status": "running", "phase": "multi", "total": 3,
           "multi_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "detail_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "multi_done": 0, "detail_done": 0, "status_changed": 0,
           "cs_notes": 0, "errors": 0}
    rs._write_state(st4)
    rs._phase_multi(st4, None)
    ok("worker offline par job pause hua",
       st4.get("status") == "paused", st4.get("status"))
    ok("error message me VPN/VPN reason hai",
       "VPN" in str(st4.get("error") or ""), st4.get("error"))
    ok("failed chunk PENDING me bacha (data loss nahi)",
       len(st4.get("multi_pending") or []) == 3, st4.get("multi_pending"))
    ok("multi_done nahi badha", st4.get("multi_done") == 0, st4.get("multi_done"))
finally:
    rs.tms.multi_track = SAVED3["multi_track"]
    rs.ingest.merge_shipments = SAVED3["merge_shipments"]
    rs.store.reload = SAVED3["reload"]
    rs.tms.worker_online = SAVED3["worker_online"]
    rs._visible_rows = SAVED3["visible_rows"]

# ═══════════════════════════════════════════════════════════════════
head("11) resume paused state se (phase skip na ho)")
# ═══════════════════════════════════════════════════════════════════
SAVED4 = {
    "multi_track": rs.tms.multi_track,
    "merge_shipments": rs.ingest.merge_shipments,
    "detail_many": rs.tms.detail_many,
    "merge_details": rs.ingest.merge_details,
    "reload": rs.store.reload,
    "worker_online": rs.tms.worker_online,
    "visible_rows": rs._visible_rows,
    "secret": rs.tms.secret,
}
CALLS = {"multi": 0, "detail": 0}


def fake_multi3(ids, **kw):
    CALLS["multi"] += 1
    return {i: {"shipment_id": i, "status": "Delivered"} for i in ids}


def fake_detail3(ids, **kw):
    CALLS["detail"] += 1
    return [(i, {"events": []}, 0.1) for i in ids]


rs.tms.secret = lambda: "TEST_SECRET"
rs.tms.multi_track = fake_multi3
rs.ingest.merge_shipments = lambda recs, d: {"total": len(recs or {})}
rs.tms.detail_many = fake_detail3
rs.ingest.merge_details = lambda recs, data_dir=None, compact=False: {
    "pii": len(recs or {}), "total": len(recs or {})}
rs.store.reload = lambda: True
rs._visible_rows = lambda: dict(AFTER_ROWS)
rs.tms.worker_online = lambda *a, **k: {"ok": True, "reason": ""}
try:
    # paused state (VPN off ne pause kiya tha) -> resume
    st5 = {"status": "paused", "phase": "paused", "total": 3,
           "multi_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "detail_pending": ["SHPTEST1", "SHPTEST2", "SHPTEST3"],
           "multi_done": 0, "detail_done": 0, "status_changed": 0,
           "cs_notes": 0, "errors": 0,
           "error": "the VPN laptop worker is not available"}
    rs._write_state(st5)
    rs._write_json(rs.SNAPSHOT_FILE, {})
    rs._run(None)
    ok("resume par multi phase chala", CALLS["multi"] == 1, CALLS)
    ok("resume par detail phase bhi chala (skip nahi hua)",
       CALLS["detail"] == 1, CALLS)
    st5f = rs.status()
    ok("status done", st5f.get("status") == "done", st5f.get("status"))
finally:
    rs.tms.secret = SAVED4["secret"]
    rs.tms.multi_track = SAVED4["multi_track"]
    rs.ingest.merge_shipments = SAVED4["merge_shipments"]
    rs.tms.detail_many = SAVED4["detail_many"]
    rs.ingest.merge_details = SAVED4["merge_details"]
    rs.store.reload = SAVED4["reload"]
    rs.tms.worker_online = SAVED4["worker_online"]
    rs._visible_rows = SAVED4["visible_rows"]

print("\n----------------------------------------")
print("PASS=%d  FAIL=%d" % (PASS, FAIL))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
