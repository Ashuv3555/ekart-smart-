"""BULK PULL - bag se linked saare missing tracking IDs ka poora data.

Do phase:

  1. multi  : bulk multi-track (status / items / COD / hub) - chunk 1000.
               Poore ~19k IDs ka operational data ~3-5 min me.
  2. detail : per-ID track call (customer name / address / pincode) -
               20 workers parallel (~1.7 IDs/s -> ~3 ghante).

App ka process har 45 min restart hota hai (host 60-min limit), isliye
progress PRIVATE state file (pull_state.json) me checkpoint hota hai aur
app boot par pull apne aap resume ho jaata hai.

Data files:
  data/shipments.json          public rows (PII-free)
  data/items.json              public item rows
  private/detail_pii.json      customer contact (compact form)
  private/pull_state.json      progress checkpoint
"""
import json
import os
import threading
import time

try:
    from core import ingest, jobs, paths, store, tms
    from core import isttime
except ImportError:                     # direct module import
    from . import ingest, jobs, paths, store, tms  # type: ignore
    from . import isttime  # type: ignore

PRIVATE_DIR = paths.PRIVATE_DIR
STATE_FILE = os.path.join(PRIVATE_DIR, "pull_state.json")

MULTI_CHUNK = int(os.environ.get("EKART_PULL_CHUNK", "1000"))
# ⚠️ 06-Dec speed fix: detail phase ab BATCHED wave me chalta hai
#    (1 relay push + 1 relay fetch per wave) - pehle har ID ka alag
#    push + polling loop tha. Worker 24 threads me parallel execute karta
#    hai, to ek wave = wave-size calls ek saath.
DETAIL_WORKERS = int(os.environ.get("EKART_PULL_WORKERS", "24"))
# Ek wave me kitni detail calls push kare (worker threads = 24)
DETAIL_WAVE = int(os.environ.get("EKART_PULL_WAVE", "24"))
DETAIL_BATCH = int(os.environ.get("EKART_PULL_BATCH", "100"))
# State checkpoint har N record par (app 45 min me restart hota hai -
# checkpoint nahi hua to woh kaam dobara hoga).
CKPT_EVERY = int(os.environ.get("EKART_PULL_CKPT", "25"))
RELOAD_EVERY = int(os.environ.get("EKART_PULL_RELOAD_EVERY", "2000"))
# Relay (free PHP hosting) har poll request me bottleneck hota hai - 0.7s
# poll se relay saturate ho jata tha aur fetch fail hote the. Batched
# protocol me ek wave me 1 fetch hota hai, to chhota poll sleep safe hai.
POLL_SLEEP = float(os.environ.get("EKART_PULL_POLL_SLEEP", "0.5"))
# Relay priority lane ka naam (admin Stop ke baad release karte hain)
LANE = "bulk-pull"
DETAIL_TIMEOUT = int(os.environ.get("EKART_PULL_DETAIL_TIMEOUT", "90"))
# ⚠️ (07-Dec) DURABLE admin-stop flag (separate file - state JSON se safe)
FLAG = "bulk-pull.stopped"

_lock = threading.Lock()
_run_lock = threading.Lock()
# Admin "Stop queue" button - job rok do (data safe, checkpoint bacha rehta hai)
_cancel = threading.Event()


def _stamp():
    return isttime.stamp()


