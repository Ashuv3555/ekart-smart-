"""OFFLINE TEST - ROUND 18 (12-Dec) Bulk Bags "unconfirmed" cap.

Background
----------
12-Dec LIVE: the Bags Creator / Super Bulk Bag job was stuck in phase "multi"
for ever - `done` frozen at 3083/3232 while `calls` kept growing.  Cause: a
single-ID chunk that TMS never confirms (partial) was left "pending" and
retried INFINITELY (tries = 1000+).  The multi phase could therefore never
finish -> the shipments phase ("bag shipments -> All Shipments") never ran and
the VPN bandwidth was burnt every minute.

Fix (core/bulkbags.py): a chunk that could not be confirmed is retried at most
MAX_CHUNK_TRIES times and then parked in state "unconfirmed".  Unconfirmed IDs
are NOT "missing" (missing = "TMS me exist nahi karta") - they are written to
their own file and counted separately.  After the cap the job advances to the
shipments phase.

Covers:
  1) unconfirmed cap  - chunk "unconfirmed", IDs in the unconfirmed file,
                        NOT in the missing file, loop ENDS (no hang)
  2) live-like case   - chunk with tries=1000 -> immediately unconfirmed
  3) progress math    - done = found + missing + unconfirmed
  4) queue stats      - "unconfirmed" counted separately (not "pending")
  5) shipments phase  - runs AFTER the multi phase and its queue contains
                        ZERO excluded tracking IDs (exclusion-first)
  6) status()         - exposes unconfirmed + unconfirmed_ids
  7) fresh list       - unconfirmed file reset on a new list

Offline: temp data dir, no network / sheet / TMS call.
"""
import os
import shutil
import signal
import sys
import tempfile
import threading

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_round18_")
PRIV = os.path.join(TMP, "private")
os.environ["EKART_PRIVATE_DIR"] = PRIV
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_RELAY_SECRET"] = "round18-test-secret"
# exclusion rules (deterministic, no saved settings)
os.environ["EKART_EXCLUDE_PREFIXES"] = "FMPC"
os.environ["EKART_EXCLUDE_POS4"] = "Z"
os.makedirs(PRIV, exist_ok=True)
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


def alarm_handler(signum, frame):
    raise TimeoutError("test timed out - infinite loop detected")


_HAVE_ALARM = hasattr(signal, "SIGALRM")
if _HAVE_ALARM:
    signal.signal(signal.SIGALRM, alarm_handler)


def guard(seconds, label):
    """Portable hang guard (Windows me SIGALRM nahi hota)."""
    if _HAVE_ALARM:
        signal.alarm(seconds)
        return

    def _kill():
        print("  FAIL  %s  TIMEOUT (%s s) - infinite loop detected"
              % (label, seconds))
        print("\nROUND 18 RESULT: PASS=%d FAIL=%d (timeout)" % (PASS, FAIL + 1))
        sys.stdout.flush()
        os._exit(1)

    t = threading.Timer(seconds, _kill)
    t.daemon = True
    t.start()
    return t

from core import bulkbags, store  # noqa: E402

# ── sab bulkbags files temp dir me ───────────────────────────────────────
bulkbags.STATE_FILE = os.path.join(PRIV, "bulk_bags_state.json")
bulkbags.IDS_FILE = os.path.join(PRIV, "bulk_bags_ids.txt")
bulkbags.FOUND_FILE = os.path.join(PRIV, "bulk_bags_found.txt")
bulkbags.MISSING_FILE = os.path.join(PRIV, "bulk_bags_missing.txt")
bulkbags.UNCONFIRMED_FILE = os.path.join(PRIV, "bulk_bags_unconfirmed.txt")
bulkbags.SHIPMENTS_FILE = os.path.join(PRIV, "bulk_bags_shipments.txt")
bulkbags.SHIPMENTS_DONE_FILE = os.path.join(PRIV, "bulk_bags_ship_done.txt")
bulkbags.SHIPMENTS_MISSING_FILE = os.path.join(PRIV, "bulk_bags_ship_missing.txt")
bulkbags.NEXT_FILE = os.path.join(PRIV, "bulk_bags_next.txt")
bulkbags.NEXT_META = os.path.join(PRIV, "bulk_bags_next.json")
bulkbags.PREV_DIR = os.path.join(PRIV, "bulk_bags_history")
bulkbags.PREV_IDS = os.path.join(PRIV, "bulk_bags_last_ids.txt")
bulkbags.PREV_FOUND = os.path.join(PRIV, "bulk_bags_last_found.txt")
bulkbags.PREV_MISSING = os.path.join(PRIV, "bulk_bags_last_missing.txt")
bulkbags.PREV_SHIPMENTS = os.path.join(PRIV, "bulk_bags_last_shipments.txt")
bulkbags.PREV_META = os.path.join(PRIV, "bulk_bags_last.json")
bulkbags.HISTORY_INDEX = os.path.join(PRIV, "bulk_bags_history", "index.json")

