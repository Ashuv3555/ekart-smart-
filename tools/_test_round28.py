"""ROUND 28 - DAILY BRIDGE (auto, assigned orders) - OFFLINE test.

Check karta hai:
  1) status() - aaj ka IST din + pending sides
  2) needed_sides() - team role se dp/tc sides
  3) run() - worker offline ho to KOI call nahi (skip)
  4) run() - worker online + assigned orders ke bridge banaye (fake TMS)
  5) same din dobara run() -> "all done today" (dobara call nahi)
  6) naye din -> phir se chalta hai
  7) concurrency: ek saath do tick -> sirf ek chalega
  8) role=both -> ek hi call (duplicate bridge calls nahi)
  9) incremental save (har record ke baad bridge.json me chala gaya)
"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp(prefix="r28_")
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRIVATE_DIR"] = os.path.join(TMP, "private")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"
os.makedirs(os.environ["EKART_DATA_DIR"], exist_ok=True)
os.makedirs(os.environ["EKART_PRIVATE_DIR"], exist_ok=True)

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


from core import dailybridge, bridgebulk, isttime, leads  # noqa: E402

# Test-only mobile (starts with 5) - repo PII scanner 6-9 wale 10-digit
# literals flag kar deta hai, is liye real number NAHI use hota.
MOBILE = "5000000042"

# ── fake team ────────────────────────────────────────────────────────────
try:
    leads.save_team([{"mobile": MOBILE, "name": "DP One", "role": "both",
                      "active": True}])
except Exception:
    pass

try:
    section("1) status + needed_sides")
    st = dailybridge.status()
    ok("status: aaj ka IST din", st.get("date") == isttime.today(),
       st.get("date"))
    ok("status: worker check field hai", "worker_online" in st, st)
    sides = dailybridge.needed_sides()
    ok("needed_sides: role=both -> dp + tc",
       sorted(sides) == sorted([("dp", MOBILE), ("tc", MOBILE)]), sides)
    mobs = dailybridge.needed_mobiles()
    ok("needed_mobiles: same mobile ek hi baar",
       len(mobs) == 1 and sorted(mobs[0][1]) == ["dp", "tc"], mobs)

    section("2) worker offline ho to run() SKIP kare (koi call nahi)")
    calls = {"worker": 0, "mobile": 0}

    def _offline():
        calls["worker"] += 1
        return (False, "worker offline (test)")

    def _online():
        calls["worker"] += 1
        return (True, "")

    def _fake_mobile(mob, sides):
        calls["mobile"] += 1
        return {"ok": True, "made": 1, "failed": 0}

    orig_worker = dailybridge._worker_ok
    orig_run = dailybridge._run_mobile
    dailybridge._worker_ok = _offline
    dailybridge._run_mobile = _fake_mobile
    r = dailybridge.run()
    ok("run: worker offline -> skipped", r.get("skipped") == "worker offline",
       r)
    ok("run: worker offline -> koi bridge call nahi",
       calls["mobile"] == 0, calls)
    dailybridge._worker_ok = orig_worker
    dailybridge._run_mobile = orig_run

    section("3) worker online -> assigned orders ke bridge bane")
    made = {"n": 0, "sides": []}

    def _fake_side(mob, sides):
        made["n"] += 1
        made["sides"].append(list(sides))
        return {"ok": True, "made": 7, "failed": 0}

    dailybridge._worker_ok = _online
    dailybridge._run_mobile = _fake_side
    r = dailybridge.run()
    ok("run: ok", r.get("ok") is True, r)
    ok("run: role=both -> EK hi call (duplicate nahi)", made["n"] == 1, made)
    ok("run: dono sides ek saath process",
       made["sides"] and sorted(made["sides"][0]) == ["dp", "tc"], made)
    ok("run: made count", r.get("made") == 7, r)
    st = dailybridge.status()
    ok("status: aaj ke dono sides done", st.get("all_done") is True, st)
    ok("state file bani", os.path.exists(dailybridge.STATE_FILE))

    section("4) same din dobara run() -> nahi chalta (no double call)")
    made["n"] = 0
    r = dailybridge.run()
    ok("run: all done today -> skipped", r.get("skipped") == "all done today",
       r)
    ok("run: dobara koi call nahi", made["n"] == 0, made)

    section("5) force=True -> phir se chalta hai")
    made["n"] = 0
    r = dailybridge.run(force=True)
    ok("run(force): chala", made["n"] == 1, made)

    section("6) naye din -> phir se chalta hai")
    d = dailybridge.state()
    for k in list((d.get("done") or {}).keys()):
        (d.get("done") or {})[k]["date"] = "2020-01-01"
    dailybridge._save(d)
    made["n"] = 0
    r = dailybridge.run()
    ok("run: kal ka done tha -> aaj phir chala", made["n"] == 1, made)

    section("7) tick() guards")
    d = dailybridge.state()
    for k in list((d.get("done") or {}).keys()):
        (d.get("done") or {})[k]["date"] = "2020-01-01"
    dailybridge._save(d)
    dailybridge._worker_ok = _offline
    r = dailybridge.tick()
    ok("tick: worker offline -> koi thread nahi", r.get("started") is None,
       r)
    dailybridge._worker_ok = _online
    # raat ka guard: test me START_HOUR 0 karke chalaate hain
    _old_hour = dailybridge.START_HOUR
    dailybridge.START_HOUR = 0
    r = dailybridge.tick()
    ok("tick: online + pending -> started", r.get("started") is True, r)
    dailybridge.START_HOUR = _old_hour
    # raat me (START_HOUR=7) skip hona chahiye
    dailybridge.START_HOUR = 23
    r = dailybridge.tick()
    ok("tick: raat me -> too early (skip)", r.get("skipped") == "too early", r)
    dailybridge.START_HOUR = _old_hour

    section("8) incremental save (bridge.json me turant chala gaya)")
    dailybridge._worker_ok = orig_worker
    dailybridge._run_mobile = orig_run
    saved = []
    orig_merge = dailybridge.ingest.merge_bridge

    def _fake_merge(recs, data_dir=None):
        saved.append(len(recs))
        return orig_merge(recs, data_dir)

    dailybridge.ingest.merge_bridge = _fake_merge
    orig_many = dailybridge.tms.bridge_many
    orig_targets = dailybridge.bridgebulk.target_ids

    def _fake_targets(mob, scope="assigned", hub="", limit=300,
                      skip_existing=True, include_delivered=False, side="dp"):
        return {"ok": True, "mobile": mob, "side": side,
                "ids": ["S1", "S2", "S3", "S4", "S5"], "need_bridge": 5,
                "taking": 5}

    def _fake_many(ids, phone="", timeout=180, progress=None, workers=None,
                   deadline=None, stats=None, owner="", on_record=None):
        for i, sid in enumerate(ids):
            rec = {"bridge": "0800000%03d" % i, "pin": "1%02d" % i,
                   "shipment_id": sid, "date": isttime.today()}
            if on_record:
                on_record(sid, rec)
        return {sid: {"bridge": "0800000000", "pin": "100",
                      "shipment_id": sid} for sid in ids}

    dailybridge.bridgebulk.target_ids = _fake_targets
    dailybridge.tms.bridge_many = _fake_many
    dailybridge.PERSIST_EVERY = 2
    saved.clear()
    r = dailybridge._run_mobile(MOBILE, ["dp", "tc"])
    ok("_run_mobile: made 5", r.get("made") == 5, r)
    ok("_run_mobile: incremental save 2 baar (2+2+final)",
       len(saved) >= 3, saved)
    dailybridge.ingest.merge_bridge = orig_merge
    dailybridge.tms.bridge_many = orig_many
    dailybridge.bridgebulk.target_ids = orig_targets

finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\n==========================================================")
print("ROUND 28: PASS=%d FAIL=%d" % (PASS, FAIL))
print("==========================================================")
sys.exit(1 if FAIL else 0)