def _read_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_state(d):
    try:
        os.makedirs(PRIVATE_DIR, exist_ok=True)
        tmp = STATE_FILE + ".%d.%d.tmp" % (os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
        return True
    except Exception:
        return False


# ── ID lists ──────────────────────────────────────────────────────────────
def bag_ids():
    """Saare bag-linked tracking IDs (unique, order me)."""
    bags, index = store.bag_dataset()
    out = []
    seen = set()
    for b in bags:
        for sid in (b.get("shipment_ids") or []):
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    for sid in (index or {}):
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    # Bag-derived IDs must pass the full exclusion policy before any TMS
    # bulk/detail queue is built.
    return store.filter_visible_ids(out)


def missing_ids():
    """Jo bag-linked IDs store me nahi hain."""
    have = set(store.load()["by_id"].keys())
    return [i for i in bag_ids() if i not in have]


def _fresh_state():
    store.load()
    miss = missing_ids()
    return {"status": "running", "phase": "multi",
            "started": _stamp(), "updated": _stamp(),
            "total": len(miss),
            "multi_pending": miss,
            "detail_pending": list(miss),
            "multi_done": 0, "detail_done": 0, "errors": 0,
            "finished": ""}


def status():
    """Pull ka current state (counts + pending)."""
    st = _read_state()
    st["pending_multi"] = len(st.get("multi_pending") or [])
    st["pending_detail"] = len(st.get("detail_pending") or [])
    # ⚠️ (07-Dec) durable flag (separate file) se admin_stopped confirm karo
    try:
        from core import flags
        if flags.is_set(FLAG):
            st["admin_stopped"] = True
            if st.get("status") == "running":
                st["status"] = "paused"
    except Exception:
        pass
    # full list nahi bhejo (18k IDs = 400KB response)
    st.pop("multi_pending", None)
    st.pop("detail_pending", None)
    st["running"] = _run_lock.locked()
    st["state_file"] = STATE_FILE
    st.setdefault("status", "idle")
    st.setdefault("phase", "idle")
    st.setdefault("total", 0)
    st.setdefault("multi_done", 0)
    st.setdefault("detail_done", 0)
    st.setdefault("errors", 0)
    return st


# ── job ───────────────────────────────────────────────────────────────────
def cancel():
    """Admin ne pull queue stop ki - job rukega, data safe rahega.

    ⚠️ `admin_stopped` flag DURABLE hai - isko koi bhi phase ka
       `st["error"] = ""` wipe NAHI kar sakta. Isse auto-resume /
       watchdog job ko dobara nahi chala sakta jab tak admin khud
       Resume na dabaye.

    ⚠️ (07-Dec BUG FIX) Flag ab SEPARATE FILE me hai (`core/flags.py`).
       Pehle ye state JSON me tha - aur running thread ka stale
       in-memory dict usse OVERWRITE kar deta tha -> auto-resume queue
       ko wapas chala deta tha (stop ke 5 s baad hi).
    """
    _cancel.set()
    st = _read_state()
    st["status"] = "paused"
    st["phase"] = "paused"
    st["error"] = "cancelled by admin"
    st["admin_stopped"] = True
    st["updated"] = _stamp()
    _write_state(st)
    try:
        from core import flags
        flags.set_flag(FLAG, True, note="admin stopped the bulk-pull queue")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    print("[PULL] stop requested by the admin", flush=True)
    return {"ok": True, "pull": status()}


def resume():
    """Paused pull ko wapas chalao."""
    _cancel.clear()
    st = _read_state()
    if st.get("status") == "done":
        return {"ok": False, "error": "Pull already finished", "pull": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True, "pull": status()}
    # purana "cancelled by admin" message hatao - job ab chal raha hai
    if st.get("error") == "cancelled by admin":
        st["error"] = ""
        st["status"] = "running"
        _write_state(st)
    st = _read_state()
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)          # durable flag hatao
    except Exception:
        pass
    job_id = jobs.start(_run, kind="bulk-pull", meta={})
    return {"ok": True, "job_id": job_id, "pull": status()}


def start(reset=False):
    """Pull shuru karo (already chal raha ho to wahi job chalega)."""
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    _cancel.clear()
    st = _read_state()
    if reset:
        st = {}
    if st.get("status") == "done" and not st.get("multi_pending") \
            and not st.get("detail_pending"):
        return {"ok": False, "error": "Pull already finished",
                "pull": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True, "pull": status()}
    job_id = jobs.start(_run, kind="bulk-pull", meta={})
    return {"ok": True, "job_id": job_id, "pull": status()}


def _detail_one(sid):
    """Per-ID detail - circuit breaker off (bulk me har ID retry karti hai)."""
    t0 = time.time()
    try:
        dt = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False,
                             poll_sleep=POLL_SLEEP, owner="bulk-pull")
    except Exception as e:
        dt = {"_error": "%s: %s" % (type(e).__name__, e)}
    return sid, (dt or {}), round(time.time() - t0, 1)


