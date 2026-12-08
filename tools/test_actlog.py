"""OFFLINE TEST - Logs / Server Monitor (core/actlog + /api/logs).

Rules: no network, no Chrome, no Telegram/webhook.
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

FAIL = 0
PASS = 0


def ok(m):
    global PASS
    PASS += 1
    print("  [OK]   %s" % m)


def bad(m):
    global FAIL
    FAIL += 1
    print("  [FAIL] %s" % m)


def section(t):
    print("\n" + "=" * 70)
    print("  %s" % t)
    print("=" * 70)


section("1. core/actlog - bounded buffers")
from core import actlog  # noqa: E402

actlog.clear()
actlog.note_req("GET", "/api/meta", 200, 12.5, user="admin", ip="1.2.3.4")
actlog.note_req("POST", "/api/search", 500, 900.0)
actlog.note_event("data", "ingest: 10 rows", new=10)
actlog.note_event("error", "boom")
actlog.note_relay("humanrightswing.in", "search", 820.0, True, "")
actlog.note_relay("ekart.byethost7.com", "search", 5000.0, False, "timeout")

reqs = actlog.requests_log(10)
evts = actlog.events_log(10)
rels = actlog.relay_log(10)
if len(reqs) == 2:
    ok("requests logged: %d" % len(reqs))
else:
    bad("requests count = %d" % len(reqs))
if reqs[0].get("path") == "/api/search":
    ok("newest request first")
else:
    bad("ordering wrong: %s" % reqs[0].get("path"))
if reqs[0].get("status") == 500 and reqs[0].get("ms") == 900.0:
    ok("status + ms stored")
else:
    bad("status/ms missing: %s" % reqs[0])
if len(evts) == 2 and evts[0].get("kind") == "error":
    ok("events logged + newest first")
else:
    bad("events wrong: %s" % evts)
if len(rels) == 2 and rels[0].get("ok") is False and rels[0].get("host"):
    ok("relay calls logged (host/action/ok/err)")
else:
    bad("relay log wrong: %s" % rels)

# bounded: 2000 entries -> deque maxlen se zyada nahi
for i in range(2000):
    actlog.note_req("GET", "/x%d" % i, 200, 1.0)
if len(actlog.requests_log(1000)) <= actlog.MAX_REQ:
    ok("request buffer bounded (%d <= %d)"
       % (len(actlog.requests_log(1000)), actlog.MAX_REQ))
else:
    bad("request buffer unbounded")
if actlog.requests_log(5) and len(actlog.requests_log(5)) == 5:
    ok("limit respected")
else:
    bad("limit not respected")

section("2. in-flight tracking (server busy)")
tok = actlog.req_start("/api/shipments", "GET", "admin")
st = actlog.server_status()
if st.get("inflight", 0) >= 1:
    ok("in-flight request tracked (%d)" % st["inflight"])
else:
    bad("in-flight not tracked")
if any(r.get("path") == "/api/shipments"
       for r in (st.get("inflight_list") or [])):
    ok("in-flight list has path")
else:
    bad("in-flight list missing path")
actlog.req_end(tok)
st2 = actlog.server_status()
if st2.get("inflight", 0) < st.get("inflight", 0):
    ok("in-flight cleared after end")
else:
    bad("in-flight not cleared")

section("3. server_status fields")
st = actlog.server_status()
need = ["uptime", "load1", "load5", "load15", "cpus", "mem_total",
        "mem_avail", "mem_pct", "rss", "disk_total", "disk_free",
        "disk_pct", "inflight", "per_min", "req_total", "err_total",
        "busy", "threads", "boot"]
miss = [k for k in need if k not in st]
if not miss:
    ok("all status fields present")
else:
    bad("missing status fields: %s" % miss)
if st.get("uptime", 0) >= 0 and st.get("threads", 0) >= 1:
    ok("uptime + threads sane")
else:
    bad("uptime/threads broken")
if isinstance(st.get("per_min"), list) and st["per_min"]:
    m = st["per_min"][-1]
    if "n" in m and "minute" in m:
        ok("per-minute series present")
    else:
        bad("per-minute entry wrong: %s" % m)
else:
    bad("per-minute series empty")
if st.get("busy") in ("idle", "warm", "busy"):
    ok("busy state = %s" % st.get("busy"))
else:
    bad("busy state wrong: %s" % st.get("busy"))

section("4. clear()")
actlog.note_req("GET", "/x", 200, 1.0)
actlog.clear()
if not actlog.requests_log(10) and not actlog.events_log(10) \
        and not actlog.relay_log(10):
    ok("clear() empties all buffers")
else:
    bad("clear() did not empty buffers")

section("5. /api/logs endpoint (Flask test client, offline)")
os.environ["EKART_SCHEDULERS"] = "0"
os.environ["EKART_AUTOPULL"] = "0"
try:
    from app import app as flask_app
    flask_app.config["TESTING"] = True
    c = flask_app.test_client()
    r = c.get("/api/logs")
    if r.status_code == 401:
        ok("no-login /api/logs -> 401")
    else:
        bad("no-login /api/logs -> %s (expected 401)" % r.status_code)
    admin_id = os.environ.get("EKART_ADMIN_ID") or ""
    admin_pwd = os.environ.get("EKART_ADMIN_PASS") or ""
    if not admin_id:
        try:
            from core import paths
            a = json.load(open(os.path.join(paths.PRIVATE_DIR, "admin.json"),
                               encoding="utf-8"))
            admin_id = a.get("id") or ""
            admin_pwd = a.get("pass") or ""
        except Exception:
            admin_id = admin_pwd = ""
    if admin_id and admin_pwd:
        c.post("/api/login", json={"uid": admin_id, "pwd": admin_pwd})
        r = c.get("/api/logs?limit=20")
        if r.status_code == 200:
            d = r.get_json() or {}
            keys = ["server", "jobs", "queues", "data", "relays", "requests",
                    "events", "relay_calls"]
            miss = [k for k in keys if k not in d]
            if not miss and d.get("ok"):
                ok("/api/logs -> 200 with all sections")
            else:
                bad("/api/logs missing keys: %s" % miss)
            if (d.get("requests") or []) and \
                    d["requests"][0].get("path"):
                ok("request log captured via Flask")
            else:
                bad("Flask requests not captured")
            if (d.get("server") or {}).get("uptime") is not None:
                ok("server status served")
            else:
                bad("server status missing")
            r2 = c.post("/api/logs/clear", json={})
            if r2.status_code == 200:
                ok("/api/logs/clear -> 200")
            else:
                bad("/api/logs/clear -> %s" % r2.status_code)
        else:
            bad("/api/logs -> %s" % r.status_code)
    else:
        print("  [SKIP] admin creds nahi mili - endpoint test skip")
except Exception as e:
    bad("endpoint test crash: %s: %s" % (type(e).__name__, e))

print("\n" + "=" * 70)
print("  OFFLINE TEST (logs / server monitor): FAIL=%d PASS=%d" % (FAIL, PASS))
print("=" * 70)
sys.exit(1 if FAIL else 0)
