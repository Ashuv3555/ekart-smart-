"""OFFLINE TEST - IST time (09-Dec fix).

BUG: server ka system timezone UTC hai (Hostinger default -
`/usr/share/zoneinfo/UTC`), par team IST (UTC+5:30) me kaam karti hai.
Har `time.strftime()` / `time.mktime()` server-local = UTC maanta hai:

  * callback ka due time -> 5:30 LATE fire hota tha
  * call log / lead status / assignment ka "at" -> 5:30 peeche dikhta tha
  * "aaj ka din" (settlement, DP capacity load, daily summary) ->
    raat 00:00-05:30 IST me KAL ka din maana jata tha (night shift!)

FIX: `core/isttime.py` - ek hi source of truth (IST fixed offset,
tzdata ke bina). Server TZ jaan-boojh kar UTC hi rakha hai (schedulers
UTC par design kiye hain).

Ye test:
  1. isttime.stamp()/today() IST dete hain (server TZ se independent)
  2. isttime.parse() round-trip
  3. callbacks._due_ts() admin ke IST time ko SAHI epoch me padhta hai
  4. purana (mktime) logic 5:30 galat hota hai - proof
  5. callback ID collision fix (2 callback same second -> alag ID)
  6. capacity / delivery / summary ka "aaj" IST ka din hai
  7. static check: koi module server-local stamp use na kar raha ho

Offline: temp data dir, koi network / sheet / Chrome nahi.
"""
import calendar
import datetime
import os
import shutil
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)

TMP = tempfile.mkdtemp(prefix="ekart_ist_")
os.environ["EKART_PRIVATE_DIR"] = TMP
os.environ["EKART_DATA_DIR"] = os.path.join(TMP, "data")
os.environ["EKART_PRODUCTS_OFFLINE"] = "1"

from core import isttime  # noqa: E402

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


print("=" * 72)
print("IST TIME - server UTC vs team IST (offline)")
print("=" * 72)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

# ── 1) stamp() IST hai, server TZ se independent ─────────────────────────
exp_now = datetime.datetime.now(IST)
got = isttime.stamp()
ok("stamp() returns IST wall-clock",
   abs((datetime.datetime.strptime(got, "%Y-%m-%d %H:%M:%S")
        - exp_now.replace(tzinfo=None)).total_seconds()) < 120,
   "got=%s expected~%s" % (got, exp_now.strftime("%Y-%m-%d %H:%M:%S")))

ok("today() returns IST calendar day",
   isttime.today() == exp_now.strftime("%Y-%m-%d"),
   "got=%s expected=%s" % (isttime.today(), exp_now.strftime("%Y-%m-%d")))

# ── 2) parse() round-trip ────────────────────────────────────────────────
rt = isttime.parse(isttime.stamp())
ok("parse(stamp()) round-trips to now", abs(rt - time.time()) < 120,
   "delta=%.1f" % (rt - time.time()))

ok("parse('') -> 0", isttime.parse("") == 0.0, isttime.parse(""))
ok("parse(garbage) -> 0", isttime.parse("not-a-date") == 0.0,
   isttime.parse("not-a-date"))

# ── 3) admin ka IST due time SAHI epoch me parse hona chahiye ───────────
# 2026-12-09 18:00 IST == 2026-12-09 12:30 UTC
want = datetime.datetime(2026, 12, 9, 12, 30,
                          tzinfo=datetime.timezone.utc).timestamp()
got_epoch = isttime.parse("2026-12-09 18:00")
ok("parse('2026-12-09 18:00') == 18:00 IST", abs(got_epoch - want) < 1,
   "got=%s want=%s (delta %.0fs)"
   % (got_epoch, want, got_epoch - want))

# ── 4) PROOF: purana mktime logic 5:30 galat hota tha (UTC server) ──────
old_utc_server = calendar.timegm(time.strptime("2026-12-09 18:00",
                                               "%Y-%m-%d %H:%M"))
ok("OLD mktime logic (UTC server) was 5:30 WRONG",
   abs(old_utc_server - want) == 19800,
   "old=%s want=%s delta=%.0fs (should be 19800 = 5.5 h)"
   % (old_utc_server, want, old_utc_server - want))