def _run(progress):
    """Background job body - dono phase, checkpoint ke saath."""
    with _run_lock:
        st = _read_state()
        if not st or st.get("status") in (None, "idle"):
            st = _fresh_state()
            _write_state(st)
        try:
            _phase_multi(st, progress)
            _phase_detail(st, progress)
            left = len(st.get("detail_pending") or []) \
                + len(st.get("multi_pending") or [])
            if _cancel.is_set():
                # ⚠️ (07-Dec) admin ne stop kiya - "cancelled by admin" likho
                #    (relay/TMS wala message NAHI - warna admin ko galat
                #    reason dikhta hai).
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = "cancelled by admin"
                st["admin_stopped"] = True
                print("[PULL] stopped by the admin", flush=True)
            elif left:
                # kuch IDs abhi pending hain (relay/TMS down tha) - DONE mat
                # mark karo, warna auto-resume ruk jayega
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = "relay/TMS unavailable - %d IDs pending" % left
                print("[PULL] paused - %d IDs still pending" % left, flush=True)
            else:
                st["status"] = "done"
                st["phase"] = "done"
                st["finished"] = _stamp()
            st["updated"] = _stamp()
            _write_state(st)
            try:
                store.reload()
            except Exception:
                pass
            return {"total": st.get("total"), "multi_done": st.get("multi_done"),
                    "detail_done": st.get("detail_done"),
                    "errors": st.get("errors"),
                    "pending": left}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            st["updated"] = _stamp()
            _write_state(st)
            raise
        finally:
            # ⚠️ (09-Dec) Relay lane LEAK: job khatam hone par lane
            #    release nahi hota tha -> priority file 20 min (TTL) tak
            #    "bulk-pull" ko hold karti rahi. Har web search 8 s extra
            #    wait karta tha (budget khatam -> TIMEOUT error).
            try:
                tms.release_priority(LANE)
            except Exception:
                pass


def _phase_multi(st, progress):
    """Phase 1 - bulk multi-track (status / items / COD / hub)."""
    pending = st.get("multi_pending") or []
    # Resume-safe scrub: rules may have changed since this checkpoint was
    # written.  Excluded IDs must not be sent to TMS.
    visible_pending = store.filter_visible_ids(pending)
    if len(visible_pending) != len(pending):
        st["excluded_removed"] = (st.get("excluded_removed") or 0) + \
            (len(pending) - len(visible_pending))
    pending = visible_pending
    st["multi_pending"] = pending
    if not pending:
        st["phase"] = "detail"
        _write_state(st)
        return
    st["phase"] = "multi"
    _write_state(st)
    while pending:
        if _cancel.is_set():
            st["status"] = "paused"
            st["phase"] = "paused"
            st["error"] = "cancelled by admin"
            st["updated"] = _stamp()
            _write_state(st)
            print("[PULL] stopped by the admin", flush=True)
            return
        chunk = pending[:MULTI_CHUNK]
        recs = tms.multi_track(chunk, chunk=MULTI_CHUNK, timeout=280,
                               stop_check=_cancel.is_set, owner="bulk-pull")
        if recs:
            ingest.merge_shipments(recs, store.DATA_DIR)
        pending = pending[MULTI_CHUNK:]
        st["multi_pending"] = pending
        st["multi_done"] = st.get("multi_done", 0) + len(chunk)
        st["updated"] = _stamp()
        _write_state(st)
        try:
            store.reload()
        except Exception:
            pass
        print("[PULL] multi %d/%d (got %d)" % (st["multi_done"],
                                                st.get("total") or 0,
                                                len(recs)), flush=True)
        if progress:
            progress(st["multi_done"], st.get("total") or 0, "bulk status")
    try:
        paths.trim_memory()
    except Exception:
        pass


