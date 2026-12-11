"""BAG FOLLOW-UP - bag search ke baad us bag ke SAARE shipments ka data
All Shipments me daalna.

Problem: bag ID search karne par TMS se bag ka record milta hai jisme us
bag ke shipment IDs hote hain. Lekin un shipments ka apna data (status /
item / COD / hub / pincode / customer) alag se fetch karna padta hai -
warna All Shipments me sirf bag dikhta hai, uske shipments nahi.

Ye module background me:
  1. bag ke shipment IDs nikalta hai (jo app me pehle se nahi hain)
  2. multi-track chunk 1000 se bulk operational data laata hai
     (status / item / COD / hub / pincode) aur data/shipments.json me
     merge karta hai -> All Shipments me turant dikhta hai
  3. (optional) per-ID detail -> customer contact (naam / address / pincode)

Checkpoint PRIVATE state file me hai - app har 45 min restart hota hai
(host ka 60 min limit), to kaam wahi se continue hota hai.

Files:
    private/bag_follow_state.json     progress checkpoint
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
STATE_FILE = os.path.join(PRIVATE_DIR, "bag_follow_state.json")

MULTI_CHUNK = int(os.environ.get("EKART_BAGF_CHUNK", "1000"))
DETAIL_WORKERS = int(os.environ.get("EKART_BAGF_WORKERS", "6"))
DETAIL_BATCH = int(os.environ.get("EKART_BAGF_BATCH", "50"))
DETAIL_TIMEOUT = int(os.environ.get("EKART_BAGF_DETAIL_TIMEOUT", "90"))
RELOAD_EVERY = int(os.environ.get("EKART_BAGF_RELOAD_EVERY", "10000"))
# Relay priority lane ka naam (admin Stop ke baad release karte hain)
LANE = "bag-follow"
# ⚠️ (07-Dec) DURABLE admin-stop flag (separate file - state JSON se safe)
FLAG = "bag-follow.stopped"

_lock = threading.Lock()
_run_lock = threading.Lock()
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
def bag_shipment_ids(bag_ids=None):
    """In bags ke shipment IDs (unique, order me)."""
    bags, index = store.bag_dataset()
    want = set(str(b) for b in (bag_ids or []))
    out = []
    seen = set()
    for b in bags:
        bid = str(b.get("bag_tracking_id") or "")
        if want and bid not in want:
            continue
        for sid in (b.get("shipment_ids") or []):
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    if not want:
        for sid in (index or {}):
            if sid not in seen:
                seen.add(sid)
                out.append(sid)
    # Full exclusion policy is applied BEFORE any TMS bulk-search queue is
    # created.  Prefix/status/RTO excluded IDs never reach the relay.
    return store.filter_visible_ids(out)


def missing_ids(bag_ids=None, refresh=False):
    """Jo shipment IDs app data me nahi hain (ya refresh maanga ho)."""
    store.load()
    have = set(store.load()["by_id"].keys())
    ids = bag_shipment_ids(bag_ids)
    if refresh:
        return ids
    return [i for i in ids if i not in have]


def _fresh_state(bag_ids, with_detail, refresh):
    ids = missing_ids(bag_ids, refresh=refresh)
    return {"status": "running", "phase": "multi",
            "started": _stamp(), "updated": _stamp(),
            "bags": [str(b) for b in (bag_ids or [])],
            "total": len(ids),
            "pending": ids,
            "detail_pending": list(ids) if with_detail else [],
            "done": 0, "found": 0, "errors": 0,
            "with_detail": bool(with_detail),
            "finished": "", "error": ""}


def status():
    """Follow-up ka current state (counts)."""
    st = _read_state()
    st["pending_count"] = len(st.get("pending") or [])
    st["detail_pending_count"] = len(st.get("detail_pending") or [])
    st.pop("pending", None)
    st.pop("detail_pending", None)
    st["running"] = _run_lock.locked()
    st["cancelled"] = _cancel.is_set()
    # ⚠️ (07-Dec) durable flag (separate file) se admin_stopped confirm karo
    try:
        from core import flags
        if flags.is_set(FLAG):
            st["admin_stopped"] = True
            if st.get("status") == "running":
                st["status"] = "paused"
    except Exception:
        pass
    st.setdefault("status", "idle")
    st.setdefault("phase", "idle")
    st.setdefault("total", 0)
    st.setdefault("done", 0)
    st.setdefault("found", 0)
    st.setdefault("errors", 0)
    st.setdefault("with_detail", False)
    st["state_file"] = STATE_FILE
    return st


# ── start / cancel ────────────────────────────────────────────────────────
def start(bag_ids=None, with_detail=False, refresh=False):
    """Bag ke shipments All Shipments me laao (background job).

    `bag_ids` empty / None = saare bag-linked shipments.
    """
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    bag_ids = [str(b) for b in (bag_ids or []) if str(b).strip()]
    if _run_lock.locked():
        # already chal raha hai - naye bag IDs uske queue me daal do
        st = _read_state()
        if bag_ids:
            extra = missing_ids(bag_ids)
            have = set(st.get("pending") or [])
            add = [i for i in extra if i not in have]
            if add:
                st["pending"] = list(st.get("pending") or []) + add
                st["detail_pending"] = list(st.get("detail_pending") or []) + \
                    (add if st.get("with_detail") else [])
                st["total"] = len(st.get("pending") or []) + \
                    (st.get("done") or 0)
                _write_state(st)
        return {"ok": True, "already": True, "follow": status()}
    st = _fresh_state(bag_ids, with_detail, refresh)
    if not st["total"]:
        st["status"] = "done"
        st["phase"] = "done"
        st["finished"] = _stamp()
        _write_state(st)
        return {"ok": True, "job_id": "", "follow": status(),
                "note": "All shipments of these bags are already in the app"}
    _cancel.clear()
    _write_state(st)
    job_id = jobs.start(_run, kind="bag-follow",
                        meta={"bags": len(bag_ids), "total": st["total"]})
    return {"ok": True, "job_id": job_id, "follow": status()}


def cancel():
    """Chalu job rok do (data jo save ho chuka hai wahi rahega).

    ⚠️ `admin_stopped` flag DURABLE hai - isko koi bhi phase ka
       `st["error"] = ""` wipe NAHI kar sakta (warna auto-resume job ko
       dobara chala deta hai aur admin ka Stop bekaar ho jata hai).
    """
    _cancel.set()
    st = _read_state()
    st["admin_stopped"] = True
    if st.get("status") == "running":
        st["status"] = "paused"
        st["error"] = "cancelled by admin"
    _write_state(st)
    # ⚠️ (07-Dec BUG FIX) durable flag SEPARATE FILE me - state JSON ka
    #    stale in-memory dict ise wipe kar deta tha -> auto-resume queue
    #    ko wapas chala deta tha.
    try:
        from core import flags
        flags.set_flag(FLAG, True, note="admin stopped the bag-follow queue")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    return {"ok": True, "follow": status()}


def resume():
    """Paused job wapas chalao."""
    st = _read_state()
    if not st:
        return {"ok": False, "error": "Nothing to resume"}
    if _run_lock.locked():
        return {"ok": True, "already": True, "follow": status()}
    _cancel.clear()
    st["status"] = "running"
    st["error"] = ""
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)          # durable flag hatao
    except Exception:
        pass
    job_id = jobs.start(_run, kind="bag-follow", meta={"resume": True})
    return {"ok": True, "job_id": job_id, "follow": status()}


# ── job body ──────────────────────────────────────────────────────────────
def _run(progress):
    with _run_lock:
        st = _read_state()
        try:
            _phase_multi(st, progress)
            _phase_detail(st, progress)
            left = len(st.get("pending") or []) + \
                len(st.get("detail_pending") or [])
            if _cancel.is_set():
                # ⚠️ (07-Dec) admin ne stop kiya - sahi reason dikhao
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = "cancelled by admin"
                st["admin_stopped"] = True
            elif left:
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = "relay/TMS unavailable - %d shipment(s) pending" % left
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
            return {"total": st.get("total"), "done": st.get("done"),
                    "found": st.get("found"), "errors": st.get("errors"),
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
            #    "bag-follow" ko hold karti rahi. Har web search 8 s
            #    (LANE_PREEMPT_AFTER) extra wait karta tha aur search
            #    ka 40 s budget khatam ho jata tha (TIMEOUT error).
            try:
                tms.release_priority(LANE)
            except Exception:
                pass


def _phase_multi(st, progress):
    """Phase 1 - bulk multi-track (status / item / COD / hub)."""
    pending = st.get("pending") or []
    # ⚠️ RESUME-SAFE: state file purane run se aayi ho to usme excluded
    #    IDs ho sakte hain. Queue banne se PEHLE full exclusion policy
    #    apply karo (excluded ID TMS tak nahi jaana chahiye).
    _vis = store.filter_visible_ids(pending)
    if len(_vis) != len(pending):
        st["excluded_removed"] = (st.get("excluded_removed") or 0) + \
            (len(pending) - len(_vis))
        pending = _vis
        st["pending"] = pending
        st["updated"] = _stamp()
        _write_state(st)
    if not pending:
        st["phase"] = "detail"
        _write_state(st)
        return
    st["phase"] = "multi"
    _write_state(st)
    while pending:
        if _cancel.is_set():
            return
        # ── VPN laptop worker online hai? ───────────────────────────────
        # Laptop offline ho to har chunk 4-5 minute wait karke fail hota
        # hai (relay pe request atak jaati hai).
        w = tms.worker_online()
        if not w.get("ok"):
            st["status"] = "paused"
            st["phase"] = "paused"
            st["error"] = (
                "the VPN laptop worker is not available (%s) - the bag follow "
                "is paused and will continue when the worker is back."
                % (w.get("reason") or "offline"))
            st["updated"] = _stamp()
            _write_state(st)
            print("[BAGFOLLOW] paused - %s" % st["error"], flush=True)
            return
        chunk = pending[:MULTI_CHUNK]
        recs = tms.multi_track(chunk, chunk=MULTI_CHUNK, timeout=280,
                               stop_check=_cancel.is_set, owner="bag-follow")
        if recs:
            ingest.merge_shipments(recs, store.DATA_DIR)
            st["found"] = (st.get("found") or 0) + len(recs)
        pending = pending[MULTI_CHUNK:]
        st["pending"] = pending
        st["done"] = (st.get("done") or 0) + len(chunk)
        st["updated"] = _stamp()
        _write_state(st)
        try:
            store.reload()
        except Exception:
            pass
        print("[BAGFOLLOW] multi %d/%d (got %d)" % (st["done"],
                                                     st.get("total") or 0,
                                                     len(recs)), flush=True)
        if progress:
            progress(st["done"], st.get("total") or 0, "shipment data")
    try:
        paths.trim_memory()
    except Exception:
        pass


def _phase_detail(st, progress):
    """Phase 2 - per-ID customer detail (PII)."""
    pending = st.get("detail_pending") or []
    # Resume-safe scrub (same rule as _phase_multi).
    _vis = store.filter_visible_ids(pending)
    if len(_vis) != len(pending):
        st["excluded_removed"] = (st.get("excluded_removed") or 0) + \
            (len(pending) - len(_vis))
        pending = _vis
        st["detail_pending"] = pending
        st["updated"] = _stamp()
        _write_state(st)
    if not pending:
        return
    st["phase"] = "detail"
    _write_state(st)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    batch = []
    done = 0
    errors = 0
    since_reload = 0
    done_set = set()

    def flush(force=False):
        nonlocal batch, since_reload
        if batch and (force or len(batch) >= DETAIL_BATCH):
            ingest.merge_details(batch, compact=True)
            batch = []
            if force or since_reload >= RELOAD_EVERY:
                since_reload = 0
                try:
                    store.reload()
                except Exception:
                    pass

    def one(sid):
        try:
            dt = tms._detail_raw(sid, timeout=DETAIL_TIMEOUT, circuit=False,
                                 owner="bag-follow")
        except Exception as e:
            dt = {"_error": "%s: %s" % (type(e).__name__, e)}
        return sid, (dt or {})

    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as ex:
        futs = {ex.submit(one, sid): sid for sid in pending}
        for f in as_completed(futs):
            if _cancel.is_set():
                break
            sid = futs[f]
            try:
                _, dt = f.result()
            except Exception:
                dt = {"_error": "failed"}
            if dt and not dt.get("_error"):
                batch.append({sid: dt})
                done_set.add(sid)
            else:
                errors += 1
                done_set.add(sid)
            done += 1
            since_reload += 1
            # checkpoint (app 45 min me restart hota hai)
            st["detail_pending"] = [x for x in pending if x not in done_set]
            st["updated"] = _stamp()
            _write_state(st)
            flush()
            if progress:
                progress(done, len(pending), "customer contact")
            # ── VPN laptop worker offline ho gaya? ───────────────────────
            if done % 25 == 0 and errors >= 10:
                w = tms.worker_online()
                if not w.get("ok"):
                    st["status"] = "paused"
                    st["error"] = (
                        "the VPN laptop worker is not available (%s) - the bag "
                        "follow is paused."
                        % (w.get("reason") or "offline"))
                    st["updated"] = _stamp()
                    _write_state(st)
                    print("[BAGFOLLOW] detail paused - %s" % st["error"],
                          flush=True)
                    break
    flush(force=True)
    st["detail_pending"] = [x for x in pending if x not in done_set]
    st["errors"] = (st.get("errors") or 0) + errors
    st["updated"] = _stamp()
    _write_state(st)
    try:
        store.reload()
    except Exception:
        pass


def resume_if_needed():
    """App boot par pending follow-up resume karo."""
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "follow": status()}
    if _run_lock.locked():
        return {"ok": True, "already": True}
    # admin ne stop kiya hai - auto-resume NAHI (Resume button se chalega)
    # ⚠️ (07-Dec) SEPARATE FILE flag bhi check karo - state JSON ka stale
    #    in-memory dict `admin_stopped` ko wipe kar deta tha.
    try:
        from core import flags
        if flags.is_set(FLAG):
            return {"ok": True, "skipped": True, "reason": "cancelled",
                    "follow": status()}
    except Exception:
        pass
    if st.get("admin_stopped") or st.get("error") == "cancelled by admin":
        return {"ok": True, "skipped": True, "reason": "cancelled",
                "follow": status()}
    return resume()
