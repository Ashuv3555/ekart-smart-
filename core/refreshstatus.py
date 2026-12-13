"""REFRESH ALL STATUSES - visible shipments (after exclusions) ka status +
CS notes refresh (dashboard ka one-click button).

USER (09-Dec): "jitni bhi shipments after exclusions bachi hain unke status
ko refresh karna hoga ... ek button bana do dashboard mai ... one click mai
sab shipment ka status change krke dede" + "isse hume CS note mil jayega".

DO PHASE (background job - web request 60 s par mar jati hai):
  1. multi  : bulk multi-track (status / hub / items / COD) - chunk 1000
  2. detail : per-ID track call - CS notes (events) + customer + timeline

⚠️ (09-Dec) web request 60 s par LiteSpeed HTML 504 mar deta hai (is liye
   dashboard button turant job_id deta hai aur UI progress poll karta hai).

STATE (private/refresh_state.json):
  * checkpoint (app har ~45 min restart hota hai - kaam dobara na ho)
  * progress counters (status changed / CS notes / errors)

SNAPSHOT (private/refresh_snapshot.json):
  * refresh se PEHLE ka status - isse pata chalta hai kitne shipments ka
    status ACTUALLY change hua (alag file taaki state file chhota rahe)

DURABLE stop flag: core/flags.py -> "refresh-status.stopped"
  (admin "Stop" dabane par auto-resume NAHI chalaega)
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
STATE_FILE = os.path.join(PRIVATE_DIR, "refresh_state.json")
# Snapshot (purana status) alag file me - state file chhota rehta hai
# (har checkpoint pe 200 KB likhne se RAM/disk jaldi kharab hoti).
SNAPSHOT_FILE = os.path.join(PRIVATE_DIR, "refresh_snapshot.json")

MULTI_CHUNK = int(os.environ.get("EKART_REFRESH_CHUNK", "1000"))
DETAIL_WAVE = int(os.environ.get("EKART_REFRESH_WAVE", "24"))
DETAIL_BATCH = int(os.environ.get("EKART_REFRESH_BATCH", "100"))
CKPT_EVERY = int(os.environ.get("EKART_REFRESH_CKPT", "25"))
RELOAD_EVERY = int(os.environ.get("EKART_REFRESH_RELOAD_EVERY", "500"))
POLL_SLEEP = float(os.environ.get("EKART_REFRESH_POLL_SLEEP", "0.5"))
DETAIL_TIMEOUT = int(os.environ.get("EKART_REFRESH_DETAIL_TIMEOUT", "90"))
MULTI_TIMEOUT = int(os.environ.get("EKART_REFRESH_MULTI_TIMEOUT", "280"))
# Relay priority lane ka naam (admin Stop ke baad release karte hain)
LANE = "refresh-status"
FLAG = "refresh-status.stopped"

_lock = threading.Lock()
_run_lock = threading.Lock()
# ⚠️ Double-start guard: `jobs.start()` thread ko asynchronously chalaata
#    hai - `_run_lock.locked()` us window me FALSE hota hai. Isliye ek
#    alag Event hai jo `start()` me SYNCHRONOUSLY set hota hai.
_active = threading.Event()
# Admin "Stop" button - job rok do (data safe, checkpoint bacha rehta hai)
_cancel = threading.Event()


def _stamp():
    return isttime.stamp()


def _log(msg, **fields):
    """Audit trail (Logs menu me dikhta hai)."""
    try:
        from core import actlog
        actlog.note_event("refresh", msg, **fields)
    except Exception:
        pass


def _write_json(path, d):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _read_state():
    return _read_json(STATE_FILE)


def _write_state(d):
    return _write_json(STATE_FILE, d)


# ── ID list ──────────────────────────────────────────────────────────────
def _visible_rows():
    """VISIBLE shipment rows -> {shipment_id: row}.

    ⚠️ (09-Dec) BUG FIX: pehle `store.load()["by_id"]` use hota tha -
       lekin `_ByIdView` SQLite se SAARE IDs deta hai (hidden/excluded
       bhi!). Sirf `store.all_shipments()` (= `_View("shipments")`)
       exclusion rules lagata hai.
       User ka rule: "Exclusion ke baad bache saare shipments" - to
       hidden (excluded) shipments kabhi touch nahi hone chahiye.
    """
    out = {}
    try:
        for row in store.all_shipments() or []:
            row = row or {}
            sid = str(row.get("shipment_id") or "")
            if sid:
                out[sid] = row
    except Exception:
        pass
    return out


def visible_ids(non_delivered_only=False):
    """Exclusion ke BAAD bache hue (visible) shipment IDs."""
    rows = _visible_rows()
    out = []
    for sid, rec in rows.items():
        if non_delivered_only:
            if str((rec or {}).get("is_delivered") or "").upper() == "YES":
                continue
        out.append(sid)
    return sorted(out)


def _status_snapshot(ids):
    """Refresh se PEHLE ka status (taaki pata chale kitna status badla).

    ⚠️ Snapshot ALAG file me (refresh_snapshot.json) - state file chhota
       rehta hai (checkpoint har 25 wave pe likhta hai).
    """
    rows = _visible_rows()
    snap = {}
    for sid in ids:
        rec = rows.get(sid) or {}
        snap[sid] = str(rec.get("status") or "")
    _write_json(SNAPSHOT_FILE, snap)
    return snap


def _read_snapshot():
    return _read_json(SNAPSHOT_FILE)


def _status_after(ids):
    """Refresh ke BAAD ka status + shipment-level CS note."""
    rows = _visible_rows()
    out = {}
    for sid in ids:
        rec = rows.get(sid) or {}
        out[sid] = (str(rec.get("status") or ""),
                    str(rec.get("cs_notes") or "").strip())
    return out


def _has_cs_note(dt):
    """Is detail record me koi CS note hai?"""
    dt = dt or {}
    if str(dt.get("fe_app_notes") or "").strip():
        return True
    ecs = dt.get("event_current_status")
    if isinstance(ecs, list) and ecs and isinstance(ecs[0], dict):
        if str(ecs[0].get("cs_notes") or "").strip():
            return True
    for e in (dt.get("events") or []):
        if isinstance(e, dict) and str(e.get("cs_notes") or "").strip():
            return True
    return False


# ── status ───────────────────────────────────────────────────────────────
# ⚠️ (13-Dec round-28) LIVE count cache (30 s) - har 5 s poll par full
#    scan nahi hota (bade dataset par mehnga).
_live_cache = {"at": 0.0, "total": 0, "non_delivered": 0}


def _live_counts(max_age=30.0):
    """CURRENT visible counts -> (total, non_delivered).

    ⚠️ USER RULE (13-Dec): "Refresh all shipment statuses section pr jo
    dashboard mai hai uska count of shipments sahi nahi aa raha hai".
    Pehle UI `state.total` (job START ka snapshot) dikhaata tha - naye
    import / exclusion badalne par wo STALE ho jata tha. Ab live count
    bhi milta hai (dashboard ke number ke saath match).
    """
    now = time.time()
    if now - float(_live_cache.get("at") or 0) > max_age:
        rows = _visible_rows()
        total = len(rows)
        nd = 0
        for rec in rows.values():
            if str((rec or {}).get("is_delivered") or "").upper() != "YES":
                nd += 1
        _live_cache["at"] = now
        _live_cache["total"] = total
        _live_cache["non_delivered"] = nd
    return int(_live_cache["total"]), int(_live_cache["non_delivered"])


def status():
    """Refresh job ka current state (counts + pending)."""
    st = _read_state()
    st["pending_multi"] = len(st.get("multi_pending") or [])
    st["pending_detail"] = len(st.get("detail_pending") or [])
    try:
        from core import flags
        if flags.is_set(FLAG):
            st["admin_stopped"] = True
            if st.get("status") == "running":
                st["status"] = "paused"
    except Exception:
        pass
    # badi list bhejne ki zaroorat nahi (2,000+ IDs = 100 KB response)
    st.pop("multi_pending", None)
    st.pop("detail_pending", None)
    st.pop("snapshot", None)
    st["running"] = _run_lock.locked() or _active.is_set()
    st["state_file"] = STATE_FILE
    st.setdefault("status", "idle")
    st.setdefault("phase", "idle")
    st.setdefault("total", 0)
    st.setdefault("multi_done", 0)
    st.setdefault("detail_done", 0)
    st.setdefault("status_changed", 0)
    st.setdefault("cs_notes", 0)
    st.setdefault("errors", 0)
    st.setdefault("error", "")
    # ⚠️ (13-Dec round-28) LIVE counts - dashboard ke number ke saath match.
    #    `total` = job START ka snapshot hai (stale ho sakta hai - naye
    #    import / exclusion badalne par). UI ko dono dikhane chahiye.
    try:
        lt, lnd = _live_counts()
    except Exception:
        lt, lnd = 0, 0
    st["live_total"] = int(lt)
    st["live_non_delivered"] = int(lnd)
    return st


# ── start / cancel / resume ──────────────────────────────────────────────
def _fresh_state(non_delivered_only=False):
    ids = visible_ids(non_delivered_only=non_delivered_only)
    snap = _status_snapshot(ids)
    return {"status": "running", "phase": "multi",
            "started": _stamp(), "updated": _stamp(), "finished": "",
            "total": len(ids),
            "non_delivered_only": bool(non_delivered_only),
            "multi_pending": list(ids),
            "detail_pending": list(ids),
            "multi_done": 0, "detail_done": 0,
            "status_changed": 0, "cs_notes": 0, "errors": 0,
            "snapshot_count": len(snap),
            "error": ""}


def start(reset=False, non_delivered_only=False):
    """Refresh shuru karo (already chal raha ho to wahi job chalega)."""
    if not tms.secret():
        return {"ok": False,
                "error": "EKART_RELAY_SECRET is not configured"}
    # ⚠️ Pehle running check - warna `reset=True` se chal raha job ka
    #    state file wipe ho jata tha (2 job ek saath chalte).
    if _active.is_set() or _run_lock.locked():
        return {"ok": True, "already": True, "refresh": status()}
    _cancel.clear()
    st = _read_state()
    if reset:
        st = {}
    if st.get("status") == "done" and not st.get("multi_pending") \
            and not st.get("detail_pending"):
        if not reset:
            return {"ok": False,
                    "error": "Refresh already finished - press it again to "
                             "run a new refresh.",
                    "refresh": status()}
    if not st or st.get("status") in (None, "idle"):
        st = _fresh_state(non_delivered_only=non_delivered_only)
        _write_state(st)
    elif non_delivered_only and not st.get("non_delivered_only"):
        # naya scope (sirf non-delivered) - fresh list banao
        st = _fresh_state(non_delivered_only=True)
        _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)
    except Exception:
        pass
    _active.set()
    try:
        job_id = jobs.start(_run, kind="refresh-status", meta={})
    except Exception:
        _active.clear()
        raise
    _log("status refresh started", job=job_id,
         total=st.get("total"), reset=bool(reset),
         non_delivered_only=bool(non_delivered_only))
    return {"ok": True, "job_id": job_id, "refresh": status()}


def cancel():
    """Admin ne refresh rok diya - data safe, checkpoint bacha rahega."""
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
        flags.set_flag(FLAG, True, note="admin stopped the refresh job")
    except Exception:
        pass
    try:
        tms.release_priority(LANE)
    except Exception:
        pass
    print("[REFRESH] stop requested by the admin", flush=True)
    _log("status refresh stopped by admin")
    return {"ok": True, "refresh": status()}


def resume():
    """Paused refresh ko wapas chalao."""
    if _active.is_set() or _run_lock.locked():
        return {"ok": True, "already": True, "refresh": status()}
    _cancel.clear()
    st = _read_state()
    if st.get("status") == "done":
        return {"ok": False, "error": "Refresh already finished",
                "refresh": status()}
    if st.get("error") == "cancelled by admin":
        st["error"] = ""
        st["status"] = "running"
        _write_state(st)
    st = _read_state()
    st["status"] = "running"
    st["admin_stopped"] = False        # admin ne khud resume bola -> OK
    _write_state(st)
    try:
        from core import flags
        flags.clear_flag(FLAG)
    except Exception:
        pass
    _active.set()
    try:
        job_id = jobs.start(_run, kind="refresh-status", meta={})
    except Exception:
        _active.clear()
        raise
    _log("status refresh resumed", job=job_id,
         total=st.get("total"))
    return {"ok": True, "job_id": job_id, "refresh": status()}


def relay_ok(timeout=25):
    """Relay reachable hai? (resume karne se pehle check)"""
    try:
        r = tms.relay("ping", timeout=timeout)
        return bool((r or {}).get("ok"))
    except Exception:
        return False


def resume_if_needed():
    """App boot par pending refresh ko resume karo (app restart = normal)."""
    st = _read_state()
    if st.get("status") not in ("running", "paused"):
        return {"ok": True, "skipped": True, "refresh": status()}
    if _active.is_set() or _run_lock.locked():
        return {"ok": True, "already": True}
    try:
        from core import flags
        if flags.is_set(FLAG):
            return {"ok": True, "skipped": True, "reason": "cancelled",
                    "refresh": status()}
    except Exception:
        pass
    if st.get("admin_stopped") or st.get("error") == "cancelled by admin":
        return {"ok": True, "skipped": True, "reason": "cancelled",
                "refresh": status()}
    if st.get("status") == "paused":
        if not relay_ok():
            print("[REFRESH] relay down - resume nahi kiya", flush=True)
            return {"ok": True, "skipped": True, "relay": "down"}
    return start()


# ── job body ─────────────────────────────────────────────────────────────
def _import_running():
    """Naya bulk import chal raha hai? (usko relay priority do)"""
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


def _run(progress):
    """Background job body - dono phase, checkpoint ke saath."""
    with _run_lock:
        st = _read_state()
        if not st or st.get("status") in (None, "idle"):
            st = _fresh_state()
            _write_state(st)
        elif st.get("status") == "paused":
            # ⚠️ Resume: paused state se chal rahe hain - status wapas
            #    "running" karna zaroori hai, warna detail phase skip ho
            #    jayega (multi phase ke baad status check).
            st["status"] = "running"
            st["error"] = ""
            st["updated"] = _stamp()
            _write_state(st)
        try:
            tms.hold_priority(LANE)
            _phase_multi(st, progress)
            # ⚠️ multi phase pause ho gaya (relay/VPN down) to detail phase
            #    mat chalao - warna 2,000 IDs × 90 s ka wait.
            if st.get("status") != "paused":
                _phase_detail(st, progress)
            left = len(st.get("multi_pending") or []) \
                + len(st.get("detail_pending") or [])
            if _cancel.is_set():
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = "cancelled by admin"
                st["admin_stopped"] = True
                print("[REFRESH] stopped by the admin", flush=True)
            elif left:
                st["status"] = "paused"
                st["phase"] = "paused"
                # ⚠️ Agar phase ne SPECIFIC reason diya hai (VPN off /
                #    worker offline) to usko mat over-write karo.
                prev = str(st.get("error") or "")
                if not prev or prev.startswith("relay/TMS unavailable"):
                    st["error"] = ("relay/TMS unavailable - %d IDs pending"
                                   % left)
                print("[REFRESH] paused - %d IDs still pending (%s)"
                      % (left, st.get("error")), flush=True)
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
            _log("status refresh finished", status=st.get("status"),
                 total=st.get("total"), multi_done=st.get("multi_done"),
                 detail_done=st.get("detail_done"),
                 status_changed=st.get("status_changed"),
                 cs_notes=st.get("cs_notes"), errors=st.get("errors"),
                 pending=left)
            return {"total": st.get("total"),
                    "multi_done": st.get("multi_done"),
                    "detail_done": st.get("detail_done"),
                    "status_changed": st.get("status_changed"),
                    "cs_notes": st.get("cs_notes"),
                    "errors": st.get("errors"),
                    "pending": left}
        except Exception as e:
            st["status"] = "paused"
            st["error"] = "%s: %s" % (type(e).__name__, e)
            st["updated"] = _stamp()
            _write_state(st)
            raise
        finally:
            try:
                tms.release_priority(LANE)
            except Exception:
                pass
            _active.clear()


def _phase_multi(st, progress):
    """Phase 1 - bulk multi-track (status / hub / items / COD)."""
    pending = st.get("multi_pending") or []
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
            print("[REFRESH] stopped by the admin", flush=True)
            return
        chunk = pending[:MULTI_CHUNK]
        try:
            recs = tms.multi_track(chunk, chunk=MULTI_CHUNK,
                                   timeout=MULTI_TIMEOUT,
                                   stop_check=_cancel.is_set, owner=LANE)
        except Exception as e:
            print("[REFRESH] multi chunk failed: %s: %s"
                  % (type(e).__name__, str(e)[:140]), flush=True)
            recs = {}
        if not recs:
            # ⚠️ ZERO records - ya to relay/TMS down hai (VPN laptop
            #    off) ya IDs TMS me hi nahi hain. Worker offline ho to
            #    chunk WAPAS pending me chhod do (warna wo shipments
            #    kabhi refresh nahi honge) aur job pause kar do.
            w = tms.worker_online()
            if not w.get("ok"):
                st["multi_pending"] = pending
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = (
                    "the VPN laptop worker is not available (%s) - the "
                    "refresh is paused and will continue when the worker "
                    "is back." % (w.get("reason") or "offline"))
                st["updated"] = _stamp()
                _write_state(st)
                print("[REFRESH] paused - %s" % st["error"], flush=True)
                return
            st["errors"] = int(st.get("errors") or 0) + len(chunk)
        if recs:
            try:
                ingest.merge_shipments(recs, store.DATA_DIR)
            except Exception as e:
                print("[REFRESH] merge failed: %s: %s"
                      % (type(e).__name__, str(e)[:140]), flush=True)
        pending = pending[MULTI_CHUNK:]
        st["multi_pending"] = pending
        st["multi_done"] = st.get("multi_done", 0) + len(chunk)
        st["updated"] = _stamp()
        _write_state(st)
        try:
            store.reload()
        except Exception:
            pass
        # ⚠️ (10-Dec) PINCODE CHANGE CHECK - TMS multi-track ne status +
        #    pincode update kiya hai. Naya pincode DP ke area me nahi hai
        #    to order delivery boy se hat jana chahiye (user rule).
        try:
            from core import pinwatch
            _pc = pinwatch.revalidate(list(recs.keys()), by="tms-refresh",
                                      status="", source="tms-refresh")
            if _pc.get("removed"):
                st["pincode_changed_removed"] = int(
                    st.get("pincode_changed_removed") or 0) + int(
                        _pc.get("removed") or 0)
                print("[REFRESH] pincode change - %d order(s) delivery boy "
                      "se hataye" % _pc.get("removed"), flush=True)
        except Exception as e:
            print("[REFRESH] pincode check failed: %s"
                  % str(e)[:140], flush=True)
        print("[REFRESH] multi %d/%d (got %d)"
              % (st["multi_done"], st.get("total") or 0, len(recs)), flush=True)
        if progress:
            progress(st["multi_done"], st.get("total") or 0, "status refresh")
    # ── kitne shipments ka status ACTUALLY badla + CS notes ─────────────
    snap = _read_snapshot()
    after = _status_after(st.get("detail_pending") or [])
    changed = 0
    notes = 0
    for sid, (new_st, note) in after.items():
        old = snap.get(sid)
        if old is not None and str(new_st or "") != str(old or ""):
            changed += 1
        if note:
            notes += 1
    st["status_changed"] = int(st.get("status_changed") or 0) + changed
    st["cs_notes"] = int(st.get("cs_notes") or 0) + notes
    st["updated"] = _stamp()
    _write_state(st)
    try:
        os.remove(SNAPSHOT_FILE)
    except Exception:
        pass
    print("[REFRESH] status changed for %d shipment(s), %d CS note(s) "
          "(shipment level)" % (changed, notes), flush=True)


def _phase_detail(st, progress):
    """Phase 2 - per-ID detail (CS notes / events / customer)."""
    pending = st.get("detail_pending") or []
    if not pending:
        return
    st["phase"] = "detail"
    _write_state(st)
    print("[REFRESH] detail phase start - %d IDs (%d per wave)"
          % (len(pending), DETAIL_WAVE), flush=True)
    done_set = set()
    batch = {}
    errors = 0
    cs_notes = 0
    since_reload = 0
    since_ckpt = 0
    wave = max(1, min(int(DETAIL_WAVE or 24), 60))

    def flush(force=False):
        nonlocal batch, since_reload, since_ckpt
        if batch and (force or len(batch) >= DETAIL_BATCH):
            # ⚠️ compact=False - events (CS notes) chahiye! compact=True
            #    events/attributes chha deta hai (CS notes gayab).
            try:
                ingest.merge_details(batch, compact=False)
            except Exception as e:
                print("[REFRESH] detail merge failed: %s: %s"
                      % (type(e).__name__, str(e)[:140]), flush=True)
            batch = {}
            if force or since_reload >= RELOAD_EVERY:
                since_reload = 0
                try:
                    store.reload()
                except Exception:
                    pass
        since_ckpt += 1
        if force or since_ckpt >= CKPT_EVERY:
            since_ckpt = 0
            st["detail_pending"] = [x for x in pending if x not in done_set]
            st["updated"] = _stamp()
            _write_state(st)

    i = 0
    wave_fail = 0
    while i < len(pending):
        if _cancel.is_set():
            break
        grp = pending[i:i + wave]
        i += wave
        try:
            res = tms.detail_many(grp, timeout=DETAIL_TIMEOUT, owner=LANE,
                                   stop_check=_cancel.is_set,
                                   poll_sleep=POLL_SLEEP, wave=wave)
        except Exception as e:
            print("[REFRESH] detail wave failed: %s: %s"
                  % (type(e).__name__, str(e)[:140]), flush=True)
            res = []
        got = 0
        for sid, dt, _sec in (res or []):
            err = str((dt or {}).get("_error") or "")
            if dt and not err:
                batch[sid] = dt
                done_set.add(sid)
                got += 1
                st["detail_done"] = st.get("detail_done", 0) + 1
                if _has_cs_note(dt):
                    cs_notes += 1
            elif err:
                errors += 1
            else:
                done_set.add(sid)
                got += 1
            since_reload += 1
        # ⚠️ Puri wave fail (0 record) + worker offline -> ruk jao.
        #    Warna 2,000 IDs × 90 s = kai ghante ka wait, aur koi data
        #    aayega hi nahi. Resume par wahi wave dubara try hogi.
        if not got:
            wave_fail += 1
            w = tms.worker_online()
            if not w.get("ok") and wave_fail >= 2:
                st["detail_pending"] = [x for x in pending if x not in done_set]
                st["status"] = "paused"
                st["phase"] = "paused"
                st["error"] = (
                    "the VPN laptop worker is not available (%s) - the "
                    "refresh is paused and will continue when the worker "
                    "is back." % (w.get("reason") or "offline"))
                st["updated"] = _stamp()
                _write_state(st)
                print("[REFRESH] paused - %s" % st["error"], flush=True)
                flush(force=True)
                return
        else:
            wave_fail = 0
        flush()
        if progress:
            progress(st.get("detail_done", 0), len(pending),
                     "CS notes + customer detail")
        # naya bulk import chal raha hai to usko priority do
        if _import_running():
            print("[REFRESH] paused - a bulk import is running (it has the "
                  "relay priority)", flush=True)
            break
    flush(force=True)
    st["cs_notes"] = int(st.get("cs_notes") or 0) + cs_notes
    st["errors"] = int(st.get("errors") or 0) + errors
    st["detail_pending"] = [x for x in pending if x not in done_set]
    st["updated"] = _stamp()
    _write_state(st)
    print("[REFRESH] detail done - %d IDs, %d CS note(s), %d error(s)"
          % (st.get("detail_done") or 0, cs_notes, errors), flush=True)