def _phase_detail(st, progress):
    """Phase 2 - per-ID customer detail (PII)."""
    pending = st.get("detail_pending") or []
    pending = store.filter_visible_ids(pending)
    st["detail_pending"] = pending
    if not pending:
        return
    st["phase"] = "detail"
    # non-delivered pehle - telecaller ke leads jaldi ready ho
    by_id = store.load()["by_id"]
    pending = sorted(pending,
                     key=lambda s: 0 if (by_id.get(s) or {}).get(
                         "is_delivered") != "YES" else 1)
    st["detail_pending"] = pending
    _write_state(st)
    print("[PULL] detail phase start - %d IDs (%d per wave)"
          % (len(pending), DETAIL_WAVE), flush=True)

    done_set = set()
    retry = []
    # ⚠️ batch ek DICT hona chahiye ({tracking_id: detail}) - merge_details
    # list nahi, dict lega. List bhejne se "AttributeError: 'list' object has
    # no attribute 'items'" aata tha aur poora detail phase crash ho jata tha.
    batch = {}
    errors = 0
    empty = 0
    since_reload = 0
    since_ckpt = 0
    last_fail = 0            # consecutive failures (endpoint down detector)

    def flush(force=False):
        nonlocal batch, since_reload, since_ckpt
        if batch and (force or len(batch) >= DETAIL_BATCH):
            ingest.merge_details(batch, compact=True)
            batch = {}
            # in-memory store refresh (dashboard live dikhe) - har 1000 record
            if force or since_reload >= RELOAD_EVERY:
                since_reload = 0
                try:
                    store.reload()
                except Exception:
                    pass
        # ── checkpoint ──
        # App har 45 min restart hota hai - state file nahi likha to woh
        # 45 min ka kaam dobara hoga. Isliye har 25 record par state likho
        # (370 KB ka write, 1-2 sec me ho jaata hai).
        since_ckpt += 1
        if force or since_ckpt >= CKPT_EVERY:
            since_ckpt = 0
            st["detail_pending"] = [x for x in pending if x not in done_set]
            st["updated"] = _stamp()
            _write_state(st)

    def _pass(ids):
        """Ek wave - list of ids -> (retry_ids, error_count).

        ⚠️ 06-Dec speed fix: pehle har ID ke liye alag thread + alag
        relay push + alag polling loop tha (10 threads → relay pe
        SQLite lock storm → ~2 IDs/s). Ab:
          * ek wave me `DETAIL_WAVE` IDs push hoti hain (1 HTTP call),
          * worker unhe 24 threads me parallel execute karta hai,
          * result bhi 1 fetch call me aata hai.
        Wall-clock per wave ≈ ek TMS call (~5-10s) for 24 IDs.
        """
        nonlocal batch, errors, empty, last_fail, since_reload, since_ckpt
        retry_ids = []
        err_count = 0
        t_start = time.time()
        n_done = 0
        err_sample = ""
        wave_size = max(1, min(int(DETAIL_WAVE or 24), 60))
        for w0 in range(0, len(ids), wave_size):
            if _cancel.is_set():
                # admin ne stop kiya - pending list bach jayegi (resume)
                break
            grp = ids[w0:w0 + wave_size]
            try:
                res = tms.detail_many(grp, timeout=DETAIL_TIMEOUT,
                                       owner=LANE, stop_check=_cancel.is_set,
                                       poll_sleep=POLL_SLEEP,
                                       wave=wave_size)
            except Exception as e:
                res = [(sid, {"_error": "%s: %s" % (type(e).__name__, e)}, 0)
                       for sid in grp]
            for sid, dt, _sec in res:
                err = str((dt or {}).get("_error") or "")
                if dt and not err:
                    batch[sid] = dt
                    done_set.add(sid)
                    st["detail_done"] = st.get("detail_done", 0) + 1
                    last_fail = 0
                elif err:
                    err_count += 1
                    last_fail += 1
                    if not err_sample:
                        err_sample = err[:160]
                    retry_ids.append(sid)
                else:
                    # 200 par koi result nahi - shipment hi nahi hai
                    empty += 1
                    done_set.add(sid)
                since_reload += 1
                n_done += 1
            if progress:
                progress(st.get("detail_done", 0), len(pending),
                         "customer detail")
            # ── naya bulk import chal raha hai to usko priority do ────
            if _import_running() or _contact_running():
                print("[PULL] paused - a bulk import or the customer "
                      "contact fill is running (it has the relay priority)",
                      flush=True)
                break
            el = time.time() - t_start
            rate = n_done / el if el else 0
            print("[PULL] detail %d/%d ok=%d err=%d rate=%.2f/s %s"
                  % (n_done, len(ids), n_done - err_count, err_count,
                     rate, ("last_err=" + err_sample) if err_sample
                     else ""), flush=True)
            flush()
            # sab fail ho raha hai (relay/TMS down) - ruk jao, warna
            # 18k IDs × 90s timeout = kai din ka wait
            if err_count >= 30 and err_count == n_done:
                print("[PULL] detail paused - first %d calls all failed: %s"
                      % (err_count, err_sample), flush=True)
                break
            # ── VPN laptop worker offline ho gaya? ───────────────────
            if n_done % wave_size == 0 and last_fail >= 10:
                w = tms.worker_online()
                if not w.get("ok"):
                    st["status"] = "paused"
                    st["error"] = (
                        "the VPN laptop worker is not available (%s) - "
                        "the pull is paused."
                        % (w.get("reason") or "offline"))
                    _write_state(st)
                    print("[PULL] detail paused - %s" % st["error"],
                          flush=True)
                    break
        return retry_ids, err_count

    # ── main pass ────────────────────────────────────────────────────────
    retry, _ = _pass(pending)
    flush(force=True)

    # ── retry pass (transient errors / endpoint busy) ────────────────────
    for rnd in range(3):
        remaining = [x for x in pending if x not in done_set]
        if not remaining:
            break
        if _cancel.is_set():
            # admin ne stop diya - retry mat karo (pending list bachi rahegi)
            break
        if last_fail > 20:
            # endpoint lag raha hai - thoda ruko, phir try karo
            # ⚠️ (07-Dec) cancel ho gaya hai to ruko mat - sleep chhota karo
            for _i in range(60):
                if _cancel.is_set():
                    break
                time.sleep(1)
        st["detail_pending"] = remaining
        st["updated"] = _stamp()
        _write_state(st)
        retry, err_count = _pass(remaining)
        flush(force=True)
        if err_count:
            errors += err_count

    if retry:
        errors += len(retry)
    st["errors"] = st.get("errors", 0) + errors
    st["empty"] = st.get("empty", 0) + empty
    # jo complete nahi hua (fail / cancel / abort) - wahi pending me rahe
    st["detail_pending"] = [x for x in pending if x not in done_set]
    st["updated"] = _stamp()
    _write_state(st)