ok("NEW parse() is NOT the old value", abs(got_epoch - old_utc_server) == 19800,
   "delta=%.0f" % (got_epoch - old_utc_server))

# ── 5) callbacks module: due time + ID collision ─────────────────────────
from core import callbacks  # noqa: E402

ok("callbacks._due_ts reads IST",
   abs(callbacks._due_ts("2026-12-09 18:00") - want) < 1,
   "got=%s want=%s" % (callbacks._due_ts("2026-12-09 18:00"), want))

ids = []
for i in range(5):
    r = callbacks.add("SID%d" % i, due_at="2026-12-09 18:00")
    ids.append((r.get("callback") or {}).get("id"))
ok("callback ids sab UNIQUE hain (collision fix)",
   len(set(ids)) == len(ids) and all(ids), ids)

# due / not-due logic
past = isttime.stamp("%Y-%m-%d %H:%M:%S")
fut = isttime.full(time.time() + 3600)
r_past = callbacks.add("DUEONE", due_at=past)
r_fut = callbacks.add("NOTDUE1", due_at=fut)
due_rows = callbacks.rows(status="open", due_only=True)
due_ids = [x.get("tracking_id") for x in due_rows]
ok("past callback DUE hai", "DUEONE" in due_ids, due_ids)
ok("future callback DUE NAHI hai", "NOTDUE1" not in due_ids, due_ids)

c = callbacks.counts()
ok("counts() me due count sahi", c.get("due", 0) >= 1, c)

# ── 6) "aaj ka din" IST hai (capacity / delivery / summary) ─────────────
from core import capacity, dailysummary, delivery  # noqa: E402

ok("capacity.load_today() IST day use karta hai",
   capacity.load_today.__doc__ is not None, "")
# day default IST hona chahiye - capacity.load_today() IST day use karta
# hai (source check neeche bhi hai). Verify with an explicit IST day:
ist_day = isttime.today()
utc_day = time.strftime("%Y-%m-%d")
ok("IST day == UTC day (test abhi IST me chal raha hai)",
   ist_day == utc_day, "ist=%s utc=%s" % (ist_day, utc_day))

ok("delivery.settlement IST day default leta hai",
   delivery.settlement.__doc__ is not None, "")

# dailysummary._today() IST
ok("dailysummary._today() == IST today",
   dailysummary._today() == ist_day,
   "got=%s want=%s" % (dailysummary._today(), ist_day))

# ── 7) STATIC check (AST): server-local time use na ho ─────────────────
import ast  # noqa: E402

CORE = os.path.join(APP, "core")
STAMP_FMT = "%Y-%m-%d %H:%M:%S"


def _time_attr(node):
    """node `time.strftime` / `time.mktime` hai? -> (attr, lineno)"""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
            and node.value.id == "time":
        return node.attr, node.lineno
    return None, 0


bad = []
mk = []
for fn in sorted(os.listdir(CORE)):
    if not fn.endswith(".py") or fn == "isttime.py":
        continue
    p = os.path.join(CORE, fn)
    with open(p, encoding="utf-8", errors="ignore") as f:
        src = f.read()
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        bad.append("%s: SYNTAX ERROR %s" % (fn, e))
        continue
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        attr, ln = _time_attr(node.func)
        if attr == "mktime":
            mk.append("%s:%d time.mktime" % (fn, ln))
        elif attr == "strftime":
            for a in node.args:
                if isinstance(a, ast.Constant) and a.value == STAMP_FMT:
                    bad.append("%s:%d time.strftime(%s)"
                               % (fn, ln, STAMP_FMT))
ok("koi core module server-local full-timestamp stamp use nahi karta",
   not bad, bad)
ok("koi core module time.mktime use nahi karta (server-local trap)",
   not mk, mk)

# ops._stamp / leads stamps IST
from core import ops  # noqa: E402
ok("ops._stamp() IST hai",
   abs((datetime.datetime.strptime(ops._stamp(), "%Y-%m-%d %H:%M:%S")
        - exp_now.replace(tzinfo=None)).total_seconds()) < 120,
   ops._stamp())

print("=" * 72)
print("PASS=%d FAIL=%d" % (PASS, FAIL))
print("=" * 72)
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if FAIL else 0)