# ── fake TMS / worker (no network) ───────────────────────────────────────
bulkbags.tms.secret = lambda: "x" * 21
bulkbags.tms.worker_online = lambda *a, **k: {"ok": True}
bulkbags.tms.hold_priority = lambda *a, **k: None
bulkbags.tms.release_priority = lambda *a, **k: None
bulkbags.ingest.merge_bags = lambda *a, **k: {"bags": 0}
bulkbags.ingest.merge_shipments = lambda *a, **k: {"shipments": 0}
bulkbags.store.clear_cache = lambda: None
bulkbags.jobs.start = lambda *a, **k: "job-round18"

BAG_SIDS = {
    "BAGOK-0001": ["SHIPOK000000001"],
    "BAGMISS-0002": [],
    "BAGPART-0003": ["SHIPPART0000003"],
    "BAGEXC-0004": ["FMPC123456789X", "SHIPOK000000001"],
}


def fake_bmt(bags, **kw):
    """OK -> record, BAGMISS -> confirmed missing, BAGPART -> unconfirmed."""
    miss = kw.get("missing")
    part = kw.get("partial")
    stats = kw.get("stats")
    out = {}
    for b in bags:
        if b.startswith("BAGMISS"):
            if miss is not None:
                miss.add(b)
        elif b.startswith("BAGPART"):
            if part is not None:
                part.add(b)
        else:
            out[b] = {"bag_tracking_id": b,
                      "shipment_ids": list(BAG_SIDS.get(b) or [])}
    if stats is not None:
        stats["calls"] = 1
    return out


bulkbags.tms.bag_multi_track = fake_bmt
bulkbags.tms.multi_track = lambda ids, **kw: {
    s: {"shipment_id": s, "status": "IN_TRANSIT"} for s in ids}

# ═══════════════════════════════════════════════════ 1) UNCONFIRMED CAP
section("1) UNCONFIRMED CAP - infinite retry loop band")
st = {"status": "running", "phase": "multi", "cursor": 0, "total": 3,
      "done": 0, "found": 0, "missing": 0, "errors": 0,
      "with_shipments": False, "with_detail": False}
bulkbags._write_state(st)
try:
    _t = guard(45, "multi phase loop khatam hota hai")
    bulkbags._phase_multi(st, ["BAGOK-0001", "BAGMISS-0002",
                               "BAGPART-0003"], None)
    if _HAVE_ALARM:
        signal.alarm(0)
except TimeoutError:
    if _HAVE_ALARM:
        signal.alarm(0)
    ok("multi phase loop khatam hota hai (infinite retry nahi)", False,
       "TIMEOUT - 45 s me phase complete nahi hua")

if st.get("phase") == "follow":
    ok("multi phase loop khatam hota hai (infinite retry nahi)", True)
else:
    ok("multi phase loop khatam hota hai (infinite retry nahi)", False,
       "phase=%s" % st.get("phase"))

ok("found / missing count sahi", st.get("found") == 1 and
   st.get("missing") == 1, "found=%s missing=%s" % (st.get("found"),
                                                     st.get("missing")))
ok("unconfirmed count alag hai", st.get("unconfirmed") == 1,
   "unconfirmed=%s" % st.get("unconfirmed"))
unc_ids = bulkbags._read_lines(bulkbags.UNCONFIRMED_FILE)
miss_ids = bulkbags._read_lines(bulkbags.MISSING_FILE)
ok("unconfirmed ID unconfirmed file me", "BAGPART-0003" in unc_ids, unc_ids)
ok("unconfirmed ID missing file me NAHI", "BAGPART-0003" not in miss_ids,
   miss_ids)
ok("confirmed missing missing file me", "BAGMISS-0002" in miss_ids, miss_ids)
ok("done = found + missing + unconfirmed", st.get("done") == 3,
   "done=%s" % st.get("done"))

qs = bulkbags._queue_stats(st.get("queue") or [])
ok("queue stats: unconfirmed alag count", qs.get("unconfirmed") == 1 and
   qs.get("pending") == 0, qs)