def _import_running():
    """Kya naya bulk import (50k-1 lakh IDs) chal raha hai?

    Agar haan to purana pull ruk jaata hai - relay capacity import ke liye.
    """
    try:
        from core import bulkimport
    except ImportError:
        try:
            from . import bulkimport      # type: ignore
        except Exception:
            return False
    try:
        return bool(bulkimport.status().get("running"))
    except Exception:
        return False


def _contact_running():
    """Kya bulk customer-contact fill chal raha hai?

    Woh bhi per-ID detail calls karta hai - dono ek saath chale to TMS
    overload ho jata hai aur calls time out hoti hain. Isliye contact fill
    ko priority dete hain (wo naya missing queue cover karta hai).
    """
    try:
        from core import contact_bulk
    except ImportError:
        try:
            from . import contact_bulk     # type: ignore
        except Exception:
            return False
    try:
        return bool(contact_bulk.status().get("running"))
    except Exception:
        return False


def relay_ok(timeout=25):
    """Relay reachable hai? (pull resume karne se pehle check)"""
    try:
        r = tms.relay("ping", timeout=timeout)
        return bool((r or {}).get("ok"))
    except Exception:
        return False


def resume_if_needed():
    """App boot par pending pull ko resume karo (app restart = normal)."""
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "pull": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    # admin ne stop kiya hai - auto-resume NAHI karna (Resume button se chalega)
    # ⚠️ durable flag check karo - `error` field kisi phase me wipe ho jata hai
    # ⚠️ (07-Dec) SEPARATE FILE flag bhi check karo - state JSON ka stale
    #    in-memory dict `admin_stopped` ko wipe kar deta tha.
    try:
        from core import flags
        if flags.is_set(FLAG):
            return {"ok": True, "skipped": True, "reason": "cancelled",
                    "pull": status()}
    except Exception:
        pass
    if st.get("admin_stopped") or st.get("error") == "cancelled by admin":
        return {"ok": True, "skipped": True, "reason": "cancelled",
                "pull": status()}
    if st.get("status") == "paused":
        # relay abhi down hai? - phir mat chalao (wapas try karenge)
        if not relay_ok():
            print("[PULL] relay down - resume nahi kiya", flush=True)
            return {"ok": True, "skipped": True, "relay": "down"}
    return start()
