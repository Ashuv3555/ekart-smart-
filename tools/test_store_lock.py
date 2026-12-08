"""Deadlock smoke test (08-Dec) - store lock + background threads.

Ye script < 120 s me chalna chahiye. Agar hang hua to RLock fix
kaam nahi kiya.
"""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

t0 = time.time()


def step(name, fn):
    s = time.time()
    try:
        r = fn()
        print("  [OK]   %-34s %.2fs" % (name, time.time() - s))
        return r
    except Exception as e:
        print("  [FAIL] %-34s %s: %s" % (name, type(e).__name__, e))
        raise


from core import store  # noqa: E402

step("store.load()", lambda: store.load())
step("bag_dataset()", lambda: store.bag_dataset())
step("visible_map()", lambda: store.visible_map())
step("bag_summary() (1st, bg)", store.bag_summary)
print("  [..]   waiting 6s for background summary")
time.sleep(6)
s2 = store.bag_summary()
print("  [OK]   summary after bg: bags=%s links=%s" %
      (s2.get("bags"), s2.get("links")))
step("warm_bag_summary()", store.warm_bag_summary)
step("exclusion_breakdown()", store.exclusion_breakdown)
step("_exclusion_sql(shipments)", lambda: store._exclusion_sql("shipments"))
step("_exclusion_sql(items)", lambda: store._exclusion_sql("items"))
step("hidden_status_ids()", store.hidden_status_ids)

# concurrent hammer: 8 threads calling load/summary/map at once
errs = []


def hammer(i):
    try:
        for _ in range(3):
            store.load()
            store.bag_summary()
            store.visible_map()
    except Exception as e:
        errs.append("%s: %s" % (type(e).__name__, e))


ths = [threading.Thread(target=hammer, args=(i,)) for i in range(8)]
for t in ths:
    t.start()
for t in ths:
    t.join(120)
alive = [t for t in ths if t.is_alive()]
print("  [%s] 8 concurrent hammers: alive=%d errs=%d"
      % ("OK" if not alive and not errs else "FAIL", len(alive), len(errs)))
if errs:
    for e in errs[:5]:
        print("        %s" % e)
print("TOTAL %.1fs" % (time.time() - t0))
print("RESULT: %s" % ("PASS" if not alive and not errs else "FAIL"))