# ═════════════════════════════════════════════ 2) LIVE-LIKE STUCK CHUNK
section("2) LIVE-LIKE - tries=1000 wala chunk turant unconfirmed")
st2 = {"status": "running", "phase": "multi", "cursor": 0, "total": 1,
       "done": 0, "found": 0, "missing": 0, "errors": 0,
       "with_shipments": False, "with_detail": False,
       "queue": [{"ids": ["BAGPART-0003"], "step": 2, "tries": 1000,
                  "state": "pending", "found": 0, "missing": 0}]}
bulkbags._write_state(st2)
try:
    _t = guard(45, "1000+ tries wala chunk")
    bulkbags._phase_multi(st2, ["BAGPART-0003"], None)
    if _HAVE_ALARM:
        signal.alarm(0)
except TimeoutError:
    if _HAVE_ALARM:
        signal.alarm(0)
ok("1000+ tries wala chunk bhi unconfirmed ho jata hai",
   st2.get("phase") == "follow" and st2.get("unconfirmed") == 1,
   "phase=%s unconfirmed=%s" % (st2.get("phase"), st2.get("unconfirmed")))

# ═════════════════════════════════════ 3) SHIPMENTS PHASE + EXCLUSION
section("3) SHIPMENTS PHASE - multi ke baad chalta hai, queue exclusion-first")
st3 = {"status": "running", "phase": "multi", "cursor": 0, "total": 4,
       "done": 0, "found": 0, "missing": 0, "errors": 0,
       "with_shipments": True, "with_detail": False}
bulkbags._write_state(st3)
try:
    _t = guard(90, "shipments phase chalta hai")
    bulkbags._phase_multi(st3, ["BAGOK-0001", "BAGMISS-0002",
                                "BAGPART-0003", "BAGEXC-0004"], None)
    # purane run ka stale excluded ID shipments file me hai (live case)
    bulkbags._append_lines(bulkbags.SHIPMENTS_FILE, ["FMPC99999999X"])
    bulkbags._phase_shipments(st3, None)
    if _HAVE_ALARM:
        signal.alarm(0)
except TimeoutError:
    if _HAVE_ALARM:
        signal.alarm(0)
    ok("shipments phase chalta hai", False, "TIMEOUT")

ok("shipments phase chala (ship_total > 0)", int(st3.get("ship_total") or 0) > 0,
   "ship_total=%s phase=%s" % (st3.get("ship_total"), st3.get("phase")))
ok("excluded IDs phase level pe giraye gaye",
   int(st3.get("ship_excluded") or 0) >= 1,
   "ship_excluded=%s" % st3.get("ship_excluded"))
q_ids = []
for c in (st3.get("ship_queue") or []):
    q_ids.extend(c.get("ids") or [])
vis, hid = store.split_visible_ids(q_ids)
ok("shipment queue me ZERO excluded IDs", len(hid) == 0,
   "hidden=%s %s" % (len(hid), hid[:5]))
ok("shipment queue me visible IDs hain", len(vis) > 0, vis[:5])

# ═════════════════════════════════════════════════════ 4) status() fields
section("4) STATUS - unconfirmed expose hota hai")
sx = bulkbags.status()
ok("status: unconfirmed count", int(sx.get("unconfirmed") or 0) >= 1,
   sx.get("unconfirmed"))
ok("status: unconfirmed_ids count", int(sx.get("unconfirmed_ids") or 0) >= 1,
   sx.get("unconfirmed_ids"))
ok("status: queue_stats me unconfirmed",
   int((sx.get("queue_stats") or {}).get("unconfirmed") or 0) >= 1,
   sx.get("queue_stats"))

# ═════════════════════════════════════════════════ 5) fresh list resets
section("5) NAYI LIST - unconfirmed file reset")
bulkbags._write_lines(bulkbags.UNCONFIRMED_FILE, ["BAGPART-0003"])
res = bulkbags._start(["BAGNEW-0001"], with_shipments=False)
ok("nayi list start hui", res.get("ok"), res)
ok("nayi list par unconfirmed file reset",
   bulkbags._read_lines(bulkbags.UNCONFIRMED_FILE) == [],
   bulkbags._read_lines(bulkbags.UNCONFIRMED_FILE))

shutil.rmtree(TMP, ignore_errors=True)
print("\nROUND 18 RESULT: PASS=%d FAIL=%d" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
